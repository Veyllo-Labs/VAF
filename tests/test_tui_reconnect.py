# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The attached terminal connects again by itself (vaf/cli/tui_app/service_bridge.py, WHEN THE
CONNECTION ENDS): the idle terminal is simply there again, no message is sent twice and none
disappears without a word, the old token goes only to the service's own process, and quitting
works in every phase.

`attach_harness.FakeService.successor` is the service that answers next; `link` ends a connection
and says what the terminal finds after it. Two groups ask the real `/ws` handler, with real token
rows. Each test names the mutation it catches.
"""
import contextlib
import os
import subprocess
import sys
import textwrap
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from attach_harness import FakeService, Recorder
from test_tui_service_bridge import (  # noqa: F401
    CHAT, _frames, _notes, _run, _settle, _start, _until, attached_app, boot)
from vaf.cli.tui_app import service_bridge as sb

ROOT = Path(__file__).resolve().parents[1]
OTHER = "web_chat-other-0002"
THIRD = "web_chat-third-0003"


def _instance(pid):
    from vaf.core.instance import Instance
    return Instance(pid=pid, mode="tray")


@pytest.fixture
def link(boot):  # noqa: F811
    """`boot` with a running service, pid 1. `lose(running=, back=, **changes)` ends the
    connection: the same process (`running`) or another one answers next, or none yet
    (`back=False`, until `back()`)."""
    boot.running = _instance(1)

    def lose(*, running=False, back=True, **changes):
        old = boot.service
        after = old.successor(running=running, **changes)
        found = boot.running if running else _instance(boot.running.pid + 1)

        def _back():
            boot.service, boot.running = after, found
        boot.running = None
        if back:
            _back()
        else:
            boot.running = None
        boot.back = _back
        old.close()
        return after
    boot.lose = lose

    def opened(session_id=CHAT):
        boot.bridge, boot.events = boot.run(session_id)
        _start(boot.bridge)
        return boot.bridge, boot.events
    boot.opened = opened
    boot.notes = lambda: [n for (n,) in boot.events.of("system_note")]
    boot.again = lambda: _until(lambda: len(boot.tokens) > 1 and not boot.bridge._closed)
    return boot


def _stream(service, text, turn=None, sid=CHAT):
    frame = {"type": "agent_message_update", "sessionId": sid, "role": "assistant", "round": 1,
             "content": text}
    service.push(frame if turn is None else dict(frame, turnId=turn))


def _said(events):
    return [c[1] for c in events.calls if c[0] == "agent_chunk"]


# ── an idle terminal ────────────────────────────────────────────────────────────────

def test_an_idle_terminal_comes_back(attached_app, boot):  # noqa: F811
    """The service is gone and comes back as another process: without a key the terminal is on
    the same chat, everything on screen stays, and the next message is answered. MUTATION: end
    the reader at the first close; draw the chat anew every time - red."""
    from vaf.cli.tui_app.widgets import AgentMessage, TopBar, UserMessage
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(AgentMessage)) == 1)
        bar, before = app.query_one("#topbar", TopBar), list(app.transcript.children)
        after = service.successor()
        service.close()
        assert await _settle(pilot, lambda: any(sb.LOST_NOTE in n for n in _notes(app)))
        assert "connecting" in bar._shown_left and not bar.working
        boot.service, boot.running = after, _instance(2)
        assert await _settle(pilot, lambda: any(sb.CONNECTED_NOTE in n for n in _notes(app)))
        assert await _settle(pilot, lambda: "ready" in bar._shown_left)
        assert list(app.transcript.children)[:len(before)] == before
        assert len(app.transcript.children) == len(before) + 2      # the two lines
        assert bridge.session.id == CHAT
        app._send_user("are you there?")
        assert after.sent[-1]["content"] == "are you there?"
        _stream(after, "Yes.")
        after.push({"type": "message_complete", "sessionId": CHAT, "content": "Yes."})
        assert await _settle(pilot, lambda: len(app.query(AgentMessage)) == 2
                             and "ready" in bar._shown_left)
        assert len(app.query(UserMessage)) == 2
    _run(app, drive)


# ── the real handler, real token rows ───────────────────────────────────────────────

@pytest.fixture
def real(monkeypatch, tmp_path):
    """VAF's own `/ws` over real token rows (SQLite). `serve()` starts a server on a free port,
    which `internal_api_base` then names; `mint(hours)` makes a terminal's token; `terminal`
    opens a bridge with it. The look at who listens is the real one: the server's process is
    this one."""
    import asyncio

    import uvicorn

    import vaf.core.instance as instance
    import vaf.core.parent_relay as parent_relay
    from auth_harness import JWT_SECRET, Harness
    from door_harness import serving
    from server_app import shared_app
    from vaf.auth import sessions
    from vaf.core.config import get_local_admin_username
    from vaf.core.task_queue import TaskQueue
    from vaf.harness.web_interface import get_web_interface
    from vaf.harness.ws_client import ServiceSocket

    h = Harness(monkeypatch)
    monkeypatch.setattr("vaf.auth.crypto.get_jwt_secret", lambda: JWT_SECRET)
    h.add_user(get_local_admin_username(), "admin-password-1", role="admin",
               no_second_factor=True)
    monkeypatch.setattr(TaskQueue, "_instance", None)
    monkeypatch.setenv("VAF_WEBUI_ACTIVE", "0")
    manager = get_web_interface()
    monkeypatch.setattr(manager, "_server_loop", manager._server_loop)
    world = SimpleNamespace(h=h, base="", dials=[], service=_instance(os.getpid()),
                            manager=manager, bridges=[])
    monkeypatch.setattr(instance, "find_service", lambda: world.service)
    monkeypatch.setattr(instance, "read_record", lambda: world.service)
    monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: pid == os.getpid())
    monkeypatch.setattr(parent_relay, "internal_api_base", lambda: world.base)
    monkeypatch.setattr(sb, "RETRY_S", 0.05)
    connect = ServiceSocket.connect.__func__
    monkeypatch.setattr(ServiceSocket, "connect", classmethod(
        lambda cls, token, **k: (world.dials.append(k["base"]), connect(cls, token, **k))[1]))

    @contextlib.contextmanager
    def serve():
        loops = []

        def _loop():
            loops.append(asyncio.new_event_loop())
            return loops[-1]
        config = uvicorn.Config(shared_app(), lifespan="off", log_level="error")
        with serving(config, _loop) as (port, _server):
            manager.set_server_loop(loops[0])
            world.base = f"http://127.0.0.1:{port}"
            yield world.base
            manager._server_loop = None

    def mint(hours=12.0):
        async def _mint(db):
            return (await sessions.mint_terminal_token(
                db, h.user(get_local_admin_username()), hours=hours))[0]
        return h.run_db(_mint)

    def terminal(token, ends_in=12 * 3600.0):
        events = Recorder()
        bridge = sb.ServiceBridge(ServiceSocket.connect(token, base=world.base), events,
                                  token=token, token_ends=time.time() + ends_in,
                                  service=world.service)
        world.bridges.append(bridge)
        bridge.open_chat(None)
        bridge.start()
        return bridge, events
    world.serve, world.mint, world.terminal = serve, mint, terminal
    yield world
    for bridge in world.bridges:
        bridge.shutdown()


def _message_stored(bridge, text, answer):
    """The runner's end of a turn, on disk."""
    from vaf.core.session import SessionManager
    store = SessionManager()
    chat = store.load(bridge.session.id, restore_state=False, repoint=False)
    chat.add_message("user", text)
    chat.add_message("assistant", answer)
    store.save(chat)


def test_over_the_real_handler(real, monkeypatch):
    """The service stops and starts again on another port: the same chat, the same token, no
    word about the chat, and a message goes through. MUTATION: end the reader at the first close;
    ask for a new chat instead of the one on screen - red."""
    from vaf.core.task_queue import TaskQueue
    monkeypatch.setattr(sb, "SAY_LOST_S", 0.0)      # ten seconds, as long as the wait below
    token = real.mint()
    with real.serve() as first:
        bridge, events = real.terminal(token)
        chat = bridge.session.id
        _message_stored(bridge, "first question", "first answer")
        bridge.session.messages = [{"role": "user", "content": "first question"},
                                   {"role": "assistant", "content": "first answer"}]
    assert _until(lambda: (sb.LOST_NOTE,) in events.of("system_note"), 10)
    with real.serve() as second:
        assert _until(lambda: not bridge._closed, 10)
        assert first != second and real.dials[-1] == second
        assert bridge.session.id == chat
        assert [m["content"] for m in bridge.session.messages] == ["first question",
                                                                   "first answer"]
        assert events.of("system_note") == [(sb.LOST_NOTE,), (sb.CONNECTED_NOTE,)]
        assert events.of("transcript_replay") == []
        assert events.of("presence")[-1] == ("idle", "")
        assert bridge.submit_turn("second question")
        assert _until(lambda: TaskQueue().get_queue_size() >= 1, 10)
        assert _until(lambda: list(bridge._unfinished[chat].values()) != [None], 10)
    assert len(real.h.sessions()) == 1


