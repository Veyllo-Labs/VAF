# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`/context` and `/restore`: what the agent has of a chat, and the whole stored chat again.

The engine is the real `Agent` with a scripted model, the server is VAF's own `/ws` handler, and
the attached terminal is the real bridge over `attach_harness.FakeService` or that handler. Two
chats of two accounts carry marker words, and both left archive files behind: no restore may bring
a word of the other one. Each test names the mutation it catches.
"""
import json
from types import SimpleNamespace

import pytest

from test_chat_wait import (  # noqa: F401
    SCOPE, SID, SID2, _bob, _busy, _fresh_queue, _send, _take, _until as _frames_until)
from test_session_switch_context_state import (  # noqa: F401
    CALLER_SCOPE, OTHER_OWN_SESSION, OTHER_SCOPE, OWNER_SCOPE, OWNER_SESSION, OWNER_TAG,
    _context_runtime_state, _seed, make_agent)
from test_tui_reconnect import OTHER, link, real  # noqa: F401
from test_tui_service_bridge import (  # noqa: F401
    CHAT, _notes, _run, _settle, _start, _until, attached_app, boot)
from vaf.cli.tui_app import service_bridge as sb

RESTORED = ("The agent has the whole stored chat again. What does not fit its context is "
            "shortened again.")
NOT_RESTORED = "This chat is not stored or cannot be read, so nothing was changed."
NO_FIGURES = "No figures for this chat yet. They come once the agent has read it."
BUSY = "A reply is being written; restore once it has ended (esc stops it)."
BUSY_ELSEWHERE = "A reply is being written; restore once it has ended."
TOO_OLD = "The running VAF service is too old for this. Restart VAF."
UNREADABLE = "The VAF service could not do this now. The stored chat is unchanged."
CHAT_CHANGED = "Another chat opened before the restore went out; nothing was changed."
UNANSWERED = "The VAF service did not answer. Try `restore` again."

FIRST = "MINE7Q the first question"
FOREIGN = "THEIRS7Q"


@pytest.fixture(autouse=True)
def _no_note_left():
    from vaf.core import session
    session._TRANSCRIPT_CHANGED.clear()
    yield
    session._TRANSCRIPT_CHANGED.clear()


# ── the engine ──────────────────────────────────────────────────────────────────────

def _store(sid, scope, tag, rounds=30, runtime_state=None):
    """A stored chat with `rounds` exchanges; the fourth called a tool."""
    from vaf.core.session import Session, SessionManager
    chat = Session(id=sid, name=sid)
    chat.metadata.update(user_scope_id=scope, username=tag.lower())
    for n in range(rounds):
        chat.add_message(role="user", content=f"{tag} the first question" if n == 0
                         else f"{tag} question {n}")
        if n == 3:
            chat.add_message(role="assistant", content="", tool_calls=[{
                "id": f"call-{tag}", "type": "function",
                "function": {"name": "read_file", "arguments": "{}"}}])
            chat.add_message(role="tool", content=f"{tag} tool result", tool_call_id=f"call-{tag}")
        chat.add_message(role="assistant", content=f"{tag} answer {n} " + "word " * 60)
    if runtime_state is not None:
        chat.runtime_state = runtime_state
    SessionManager().save(chat, sync_state=False)


def _whole(agent) -> str:
    return json.dumps(agent.history, ensure_ascii=False, default=str)


def _adjacent(history) -> bool:
    """Every tool call is followed by its answers, and no answer stands alone."""
    waiting = []
    for message in history:
        if message.get("role") == "tool":
            if message.get("tool_call_id") not in waiting:
                return False
            waiting.remove(message["tool_call_id"])
            continue
        if waiting:
            return False
        waiting = [call["id"] for call in message.get("tool_calls") or []]
    return not waiting


def _shorten(agent):
    """The history as a compression leaves it, with its archive file."""
    agent.history = agent.context_manager.compress(agent.history)


def _two_chats(make_agent):  # noqa: F811
    """The agent on its own chat, shortened, after another account's chat was shortened last: the
    newest archive file is the other one's."""
    _store(OWNER_SESSION, OWNER_SCOPE, "MINE7Q", runtime_state=_context_runtime_state(OWNER_TAG))
    _store(OTHER_OWN_SESSION, OTHER_SCOPE, FOREIGN)
    agent = make_agent()
    agent.load_session_context(OWNER_SESSION)
    _shorten(agent)
    mine = agent.context_manager.created_archives[-1]
    agent.load_session_context(OTHER_OWN_SESSION)
    _shorten(agent)
    theirs = agent.context_manager.created_archives[-1]
    theirs.rename(theirs.with_name("context_99991231_235959_ffffff.json"))
    agent.load_session_context(OWNER_SESSION)
    _shorten(agent)
    assert mine.exists()
    return agent