@pytest.mark.parametrize("ended", ["while it ran", "while none ran"])
def test_an_ended_sign_in_stays_ended(real, ended):
    """Settings, Account ends the sign-in: the terminal does not come back, says so, and makes no
    other token. MUTATION: take HTTP 403 for a try that may succeed later; mint again - red."""
    from vaf.auth import sessions
    from vaf.auth.crypto import token_hash_for_db
    token = real.mint()

    def _end():
        real.h.run_db(lambda db: sessions.end_session(db, token))
    with real.serve():
        bridge, events = real.terminal(token)
        if ended == "while it ran":
            _end()
            real.manager.close_session_connections(token_hash_for_db(token))
            assert _until(lambda: bridge._ended_note, 10)
    if ended == "while none ran":
        _end()
        with real.serve():
            assert _until(lambda: bridge._ended_note, 10)
    assert bridge._ended_note == bridge.send_refusal() == sb.SIGNED_OUT_NOTE
    assert events.of("presence")[-1] == ("disconnected", "")
    assert not _until(lambda: bridge._reader.is_alive(), 0.2)
    assert len(real.h.sessions()) == 1


def test_an_expired_token_is_not_sent(real, monkeypatch):
    """With the local network on, the service takes an expired token from this machine for the
    machine's own window: the terminal is the one that must not send it. MUTATION: drop the look
    at the clock - red."""
    from vaf.core.config import Config
    from vaf.harness.ws_client import ServiceSocket
    real_get = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: True if key == "local_network_enabled"
        else real_get(key, default)))
    token = real.mint(hours=-1)
    with real.serve() as base:
        ServiceSocket.connect(token, base=base).close()          # accepted, though it expired
        bridge, events = real.terminal(token, ends_in=59.0)      # less than the minute kept back
        dials = len(real.dials)
        bridge._socket.close()
        assert _until(lambda: bridge._ended_note, 10)
        assert bridge._ended_note == sb.EXPIRED_NOTE and len(real.dials) == dials
        assert events.of("system_note") == [(sb.EXPIRED_NOTE,)]


# ── who gets the token ──────────────────────────────────────────────────────────────

def test_no_token_for_a_foreign_port(boot, monkeypatch):  # noqa: F811
    """Another program holds the web server's port while the service runs: it gets nothing, and
    the terminal connects once the service's own process serves. MUTATION: connect without the
    look - red."""
    import socket

    import vaf.core.instance as instance
    import vaf.core.parent_relay as parent_relay
    child = subprocess.Popen([sys.executable, "-c", textwrap.dedent("""
        import socket
        s = socket.create_server(("127.0.0.1", 0))
        print(s.getsockname()[1], flush=True)
        s.accept()
        print("reached", flush=True)
        """)], stdout=subprocess.PIPE, text=True)
    own = socket.create_server(("127.0.0.1", 0))
    try:
        port = SimpleNamespace(now=int(child.stdout.readline()))
        boot.running = me = _instance(os.getpid())
        bridge, _events = boot.run(CHAT)
        monkeypatch.undo_look()
        monkeypatch.setattr(instance, "is_live_vaf_pid", lambda pid: True)
        monkeypatch.setattr(instance, "read_record", lambda: me)
        monkeypatch.setattr(parent_relay, "internal_api_base",
                            lambda: f"http://127.0.0.1:{port.now}")
        looks = []
        check = sb._check_serving
        monkeypatch.setattr(sb, "_check_serving", lambda *a, **k: (looks.append(1), check(*a, **k)))
        old, boot.service = boot.service, boot.service.successor()
        old.close()
        _start(bridge)
        assert _until(lambda: len(looks) > 3)
        assert len(boot.tokens) == 1 and child.poll() is None
        port.now = own.getsockname()[1]
        assert _until(lambda: not bridge._closed)
        assert boot.tokens[1:] == [("tok", f"http://127.0.0.1:{port.now}")]
    finally:
        own.close()
        child.kill()
        said = child.communicate(timeout=10)[0]
    assert "reached" not in said


@pytest.fixture
def monkeypatch(monkeypatch):
    """pytest's own, plus `undo_look()`: the real `wait_until_serving` behind the look at the
    port, which `boot` replaces."""
    import vaf.core.instance as instance
    looked = instance.wait_until_serving
    monkeypatch.undo_look = lambda: monkeypatch.setattr(instance, "wait_until_serving", looked)
    return monkeypatch


def test_the_service_is_found_anew(link, monkeypatch):
    """Another process on another port (its TLS was switched on): both are asked for at the try,
    and the token goes to the address that was looked at. MUTATION: keep the service or the
    address of the start; skip the look - red."""
    import vaf.core.parent_relay as parent_relay
    base = SimpleNamespace(now="http://127.0.0.1:8001")
    monkeypatch.setattr(parent_relay, "internal_api_base", lambda: base.now)
    link.opened()
    base.now = "http://127.0.0.1:8005"
    link.lose()
    assert link.again()
    # Before the token is made, before the connection, and once the port has answered.
    assert link.looked == [(1, 8001)] * 3 + [(2, 8005)] * 2
    assert link.tokens == [("tok", "http://127.0.0.1:8001"), ("tok", "http://127.0.0.1:8005")]
    assert link.minted == 1


# ── what is final ───────────────────────────────────────────────────────────────────

def _refused(final="", code=0):
    from vaf.harness.ws_client import ServiceRefused
    return ServiceRefused("no", code=code, final=final)


@pytest.mark.parametrize("why, sentence", [
    ("signed out", sb.SIGNED_OUT_NOTE), ("other version", sb.OTHER_VERSION_NOTE),
    ("no greeting", sb.NO_GREETING_NOTE),
    ("expired", sb.EXPIRED_NOTE), ("nobody answers", ""), ("web server silent", ""),
    ("other account", ""), ("other folder", ""), ("no service", ""), ("an error", ""),
    ("chat silent", ""), ("chat unreadable", "")])
def test_what_is_final(link, monkeypatch, why, sentence):
    """Some ends are final, each with its sentence and no later try; after anything else the
    terminal goes on until the service is there. MUTATION: treat a refused port as final; go on
    after a final end; say of an unreadable chat that the connection ended - red."""
    import vaf.core.instance as instance
    bridge, events = link.opened()
    searches = []
    find = instance.find_service
    monkeypatch.setattr(instance, "find_service", lambda: (searches.append(1), find())[1])
    after = link.service.successor()
    if why in ("signed out", "other version", "no greeting"):
        link.refuses = _refused(final=why)
    elif why == "expired":
        bridge._token_ends = time.time() + 30
    elif why == "nobody answers":
        link.refuses = _refused()
    elif why == "an error":
        link.refuses = RuntimeError("never seen before")
    elif why == "no service":
        link.running = None
    elif why == "chat silent":
        monkeypatch.setattr(sb, "OPEN_TIMEOUT_S", 0.05)
        after.unanswered = {CHAT}
    elif why == "chat unreadable":
        after.unloadable = {CHAT}           # `failed`: it may be readable again later
    else:
        link.serving = {"web server silent": instance.NOT_SERVING,
                        "other account": instance.OTHER_ACCOUNT,
                        "other folder": instance.OTHER_FOLDER}[why]
    old, link.service = link.service, after
    old.close()
    if sentence:
        assert _until(lambda: not bridge._reader.is_alive())
        assert link.notes() == [sentence] and events.of("presence")[-1] == ("disconnected", "")
        assert bridge.send_refusal() == bridge.command_refusal("model") == sentence
        asked = len(searches)
        assert asked == (0 if why == "expired" else 1)
        return
    assert _until(lambda: len(searches) > 3)
    assert bridge.send_refusal() == sb.CLOSED_NOTE
    assert events.of("presence")[-1] == ("connecting", "")
    link.refuses, link.serving, link.running = None, instance.SERVING, _instance(1)
    after.unloadable, after.unanswered = set(), set()
    after.closed.clear()
    link.service = after.successor()
    assert link.again()
    if why == "chat unreadable":
        # A VAF that answers and only cannot read the chat is not away; said once, not per try.
        said = sb.UNREADABLE_NOTE.format(chat='chat "Chat 0001"', said=(
            "This chat's file is there, but VAF cannot read it. VAF's log usually names the "
            "reason."))
        assert link.notes()[0] == said and link.notes().count(said) == 1
        assert link.notes()[-1] == sb.CONNECTED_NOTE
        return
    assert link.notes() == [sb.LOST_NOTE, sb.CONNECTED_NOTE]