def test_the_whole_stored_chat_comes_back_and_no_word_of_another(make_agent):  # noqa: F811
    """After a compression the agent reads its own stored chat, however many archives there are.
    MUTATION: take the newest archive file; load without `force` - red."""
    agent = _two_chats(make_agent)
    assert FIRST not in _whole(agent), "the compression kept everything, so nothing is proven"

    assert agent.restore_context() is True

    text = _whole(agent)
    assert FIRST in text and "MINE7Q question 29" in text and "MINE7Q tool result" in text
    assert FOREIGN not in text
    assert agent.history[0]["role"] == "system"
    assert [m["role"] for m in agent.history].count("system") == 1
    assert _adjacent(agent.history)


def test_a_chat_too_long_for_the_context_is_shortened_again(make_agent):  # noqa: F811
    """The rebuild ends like every load: what does not fit gives way, and no tool answer is left
    without its call. MUTATION: put the stored messages into the history by hand - red."""
    agent = _two_chats(make_agent)
    agent.context_manager.set_max_tokens(1500)
    agent.config = dict(agent.config, context_compress_tokens=1500)

    assert agent.restore_context() is True

    text = _whole(agent)
    assert "MINE7Q question 29" in text and FIRST not in text and FOREIGN not in text
    assert _adjacent(agent.history)


def test_a_restore_keeps_who_asks_and_what_the_chat_noted(make_agent):  # noqa: F811
    """The bound identity, the goal, the summary and the task list survive the rebuild. MUTATION:
    load without `keep_identity`; reset the chat's state first - red."""
    from vaf.core.identity_binding import Identity, bind_identity
    agent = _two_chats(make_agent)
    bind_identity(agent, Identity(scope=CALLER_SCOPE, username="carol", role="user"))
    agent.context_manager.intent.primary_goal = "the live goal"
    agent.context_manager.state.narrative_summary = "the live summary"
    agent.main_persistence.update_working_memory(add_notes=["the live note"])

    assert agent.restore_context() is True

    assert (agent._current_user_scope_id, agent._current_username) == (CALLER_SCOPE, "carol")
    assert agent.context_manager.intent.primary_goal == "the live goal"
    assert agent.context_manager.state.narrative_summary == "the live summary"
    assert "the live note" in json.dumps(agent.main_persistence.get_working_memory(), default=str)
    assert agent.current_session_id == OWNER_SESSION


@pytest.mark.parametrize("why", ["no chat", "gone", "damaged"])
def test_a_chat_that_cannot_be_read_changes_nothing(make_agent, why):  # noqa: F811
    """False, and the agent keeps what it has: a load would start an empty conversation there.
    MUTATION: load without looking at the file first - red."""
    from vaf.core.session import SessionManager
    agent = _two_chats(make_agent)
    stored = SessionManager().storage_dir / f"{OWNER_SESSION}.json"
    if why == "no chat":
        agent.current_session_id = None
    elif why == "gone":
        stored.unlink()
    else:
        stored.write_bytes(b"{ not a chat")
    before, chat = list(agent.history), agent.current_session_id

    assert agent.restore_context() is False

    assert agent.history == before and agent.current_session_id == chat


def test_the_chat_is_read_once(make_agent, monkeypatch):  # noqa: F811
    """The file goes away right after the look at it: the chat that was read is the one built up.
    MUTATION: read the file again for the rebuild - red."""
    from vaf.core.session import SessionManager
    agent, real = _two_chats(make_agent), SessionManager.load
    stored = SessionManager().storage_dir / f"{OWNER_SESSION}.json"

    def _once(self, sid, *a, **k):
        chat = real(self, sid, *a, **k)
        stored.unlink(missing_ok=True)
        return chat
    monkeypatch.setattr(SessionManager, "load", _once)
    assert agent.restore_context() is True
    assert FIRST in _whole(agent) and not stored.exists()


@pytest.mark.parametrize("at", ["init_chat", "model_text", "_compress_history_if_needed"])
@pytest.mark.parametrize("noted", [False, True])
def test_a_rebuild_that_fails_leaves_the_live_chat(make_agent, monkeypatch, at, noted):  # noqa: F811
    """An error while the chat is built up, before, among and after its messages: False, and the
    agent goes on with what it had; a message stored behind it is still to be read. MUTATION:
    start an empty conversation there; empty it as a failed switch does; put nothing back; forget
    the note - red."""
    from vaf.core import session
    agent = _two_chats(make_agent)
    agent._current_user_scope_id, agent._current_username = CALLER_SCOPE, "carol"
    agent.context_manager.intent.primary_goal = "the live goal"
    names = ("history", "prompt_manager", "main_persistence", "current_session_id",
             "_current_user_scope_id", "_current_username", "_is_new_session")
    before = {name: getattr(agent, name) for name in names}
    messages = list(agent.history)

    def _fails(*a, **k):
        raise RuntimeError("not now")
    monkeypatch.setattr(session if at == "model_text" else agent, at, _fails)
    if noted:
        session.note_transcript_changed(OWNER_SESSION)
    assert agent.restore_context() is False
    assert {name: getattr(agent, name) for name in names} == before
    assert agent.history == messages
    assert agent.context_manager.intent.primary_goal == "the live goal"
    assert _noted(OWNER_SESSION) is noted