# ── when it tries, and quitting ─────────────────────────────────────────────────────

class _Clock:
    """`time` of the bridge and the event it waits on: a pause passes at once and is written
    down."""

    def __init__(self, monkeypatch, bridge):
        self.now, self.pauses, self.on_pause = 1000.0, [], lambda: None
        monkeypatch.setattr(sb, "time", SimpleNamespace(
            monotonic=lambda: self.now, time=time.time, strftime=time.strftime))
        self.stop = False
        bridge._stopping = self

    def is_set(self):
        return self.stop

    def set(self):
        self.stop = True

    def wait(self, seconds):
        if seconds:
            self.pauses.append(seconds)
            self.now += seconds
            self.on_pause()
        return self.stop


def test_an_unreadable_chat_is_said_once_and_not_as_a_vaf_that_is_away(link, monkeypatch):
    """VAF answers every try for five minutes that it cannot read the chat. MEASURED BEFORE: "VAF
    is not back yet". MUTATIONS: say it at every try; go on to the notes about a VAF that is
    away - red."""
    monkeypatch.setattr(sb, "SAY_LOST_S", 10.0)
    monkeypatch.setattr(sb, "RETRY_S", 1.0)
    monkeypatch.setattr(sb, "RETRY_LONG_S", 5.0)
    bridge, events = link.run(CHAT)
    link.events = events
    clock = _Clock(monkeypatch, bridge)

    def _unreadable():
        if sum(clock.pauses) < 300:
            raise sb.ChatRefused("The VAF service could not open it.", said="VAF cannot read it.")
        return True
    monkeypatch.setattr(bridge, "_try_again", _unreadable)
    bridge._connection_ended()
    assert bridge._connect_again()
    assert link.notes() == [sb.UNREADABLE_NOTE.format(chat='chat "Chat 0001"',
                                                      said="VAF cannot read it.")]


def test_the_pauses(link, monkeypatch):
    """At once, every second for a minute, then every five; a connection that ended within a
    minute goes on with that wait, a longer one starts a new one. The first line comes after ten
    seconds. MUTATION: reset the wait at every connection; pause before the first try; keep the
    short pause; say the line at the first failure - red."""
    monkeypatch.setattr(sb, "SAY_LOST_S", 10.0)
    monkeypatch.setattr(sb, "RETRY_S", 1.0)
    monkeypatch.setattr(sb, "RETRY_LONG_S", 5.0)
    bridge, events = link.run(CHAT)
    link.events = events
    clock = _Clock(monkeypatch, bridge)
    link.running = None
    old, link.service = link.service, link.service.successor()
    old.close()
    said_after = []

    def _on_pause():
        link.running = _instance(2) if len(clock.pauses) == 70 else None
        if link.notes() and not said_after:
            said_after.append(sum(clock.pauses[:-1]))
    clock.on_pause = _on_pause

    def _ends():
        bridge._connection_ended()
        return bridge._connect_again()
    assert _ends()
    assert clock.pauses == [1.0] * 60 + [5.0] * 10 and said_after == [10.0]
    assert link.notes() == [sb.LOST_NOTE, sb.STILL_AWAY_NOTE.format(chat=f" --session {CHAT}"),
                            sb.CONNECTED_NOTE]
    # It ends again after half a minute: no try at once, no line a second time.
    link.running, clock.on_pause = _instance(3), lambda: None
    del clock.pauses[:]
    for _ in range(3):
        clock.now += 30
        link.service = link.service.successor()
        assert _ends()
    assert clock.pauses == [5.0] * 3 and len(link.notes()) == 3
    # After a minute the next end is a new one.
    clock.now += 61
    link.service = link.service.successor()
    assert _ends() and clock.pauses == [5.0] * 3 and len(link.notes()) == 3


@pytest.mark.parametrize("phase", ["pause", "connect", "chat"])
def test_quitting_while_it_tries(link, monkeypatch, phase):
    """Quitting is over at once, the reader ends, nothing is said or drawn any more, and the
    token is ended once. MUTATION: wait with `time.sleep`; wait for the whole connection on the
    way out - red."""
    from vaf.harness import ws_client
    bridge, events = link.opened()
    reached, go_on = threading.Event(), threading.Event()
    if phase == "pause":
        monkeypatch.setattr(sb, "RETRY_S", 30.0)
        link.lose(back=False)
        assert _until(lambda: sb.LOST_NOTE in link.notes())
    elif phase == "connect":
        def _connect(cls, token, **k):
            reached.set()
            go_on.wait(20)
            return link.service
        monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(_connect))
        link.lose()
        assert reached.wait(5)
    else:
        after = link.lose(silent={"load_session"})
        assert _until(lambda: "load_session" in after.sent_types())
    said, reader, joins = len(events.calls), bridge._reader, []
    bridge._reader = SimpleNamespace(is_alive=reader.is_alive, join=lambda timeout: joins.append(
        timeout))
    bridge.shutdown()
    assert link.ended == 1 and joins == [0.2]       # all that the way out waits for it
    go_on.set()
    assert _until(lambda: not reader.is_alive(), 3)
    # A socket that opened too late is closed by the thread that opened it, and asked nothing.
    assert link.service.closed.is_set() or phase == "pause"
    assert phase != "connect" or link.service.sent == []
    assert events.calls[said:] == []
    bridge.shutdown()
    assert link.ended == 1


# ── what it says ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("answers_for", ["cd34ef56", None, "ab12cd34"])
def test_another_account_gets_nothing(link, answers_for):
    """The service answers a connection for another account than the first one (a sign-in it could
    not read, with another local admin by now), or names none: it ends for good, and nothing went
    out. MUTATION: drop the comparison; compare after the chat was asked for - red."""
    bridge, events = link.opened()
    after = link.lose(account=answers_for)
    if answers_for == "ab12cd34":
        assert link.again()
        return
    assert _until(lambda: not bridge._reader.is_alive())
    assert link.notes() == [sb.OTHER_ACCOUNT_NOTE] and after.sent == []
    assert after.closed.is_set() and events.of("presence")[-1] == ("disconnected", "")


def test_a_service_that_named_no_account_is_not_compared(link):
    """MUTATION: compare with nothing - red."""
    link.service.account = None
    link.opened()
    link.lose(account="ab12cd34")
    assert link.again()


def test_a_restart_of_a_few_seconds_says_nothing(link, monkeypatch):
    """The bar alone says it. MUTATION: say the line at the first failure - red."""
    monkeypatch.setattr(sb, "SAY_LOST_S", 10.0)
    _bridge, events = link.opened()
    link.lose(back=False)
    assert _until(lambda: len(events.of("presence")) == 1)
    link.back()
    assert link.again()
    assert link.notes() == [] and events.of("presence") == [("connecting", ""), ("idle", "")]


def test_a_short_loss_says_nothing(link):
    """The first try succeeds: the bar alone said so. MUTATION: say "Connected again." after it -
    red."""
    _bridge, events = link.opened()
    link.lose(running=True)
    assert link.again()
    assert link.notes() == [] == events.of("transcript_replay")
    assert events.of("presence") == [("connecting", ""), ("idle", "")]


@pytest.mark.parametrize("used", [True, False])
def test_the_line_after_a_minute_names_the_way_on(link, monkeypatch, used):
    """MUTATION: name a chat nobody wrote in - red."""
    monkeypatch.setattr(sb, "LONG_WAIT_S", 0.05)
    bridge, _events = link.opened(CHAT if used else None)
    link.lose(back=False)
    assert _until(lambda: len(link.notes()) == 2)
    assert link.notes()[1] == (
        "VAF is not back yet. An update can take minutes. If VAF was stopped, `vaf start` starts "
        "it. To go on without it, quit and run `vaf run --local"
        + (f" --session {CHAT}`." if used else "`."))
    assert not _until(lambda: len(link.notes()) > 2, 0.2)


@pytest.mark.parametrize("on_disk, said", [("9.9.9", 1), ("", 0), (None, 0)])
def test_an_updated_vaf_is_said_once(link, monkeypatch, on_disk, said):
    """`None`: the version this process runs. MUTATION: say it at every reconnect; compare with
    the module, which is the old one - red."""
    import vaf
    from vaf.core import update_check
    monkeypatch.setattr(update_check, "version_on_disk",
                        lambda: vaf.__version__ if on_disk is None else on_disk)
    link.opened()
    for count in (2, 3):
        link.lose()
        assert _until(lambda: len(link.tokens) == count and not link.bridge._closed)
    assert link.notes() == [sb.UPDATED_NOTE] * said


def test_the_version_on_disk_is_the_files(monkeypatch, tmp_path):
    """MUTATION: return `__version__` - red."""
    import vaf
    from vaf.core.update_check import version_on_disk
    assert version_on_disk() == vaf.__version__
    (tmp_path / "version.py").write_text("# x\n__version__ = '9.8.7'\n", encoding="utf-8")
    monkeypatch.setitem(vars(vaf), "__file__", str(tmp_path / "__init__.py"))
    assert version_on_disk() == "9.8.7"
    (tmp_path / "version.py").unlink()
    assert version_on_disk() == ""


def test_a_service_that_takes_the_folder_gets_it(link, tmp_path, monkeypatch):
    """The service before was older than the terminal; the one that answers now takes the folder.
    MUTATION: keep the greeting of the start - red."""
    monkeypatch.chdir(tmp_path)
    link.service.legacy = True
    bridge, _events = link.opened()
    after = link.lose(legacy=False)
    assert link.again()
    assert bridge.submit_turn("hello") and after.sent[-1]["workFolder"] == str(tmp_path)


# ── what became of the reply ────────────────────────────────────────────────────────

def _sent(link, text="do it"):
    assert link.bridge.submit_turn(text)
    assert _until(lambda: None not in link.bridge._unfinished[CHAT].values())
    return list(link.bridge._unfinished[CHAT].values())[-1]


def _streaming(link, text):
    _stream(link.service, text)
    assert _until(lambda: "".join(_said(link.events)) == text)


def _ends(link, after, text):
    _stream(after, text)
    after.push({"type": "message_complete", "sessionId": CHAT, "content": text})
    assert _until(lambda: not link.bridge.busy and ("idle", "") == link.events.of("presence")[-1])


def test_a_reply_that_still_runs_goes_on(link):
    """The same process, the reply half written: it goes on where the screen stopped, nothing
    twice. MUTATION: reset the feed when the turn goes on - red."""
    bridge, events = link.opened()
    turn = _sent(link)
    _streaming(link, "Half")
    after = link.lose(running=True)
    assert link.again()
    assert bridge.busy and events.of("presence")[-1] == ("thinking", "")
    assert list(bridge._unfinished[CHAT].values()) == [turn]
    _ends(link, after, "Half of it.")
    assert _said(events) == ["Half", " of it."]
    assert link.notes() == [] == events.of("transcript_replay")
    assert "chat" not in after.sent_types()


def test_a_tool_that_ended_meanwhile_does_not_run_on(link):
    """Its end came while the terminal was away, and the turn then ends with an answer. MUTATION:
    leave the card open - red (its spinner turns for good)."""
    _bridge, events = link.opened()
    _sent(link)
    link.service.push({"type": "tool_update", "sessionId": CHAT, "subType": "start",
                       "name": "web_search", "toolId": "c1", "data": "{}"})
    assert _until(lambda: events.of("tool_start"))
    after = link.lose(running=True)
    assert link.again() and events.of("tool_end") == []
    _ends(link, after, "Found it.")
    assert events.of("tool_end") == [("web_search", True, "", "")]


def test_a_chat_drawn_anew_forgets_its_open_cards(attached_app):  # noqa: F811
    """The next call of the same tool ends its own card, not one that is off the screen. MUTATION:
    keep the open cards - red."""
    from vaf.cli.tui_app.widgets import ToolCard
    app = attached_app.app

    async def drive(pilot):
        await pilot.pause()
        app.tool_started("web_search", "")
        app.replay_transcript([], True)
        app.tool_started("web_search", "")
        app.tool_ended("web_search", True, "1.0s")
        await pilot.pause()
        assert [card._status for card in app.query(ToolCard)] == ["ok"]
    _run(app, drive)


def test_a_message_the_service_had_not_answered_is_found_by_its_text(link):
    """MUTATION: drop the match by text - red."""
    bridge, events = link.opened()
    link.service.silent = {"chat_queued"}
    link.service.legacy = True                      # its `chat_queued` never came
    assert bridge.submit_turn("do it ")
    after = link.lose(running=True, legacy=False)
    assert link.again()
    assert list(bridge._unfinished[CHAT].values()) == after.turns[CHAT] and bridge.busy
    _ends(link, after, "Done.")
    assert _said(events) == ["Done."] and link.notes() == []


def test_the_same_words_asked_before_are_not_the_message(link):
    """The chat holds the same question from before; the new one is lost. MUTATION: match the
    stored question - red."""
    bridge, _events = link.opened()
    link.service.chats[CHAT] = []
    first = _sent(link, "again")
    link.service.store(CHAT, "one", turn=first, asked="again")
    link.service.push({"type": "message_complete", "sessionId": CHAT, "content": "one",
                       "turnId": first})
    assert _until(lambda: not bridge.busy)
    link.service.legacy = True
    assert bridge.submit_turn("again")
    link.lose(legacy=False)
    assert link.again() and _until(lambda: sb.CUT_OFF_NOTE in link.notes())
    assert not bridge.busy


@pytest.mark.parametrize("running", [True, False])
def test_a_reply_that_ended_meanwhile_is_drawn_from_the_chat(link, running):
    """The turn ended and was stored while the terminal was away: the chat is drawn from the
    stored one, so the reply is there once and whole. MUTATION: keep the half reply; append it
    below - red."""
    bridge, events = link.opened()
    _sent(link)
    _streaming(link, "Half")
    link.service.store(CHAT, "Half of it.")
    link.lose(running=running)
    assert link.again()
    assert [r[1] for r in events.of("transcript_replay")] == [True]
    rows = events.of("transcript_replay")[0][0]
    assert [t for _r, t, _w in rows] == ["first question", "first answer", "do it", "Half of it."]
    assert not bridge.busy and link.notes() == [] and bridge._feed.any_bubble is False


def test_a_reply_cut_off_is_named_and_not_sent_again(link):
    """Another process answers: the turn is nowhere. Its bubble closes with what was shown, the
    open tool card ends as failed, one line names it, and nothing goes out. MUTATION: send the
    message again; leave the card running; leave the message in the count - red."""
    bridge, events = link.opened()
    _sent(link)
    _streaming(link, "Half")
    link.service.push({"type": "tool_update", "sessionId": CHAT, "subType": "start",
                       "name": "web_search", "toolId": "c1", "data": "{}"})
    assert _until(lambda: events.of("tool_start"))
    after = link.lose()
    assert link.again()
    assert events.of("tool_end") == [("web_search", False, "", "")]
    assert events.of("turn_finished") == [(True,)]
    assert link.notes() == [sb.CUT_OFF_NOTE + " Part of it may have been done already."]
    assert not bridge.busy and not bridge.turn_running and "chat" not in after.sent_types()
    assert "do it" not in [m["content"] for m in bridge.session.messages]
    assert [n for n in events.names() if n in ("tool_end", "agent_message_done", "system_note")
            ] == ["tool_end", "agent_message_done", "system_note"]


def test_a_message_taken_for_ended_is_named(link):
    """The end of a turn this terminal does not know came before the service's word on the
    message, which was then taken for the ended one; the connection ends right after. MUTATION:
    look at the open messages alone - red (it is gone without a word)."""
    bridge, _events = link.opened()
    link.service.hold = True                        # its `chat_queued` never comes
    assert bridge.submit_turn("do it")
    link.service.push({"type": "message_complete", "sessionId": CHAT, "content": "", "turnId": "b"})
    assert _until(lambda: bridge._guessed)
    after = link.lose()
    assert link.again()
    assert link.notes() == [sb.CUT_OFF_NOTE] and "chat" not in after.sent_types()


@pytest.mark.parametrize("stored", [True, False])
def test_a_service_that_names_no_turns_ends_its_messages(link, stored):
    """An older one: every message ends by such a guess, and its text in the chat is the proof.
    MUTATION: name every guessed message - red."""
    bridge, _events = link.opened()
    link.service.legacy = True
    assert bridge.submit_turn("do it")
    link.service.push({"type": "message_complete", "sessionId": CHAT, "content": "done",
                       "turnId": "b"})
    assert _until(lambda: bridge._guessed)
    if stored:
        link.service.chats[CHAT] = [*link.service.chats[CHAT], {"role": "user", "content": "do it"},
                                    {"role": "assistant", "content": "done"}]
    link.lose()
    assert link.again() and not bridge.busy
    assert link.notes() == ([] if stored else [sb.CUT_OFF_NOTE])