@pytest.mark.parametrize("reaches_the_load", [True, False])
def test_a_subclass_with_the_public_signature_restores(make_agent, monkeypatch, reaches_the_load):  # noqa: F811
    """An embedder's override of `load_session_context` takes the documented arguments and no
    other, and a chat it did not hand on is not used by a later load. Mutations: pass the read
    chat as an argument; no clearing after the restore."""
    _store(OWNER_SESSION, OWNER_SCOPE, "MINE7Q")
    agent = make_agent()
    agent.load_session_context(OWNER_SESSION)
    _shorten(agent)
    seen = []

    class Mine(type(agent)):
        def load_session_context(self, session_id, *, force=False, keep_identity=False):
            seen.append((session_id, force, keep_identity))
            if reaches_the_load:
                super().load_session_context(session_id, force=force, keep_identity=keep_identity)

    monkeypatch.setattr(agent, "__class__", Mine)
    assert agent.restore_context() is True
    assert seen == [(OWNER_SESSION, True, True)]
    assert (FIRST in _whole(agent)) is reaches_the_load
    assert agent._restore_from is None


def test_the_archives_have_no_reader_left():
    """The files name no chat, so no method hands one back. MUTATION: bring one back - red."""
    from vaf.core.context import ContextManager
    for name in ("restore_latest", "restore_from_file", "list_archives"):
        assert not hasattr(ContextManager, name), name


def _figures_of(agent, monkeypatch):
    """The `context_status` events of this agent from now on."""
    from vaf.core import agent as agent_module
    seen = []
    monkeypatch.setattr(agent_module.agent_events, "publish", lambda _agent, kind, fields, **k: (
        kind == "context_status" and seen.append((k.get("session_id"), fields["stats"]))))
    monkeypatch.setattr(agent_module, "_emit_to_web_ui", lambda: True)
    return seen


def test_the_figures_carry_the_goal_the_files_and_the_errors(make_agent, monkeypatch):  # noqa: F811
    """Three fields more, every older one still there, and the same values `/context` shows in
    process. MUTATION: send the goal uncut; leave one out; count the files read - red."""
    agent = _two_chats(make_agent)
    agent.context_manager.intent.primary_goal = "g" * 500
    seen = _figures_of(agent, monkeypatch)
    agent._broadcast_context_status()
    (_sid, stats), = seen
    status = agent.get_context_status()
    assert stats["intent_goal"] == "g" * 200
    assert (stats["files_touched"], stats["errors"]) == (1, 1)
    assert (status["files_touched"], status["errors"]) == (1, 1)
    assert {"tokens", "max_tokens", "percent", "message_count", "rag_preview", "system_tokens",
            "history_tokens", "tools_tokens", "user_turn_count", "compaction_interval",
            "compaction_progress"} <= set(stats)


def test_an_interval_of_zero_still_gives_the_figures(make_agent, monkeypatch):  # noqa: F811
    """`memory_compaction_interval` 0 stores memories after every turn; there is no progress to
    count. MUTATION: divide by it - red, no figures at all."""
    from vaf.core.config import Config
    agent, real = _two_chats(make_agent), Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, *a: 0 if key == "memory_compaction_interval" else real(key, *a)))
    seen = _figures_of(agent, monkeypatch)
    agent._broadcast_context_status()
    (_sid, stats), = seen
    assert (stats["compaction_interval"], stats["compaction_progress"]) == (0, 0)
    assert stats["tokens"] > 0 and stats["max_tokens"] > 0


def _a_worker_takes_the_next(agent, queue):
    """The next task as the runner takes it: bound to its own chat first, a command's included."""
    from vaf.core.headless_runner import _handle_command, _task_turn_binding
    from vaf.core.session import SessionManager
    from vaf.core.task_queue import is_system_command
    from vaf.core.turn_binding import bind_turn
    task = queue.get(timeout=0.0, worker_id="w1")
    bind_turn(agent, _task_turn_binding(task, SessionManager()))
    if is_system_command(task):
        _handle_command(task.input_text, agent, SessionManager())
    queue.task_done(task, worker_id="w1")
    return task


@pytest.mark.parametrize("noted", [False, True])
def test_a_chat_opened_again_gets_its_figures(make_agent, monkeypatch, _fresh_queue, noted):  # noqa: F811
    """`LOAD_SESSION` for the chat the worker served last, as the queue and the runner handle it,
    and a restore, which is the same command with the chat noted: the whole stored chat and its
    figures, once. MUTATION: let `_handle_command` skip a chat that is not noted; publish nothing
    after a load - red."""
    from vaf.core.session import note_transcript_changed
    from vaf.core.task_queue import enqueue_system_command
    agent = _two_chats(make_agent)
    seen = _figures_of(agent, monkeypatch)
    if noted:
        note_transcript_changed(OWNER_SESSION)
    enqueue_system_command(f"LOAD_SESSION:{OWNER_SESSION}", user_scope_id=OWNER_SCOPE)
    _a_worker_takes_the_next(agent, _fresh_queue)
    assert agent.current_session_id == OWNER_SESSION
    assert FIRST in _whole(agent) and FOREIGN not in _whole(agent)
    assert [sid for sid, _ in seen if sid != "system"] == [OWNER_SESSION]
    assert seen[-1][1]["intent_goal"] == f"{OWNER_TAG}GOAL"