@pytest.mark.parametrize("running, answered, said", [
    (False, True, True), (True, True, False), (True, False, True)])
def test_a_message_in_another_chat_is_named(link, running, answered, said):
    """After a restart it is lost, or was answered: the line says where to look. In the same
    process a message the service had taken goes on, and one it had not may be lost. MUTATION:
    say nothing; say it of a message that goes on - red."""
    bridge, events = link.opened()
    link.service.chats[OTHER] = []
    link.service.titles[OTHER] = "Trip plans"
    if answered:
        _sent(link)
    else:
        link.service.legacy = True                  # no word on the message
        assert bridge.submit_turn("do it")
    bridge.load_session(OTHER)
    assert _until(lambda: bridge.session.id == OTHER)
    link.service.titles[CHAT] = "Work"
    link.lose(running=running, legacy=False)
    assert link.again()
    assert link.notes() == ([sb.ELSEWHERE_NOTE.format(chat='chat "Work"')] if said else [])


@pytest.mark.parametrize("ends", [True, False])
def test_another_turn_after_the_reconnect_gets_its_own_bubble(link, ends):
    """The turn on screen ended while the terminal was away and left nothing in the chat (it was
    stopped before a word, or could not be stored), and another one of the same process runs.
    MUTATION: go on in the open bubble - red (the second one is not shown)."""
    bridge, events = link.opened()
    _stream(link.service, "Half", turn="turn-b")
    assert _until(lambda: _said(events))
    after = link.lose(running=True, turns={CHAT: ["turn-c"]})
    assert link.again() and bridge.turn_running and link.notes() == []
    if ends:
        after.push({"type": "message_complete", "sessionId": CHAT, "content": "Other text.",
                    "turnId": "turn-c"})
    else:
        _stream(after, "Other text.", turn="turn-c")
    assert _until(lambda: _said(events) == ["Half", "Other text."])
    assert link.notes() == [sb.REPLY_CUT_OFF_NOTE]
    assert events.names().count("agent_message_start") == 2


def test_what_a_reconnect_left_open_stays_with_its_chat(link):
    """A browser's reply that ran a tool goes on after the reconnect, and another chat is opened: a
    turn there is not taken for the one that followed it, and what it says of itself is its own.
    MUTATION: keep the turn, or its tools, across the switch - red."""
    bridge, events = link.opened()
    link.service.chats[OTHER] = []
    _stream(link.service, "Half", turn="turn-b")
    link.service.push({"type": "tool_update", "sessionId": CHAT, "subType": "start",
                       "name": "web_search", "toolId": "c1", "data": "{}", "turnId": "turn-b"})
    assert _until(lambda: events.of("tool_start"))
    after = link.lose(running=True, turns={CHAT: ["turn-b"]})
    assert link.again() and bridge._carried == "turn-b"
    bridge.load_session(OTHER)
    assert _until(lambda: bridge.session.id == OTHER)
    _stream(after, "Hello", turn="turn-z", sid=OTHER)
    assert _until(lambda: _said(events)[-1] == "Hello")
    assert link.notes() == [] == events.of("turn_finished") == events.of("tool_end")
    # Its own end is cut off next, and no tool had run in it.
    link.lose()
    assert _until(lambda: len(link.tokens) == 3 and not bridge._closed)
    assert link.notes() == [sb.REPLY_CUT_OFF_NOTE] and events.of("turn_finished") == [(False,)]


def test_a_message_kept_without_an_answer_does_not_stay_busy(link):
    """The chat keeps this terminal's message and no answer to it, and another turn runs: the first
    frame of that one ends it here. MUTATION: close the bubble alone - red (busy for good)."""
    bridge, events = link.opened()
    turn = _sent(link)
    _streaming(link, "Half")
    link.service.chats[CHAT] = [*link.service.chats[CHAT],
                                {"role": "user", "content": "do it", "turnId": turn}]
    after = link.lose(running=True, turns={CHAT: ["turn-c"]})
    assert link.again() and bridge.busy
    _stream(after, "Other text.", turn="turn-c")
    assert _until(lambda: _said(events)[-1] == "Other text.")
    assert not bridge.busy and link.notes() == [sb.REPLY_CUT_OFF_NOTE]


def test_several_messages_cut_off_are_counted(link):
    """One was answered, two were lost: the chat is drawn anew and the two are named. MUTATION:
    name only the first - red."""
    _bridge, events = link.opened()
    turn = _sent(link, "one")
    _sent(link, "two")
    _sent(link, "three")
    link.service.store(CHAT, "answer one", turn=turn, asked="one")
    link.lose()
    assert link.again()
    assert [t for _r, t, _w in events.of("transcript_replay")[0][0]][-2:] == ["one", "answer one"]
    assert link.notes() == [sb.CUT_OFF_MANY_NOTE.format(n=2)]


@pytest.mark.parametrize("case", ["cut off", "cut off, another runs", "stored", "runs"])
def test_a_reply_nobody_here_asked_for(link, case):
    """A browser's turn was being written. MUTATION: name it as this terminal's message; say
    nothing; take a turn of another process for the one on screen - red."""
    bridge, events = link.opened()
    _stream(link.service, "For the browser", turn="turn-b")
    assert _until(lambda: _said(events))
    if case == "stored":
        link.service.store(CHAT, "For the browser.", turn="turn-b", asked="from the browser")
    link.service.turns[CHAT] = ["turn-b"] if case == "runs" else []
    others = {"turns": {CHAT: ["turn-c"]}} if case == "cut off, another runs" else {}
    after = link.lose(running=not case.startswith("cut off"), **others)
    assert link.again()
    if case == "runs":
        assert bridge.turn_running and link.notes() == []
        _stream(after, "For the browser.", turn="turn-b")
        assert _until(lambda: _said(events)[-1] == ".")
        return
    assert bridge.turn_running == (case == "cut off, another runs")
    assert link.notes() == ([] if case == "stored" else [sb.REPLY_CUT_OFF_NOTE])
    assert len(events.of("transcript_replay")) == (case == "stored")


def test_what_others_wrote_meanwhile_stands_below(link):
    """Two exchanges of a browser's while the terminal was away: appended, and only those.
    MUTATION: draw the whole chat; append what was there before - red."""
    link.opened()
    link.service.push({"type": "session_list", "sessions": link.service.rows()})
    link.lose(back=False)
    assert _until(lambda: sb.LOST_NOTE in link.notes())
    link.bridge._open.heard -= 60       # entries of the last second may be on screen already
    after = link.service.successor()
    after.store(CHAT, "answer A", turn="turn-a", asked="asked A")
    after.store(CHAT, "answer B", turn="turn-b", asked="asked B")
    link.service, link.running = after, _instance(1)
    assert link.again()
    [(rows, fresh)] = link.events.of("transcript_replay")
    assert fresh is False
    assert [t for _r, t, _w in rows] == ["asked A", "answer A", "asked B", "answer B"]


@pytest.mark.parametrize("why", ["no file", "refused", "deleted meanwhile"])
@pytest.mark.parametrize("used", [True, False])
def test_a_chat_that_is_gone(link, monkeypatch, why, used):
    """A new chat opens on an empty screen, which is said only when there was something on it.
    `deleted meanwhile`: the file is there when the terminal looks and gone when the service
    does, which answers `not_found`. MUTATION: ask for the missing chat; go on trying after
    `not_found`; say it of an unused chat; leave the old conversation there - red."""
    bridge, events = link.opened(CHAT if used else None)
    gone = bridge.session.id
    after = link.service.successor()
    if why == "refused":
        after.denied.add(gone)
    else:
        if why == "deleted meanwhile":
            monkeypatch.setattr(sb, "_has_file", lambda sid: True)
        after.chats = {k: v for k, v in after.chats.items() if k != gone}
    old, link.service = link.service, after
    old.close()
    assert link.again()
    assert bridge.session.id == bridge._shown_id == after.new_id
    assert link.notes() == ([sb.CHAT_GONE_NOTE] if used else [])
    assert events.of("transcript_replay") == ([([], True)] if used else [])
    assert ("load_session" in after.sent_types()) is (why != "no file")
    assert after.new_id in bridge._husks and gone not in bridge._husks
    assert bridge.submit_turn("hello") and after.sent[-1]["sessionId"] == after.new_id