# ── the terminal that runs its own agent ────────────────────────────────────────────

def test_restore_in_the_terminals_own_agent(make_agent):  # noqa: F811
    """The same two chats behind the in-process bridge: a restore after a compression, one after
    `clear`, and one that cannot. MUTATION: say it was restored either way - red."""
    from vaf.cli.tui_app.agent_bridge import AgentBridge
    from attach_harness import Recorder
    agent, events = _two_chats(make_agent), Recorder()
    bridge = SimpleNamespace(agent=agent, events=events, _submit=lambda run: run(),
                             _refresh_context=lambda: events.context(1, 2))
    AgentBridge.restore_context(bridge)
    assert FIRST in _whole(agent) and FOREIGN not in _whole(agent)
    assert events.calls == [("system_note", RESTORED), ("context", 1, 2)]

    agent.init_chat()                       # what `clear` does
    assert FIRST not in _whole(agent)
    AgentBridge.restore_context(bridge)
    assert FIRST in _whole(agent) and FOREIGN not in _whole(agent)

    agent.current_session_id = None
    AgentBridge.restore_context(bridge)
    assert events.calls[4:] == [("event_note", "Restore", NOT_RESTORED, "warning")]


# ── the server ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def queued(monkeypatch):
    """The commands the server hands the runner."""
    import vaf.core.task_queue as tq_mod
    seen = []
    return SimpleNamespace(seen=seen, watch=lambda: monkeypatch.setattr(
        tq_mod, "enqueue_system_command", lambda command, **k: seen.append((command, k))))


def _noted(sid):
    from vaf.core import session
    return sid in session._TRANSCRIPT_CHANGED


def test_a_restore_is_noted_and_queued(monkeypatch, tmp_path, queued):
    """MUTATION: queue the load without the note, or the note without the load; without the
    account - red."""
    with _bob(monkeypatch, tmp_path) as (ws, _server):
        queued.watch()
        _send(ws, {"type": "restore_context", "sessionId": SID})
        assert _frames_until(ws, "context_restore")[-1] == {
            "type": "context_restore", "sessionId": SID, "status": "queued"}
    assert _noted(SID) and not _noted(SID2)
    assert queued.seen == [(f"LOAD_SESSION:{SID}", {"user_scope_id": SCOPE})]


def test_a_command_that_cannot_be_queued_is_refused(monkeypatch, tmp_path):
    """No load comes and no figures, so it is not called queued, and it is answered once. The next
    message still reads the whole chat. MUTATION: say queued, or say both; let the error out; take
    the note back - red."""
    import vaf.core.task_queue as tq_mod
    with _bob(monkeypatch, tmp_path) as (ws, _server):
        def _full(command, **k):
            raise RuntimeError("the queue is full")
        monkeypatch.setattr(tq_mod, "enqueue_system_command", _full)
        _send(ws, {"type": "restore_context", "sessionId": SID})
        assert _frames_until(ws, "context_restore")[-1] == {
            "type": "context_restore", "sessionId": SID, "status": "refused", "reason": "error"}
        monkeypatch.setattr(tq_mod, "enqueue_system_command", lambda command, **k: None)
        _send(ws, {"type": "restore_context", "sessionId": SID2})
        assert _frames_until(ws, "context_restore")[-1]["sessionId"] == SID2
    assert _noted(SID)


def test_another_accounts_chat_and_none_are_refused_alike(monkeypatch, tmp_path, queued):
    """A chat of somebody else, one that does not exist (also under an id the service would give
    out, `green123456`) and an id that names no file get the same answer to the letter, and nothing
    happens. MUTATION: allow a missing one; answer it in other words; note before the gate - red."""
    import vaf.harness.web_server as server
    with _bob(monkeypatch, tmp_path) as (ws, _server):
        theirs = server.session_mgr.new(name="Not Bobs", user_scope_id=OTHER_SCOPE)
        theirs.id = "web-chat-0099"
        server.session_mgr.save(theirs)
        queued.watch()
        answers = []
        for sid in ("web-chat-0099", "web-chat-0098", "green123456", "../web-chat-0021"):
            _send(ws, {"type": "restore_context", "sessionId": sid})
            answers.append(_frames_until(ws, "error")[-1])
            assert not _noted(sid)
    assert answers == [{"type": "error", "code": "access_denied", "message": "Access denied",
                        "command": "restore_context"}] * 4
    assert queued.seen == []