def test_a_first_message_cut_off_leaves_an_unused_chat(link):
    """The chat this terminal made is empty again, so it is removed when it is left. MUTATION:
    count it as used - red."""
    bridge, _events = link.opened(None)
    made = bridge.session.id
    assert bridge.submit_turn("hello") and made not in bridge._husks
    link.lose()
    assert link.again()
    assert link.notes() == [sb.CUT_OFF_NOTE] and made in bridge._husks
    assert bridge.restart_chat == ""


def test_a_message_typed_meanwhile(attached_app, boot):  # noqa: F811
    """It is back in the input box, nothing goes out, and enter sends it once after the
    reconnect. That it came back is said once per wait. MUTATION: send while not connected; keep
    the refusal after it; say it at every enter, or in the first wait only - red."""
    from vaf.cli.tui_app.widgets import PromptBox, TopBar, UserMessage
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
        after = service.successor()
        service.close()
        assert await _settle(pilot, lambda: any(sb.LOST_NOTE in n for n in _notes(app)))
        box = app.query_one("#promptbox", PromptBox)
        box.text = "what did I ask?"
        await pilot.press("enter")
        assert await _settle(pilot, lambda: any(sb.CLOSED_NOTE in n for n in _notes(app)))
        assert box.text == "what did I ask?" and len(app.query(UserMessage)) == 1
        said = len(_notes(app))
        await pilot.press("enter")                      # again: it is back without another line
        assert await _settle(pilot, lambda: box.text == "what did I ask?")
        assert len(_notes(app)) == said
        app._send_user("and this?")                     # the box is not free: this is said
        assert await _settle(pilot, lambda: any(sb.NOT_SENT in n for n in _notes(app)))
        boot.service, boot.running = after, _instance(2)
        assert await _settle(pilot, lambda: not attached_app.bridge._closed)
        assert box.text == "what did I ask?" and "chat" not in after.sent_types()
        await pilot.press("enter")
        assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 2)
        assert after.sent_types().count("chat") == 1 and box.text == ""
        # The next wait says it again, once.
        bounced = lambda: sum(sb.CLOSED_NOTE in n for n in _notes(app))
        before = bounced()
        boot.running = None
        after.close()
        assert await _settle(pilot, lambda: app.query_one("#topbar", TopBar).connecting)
        box.text = "one more"
        await pilot.press("enter")
        assert await _settle(pilot, lambda: bounced() == before + 1)
    _run(app, drive)


def test_the_up_arrow_brings_the_message_of_the_start_back(attached_app, boot):  # noqa: F811
    """The line about a cut-off message promises it, also for one that was not typed into the box.
    MUTATION: remember only typed lines - red."""
    from vaf.cli.tui_app.widgets import PromptBox
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        await pilot.pause()
        app._send_user("from the start")
        boot.service, boot.running = service.successor(), _instance(2)
        service.close()
        assert await _settle(pilot, lambda: any(sb.CUT_OFF_NOTE in n for n in _notes(app)))
        await pilot.press("up")
        assert app.query_one("#promptbox", PromptBox).text == "from the start"
    _run(app, drive)


# ── what else was open ──────────────────────────────────────────────────────────────

def test_a_question_closes_and_comes_again(attached_app, boot):  # noqa: F811
    """Its window closes with the connection; when the service still waits it is asked again, also
    below another overlay. MUTATION: leave the window open; keep the first question in the way of
    the second - red."""
    from attach_harness import press
    from vaf.cli.tui_app.screens import GateScreen, HelpScreen
    app, service = attached_app.app, attached_app.service
    gate = {"type": "gate_required", "sessionId": CHAT, "gate_id": "g-1", "tool": "host_bash",
            "reason": "r", "args_preview": "ls"}

    async def drive(pilot):
        await pilot.pause()
        service.push(gate)
        assert await _settle(pilot, lambda: isinstance(app.screen, GateScreen))
        first = app.screen
        after = service.successor(running=True)
        old, boot.service = service, after
        boot.running = _instance(0)
        old.close()
        assert await _settle(pilot, lambda: not isinstance(app.screen, GateScreen)
                             and not attached_app.bridge._closed)
        assert any("gate: the connection ended" in n for n in _notes(app))
        after.push(dict(gate, gate_id="g-2"))
        assert await _settle(pilot, lambda: isinstance(app.screen, GateScreen))
        assert app.screen is not first
        # Another overlay stands above it: it cannot be taken down, and is not in the way.
        app.push_screen(HelpScreen())
        assert await _settle(pilot, lambda: isinstance(app.screen, HelpScreen))
        app.gate_decided("the connection ended")
        after.push(dict(gate, gate_id="g-3"))
        assert await _settle(pilot, lambda: isinstance(app.screen, GateScreen))
        await press(pilot, "escape")
        assert await _settle(pilot, lambda: any(f["type"] == "gate_response" for f in after.sent))
        assert [f["gate_id"] for f in after.sent if f["type"] == "gate_response"] == ["g-3"]
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("escape")
        await pilot.press("escape")
        assert [f["gate_id"] for f in after.sent if f["type"] == "gate_response"] == ["g-3"]
    _run(app, drive)


def test_a_switch_in_progress_ends(link):
    """It ends with its note, and a new one is possible at once. MUTATION: keep the switches of
    the connection before - red."""
    bridge, events = link.opened()
    link.service.chats[OTHER] = [{"role": "user", "content": "older"}]
    link.service.silent.add("load_session")
    bridge.load_session(OTHER)
    after = link.lose()
    assert link.again()
    assert [n[1] for n in events.of("event_note")] == [sb._not_opened(OTHER, "Chat 0002")
                                                       ] or OTHER in events.of("event_note")[0][1]
    assert bridge.session.id == CHAT and not bridge._switches and not bridge._asks
    bridge.load_session(OTHER)
    assert _until(lambda: bridge.session.id == OTHER)
    assert [f["id"] for f in after.sent if f["type"] == "load_session"] == [CHAT, OTHER]


@pytest.mark.parametrize("taken", [True, False])
def test_a_rename_is_decided_by_the_first_list(link, taken):
    """MUTATION: keep it open - red (a later rename would be refused)."""
    bridge, events = link.opened()
    link.service.silent.add("rename_session")
    bridge.rename_session(CHAT, "New name")
    if taken:
        link.service.titles[CHAT] = "New name"
    link.lose()
    assert link.again() and _until(lambda: bridge._renaming is None)
    if taken:
        assert _until(lambda: link.notes() == ["session renamed to New name"])
    else:
        assert _until(lambda: events.of("event_note"))
        assert "did not take the new name" in events.of("event_note")[0][1]


def test_a_stop_and_a_tool_list_are_no_longer_waited_for(link):
    """MUTATION: keep the stops or the asked refusals across connections - red (the bar says
    "stopping" with nothing running, a later refusal is taken for the old request)."""
    bridge, events = link.opened()
    link.service.silent |= {"stop_generation", "get_tools", "delete_session"}
    _sent(link)
    bridge.stop_turn()
    bridge.show_tools()
    bridge.delete_session(OTHER)
    assert events.of("presence")[-1] == ("stopping", "")
    after = link.lose()
    assert link.again()
    assert events.of("presence")[-1] == ("idle", "")
    assert not bridge._stops and not bridge._asks and bridge._tools_wait is None
    after.tools = [{"name": "probe", "description": "x"}]
    bridge.show_tools()
    assert "get_tools" in after.sent_types()


@pytest.mark.parametrize("running, elsewhere, warned", [
    (False, True, False), (True, True, True), (True, False, False)])
def test_undo_warns_as_long_as_a_reply_may_still_write(link, running, elsewhere, warned):
    """A reply in a chat that is not on screen is not followed any more: the question before
    `undo` says so until another process answers, in which nothing of it runs. MUTATION: drop
    the warning at every reconnect; keep it for good - red."""
    bridge, _events = link.opened()
    _sent(link)
    if elsewhere:
        link.service.chats[OTHER] = []
        bridge.load_session(OTHER)
        assert _until(lambda: bridge.session.id == OTHER)
    link.lose(running=running)
    assert link.again()
    assert (sb.UNDO_CUT_OFF_NOTE in bridge.command_question("undo")) is warned


def test_the_warning_of_undo_outlasts_a_second_loss(link):
    """The reply in the other chat still runs in the same process after two losses; the warning
    goes when its end is heard. MUTATION: look at the last loss alone; keep it after that end -
    red."""
    bridge, _events = link.opened()
    turn = _sent(link)
    link.service.chats[OTHER] = []
    bridge.load_session(OTHER)
    assert _until(lambda: bridge.session.id == OTHER)
    for count in (2, 3):
        after = link.lose(running=True)
        assert _until(lambda: len(link.tokens) == count and not bridge._closed)
        assert sb.UNDO_CUT_OFF_NOTE in bridge.command_question("undo")
    after.push({"type": "message_complete", "sessionId": CHAT, "content": "done", "turnId": turn})
    assert _until(lambda: sb.UNDO_CUT_OFF_NOTE not in bridge.command_question("undo"))


@pytest.mark.parametrize("runs", [False, True])
def test_the_warning_of_undo_ends_when_the_chat_is_looked_at(link, runs):
    """A message in another chat that the service had not answered can be named by no later frame:
    opening that chat shows whether anything runs in it. MUTATION: wait for an end that names it -
    red (the warning stays until VAF is restarted)."""
    bridge, _events = link.opened()
    link.service.chats[OTHER] = []
    link.service.silent = {"chat"}
    assert bridge.submit_turn("do it")
    bridge.load_session(OTHER)
    assert _until(lambda: bridge.session.id == OTHER)
    after = link.lose(running=True, silent=set())
    assert link.again() and sb.UNDO_CUT_OFF_NOTE in bridge.command_question("undo")
    if runs:
        after.turns[CHAT] = ["turn-a"]
    bridge.load_session(CHAT)
    assert _until(lambda: bridge._shown_id == CHAT)         # the answer has been read to its end
    assert (sb.UNDO_CUT_OFF_NOTE in bridge.command_question("undo")) is runs


def _left_running(link, count=1):
    """`count` messages run in CHAT, another chat is on screen, and the same process answers after
    a loss. Returns (their turns, the open service)."""
    link.opened()
    turns = [_sent(link, f"task {n}") for n in range(count)]
    link.service.chats[OTHER] = []
    link.bridge.load_session(OTHER)
    assert _until(lambda: link.bridge.session.id == OTHER)
    after = link.lose(running=True)
    assert link.again() and sb.UNDO_CUT_OFF_NOTE in link.bridge.command_question("undo")
    return turns, after


def _undo_warns(link):
    return "may still be writing there" in link.bridge.command_question("undo")


def test_another_process_after_a_second_loss_ends_the_warning(link):
    """MUTATION: keep what the first loss left - red."""
    _left_running(link)
    link.lose()
    assert _until(lambda: len(link.tokens) == 3 and not link.bridge._closed)
    assert not _undo_warns(link)


def test_the_warning_waits_for_every_reply_of_the_chat(link):
    """MUTATION: forget the chat at the first end - red."""
    (first, second), after = _left_running(link, 2)
    for turn, warned in ((first, True), (second, False)):
        after.push({"type": "message_complete", "sessionId": CHAT, "content": "done",
                    "turnId": turn})
        assert _until(lambda: turn in link.bridge._over)
        assert _until(lambda: _undo_warns(link) is warned)


def test_a_reconnect_into_the_chat_looks_at_it_too(link):
    """It was opened while the reply ran, and the next connection finds nothing running in it.
    MUTATION: settle it only when a person opens the chat - red."""
    _left_running(link)
    bridge = link.bridge
    bridge.load_session(CHAT)
    assert _until(lambda: bridge._shown_id == CHAT) and _undo_warns(link)
    link.lose(running=True, turns={})
    assert _until(lambda: len(link.tokens) == 3 and not bridge._closed)
    assert not _undo_warns(link)


@pytest.mark.parametrize("when", ["later", "while away"])
def test_a_deleted_chat_cannot_end_the_warning(link, when):
    """No end and no look at the chat can come any more, so the question says what is known: the
    chat was deleted. It holds over a further loss, and another process ends it. MUTATION: leave
    the chat among those that may still tell; look only when a later list comes - red."""
    if when == "later":
        _turns, after = _left_running(link)
        bridge = link.bridge
        del after.chats[CHAT]
        after.push({"type": "session_list", "sessions": after.rows()})
    else:
        bridge, _events = link.opened()
        _sent(link)
        link.service.chats[OTHER] = []
        bridge.load_session(OTHER)
        assert _until(lambda: bridge.session.id == OTHER)
        del link.service.chats[CHAT]
        link.lose(running=True)
        assert link.again()
    assert _until(lambda: sb.UNDO_DELETED_NOTE in bridge.command_question("undo"))
    count = len(link.tokens)
    link.lose(running=True)
    assert _until(lambda: len(link.tokens) == count + 1 and not bridge._closed)
    assert sb.UNDO_DELETED_NOTE in bridge.command_question("undo") and bridge._left == {}
    link.lose()
    assert _until(lambda: len(link.tokens) == count + 2 and not bridge._closed)
    assert not _undo_warns(link)


@pytest.mark.parametrize("why", ["deleted", "refused"])
@pytest.mark.parametrize("asked_by", ["this terminal", "a browser", "both", "nobody"])
def test_undo_warns_of_a_reply_whose_chat_left_the_screen(link, asked_by, why):
    """The chat on screen is gone when the same process answers, and a new one opens in its place:
    a reply that ran there may still write. Deleted, nothing tells its end; still listed but
    refused, the end of each reply does. MUTATION: look only at the chats that were not on screen;
    leave out the reply a browser asked for; warn without a reply - red."""
    bridge, _events = link.opened()
    turns = []
    if asked_by in ("this terminal", "both"):
        turns.append(_sent(link))
    if asked_by in ("a browser", "both"):
        turns.append("turn-browser-1")
        _stream(link.service, "hm", turn=turns[-1])
        assert _until(lambda: bridge._running_seen.get(CHAT) == turns[-1])
    changes = {}
    if why == "deleted":
        del link.service.chats[CHAT]
    else:
        changes = {"denied": {CHAT}}
    after = link.lose(running=True, **changes)
    assert link.again() and bridge.session.id != CHAT
    question = bridge.command_question("undo")
    if asked_by == "nobody":
        assert not _undo_warns(link)
        return
    assert (sb.UNDO_DELETED_NOTE if why == "deleted" else sb.UNDO_CUT_OFF_NOTE) in question
    if why == "refused":
        for turn in turns:
            assert _undo_warns(link)
            after.push({"type": "message_complete", "sessionId": CHAT, "content": "done",
                        "turnId": turn})
            assert _until(lambda: turn in bridge._over)
        assert _until(lambda: not _undo_warns(link))
        return
    link.lose()
    assert _until(lambda: len(link.tokens) == 3 and not bridge._closed)
    assert not _undo_warns(link)


def test_a_chat_that_is_gone_with_its_process_leaves_no_warning(link):
    """No reply of the old process runs in another one. MUTATION: count the replaced chat
    whichever process answers - red."""
    bridge, _events = link.opened()
    _sent(link)
    del link.service.chats[CHAT]
    link.lose()
    assert link.again() and bridge.session.id != CHAT
    assert not _undo_warns(link)


@pytest.mark.parametrize("where", ["on screen", "in a third chat"])
def test_the_warning_of_a_deleted_chat_outlasts_another_reply(link, where):
    """Its reply may still write, whatever becomes of another one: a loss while that one runs, the
    same process again, the end of that one. Only another process ends it. MUTATION: one state for
    both reasons, so the loss writes over the deletion - red."""
    _turns, after = _left_running(link)
    bridge = link.bridge
    del after.chats[CHAT]
    after.push({"type": "session_list", "sessions": after.rows()})
    assert _until(lambda: sb.UNDO_DELETED_NOTE in bridge.command_question("undo"))
    assert bridge.submit_turn("something else")
    assert _until(lambda: after.turns.get(OTHER))
    turn = after.turns[OTHER][-1]
    if where == "in a third chat":
        after.chats[THIRD] = []
        bridge.load_session(THIRD)
        assert _until(lambda: bridge.session.id == THIRD)
    again = link.lose(running=True)
    assert _until(lambda: len(link.tokens) == 3 and not bridge._closed)
    assert sb.UNDO_DELETED_NOTE in bridge.command_question("undo")
    again.push({"type": "message_complete", "sessionId": OTHER, "content": "done",
                "turnId": turn})
    assert _until(lambda: turn in bridge._over and not bridge._left and not bridge._unfinished)
    assert sb.UNDO_DELETED_NOTE in bridge.command_question("undo")
    link.lose()
    assert _until(lambda: len(link.tokens) == 4 and not bridge._closed)
    assert not _undo_warns(link)