@pytest.mark.parametrize("waits", [True, False])
def test_a_restore_during_a_reply_changes_nothing(monkeypatch, tmp_path, queued, _fresh_queue,  # noqa: F811
                                                  waits):
    """Refused as `busy` while a turn of the chat waits or runs, also one the terminal did not
    send; another chat of the account is free. MUTATION: note before the look at the queue - red."""
    tq = _fresh_queue
    tq.add(session_id=SID, input_text="a timer", source="automation",
           metadata={"enqueue_user_scope_id": SCOPE})
    if not waits:
        _take(tq, SID)
    with _bob(monkeypatch, tmp_path) as (ws, _server):
        queued.watch()
        _send(ws, {"type": "restore_context", "sessionId": SID})
        assert _frames_until(ws, "context_restore")[-1] == {
            "type": "context_restore", "sessionId": SID, "status": "refused", "reason": "busy"}
        assert not _noted(SID) and queued.seen == []
        _send(ws, {"type": "restore_context", "sessionId": SID2})
        assert _frames_until(ws, "context_restore")[-1]["status"] == "queued"


def test_an_unreadable_chat_is_refused_for_an_administrator(monkeypatch, tmp_path, queued):
    """The administrator passes the gate without a look at the file, and a load of a chat that
    cannot be read would leave the agent with an empty one. MUTATION: drop the look - red."""
    import vaf.harness.web_server as server
    with _bob(monkeypatch, tmp_path) as (ws, _server):
        monkeypatch.setattr(server, "_ws_session_owner_ok", lambda *a, **k: (True, None))
        (server.session_mgr.storage_dir / f"{SID}.json").write_bytes(b"{ not a chat")
        queued.watch()
        _send(ws, {"type": "restore_context", "sessionId": SID})
        assert _frames_until(ws, "context_restore")[-1] == {
            "type": "context_restore", "sessionId": SID, "status": "refused", "reason": "error"}
    assert not _noted(SID) and queued.seen == []


def test_a_message_that_overtakes_the_restore_gets_the_whole_chat(make_agent, _fresh_queue):  # noqa: F811
    """The person writes before the queued load ran: the runner opens the chat for that message,
    and the note makes this load the rebuild. The queued load comes after it. MUTATION: read the
    note only for `LOAD_SESSION` - red."""
    from vaf.core.session import note_transcript_changed
    from vaf.core.task_queue import enqueue_system_command
    agent = _two_chats(make_agent)
    note_transcript_changed(OWNER_SESSION)
    _fresh_queue.add(session_id=OWNER_SESSION, input_text="what did I ask first?", source="web",
                     metadata={"user_scope_id": OWNER_SCOPE, "username": "mine7q"})
    enqueue_system_command(f"LOAD_SESSION:{OWNER_SESSION}", user_scope_id=OWNER_SCOPE)
    assert _a_worker_takes_the_next(agent, _fresh_queue).session_id == OWNER_SESSION
    agent.chat_step(user_input="what did I ask first?", raw_user_input="what did I ask first?",
                    stream_callback=lambda text: None)
    asked = "\n".join(json.dumps(r.messages, default=str) for r in agent.api_backend.requests
                      if r.streamed)
    assert FIRST in asked and FOREIGN not in asked
    _a_worker_takes_the_next(agent, _fresh_queue)
    assert FIRST in _whole(agent) and FOREIGN not in _whole(agent)


# ── the attached terminal ───────────────────────────────────────────────────────────

def _push(service, sid, **stats):
    service.push({"type": "context_status", "sessionId": sid,
                  "stats": {"tokens": 1200, "max_tokens": 10000, **stats}})


_FULL = dict(message_count=12, files_touched=3, errors=1, intent_goal="fix the [b]parser[/b]")


def _shown(events):
    return [status for status, in events.of("context_status")]


def test_context_shows_the_chat_on_screen_and_no_other(boot):  # noqa: F811
    """MUTATION: keep the figures of the chat left; take those of any chat - red."""
    boot.service.chats[OTHER] = [{"role": "user", "content": "the other one"}]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.show_context()
    assert events.of("system_note")[-1] == (NO_FIGURES,) and not _shown(events)

    _push(boot.service, OTHER, tokens=9999, **dict(_FULL, intent_goal="THEIRS"))
    _push(boot.service, CHAT, **_FULL)
    assert _until(lambda: ("context", 1200, 10000) in events.calls)
    bridge.show_context()
    assert _shown(events) == [{"tokens": 1200, "max_tokens": 10000, "usage_percent": 0.12,
                               "messages": 12, "files_touched": 3, "errors": 1,
                               "intent_goal": "fix the [b]parser[/b]"}]

    bridge.load_session(OTHER)
    assert _until(lambda: bridge._shown_id == OTHER)
    bridge.show_context()
    assert events.of("system_note")[-1] == (NO_FIGURES,) and len(_shown(events)) == 1


def test_the_figures_of_another_service_and_absurd_ones(boot):  # noqa: F811
    """A service from before the three fields: they are left out, not shown as 0. A figure that
    cannot be drawn is 0, one without a limit is no figure, and the terminal goes on. MUTATION:
    fill in what is missing; convert with `int()` - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    _push(boot.service, CHAT, message_count=12)
    assert _until(lambda: ("context", 1200, 10000) in events.calls)
    bridge.show_context()
    assert _shown(events)[-1] == {"tokens": 1200, "max_tokens": 10000, "usage_percent": 0.12,
                                  "messages": 12}
    for bad in (float("inf"), float("nan"), -5, "many", None, [1], {}):
        _push(boot.service, CHAT, tokens=bad, max_tokens=500, message_count=bad, errors=bad,
              files_touched=bad, intent_goal=7)
        _push(boot.service, CHAT, tokens=7, max_tokens=bad)
        boot.service.push({"type": "new_log", "sessionId": CHAT, "entry": {
            "source": "Router", "message": f"after {bad!r}", "level": "info"}})
        assert _until(lambda: ("Router", f"after {bad!r}", "info") in events.of("event_note"))
        bridge.show_context()
        assert _shown(events)[-1] == {"tokens": 0, "max_tokens": 500, "usage_percent": 0.0,
                                      "messages": 0, "files_touched": 0, "errors": 0}


@pytest.mark.parametrize("stats", ["x", [1], 7, None])
def test_a_frame_without_figures_changes_nothing(boot, stats):  # noqa: F811
    """MUTATION: read the figures out of anything - red (the frame ends in an error, not in the
    figures shown so far)."""
    bridge, events = boot.run(CHAT)
    _push(boot.service, CHAT, message_count=12)
    _start(bridge)
    assert _until(lambda: ("context", 1200, 10000) in events.calls)
    bridge._on_context({"type": "context_status", "sessionId": CHAT, "stats": stats})
    bridge.show_context()
    assert _shown(events)[-1]["messages"] == 12


def test_a_text_that_ends_in_a_backslash_leaves_the_markup_alone():
    """Every text the app puts between its own tags goes through this one function. MUTATION:
    escape the brackets only; cut a name after it was escaped - red (the closing tag shows)."""
    from textual.content import Content
    from vaf.cli.tui_app import screens, widgets
    assert screens._esc is widgets._escape
    for text in ("C:\\dir\\", "\\", "\\\\", "a\\[b]", "[/]", "[@click=app.quit]x[/]", "x", ""):
        shown = Content.from_markup(f"[bold]goal[/] [$text]{widgets._escape(text)}[/]|").plain
        assert shown.replace(" |", "|") == f"goal {text}|".replace(" |", "|"), text
    note = widgets.EventNote("Folder123[x", "C:\\dir\\")
    assert "[/]" not in str(note.render()) and "C:\\dir\\" in str(note.render())


def test_the_line_in_the_terminal(attached_app):  # noqa: F811
    """What `/context` draws: no archive files, which are every chat's, even where the dict counts
    them (a terminal that runs its own agent), the goal as text, and a blank line above. MUTATION:
    draw the archives; put the goal into the markup unescaped; drop the style rule - red."""
    from vaf.cli.commands import parse
    from vaf.cli.tui_app.screens import ContextNote
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        _push(service, CHAT, **_FULL)
        assert await _settle(pilot, lambda: attached_app.bridge._figures)
        app.run_command(parse("/context"))
        assert await _settle(pilot, lambda: len(app.query(ContextNote)) == 1)
        text = str(app.query_one(ContextNote).render())
        assert text.split("\n") == [
            "context  1,200/10,000 tokens (12%)",
            "messages 12   files touched 3   errors 1", "goal fix the [b]parser[/b]"]
        assert app.query_one(ContextNote).styles.margin.top == 1
        assert "archive" not in str(ContextNote({"tokens": 1, "max_tokens": 2, "messages": 3,
                                                 "archives_available": 9}).render())
        app.run_command(parse("/restore"))
        assert await _settle(pilot, lambda: any(RESTORED in n for n in _notes(app)))
    _run(app, drive)


def test_restore_asks_for_the_chat_on_screen_once(boot):  # noqa: F811
    """MUTATION: ask twice while the first waits; say it before the service answered - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("restore_context")
    bridge.restore_context()
    bridge.restore_context()
    assert [f for f in boot.service.sent if f["type"] == "restore_context"] == [
        {"type": "restore_context", "sessionId": CHAT}]
    assert events.of("system_note") == []
    boot.service.push({"type": "context_restore", "sessionId": CHAT, "status": "queued"})
    assert _until(lambda: events.of("system_note") == [(RESTORED,)])
    # An answer nobody waits for says nothing.
    boot.service.push({"type": "context_restore", "sessionId": CHAT, "status": "queued"})
    boot.service.silent.clear()
    bridge.restore_context()
    assert _until(lambda: events.of("system_note") == [(RESTORED,)] * 2)