def test_a_message_whose_files_were_being_read_comes_back(link, monkeypatch):
    """The connection ends while `@file` is read: the message goes nowhere, leaves no trace in the
    chat, and the request for the chat on the next connection is not taken for overtaken. MUTATION:
    go on to the send - red."""
    from vaf.core import at_files
    bridge, events = link.opened()

    def _read(text, on_error=None):
        after = link.lose(silent={"load_session"})
        assert _until(lambda: "load_session" in after.sent_types())
        return {}
    monkeypatch.setattr(at_files, "read_at_files", _read)
    assert bridge.submit_turn("read @x") is False
    assert events.of("turn_started") == [] and [r["passed"] for r in bridge._switches] == [""]
    assert "chat" not in link.service.sent_types() and link.notes()[-1] == sb.CLOSED_NOTE


def test_a_send_stays_on_the_connection_that_passed_the_look(link):
    """A thread has seen that the terminal is connected and stops there; meanwhile the connection
    ends and the next one is asked for the chat. Its frame does not go out on that one. MUTATION:
    read the socket after the look - red."""
    bridge, _events = link.opened()
    looked, go_on, sender = threading.Event(), threading.Event(), []

    class _Slow(type(bridge)):
        @property
        def _closed(self):
            value = self.__dict__["closed"]
            if threading.current_thread() in sender and not looked.is_set():
                looked.set()
                go_on.wait(10)
            return value

        @_closed.setter
        def _closed(self, value):
            self.__dict__["closed"] = value
    bridge.__dict__["closed"] = bridge.__dict__.pop("_closed")
    bridge.__class__ = _Slow
    done = []
    sender.append(threading.Thread(target=lambda: done.append(bridge._send(
        "save_config", config={"language": "de"})), daemon=True))
    sender[0].start()
    assert looked.wait(5)
    after = link.lose(silent={"load_session"})
    assert _until(lambda: "load_session" in after.sent_types())
    go_on.set()
    sender[0].join(5)
    assert done == [False] and after.sent_types() == ["load_session"]


def test_a_final_end_leaves_nothing_running(link):
    """Signed out in the middle of a reply that had run a tool: the bubble closes, the sentence
    comes, and the message is named. MUTATION: leave the bubble open; say nothing about the message,
    or about the tool - red."""
    bridge, events = link.opened()
    _sent(link)
    _streaming(link, "Half")
    link.service.push({"type": "tool_update", "sessionId": CHAT, "subType": "start",
                       "name": "web_search", "toolId": "c1", "data": "{}"})
    assert _until(lambda: events.of("tool_start"))
    link.refuses = _refused(final="signed out")
    link.lose()
    assert _until(lambda: not bridge._reader.is_alive())
    assert link.notes() == [sb.SIGNED_OUT_NOTE, sb.UNANSWERED_NOTE + sb.PART_DONE_NOTE]
    assert events.of("turn_finished") and not bridge.busy
    assert bridge.restart_chat == CHAT


def test_a_failed_send_does_not_end_the_terminal(link):
    """A frame that did not go out is said; whether the connection is over is the reader's to
    find. MUTATION: close the bridge for good when a send fails - red."""
    bridge, _events = link.opened()
    link.service.send_fails = True
    assert bridge.submit_turn("hello") is False
    assert not bridge._closed and not bridge.busy
    after = link.lose()
    assert link.again()
    assert link.notes() == [sb.CLOSED_NOTE], "it is back in the box, so it is not named as lost"
    assert bridge.submit_turn("hello") and after.sent_types().count("chat") == 1


def test_nothing_goes_out_before_the_chat_is_open(link):
    """The service answered and has not opened the chat yet: a message or a command then would go
    to the chat the service chose. The bar goes on saying "connecting". MUTATION: send on any open
    connection; show another presence meanwhile - red."""
    bridge, events = link.opened()
    after = link.lose(silent={"load_session"})
    assert _until(lambda: "load_session" in after.sent_types())
    assert bridge.submit_turn("hello") is False
    bridge.request_session_list()
    bridge.answer_gate("once", (CHAT, "g-1"))
    assert after.sent_types() == ["load_session"]
    assert events.of("presence")[-1] == ("connecting", "")
    after.push(after.history(CHAT))
    assert link.again() and bridge.submit_turn("hello")


def test_a_message_that_fails_while_the_connection_ends_is_named_once(link):
    """The reader finds the end while the message is on its way out: it is back in the input box,
    so it is not named as cut off too. MUTATION: leave it with the open messages - red."""
    bridge, _events = link.opened()

    def _send(kind, **fields):
        link.lose(back=False)
        assert _until(lambda: bridge._open.mine)
        raise OSError("closed")
    link.service.send = _send
    assert bridge.submit_turn("hello") is False
    link.back()
    assert link.again()
    assert sorted(link.notes()) == sorted([sb.LOST_NOTE, sb.CLOSED_NOTE, sb.CONNECTED_NOTE])


# ── after an update the files are other ones ────────────────────────────────────────

_LOADS_NOTHING = """
    import builtins, sys, threading, time
    import vaf.main
    import vaf.cli.cmd.run as run_mod
    import vaf.cli.cmd.update as update_mod
    import vaf.cli.gate as gate
    import vaf.core.instance as instance
    from vaf.cli.tui_app import app as app_mod, service_bridge as sb
    from vaf.harness import ws_client
    from attach_harness import FakeService

    chat = "web_chat-stored-0001"
    state = {"pid": 1, "looks": 0}
    def find():
        state["looks"] += 1
        return instance.Instance(pid=state["pid"], mode="tray") if state["pid"] else None
    instance.find_service = find
    instance.wait_until_serving = lambda *a, **k: instance.SERVING
    gate.is_interactive = lambda: True
    gate.require_admin_password = lambda *a, **k: True
    update_mod.update_notice = lambda: ""
    sb.mint_token = lambda: ("tok", lambda: None)
    sb.RETRY_S = 0.05
    service = FakeService({chat: [{"role": "user", "content": "hello"}]}, legacy=LEGACY)
    from vaf.core.session import Session, SessionManager
    SessionManager().save(Session(id=chat))
    del sys.modules["vaf.core.session"]             # the start's own to load
    state["service"] = service
    ws_client.ServiceSocket.connect = classmethod(lambda cls, token, **k: state["service"])
    started = []
    import os
    os.execl = lambda *a: started.append(os.environ["VAF_TERMINAL_RESTARTED"])

    class App(app_mod.VafApp):
        def run(self):
            import asyncio
            async def _go():
                async with self.run_test(size=(110, 32)) as pilot:
                    async def until(pred):
                        end = time.monotonic() + 20
                        while not pred():
                            assert time.monotonic() < end
                            await pilot.pause(0.05)
                    await pilot.pause()
                    before.update(sys.modules)
                    after = service.successor()
                    state["pid"] = 0
                    service.close()
                    await until(lambda: state["looks"] > 4)
                    after.legacy = False
                    state.update(pid=2, service=after)
                    await until(lambda: not self._bridge._closed)
                    self._request_restart()
            asyncio.run(_go())
    before = {}
    app_mod.VafApp = App
    sys.argv = ["vaf", "run", "--session", chat]
    try:
        vaf.main.main()
    except SystemExit:
        pass
    late = sorted(m for m in set(sys.modules) - set(before)
                  if m.split(".")[0] in ("vaf", "websockets"))
    print("LATE", late, "STARTED", started)
"""


@pytest.mark.parametrize("legacy", [False, True])
def test_a_reconnect_loads_nothing(tmp_path, legacy):
    """From the opened app over a reconnect to the program `restart` starts, no module of VAF's is
    loaded any more: after `vaf update` it would come from another version. `legacy`: the
    service before took no folder, the one after the update does. MUTATION: import inside the
    reconnect what the start did not - red."""
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_DATA_HOME=str(tmp_path / "d"),
               XDG_CACHE_HOME=str(tmp_path / "k"), XDG_STATE_HOME=str(tmp_path / "s"),
               LOCALAPPDATA=str(tmp_path / "d"), APPDATA=str(tmp_path / "c"),
               VAF_SKIP_DEP_CHECK="1", DISPLAY="", WAYLAND_DISPLAY="",
               PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT), str(ROOT / "tests"),
                                                         os.environ.get("PYTHONPATH")))))
    code = textwrap.dedent(_LOADS_NOTHING).replace("LEGACY", str(legacy))
    done = subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=180)
    assert "LATE [] STARTED ['web_chat-stored-0001']" in done.stdout, (
        done.stdout[-3000:] + done.stderr[-3000:])