@pytest.mark.parametrize("answer, said", [
    ({"type": "context_restore", "sessionId": CHAT, "status": "refused", "reason": "busy"},
     BUSY_ELSEWHERE),
    ({"type": "context_restore", "sessionId": CHAT, "status": "refused", "reason": "error"},
     UNREADABLE),
    ({"type": "context_restore", "sessionId": CHAT}, UNREADABLE),
    ({"type": "error", "code": "access_denied", "message": "Access denied",
      "command": "restore_context"}, UNREADABLE),
    ({"type": "error", "code": "failed", "message": "x", "command": "restore_context"}, UNREADABLE),
    ({"type": "error", "code": "unknown_type", "message": "x"}, TOO_OLD)])
def test_every_refusal_has_its_sentence(boot, answer, said):  # noqa: F811
    """MUTATION: take any answer for a success; swap two sentences - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("restore_context")
    bridge.restore_context()
    boot.service.push(answer)
    assert _until(lambda: events.of("system_note"))
    assert events.of("system_note") == [(said,)] and not bridge._waits


def test_an_older_service_and_a_reply_being_written(boot):  # noqa: F811
    """The same over what the services themselves answer; esc is named for a reply this terminal
    knows of, and only then (the test before). MUTATION: name it always, or never; take the first
    unknown type for the refusal of another request - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("work on it")
    bridge.restore_context()
    assert _until(lambda: (BUSY,) in events.of("system_note"))
    boot.service.legacy = True
    bridge.restore_context()
    assert _until(lambda: (TOO_OLD,) in events.of("system_note"))


def test_a_reply_asked_for_in_the_browser_can_be_stopped_here_too(boot):  # noqa: F811
    """A reply this terminal only saw running: esc stops it, so the refusal names it. MUTATION: ask
    only for the turns this terminal sent - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("restore_context")
    boot.service.push({"type": "agent_message_update", "sessionId": CHAT, "role": "assistant",
                       "round": 1, "content": "Found", "turnId": "t-browser"})
    assert _until(lambda: bridge.turn_running)
    bridge.restore_context()
    boot.service.push({"type": "context_restore", "sessionId": CHAT, "status": "refused",
                       "reason": "busy"})
    assert _until(lambda: events.of("system_note") == [(BUSY,)])


def test_no_answer_and_the_end_of_the_wait(boot, monkeypatch):  # noqa: F811
    """A service that says nothing: the wait ends with a sentence, once. MUTATION: wait without a
    limit - red."""
    monkeypatch.setattr(sb, "RESTORE_TIMEOUT_S", 0.05)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("restore_context")
    bridge.restore_context()
    assert _until(lambda: events.of("system_note") == [(UNANSWERED,)])
    assert not bridge._waits
    boot.service.push({"type": "context_restore", "sessionId": CHAT, "status": "queued"})
    boot.service.push({"type": "new_log", "sessionId": CHAT, "entry": {
        "source": "Router", "message": "after it", "level": "info"}})
    assert _until(lambda: ("Router", "after it", "info") in events.of("event_note"))
    assert events.of("system_note") == [(UNANSWERED,)]


def test_the_answer_for_a_chat_left_says_nothing_in_the_next(boot):  # noqa: F811
    """`/restore`, then another chat: the late answer is not that chat's, and a restore there is
    asked for at once. MUTATION: keep the wait over the switch; take an answer for any chat - red."""
    boot.service.chats[OTHER] = [{"role": "user", "content": "the other one"}]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("restore_context")
    bridge.restore_context()
    bridge.load_session(OTHER)
    assert _until(lambda: bridge._shown_id == OTHER)
    bridge.restore_context()
    assert [f["sessionId"] for f in boot.service.sent if f["type"] == "restore_context"] == [
        CHAT, OTHER]
    boot.service.push({"type": "context_restore", "sessionId": CHAT, "status": "refused",
                       "reason": "error"})
    boot.service.push({"type": "context_restore", "sessionId": OTHER, "status": "queued"})
    assert _until(lambda: (RESTORED,) in events.of("system_note"))
    assert (UNREADABLE,) not in events.of("system_note")


def test_during_a_switch_only_the_chat_on_screen_counts(boot, monkeypatch):  # noqa: F811
    """The reader is already on the next chat while the person sees the last one: `restore` sends
    nothing and says why, and `context` shows no figures of the chat that is not on screen yet.
    MUTATION: restore the bridge's chat; clear the figures after the chat is drawn - red."""
    boot.service.chats[OTHER] = [{"role": "user", "content": "the other one"}]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    _push(boot.service, CHAT, **_FULL)
    assert _until(lambda: bridge._figures)
    real, tried = bridge._draw_transcript, []

    def _in_between(*a, **k):
        tried.append((str(bridge.session.id), bridge._shown_id))
        bridge.restore_context()
        bridge.show_context()
        return real(*a, **k)
    monkeypatch.setattr(bridge, "_draw_transcript", _in_between)
    bridge.load_session(OTHER)
    assert _until(lambda: bridge._shown_id == OTHER)
    assert tried == [(OTHER, CHAT)]
    assert not [f for f in boot.service.sent if f["type"] == "restore_context"]
    assert events.of("system_note")[:2] == [(CHAT_CHANGED,), (NO_FIGURES,)]
    assert events.of("context_status") == []


_LATE = {"busy": {"type": "context_restore", "sessionId": CHAT, "status": "refused",
                  "reason": "busy"},
         "queued": {"type": "context_restore", "sessionId": CHAT, "status": "queued"},
         "denied": {"type": "error", "code": "access_denied", "message": "Access denied",
                    "command": "restore_context"}}


@pytest.mark.parametrize("late", sorted(_LATE))
def test_a_late_answer_settles_its_own_request(boot, monkeypatch, late):  # noqa: F811
    """The first wait ran out and the person asked again: the first answer is the first request's
    and says nothing, the second one is told. MUTATION: give an answer to whoever waits; forget a
    request when its wait ends - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("restore_context")
    monkeypatch.setattr(sb, "RESTORE_TIMEOUT_S", 0.05)
    bridge.restore_context()
    assert _until(lambda: events.of("system_note") == [(UNANSWERED,)])
    monkeypatch.setattr(sb, "RESTORE_TIMEOUT_S", 600)
    bridge.restore_context()
    boot.service.push(_LATE[late])
    other = "busy" if late == "queued" else "queued"
    boot.service.push(_LATE[other])
    said = BUSY_ELSEWHERE if other == "busy" else RESTORED
    assert _until(lambda: len(events.of("system_note")) == 2)
    assert events.of("system_note") == [(UNANSWERED,), (said,)]
    assert not bridge._waits and not bridge._restores


def test_the_late_refusal_of_a_chat_left_is_not_the_next_ones(boot):  # noqa: F811
    """A refusal names no chat: the oldest request takes it, not the one of the chat now open.
    MUTATION: give a refusal to whoever waits - red."""
    boot.service.chats[OTHER] = [{"role": "user", "content": "the other one"}]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.silent.add("restore_context")
    bridge.restore_context()
    bridge.load_session(OTHER)
    assert _until(lambda: bridge._shown_id == OTHER)
    bridge.restore_context()
    boot.service.push(_LATE["denied"])
    boot.service.push({"type": "context_restore", "sessionId": OTHER, "status": "queued"})
    assert _until(lambda: (RESTORED,) in events.of("system_note"))
    assert (UNREADABLE,) not in events.of("system_note")


def test_a_restore_that_was_not_sent_awaits_no_answer(boot, monkeypatch):  # noqa: F811
    """MUTATION: keep it listed - red (it would take the answer of the next one)."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    real = bridge._send
    monkeypatch.setattr(bridge, "_send", lambda *a, **k: False)
    bridge.restore_context()
    assert not bridge._waits
    monkeypatch.setattr(bridge, "_send", real)
    bridge.restore_context()
    assert _until(lambda: (RESTORED,) in events.of("system_note"))


def test_a_restore_is_not_waited_for_over_a_lost_connection(link):  # noqa: F811
    """It says so, once, and the next connection answers nothing of it. MUTATION: drop the wait
    without a word; keep it - red (a refusal of the next connection is taken for it)."""
    bridge, events = link.opened()
    link.service.silent.add("restore_context")
    bridge.restore_context()
    assert "restore" in bridge._waits
    link.lose()
    assert link.again()
    assert not bridge._waits
    assert events.of("system_note").count((UNANSWERED,)) == 1
    link.service.silent.clear()
    bridge.restore_context()                # its answer is its own, not the lost one's
    assert _until(lambda: (RESTORED,) in events.of("system_note"))


def test_restore_over_the_real_handler(real):  # noqa: F811
    """The terminal, VAF's own `/ws` and the real queue: refused while the reply is written, noted
    and queued after it. MUTATION: answer under another name; a field spelled otherwise - red."""
    from vaf.core.task_queue import TaskQueue
    with real.serve():
        bridge, events = real.terminal(real.mint())
        chat, queue = bridge.session.id, TaskQueue()
        assert bridge.submit_turn("look it up")
        assert _until(lambda: list(bridge._unfinished[chat].values()) != [None], 10)
        bridge.restore_context()
        assert _until(lambda: (BUSY,) in events.of("system_note"), 10)
        assert not _noted(chat)
        task = queue.get(timeout=0.0, worker_id="w1")
        while task.session_id != chat:          # what the runner is told about a new chat
            queue.task_done(task, worker_id="w1")
            task = queue.get(timeout=0.0, worker_id="w1")
        queue.task_done(task, worker_id="w1")
        bridge.restore_context()
        assert _until(lambda: (RESTORED,) in events.of("system_note"), 10)
        assert _noted(chat)
        command = queue.get(timeout=0.0, worker_id="w1")
        assert f"LOAD_SESSION:{chat}" in command.input_text
