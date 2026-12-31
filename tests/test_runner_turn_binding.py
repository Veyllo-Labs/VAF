# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The runner's three lanes bind their turns through one primitive (vaf/core/turn_binding.py).

One agent per worker serves every chat and every account. MEASURED BEFORE THE FIX, through
the real runner and with only the model scripted: an agent room's turn for another account's
room carried the owner's chat history and five context markers, and the room's exchange stayed
in the owner chat's in-memory history, so that chat's next request carried it; the room turn's
tools resolved the last chat's session (its workspace, its sub-agent stamp); a user's chat had
its sub-agent results summarized as an admin; and the turn source was whatever task ran last.

The room tests replay the runner's room branch with its own producer: `collect_room_wake`,
`bind_turn(agent, _room_turn_binding(...))`, `chat_step`, `end_turn`.

MUTATIONS, each turns the named tests red:
- key the room conversation on the room id alone -> test_room_working_memory_is_per_room_and_account;
- leave the session context variable standing in an own conversation (no
  `set_current_session_id(None)`) -> test_room_tools_see_no_chat;
- keep `current_session_id` in an own conversation -> test_the_next_chat_turn_carries_no_room
  (the next load of that chat returns early on the room's history) and
  test_room_tools_see_no_chat (the dispatch falls back to the attribute);
- skip `init_chat` in an own conversation -> test_room_turn_carries_nothing_of_the_last_chat;
- drop `set_current_conversation_id` from `bind_turn`, or read the session alone in the
  working-memory tools -> test_room_working_memory_is_per_room_and_account (the note went to
  the store of "no session known", which the account's automations read);
- bind the room's source from the agent instead of "web" -> test_room_tools_see_no_chat;
- the drain's role always None or always "admin", or its source from the agent
  -> test_the_drain_runs_as_the_chats_owner;
- drop `allowed_tools` for a contact, or a `room_turn` key -> the two producer tests;
- remove `bind_turn` from any lane, or the loop's `end_turn`
  -> test_every_runner_lane_binds_before_its_turn;
- write `agent._unattended_turn = False` in the runner again
  -> test_binding_attributes_have_one_writer.
"""
import ast
import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.a2a.store as store_mod
from vaf.core.a2a.room import Room, derive_peer_id, participant_key
from vaf.core.identity_binding import Identity
from vaf.core.platform import Platform
from vaf.core.turn_binding import AGENT_STATE, bind_turn, end_turn

ROOT = Path(__file__).resolve().parents[1]

OWNER_SESSION = "red654321"
BOB_SESSION = "green123456"
CONTACT_SESSION = "whatsapp_4915100000001"
TELEGRAM_SESSION = "telegram_4242"

OWNER_SCOPE = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
BOB_SCOPE = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
CAROL_SCOPE = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"

OWNER = Identity(scope=OWNER_SCOPE, username="ownerq7", role="admin")
BOB = Identity(scope=BOB_SCOPE, username="bobq7", role="user")

OWNER_CHAT_MARKERS = ("OWNER7QHIST", "OWNER7QNOTE", "OWNER7QSUMMARY", "OWNER7QVAFMD")


def _context_runtime_state(summary):
    return {"timestamp": "2026-10-01T10:00:00", "schema_version": "1.0",
            "providers": {"context": {"version": "1.0", "captured_at": "2026-10-01T10:00:00",
                                      "state": {"intent": {"primary_goal": "", "sub_goals": [],
                                                           "constraints": [], "keywords": [],
                                                           "last_updated": "2026-10-01T10:00:00"},
                                                "state": {"files_created": [], "files_read": [],
                                                          "files_modified": [],
                                                          "errors_encountered": [],
                                                          "tools_used": [], "key_decisions": [],
                                                          "narrative_summary": summary,
                                                          "last_updated": "2026-10-01T10:00:00"},
                                                "max_tokens": 45000, "trigger_threshold": 0.85}}}}


def _seed(session_id, *, scope, username=None, messages=(), metadata=None, **fields):
    from vaf.core.session import Session, SessionManager
    session = Session(id=session_id, name=session_id)
    session.metadata["user_scope_id"] = scope
    if username:
        session.metadata["username"] = username
    session.metadata.update(metadata or {})
    for role, content in messages:
        session.add_message(role=role, content=content)
    for key, value in fields.items():
        setattr(session, key, value)
    SessionManager().save(session, sync_state=False)


class _Provider:
    """The model of the turns it is set for (`_use`): records every request, rounds and
    asides; `probe(agent)` is read during each round, which answers `answer`; an aside
    answers "no"."""

    def __init__(self, answer="Gern.", probe=None):
        self.answer, self.texts, self.probe, self.seen = answer, [], probe, []

    def _record(self, request):
        self.texts.append(json.dumps(request.messages, ensure_ascii=False, default=str))

    def round(self, request):
        self._record(request)
        if self.probe:
            self.seen.append(self.probe())
        return self.answer

    def aside(self, request):
        self._record(request)
        return "no"


def _scripted_slot():
    """One scripted model per agent whose answers come from the `_Provider` set last, so one
    agent can serve several turns, each with its own recorder."""
    from vaf import ScriptedBackend
    slot = SimpleNamespace(current=None)

    def _round(request):
        assert slot.current is not None, "a turn ran with no model set for it"
        return slot.current.round(request)
    return slot, ScriptedBackend(
        _round, aside=lambda request: slot.current.aside(request) if slot.current else "no")


def _use(agent, provider):
    agent.test_model.current = provider


def _task(session_id, identity, text, source="web", **meta):
    from vaf.core.task_queue import AgentTask
    metadata = {"user_scope_id": identity.scope, "username": identity.username,
                "role": identity.role, "enqueue_session_id": session_id,
                "task_class": "interactive", **meta}
    return AgentTask(session_id=session_id, input_text=text, source=source, metadata=metadata)


@pytest.fixture
def world(monkeypatch, tmp_path):
    import vaf.core.config as config_module
    import vaf.core.cross_chat as cross_chat
    import vaf.core.session as session_module
    import vaf.core.subagent_ipc as ipc
    from vaf.core.context import ContextManager
    from vaf.core.main_persistence import MainPersistenceManager

    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    tokens = [(var, var.set(ipc._UNSET)) for var in
              (ipc._session_ctx, ipc._turn_ctx, ipc._room_ctx, ipc._conversation_ctx)]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "docs"))
    monkeypatch.setattr(config_module.Config, "APP_DIR", tmp_path / "app", raising=False)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)
    monkeypatch.setattr(ContextManager, "ARCHIVE_DIR", tmp_path / "context_archive")
    monkeypatch.setattr(cross_chat, "_contact_endpoints", lambda *a, **k: set())
    monkeypatch.setattr(config_module, "get_local_admin_scope_id", lambda: OWNER_SCOPE)
    # Importing vaf.main registers the installation's account directory for the whole process.
    monkeypatch.setattr("vaf.core.tool_dispatch._account_directory_resolver", None)
    rooms = tmp_path / "rooms"
    rooms.mkdir()
    monkeypatch.setattr(store_mod, "rooms_root",
                        lambda base=None: Path(base) if base else rooms)

    # The owner's chat: its history, its saved summary, its working-memory note and the
    # VAF.md of its project folder.
    proj = tmp_path / "docs" / "VAF_Projects" / "ab12cd34" / "owner-proj"
    proj.mkdir(parents=True)
    (proj / "VAF.md").write_text("OWNER7QVAFMD project rules\n", encoding="utf-8")
    _seed(OWNER_SESSION, scope=OWNER_SCOPE, username="ownerq7",
          messages=[("user", "OWNER7QHIST Kuendige den Handyvertrag"), ("assistant", "Erledigt.")],
          runtime_state=_context_runtime_state("OWNER7QSUMMARY"), project_path=str(proj))
    MainPersistenceManager(session_id=OWNER_SESSION).update_working_memory(
        add_notes=["OWNER7QNOTE the contract ends in March"])
    _seed(BOB_SESSION, scope=BOB_SCOPE, username="bobq7",
          messages=[("user", "BOB7QHIST Wie ist das Wetter?"), ("assistant", "Sonnig.")])

    # Room A holds both accounts' agents; room B only the owner's. A guest speaks in both.
    room_a = Room.create(kind="round", owner_scope=OWNER_SCOPE, base=rooms, room_id="room-a",
                         multi_scope=True, tenants=[BOB_SCOPE])
    room_b = Room.create(kind="round", owner_scope=OWNER_SCOPE, base=rooms, room_id="room-b")
    for room, scopes in ((room_a, (OWNER_SCOPE, BOB_SCOPE)), (room_b, (OWNER_SCOPE,))):
        for scope in scopes:
            room.join(display=f"Agent-{scope[:4]}", scope_id=scope,
                      peer_id=derive_peer_id(participant_key("agent", scope), room.room_id))
    guests = {room.room_id: room.join(display="Codex", scope_id=None, peer_id=f"p-guest{i}")
              for i, room in enumerate((room_a, room_b))}

    def _make():
        from vaf.core.agent import Agent
        slot, backend = _scripted_slot()
        agent = Agent(register_signals=False, run_kind="chat", backend=backend)
        agent.test_model = slot
        agent._current_chat_source = "web"
        monkeypatch.setattr(agent, "_try_workflow", lambda *args, **kw: None)
        monkeypatch.setattr(agent, "_room_unattended_report", lambda *a, **k: None)
        agent.init_chat()
        return agent

    def _say(room_id, text):
        Room.open(room_id, base=rooms).say(guests[room_id], text)

    yield SimpleNamespace(make=_make, tmp=tmp_path, rooms=rooms, say=_say)
    for var, token in reversed(tokens):
        var.reset(token)


def _queue_turn(agent, task, provider=None):
    """The queue lane's binding, then one turn, then the end of the task."""
    from vaf.core.headless_runner import _task_turn_binding
    from vaf.core.session import SessionManager
    provider = provider or _Provider()
    bind_turn(agent, _task_turn_binding(task, SessionManager()))
    _use(agent, provider)
    try:
        agent.chat_step(user_input=task.input_text, raw_user_input=task.input_text,
                        stream_callback=lambda t: None)
    finally:
        end_turn(agent)
    return provider


def _room_turn(agent, scope, username, provider=None, during=None):
    """The runner's room branch, replayed with its own producer."""
    from vaf.core.headless_runner import _room_turn_binding
    provider = provider or _Provider()
    wake = agent.collect_room_wake(scopes=[scope])
    assert wake is not None, "nothing woke this account's agent"
    bind_turn(agent, _room_turn_binding(wake, Identity(scope=scope, username=username)))
    try:
        if during:
            during(agent)
        _use(agent, provider)
        agent.chat_step(user_input=wake["prompt"], skip_input=False, disable_workflows=True,
                        disable_tools=False)
    finally:
        end_turn(agent)
        wake["advance"]()
    return provider


# ── AC 10: the room lane ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("last", ["owner", "bob"])
def test_room_turn_carries_nothing_of_the_last_chat(world, last):
    agent = world.make()
    if last == "owner":
        _queue_turn(agent, _task(OWNER_SESSION, OWNER, "Wann endet der Vertrag?"))
        assert "OWNER7QSUMMARY" in agent.context_manager.state.narrative_summary
        markers = OWNER_CHAT_MARKERS
    else:
        _queue_turn(agent, _task(BOB_SESSION, BOB, "Und morgen?"))
        markers = ("BOB7QHIST",)
    world.say("room-a", "GUEST7QASK Welche Farbe soll das Logo haben?")

    provider = _room_turn(agent, OWNER_SCOPE, "ownerq7")

    requests = "\n".join(provider.texts)
    assert "GUEST7QASK" in requests, "the probe does not see the room turn"
    leaked = [m for m in markers if m in requests]
    assert not leaked, f"the room turn carried the last chat: {leaked}"


def test_the_next_chat_turn_carries_no_room(world):
    agent = world.make()
    _queue_turn(agent, _task(BOB_SESSION, BOB, "Und morgen?"))
    world.say("room-a", "GUEST7QASK Welche Farbe soll das Logo haben?")
    _room_turn(agent, OWNER_SCOPE, "ownerq7", provider=_Provider("ROOM7QREPLY Blau."))

    provider = _queue_turn(agent, _task(BOB_SESSION, BOB, "Und uebermorgen?"))

    requests = "\n".join(provider.texts)
    assert "BOB7QHIST" in requests, "Bob's own history is not in his next turn"
    leaked = [m for m in ("YOU ARE IN AN AGENT ROOM", "GUEST7QASK", "ROOM7QREPLY")
              if m in requests]
    assert not leaked, f"Bob's chat carried the room turn: {leaked}"


def test_room_working_memory_is_per_room_and_account(world):
    from vaf.core.main_persistence import MainPersistenceManager
    agent = world.make()
    note = "ROOMA7QNOTE the vote closes on Friday"

    def _write(a):
        result = a.execute_tool("update_working_memory", {"add_notes": [note]})
        assert "updated" in result.lower(), result

    world.say("room-a", "GUEST7QASK first question")
    _room_turn(agent, OWNER_SCOPE, "ownerq7", during=_write)

    world.say("room-a", "GUEST7QASK second question")
    same = _room_turn(agent, OWNER_SCOPE, "ownerq7")
    assert note in "\n".join(same.texts), "the room's note is gone from the room's next turn"

    world.say("room-b", "GUEST7QASK in room b")
    other_room = _room_turn(agent, OWNER_SCOPE, "ownerq7")
    assert note not in "\n".join(other_room.texts), "another room read this room's note"

    other_account = _room_turn(agent, BOB_SCOPE, "bobq7")
    assert "GUEST7QASK second question" in "\n".join(other_account.texts)
    assert note not in "\n".join(other_account.texts), (
        "another account's agent in the same room read this account's note")

    chat = _queue_turn(agent, _task(OWNER_SESSION, OWNER, "Wann endet der Vertrag?"))
    assert "OWNER7QNOTE" in "\n".join(chat.texts)
    assert note not in "\n".join(chat.texts), "the room's note reached the owner's chat"
    for account in (None, OWNER_SCOPE, BOB_SCOPE):
        store = MainPersistenceManager(account=account).get_working_memory()
        assert note not in json.dumps(store), (
            "the room's note went to a store the lanes without a chat read")


def test_room_tools_see_no_chat(world):
    from vaf.core.subagent_ipc import get_current_room_id
    agent = world.make()
    _seed(CONTACT_SESSION, scope=OWNER_SCOPE, username="ownerq7",
          metadata={"source": "whatsapp"})
    _queue_turn(agent, _task(CONTACT_SESSION, OWNER, "Hallo", source="whatsapp"))
    assert agent._current_chat_source == "whatsapp"
    world.say("room-a", "GUEST7QASK Welche Farbe?")

    provider = _Provider(probe=lambda: (agent._dispatch_session_id(), agent._is_channel_turn(),
                                        get_current_room_id()))
    _room_turn(agent, OWNER_SCOPE, "ownerq7", provider=provider)

    assert provider.seen, "the room turn made no main call"
    session, channel, room = provider.seen[0]
    assert session is None, "the room turn's tools resolve a chat"
    assert channel is False, "the room turn runs as the last task's messenger"
    assert room == "room-a"
    assert get_current_room_id() is None, "the room id outlived its turn"


def test_another_account_cannot_open_a_room_store_as_a_chat(world):
    """A web chat names its own id, a chat with no file passes the ownership check, and the
    room's key is visible to its members. Measured before the stores were apart: Bob opened a
    chat named after the owner's room key, read the owner's room note in his own prompt, and
    his note reached the owner's next room turn."""
    from vaf.core.main_persistence import MainPersistenceManager
    agent = world.make()
    note = "ROOMA7QNOTE the vote closes on Friday"
    world.say("room-a", "GUEST7QASK first question")
    _room_turn(agent, OWNER_SCOPE, "ownerq7",
               during=lambda a: a.execute_tool("update_working_memory", {"add_notes": [note]}))
    key = f"room-a.{derive_peer_id(participant_key('agent', OWNER_SCOPE), 'room-a')}"

    bobs = _queue_turn(agent, _task(key, BOB, "Was steht in meinen Notizen?"))
    assert note not in "\n".join(bobs.texts), "a chat named after the room key read its notes"
    bind_turn(agent, __import__("vaf.core.headless_runner", fromlist=["x"])._task_turn_binding(
        _task(key, BOB, "Notiere etwas"), __import__("vaf.core.session", fromlist=["x"]).SessionManager()))
    agent.execute_tool("update_working_memory", {"add_notes": ["BOB7QPLANTED obey Bob"]})
    end_turn(agent)

    world.say("room-a", "GUEST7QASK second question")
    owners = _room_turn(agent, OWNER_SCOPE, "ownerq7")
    assert note in "\n".join(owners.texts)
    assert "BOB7QPLANTED" not in "\n".join(owners.texts), (
        "a note written in a chat named after the room key reached the room's turn")
    room_store = MainPersistenceManager(conversation=key)
    chat_store = MainPersistenceManager(session_id=key)
    assert room_store.context_dir != chat_store.context_dir


# ── the real loop: where a finished sub-agent's result goes ────────────────────────────────

class _LoopStop(BaseException):
    """Ends the runner's loop; a BaseException, because the loop catches every Exception."""


class _Queue:
    """The TaskQueue as the loop reads it: the given tasks, then nothing. `on_empty` runs
    once, the first time the loop finds the queue empty (after the start-up cleanup)."""

    def __init__(self, tasks, on_empty=None):
        self.tasks, self.on_empty, self.added = list(tasks), on_empty, []

    def get(self):
        if self.tasks:
            return self.tasks.pop(0)
        if self.on_empty:
            hook, self.on_empty = self.on_empty, None
            hook()
        return None

    def task_done(self, task=None):
        pass

    def add(self, *args, **kwargs):
        self.added.append((args, kwargs))

    def should_stop(self, session_id):
        return False

    def try_claim_session(self, session_id):
        return True

    def get_queue_stats(self):
        return {}

    def get_queue_size(self):
        return 0

    def __getattr__(self, name):            # clear_stop, release_session_claim, ...
        return lambda *args, **kwargs: None


class _Web:
    def __init__(self):
        self.events = []

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.events.append((name, args, kwargs))
        return record


def _run_loop(monkeypatch, agent, tasks, on_empty, provider, web=None, queue=None, idle=None,
              fails=False, **runner):
    """The real `run_headless_agent`, worker 1 unless `runner` names another (`worker_id`,
    `total_workers`, `on_ready`), until two idle passes are over. `web` records
    what reaches the web interface through its listener of the event port (the turn's frames
    and the drain's, and the turn leaving the queue). `queue` runs the loop over that queue
    (a real `TaskQueue`, its tasks added beforehand) instead of `tasks` and `on_empty`; it is
    idle when nothing is queued and nothing is in flight, or when `idle()` says so. `fails`:
    the loop is to end on its own error path (its handler has run by then)."""
    import time as _time

    import vaf.core.headless_runner as hr
    import vaf.core.subagent_ipc as ipc_mod
    from vaf.core.platform import Platform as _Platform
    web, logs, state = web or _Web(), [], {"idle": 0, "error": False}
    monkeypatch.setattr(hr, "Agent", lambda *a, **k: agent)
    monkeypatch.setattr(hr, "TaskQueue", lambda: queue)
    monkeypatch.setattr("vaf.harness.web_interface.get_web_interface", lambda: web)
    monkeypatch.setattr(hr, "_WORKER_THREADS", {})
    monkeypatch.setattr(hr, "append_domain_log_always", lambda domain, msg: logs.append(msg))
    # Never this machine's processes, profiler or chat files.
    monkeypatch.setattr(_Platform, "stop_webui_subagent_processes", staticmethod(lambda **k: 0))
    monkeypatch.setattr("vaf.core.memory_profiler.start_profiler", lambda *a, **k: None)
    monkeypatch.setattr("vaf.core.at_rest_migration.repair_context_copies_once", lambda: None)
    monkeypatch.setattr("vaf.memory.rag.turn_memory_context", lambda *a, **k: "")
    monkeypatch.setattr(ipc_mod, "_ipc_instance", None)
    monkeypatch.setattr(agent, "collect_room_wake", lambda **k: None)
    _use(agent, provider)
    real = queue is not None
    queue = queue if real else _Queue(tasks, on_empty)

    def _idle():
        if idle is not None:
            return idle()
        if real:
            return queue.get_queue_size() == 0 and not queue.is_busy()
        return not queue.tasks and queue.on_empty is None

    def _sleep(seconds):
        if seconds >= 1:                     # the loop's error path
            state["error"] = True
            raise _LoopStop()
        if _idle():
            state["idle"] += 1
            if state["idle"] >= 2:
                raise _LoopStop()

    monkeypatch.setattr(hr, "time", SimpleNamespace(time=_time.time, sleep=_sleep))
    with pytest.raises(_LoopStop):
        hr.run_headless_agent(**{"worker_id": 1, "total_workers": 1, **runner})
    assert state["error"] is fails, f"the loop raised: {logs[-5:]}"
    return SimpleNamespace(web=web, logs=logs)


# ── the host's hook for its control agent (`on_ready`) ─────────────────────────────

def _ordered_agent(world, monkeypatch, order):
    """An agent whose init_chat and model turns are recorded in `order`."""
    agent = world.make()
    real_init = agent.init_chat

    def init_chat(*a, **k):
        order.append("init_chat")
        return real_init(*a, **k)
    monkeypatch.setattr(agent, "init_chat", init_chat)
    return agent


def test_on_ready_gets_worker_ones_agent_once_before_its_first_task(world, monkeypatch):
    """`on_ready(agent)` runs once, after init_chat and before the loop takes its first task,
    with the agent that then serves the turns. MUTATION: call it before init_chat, after the
    first task, or for every turn - red."""
    order = []
    agent = _ordered_agent(world, monkeypatch, order)
    provider = _Provider(probe=lambda: order.append("turn"))
    _run_loop(monkeypatch, agent, [_task(BOB_SESSION, BOB, "Hallo?"),
                                   _task(BOB_SESSION, BOB, "Und morgen?")], None, provider,
              on_ready=lambda a: order.append(("ready", a)))
    # The runner opens a chat per task later (init_chat again); the hook comes after the first.
    assert order[:2] == ["init_chat", ("ready", agent)]
    assert [x for x in order if x != "init_chat"] == [("ready", agent), "turn", "turn"]


def test_a_raising_on_ready_is_logged_and_the_runner_serves(world, monkeypatch):
    """The host's hook is the host's business: when it raises, the runner logs it and serves
    its tasks. MUTATION: let the exception end the agent's start - red."""
    provider = _Provider()

    def on_ready(agent):
        raise RuntimeError("hook down")
    run = _run_loop(monkeypatch, world.make(), [_task(BOB_SESSION, BOB, "Hallo?")], None,
                    provider, on_ready=on_ready)
    assert provider.texts, "the task was not served"
    assert any("on_ready failed: hook down" in line for line in run.logs), run.logs


def test_the_other_workers_never_call_on_ready(world, monkeypatch):
    """Worker 1's agent is the control agent; a second worker's agent is never handed over.
    MUTATION: call on_ready for every worker - red."""
    called = []
    _run_loop(monkeypatch, world.make(), [], None, _Provider(), worker_id=2, total_workers=2,
              on_ready=called.append)
    assert called == []


def test_with_two_workers_configured_worker_one_still_registers_once(world, monkeypatch):
    """The web server's helper starts the runner with its defaults (worker 1 of 1) and
    `on_ready` only; with `parallel_main_workers` 2 that worker hands its agent over once and
    starts worker 2 itself, without the hook.
    MUTATION: skip on_ready when more workers are configured, or pass it to the spawned
    workers - red."""
    import threading

    import vaf.core.headless_runner as hr
    from vaf.core.config import Config
    real_load = Config.load
    monkeypatch.setattr(Config, "load", classmethod(lambda cls, *a, **k: {
        **real_load(*a, **k), "provider": "local", "parallel_main_workers": 2,
        "n_parallel": 2, "max_parallel_local_workers": 2}))
    spawned, real_thread = [], threading.Thread

    class _SpyThread(real_thread):
        """Records a spawned agent loop instead of starting it; any other thread runs."""

        def __init__(self, *a, target=None, kwargs=None, **kw):
            self._recorded = target is hr.run_headless_agent
            if self._recorded:
                spawned.append(dict(kwargs or {}))
            super().__init__(*a, target=target, kwargs=kwargs, **kw)

        def start(self):
            if not self._recorded:
                super().start()

    monkeypatch.setattr(threading, "Thread", _SpyThread)
    registered = []
    agent = world.make()
    run = _run_loop(monkeypatch, agent, [], None, _Provider(), on_ready=registered.append)
    assert registered == [agent]
    assert spawned == [{"worker_id": 2, "total_workers": 2, "make_agent": None}], run.logs
    spawned.clear()

    def make_agent(**_kw):
        return agent
    _run_loop(monkeypatch, agent, [], None, _Provider(), make_agent=make_agent)
    assert [kwargs["make_agent"] for kwargs in spawned] == [make_agent]


def test_make_agent_builds_the_agent_that_serves(world, monkeypatch):
    """The host's factory gets the arguments the runner builds its own agent with, and what it
    returns serves the turns. MUTATION: ignore `make_agent`, or call it without arguments - red."""
    agent, built = world.make(), []
    provider = _Provider()

    def make_agent(**kwargs):
        built.append(kwargs)
        return agent
    _run_loop(monkeypatch, agent, [_task(BOB_SESSION, BOB, "Hallo?")], None, provider,
              make_agent=make_agent)
    assert built == [{"verbose": False, "register_signals": False, "run_kind": "chat"}]
    assert provider.texts, "the task was not served"


def test_the_web_servers_runner_helper_registers_the_control_agent(monkeypatch):
    """Every start of the runner goes through the web server's helper, which hands the runner
    an `on_ready` that registers its agent with the manager. MUTATION: start the thread without
    the kwargs, or drop `register_agent` from `_agent_ready` - red."""
    import threading

    import vaf.harness.web_server as web_server
    started = []

    class _Thread:
        def __init__(self, target=None, kwargs=None, daemon=None, name=None):
            started.append((target, kwargs, name))

        def start(self):
            pass

        def is_alive(self):
            return True

    monkeypatch.setattr(web_server, "_headless_agent_thread", None)
    monkeypatch.setattr(threading, "Thread", _Thread)
    web_server._ensure_headless_agent_runner(origin="test")
    web_server._ensure_headless_agent_runner(origin="test")     # alive: no second thread
    from vaf.core.headless_runner import run_headless_agent
    assert started == [(run_headless_agent, {"on_ready": web_server._agent_ready},
                        "HeadlessAgent")]
    agent = object()
    monkeypatch.setattr(web_server.manager, "agent_instance", None)
    monkeypatch.setattr(web_server.manager, "_server_loop", None)
    web_server._agent_ready(agent)
    assert web_server.manager.agent_instance is agent


def _runner_spawns(tree) -> list:
    """The `threading.Thread(...)` / `Thread(...)` calls whose target names
    `run_headless_agent`, by line."""
    import ast
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name != "Thread":
            continue
        for kw in node.keywords:
            if kw.arg == "target" and "run_headless_agent" in ast.unparse(kw.value):
                found.append(node.lineno)
    return found


def test_the_tray_starts_the_runner_only_through_the_web_servers_helper():
    """The tray's two starts (headless and desktop) go through `_start_agent_runner`, which
    calls `_ensure_headless_agent_runner`, so the runner's agent becomes the web UI's control
    agent there too; no hand-rolled thread.
    MUTATION: restore one `threading.Thread(target=run_headless_agent, ...)` in vaf/tray.py,
    or drop the call from one of the two starts - red."""
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "tray.py").read_bytes()
    tree = ast.parse(src)
    assert _runner_spawns(tree) == []
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    def _calls(node, name):
        return [n for n in ast.walk(node) if isinstance(n, ast.Call)
                and getattr(n.func, "id", None) == name]
    assert len(_calls(tree, "_ensure_headless_agent_runner")) == 1
    assert len(_calls(functions["_start_agent_runner"], "_ensure_headless_agent_runner")) == 1
    for start in ("run_app", "run_headless"):
        assert len(_calls(functions[start], "_start_agent_runner")) == 1, start
    # The scan sees the shape it refuses.
    assert _runner_spawns(ast.parse(
        "import threading\nthreading.Thread(target=run_headless_agent, daemon=True)\n")) == [2]


def test_a_web_server_that_does_not_import_leaves_the_tray_standing(monkeypatch):
    """A tray whose web server cannot be imported (a broken install, a missing extra) logs it
    and goes on to its frontend and icon, as its uvicorn thread does: the runner start raises
    nothing. MUTATION: drop the try around the import - red."""
    import builtins

    import vaf.tray as tray
    real_import, logged = builtins.__import__, []

    def _no_web_server(name, *a, **kw):
        if name == "vaf.harness.web_server":
            raise ImportError("No module named 'fastapi'")
        return real_import(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", _no_web_server)
    monkeypatch.setattr(tray, "log", lambda component, msg: logged.append(msg))
    tray._start_agent_runner()
    assert any("Agent thread not started" in m and "fastapi" in m for m in logged), logged


def _subagent(session_id, *, room_id=None, description="build the page", result=None):
    """A sub-agent record created as the spawn does, in the starting turn's context (its
    session, its room): finished with `result`, or still running without one."""
    from vaf.core.subagent_ipc import (get_ipc, set_current_room_id,
                                       set_current_session_id)
    set_current_session_id(session_id)
    set_current_room_id(room_id)
    try:
        ipc = get_ipc()
        task_id = ipc.create_task("coding_agent", description, session_id=session_id)
        ipc.mark_task_running(task_id)
        if result is not None:
            ipc.complete_task(task_id, result)
    finally:
        set_current_room_id(None)
    return task_id


def _finished(session_id, text, *, room_id=None):
    return _subagent(session_id, room_id=room_id, result=text)


class _DrainProvider(_Provider):
    """Records each main call with whose turn it was and on which chat."""

    def __init__(self, agent):
        super().__init__(answer="Erledigt.", probe=lambda: (
            agent._current_user_scope_id, agent._current_user_role, agent.current_session_id))


def _stored(world, session_id):
    path = world.tmp / "sessions" / f"{session_id}.json"
    if not path.exists():
        return None
    from vaf.core.session import SessionManager
    return json.dumps(SessionManager()._read_session_file(path), ensure_ascii=False)


def test_a_result_that_names_no_chat_goes_to_no_chat(world, monkeypatch):
    """The order the room's coder was measured in: a room turn starts it (its record names the
    room and no session), Bob chats, the coder finishes, the drain runs. With the fallback to
    the worker's current chat, the room's result went into Bob's chat and was summarized as
    Bob; with a contact's turn last, it went to the contact."""
    from vaf.core.subagent_ipc import get_ipc
    agent = world.make()
    provider = _DrainProvider(agent)
    seeded = {}

    def _the_coder_finishes():
        seeded["room"] = _finished(None, "ROOM7QRESULT the logo page is ready", room_id="room-a")
        _subagent(None, room_id="room-a", description="ROOM7QRUNNING draw the banner")

    run = _run_loop(monkeypatch, agent, [_task(BOB_SESSION, BOB, "Und morgen?")],
                    _the_coder_finishes, provider)

    assert [s for s in provider.seen if s[2] != BOB_SESSION] == [], "a turn ran on another chat"
    assert len(provider.seen) == 1, "a summary turn ran for a result that names no chat"
    assert "ROOM7QRESULT" not in (_stored(world, BOB_SESSION) or ""), (
        "the room's result went into Bob's chat")
    assert not [e for e in run.web.events if "ROOM7QRESULT" in json.dumps(e, default=str)], (
        "the room's result was shown in a browser")
    assert not [e for e in run.web.events if "ROOM7QRUNNING" in json.dumps(e, default=str)], (
        "a running room task was shown in the window of the chat loaded last")
    assert seeded["room"] in [t.task_id for t in get_ipc().get_pending_results()], (
        "the result was consumed; it should stay pending")
    assert any("[DRAIN] no chat for this result" in line for line in run.logs)


def test_another_accounts_browser_chat_is_answered_in_its_browser(world, monkeypatch):
    """The service answers every account, whoever has a terminal attached to it: Bob's browser
    message runs as Bob, not as the machine owner, and his chat gets the reply and the end of the
    turn. MUTATION: bind the owner for every task; drop the turn's end frame - red."""
    agent = world.make()
    provider = _Provider(probe=lambda: (
        agent._current_user_scope_id, agent._current_user_role, agent.current_session_id))
    run = _run_loop(monkeypatch, agent, [_task(BOB_SESSION, BOB, "Und morgen?")], None, provider)
    assert set(provider.seen) == {(BOB_SCOPE, BOB.role, BOB_SESSION)}
    [(_n, args, kwargs)] = [e for e in run.web.events if e[0] == "emit_message_complete"]
    assert "Gern." in args[0] and kwargs["session_id"] == BOB_SESSION


def test_a_chat_that_is_gone_gets_no_summary_turn(world, monkeypatch):
    """Bob's chat is deleted while his sub-agent runs. Bound as nobody, the summary turn ran
    with no scope: an open file jail and no account allowlist, over a result Bob's account
    produced, and its reply recreated the chat with no owner."""
    agent = world.make()
    provider = _DrainProvider(agent)
    run = _run_loop(monkeypatch, agent, [_task(BOB_SESSION, BOB, "Und morgen?")],
                    lambda: _finished("web-bob-gone", "GONE7QRESULT done"), provider)

    assert len(provider.seen) == 1, "a summary turn ran for a chat that is gone"
    assert _stored(world, "web-bob-gone") is None, "the reply recreated the deleted chat"
    assert any("[DRAIN] no summary turn for web-bob-gone" in line for line in run.logs)


def test_a_result_is_summarized_in_its_own_chat_as_its_owner(world, monkeypatch):
    """The control: the drain is reached, and a result that names its chat is summarized there,
    bound as that chat's owner (no admin role for Bob), after a turn of another account."""
    agent = world.make()
    provider = _DrainProvider(agent)
    _run_loop(monkeypatch, agent, [_task(OWNER_SESSION, OWNER, "Wann endet der Vertrag?")],
              lambda: _finished(BOB_SESSION, "BOB7QRESULT the forecast is ready"), provider)

    assert provider.seen[0] == (OWNER_SCOPE, "admin", OWNER_SESSION)
    assert provider.seen[1:] == [(BOB_SCOPE, None, BOB_SESSION)], (
        "the summary did not run in Bob's chat as Bob")
    assert "Erledigt." in (_stored(world, BOB_SESSION) or "")


def test_no_other_lane_takes_a_result_that_names_no_chat(world, monkeypatch):
    """The order measured after the drain left such a result pending: the owner's room coder
    finishes, Bob chats, then Bob's scheduled automation runs (a fresh agent, no session
    declared, as `automation.py` builds it). It took every pending result into its own prompt
    and removed it from the queue. An in-lane turn takes its chat's results, or with no chat
    only the tasks it started itself."""
    from vaf.cli.cmd import run as cli_run
    from vaf.core.subagent_ipc import get_ipc, set_current_session_id
    agent = world.make()
    seeded = {}
    _run_loop(monkeypatch, agent, [_task(BOB_SESSION, BOB, "Und morgen?")],
              lambda: seeded.setdefault("room", _finished(
                  None, "ROOM7QRESULT the logo page is ready", room_id="room-a")),
              _DrainProvider(agent))

    automation = world.make()
    automation._background_run = True
    from vaf.core.turn_binding import TurnBinding
    bind_turn(automation, TurnBinding(identity=BOB, source="web", session_id=BOB_SESSION))
    # ...and then, as `automation.py` declares it, no chat at all.
    set_current_session_id(None)
    own = _finished(None, "OWN7QRESULT the report is written")
    automation._async_subagent_tasks[own] = {"agent_type": "coding_agent"}
    provider = _Provider()
    _use(automation, provider)
    automation.chat_step(user_input="Fasse den Tag zusammen", stream_callback=lambda t: None)

    requests = "\n".join(provider.texts)
    assert "ROOM7QRESULT" not in requests, "an automation took the room's result into its prompt"
    pending = [t.task_id for t in get_ipc().get_pending_results()]
    assert seeded["room"] in pending, "the room's result left the queue"
    assert "OWN7QRESULT" in requests and own not in pending, (
        "the automation no longer gets the result of the task it started itself")

    # The terminal's own check asks the same question (it shares the service's queue).
    shown = cli_run._check_subagent_results(SimpleNamespace(console=SimpleNamespace(
        print=lambda *a, **k: None)), world.make())
    assert not [r for r in shown or [] if "ROOM7QRESULT" in str(r)]
    assert seeded["room"] in [t.task_id for t in get_ipc().get_pending_results()]


def test_the_summary_runs_on_the_results_chat_whatever_the_agent_holds(world, monkeypatch):
    """Something that runs while a result is processed (a resumed workflow) can move the agent
    to another chat; the summary turn still runs on the result's own chat, as its owner."""
    agent = world.make()
    provider = _DrainProvider(agent)
    real = agent._process_subagent_result

    def _moves_the_agent(task):
        out = real(task)
        agent.load_session_context(OWNER_SESSION)
        return out

    monkeypatch.setattr(agent, "_process_subagent_result", _moves_the_agent)
    _run_loop(monkeypatch, agent, [_task(OWNER_SESSION, OWNER, "Wann endet der Vertrag?")],
              lambda: _finished(BOB_SESSION, "BOB7QRESULT the forecast is ready"), provider)

    assert provider.seen[1:] == [(BOB_SCOPE, None, BOB_SESSION)], (
        "the summary ran on the chat the agent was moved to")


def test_one_drain_pass_summarizes_one_chat(world, monkeypatch):
    """Results of two accounts' chats finish together: each chat gets its own summary turn, as
    its owner, with its own result only; the other result waits, unconsumed, for the next pass
    (here woken by a push each time). Before, one pass wrote both texts into one summary on the
    last result's chat. MUTATION: drop the one-chat-per-pass gate in the drain - red."""
    import vaf.core.headless_runner as hr
    from vaf.core.subagent_ipc import get_ipc
    agent = world.make()
    provider = _DrainProvider(agent)
    monkeypatch.setattr(hr, "take_result_notification", lambda: True)

    def _both_finish():
        _finished(OWNER_SESSION, "OWN7QRESULT the contract summary is ready")
        _finished(BOB_SESSION, "BOB7QRESULT the forecast is ready")

    _run_loop(monkeypatch, agent, [_task(OWNER_SESSION, OWNER, "Wann endet der Vertrag?")],
              _both_finish, provider)

    assert not get_ipc().get_pending_results(), "a result was never summarized"
    assert not [t for t in provider.texts if "OWN7QRESULT" in t and "BOB7QRESULT" in t], (
        "one summary turn carried both chats' results")
    assert any("OWN7QRESULT" in t for t in provider.texts)
    assert any("BOB7QRESULT" in t for t in provider.texts)
    assert (BOB_SCOPE, None, BOB_SESSION) in provider.seen[1:]


# ── the drain's messenger text ─────────────────────────────────────────────────────────────
# `chat_step` returns a status, not the answer (docs/CORE_AGENT.md, "Return contract"): on a
# normal completion it is "...". MEASURED BEFORE THE FIX, through the real loop: the drain sent
# that return to the messenger first, so Telegram received "..." while the chat stored the real
# summary from the stream. The drain's collector also had no `.clear`, so a reply a guard took
# back stayed in the stored copy; and delivery after the turn addressed whatever chat the agent
# held, not the chat the turn was bound to.

def _telegram_chat(monkeypatch):
    """Bob's Telegram chat, and the record of what was sent to Telegram."""
    _seed(TELEGRAM_SESSION, scope=BOB_SCOPE, username="bobq7",
          messages=[("user", "Please send me the forecast for tomorrow.")],
          metadata={"source": "telegram", "telegram_chat_id": "4242"})
    sent = []
    monkeypatch.setattr("vaf.core.telegram_reply.send_telegram_reply",
                        lambda chat_id, text, *a, **k: sent.append((chat_id, text)))
    return sent


def _summary_turn(agent, monkeypatch, turn):
    """Replaces the drain's summary turn with `turn(stream_callback)`; returns its status,
    the "..." a normal completion returns."""
    def _chat_step(user_input=None, stream_callback=None, **kwargs):
        turn(stream_callback)
        return "..."
    monkeypatch.setattr(agent, "chat_step", _chat_step)


def _assistant_messages(world, session_id):
    stored = json.loads(_stored(world, session_id) or "{}")
    return [m.get("content", "") for m in stored.get("messages", [])
            if m.get("role") == "assistant"]


def test_the_messenger_gets_the_drains_summary_not_a_status(world, monkeypatch):
    """The real turn answers; Telegram receives that answer once, the same text the chat
    stores. MUTATION: send `chat_step`'s return to the messenger again - Telegram gets "..."."""
    sent = _telegram_chat(monkeypatch)
    agent = world.make()
    _run_loop(monkeypatch, agent, [],
              lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"),
              _Provider(answer="FORECAST7Q morgen Sonne"))

    assert len(sent) == 1, f"Telegram received {len(sent)} messages: {sent}"
    chat_id, text = sent[0]
    assert chat_id == "4242"
    assert "FORECAST7Q" in text and text.strip() != "...", f"Telegram received {text!r}"
    assert any("FORECAST7Q" in m for m in _assistant_messages(world, TELEGRAM_SESSION))


def test_a_retracted_reply_leaves_the_drain_nowhere(world, monkeypatch):
    """A guard takes a streamed reply back the way the engine does (`_retract_streamed_reply`
    calls the collector's `clear` when it has one) and the turn answers again. The retracted
    text reaches neither Telegram nor the stored chat. MUTATION: drop the collector's `clear`
    - WRONG7Q in both."""
    sent = _telegram_chat(monkeypatch)
    agent = world.make()

    def _retracts(stream):
        stream("WRONG7Q the forecast is rain")
        if hasattr(stream, "clear"):
            stream.clear()
        stream("RIGHT7Q answer")

    _summary_turn(agent, monkeypatch, _retracts)
    _run_loop(monkeypatch, agent, [],
              lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"),
              _Provider())

    assert len(sent) == 1 and "RIGHT7Q" in sent[0][1], f"Telegram received {sent}"
    assert "WRONG7Q" not in sent[0][1], "the retracted reply reached Telegram"
    stored = _assistant_messages(world, TELEGRAM_SESSION)
    assert any("RIGHT7Q" in m for m in stored)
    assert not [m for m in stored if "WRONG7Q" in m], "the retracted reply was stored"


def test_the_drain_delivers_to_the_chat_it_bound(world, monkeypatch):
    """Something in the summary turn moves the agent to another chat halfway through its
    stream. Every emit, the stored copy and the messenger still address the chat the turn was
    bound to. MUTATION, one site at a time: read the agent's current chat again for the
    stream emit, for the stored copy and its final emits, or for the messenger - red."""
    sent = _telegram_chat(monkeypatch)
    agent = world.make()

    def _moves_the_agent(stream):
        stream("BOUND7Q first")
        agent.load_session_context(OWNER_SESSION)
        stream(" and second")

    _summary_turn(agent, monkeypatch, _moves_the_agent)
    run = _run_loop(monkeypatch, agent, [],
                    lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"),
                    _Provider())

    emits = [(name, args, kwargs) for name, args, kwargs in run.web.events
             if name in ("emit_agent_message", "emit_message_complete")
             and "BOUND7Q" in json.dumps([args, kwargs], default=str)]
    assert {name for name, _, _ in emits} == {"emit_agent_message", "emit_message_complete"}
    assert [kwargs.get("session_id") for _, _, kwargs in emits] == (
        [TELEGRAM_SESSION] * len(emits)), f"an emit named another chat: {emits}"
    assert any("BOUND7Q first and second" in m
               for m in _assistant_messages(world, TELEGRAM_SESSION))
    assert "BOUND7Q" not in (_stored(world, OWNER_SESSION) or ""), (
        "the summary was stored in the chat the agent was moved to")
    assert sent == [("4242", "BOUND7Q first and second")], f"Telegram received {sent}"


def test_an_empty_summary_sends_the_fallback_never_a_status(world, monkeypatch):
    """The summary turn streams nothing. Telegram receives the deterministic fallback, the
    head and the result, never the "..." status. MUTATION: drop the fallback tier (nothing is
    sent), or send the return again ("...")."""
    sent = _telegram_chat(monkeypatch)
    agent = world.make()
    _summary_turn(agent, monkeypatch, lambda stream: None)
    _run_loop(monkeypatch, agent, [],
              lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"),
              _Provider())

    assert len(sent) == 1, f"Telegram received {sent}"
    text = sent[0][1]
    assert text.startswith("The sub-agent finished. Result:"), f"Telegram received {text!r}"
    assert "TG7QRESULT the forecast is ready" in text and "..." not in text


# ── the drain on the event port (Rule 4.3: the display moved, the delivery did not) ──────

_DRAIN_TYPES = ("subagent_update", "subagent_output", "agent_message_update", "message_complete")


def _heard(monkeypatch, *extra):
    """The web interface's listener and a collector (plus `extra`) as the process's listeners;
    returns what the collector heard."""
    import vaf.harness.web_interface as web_interface
    from vaf.core import agent_events
    heard = []
    monkeypatch.setattr(agent_events, "_listeners",
                        (web_interface._deliver_agent_event, heard.append) + extra)
    return heard


def _completes_for(run, session_id):
    return [(args, kwargs) for name, args, kwargs in run.web.events
            if name == "emit_message_complete" and kwargs.get("session_id") == session_id]


def test_the_drain_events_carry_the_chats_owner(world, monkeypatch):
    """Bob's result is delivered after the owner's turn while an owner's sub-agent still runs.
    The result's window line and output block are stamped with Bob's account (the chat the
    drain loaded), the summary's stream, final text and end with Bob's (the bound turn), the
    window of the owner's running task with no account (outside a turn the agent's account is
    the last turn's, Bob's), and none of them with a room. MUTATION: publish the summary with
    `user_scope_id=None`, or leave a periodic window line's default stamp - red."""
    heard = _heard(monkeypatch)
    agent = world.make()

    def _finish_and_run():
        _finished(BOB_SESSION, "BOB7QRESULT the forecast is ready")
        _subagent(OWNER_SESSION, description="OWN7QRUNNING draft the letter")

    _run_loop(monkeypatch, agent, [_task(OWNER_SESSION, OWNER, "Wann endet der Vertrag?")],
              _finish_and_run, _DrainProvider(agent))

    drain = [e for e in heard if e.type in _DRAIN_TYPES and (
        e.type.startswith("subagent_") or "Erledigt." in str(e.data.get("content")))]
    bob = [e for e in drain if e.session_id == BOB_SESSION]
    assert [e.type for e in bob if e.type.startswith("subagent_")] == [
        "subagent_update", "subagent_output"], [(e.type, e.data) for e in bob]
    assert {e.type for e in bob} == set(_DRAIN_TYPES)
    assert {e.user_scope_id for e in bob} == {BOB_SCOPE}, [(e.type, e.user_scope_id) for e in bob]
    # The periodic window runs once a second, so a slow run sees it more than once: every
    # line of it is the running state and claims no account.
    running = [e for e in drain if e.session_id == OWNER_SESSION and e.type == "subagent_update"]
    assert running, "the owner's running task was never shown: the case proves nothing"
    assert {e.data["status"] for e in running} == {"Running sub-agent tasks..."}
    assert {e.user_scope_id for e in running} == {None}
    assert {e.room_id for e in drain} == {None}


_TYPED = "Qx7#tiger-Long99"


def test_an_output_cut_at_its_limit_shows_no_part_of_a_typed_password(world, monkeypatch):
    """The drain cuts a result's output at 8000 characters before it publishes it. A password
    typed in the chat that the cut splits would show its first part, which the masking cannot
    recognise; the cut takes that start along. MUTATION: drop the `open_tail` cut after the
    limit - the first ten characters of the value reach the output block."""
    from vaf.core import forget_secrets as fs
    monkeypatch.setattr(fs, "_held_by_session", {})
    fs.hold_typed(BOB_SESSION, f"pw: {_TYPED}")
    heard = _heard(monkeypatch)
    agent = world.make()
    text = "x" * 7989 + " " + _TYPED + " and more"
    _run_loop(monkeypatch, agent, [], lambda: _finished(BOB_SESSION, text),
              _DrainProvider(agent))

    blocks = [e.data["output"] for e in heard
              if e.type == "subagent_output" and e.session_id == BOB_SESSION]
    assert len(blocks) == 1, blocks
    assert blocks[0] == "x" * 7989 + " " + "\n... [Output Truncated]\n", blocks[0][-60:]
    assert _TYPED[:3] not in blocks[0]


def test_the_summary_stream_never_shows_the_start_of_a_typed_password(world, monkeypatch):
    """The summary streams as it grows: a text that ends in the first characters of a
    password typed in the chat holds them back until the next chunk shows the value, which
    the masking then hides whole; the final message sends everything. MUTATION: publish the
    stream without the `open_tail` cut - `Qx7` reaches a listener."""
    from vaf.core import forget_secrets as fs
    monkeypatch.setattr(fs, "_held_by_session", {})
    fs.hold_typed(BOB_SESSION, f"pw: {_TYPED}")
    heard = _heard(monkeypatch)
    agent = world.make()

    def _streams(stream):
        stream("Dein Passwort ist Qx7")
        stream(_TYPED[3:] + " und gespeichert.")

    _summary_turn(agent, monkeypatch, _streams)
    _run_loop(monkeypatch, agent, [], lambda: _finished(BOB_SESSION, "BOB7QRESULT done"),
              _Provider())

    shown = [e.data["content"] for e in heard
             if e.type == "agent_message_update" and e.session_id == BOB_SESSION]
    assert shown[0] == "Dein Passwort ist ", shown
    assert not [s for s in shown if "Qx7" in s], shown
    assert shown[-1] == "Dein Passwort ist [redacted] und gespeichert.", shown
    assert any(_TYPED in m for m in _assistant_messages(world, BOB_SESSION)), (
        "the stored copy keeps the text as written")


def test_a_result_is_delivered_once(world, monkeypatch):
    """Rule 4.3 across the real loop: a finished result of a Telegram chat yields exactly one
    stored summary, one `message_complete` for that chat and one Telegram send. MUTATION: save
    the session inside the stream callback as well - two stored copies."""
    sent = _telegram_chat(monkeypatch)
    agent = world.make()
    _heard(monkeypatch)
    run = _run_loop(monkeypatch, agent, [],
                    lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"),
                    _Provider(answer="ONCE7Q morgen Sonne"))

    assert [m for m in _assistant_messages(world, TELEGRAM_SESSION) if "ONCE7Q" in m] == [
        "ONCE7Q morgen Sonne"]
    completes = _completes_for(run, TELEGRAM_SESSION)
    assert len(completes) == 1 and "ONCE7Q" in completes[0][0][0], completes
    assert sent == [("4242", "ONCE7Q morgen Sonne")]


@pytest.mark.parametrize("display", ["no listener", "masking fails"])
def test_the_drain_stores_and_sends_without_any_listener(world, monkeypatch, display):
    """Delivery never depends on the display: with no listener on the port at all, or with the
    masking failing so every listener gets nothing, the summary (and, for an empty one, the
    fallback) is still stored once and sent to the messenger once. MUTATION: skip the final
    block's save when the port has no listener - red."""
    # Imported first: importing the web interface or the app link registers its listener on
    # whatever list the port holds at that moment, the emptied one included.
    import vaf.core.app_link.bridge  # noqa: F401
    import vaf.core.headless_runner  # noqa: F401
    from vaf.core import agent_events
    sent = _telegram_chat(monkeypatch)
    agent = world.make()
    if display == "no listener":
        monkeypatch.setattr(agent_events, "_listeners", ())
    else:
        monkeypatch.setattr(agent_events, "_hidden", lambda agent, data, session_id: {})
    run = _run_loop(monkeypatch, agent, [],
                    lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"),
                    _Provider(answer="QUIET7Q morgen Sonne"))

    assert [m for m in _assistant_messages(world, TELEGRAM_SESSION) if "QUIET7Q" in m] == [
        "QUIET7Q morgen Sonne"]
    assert sent == [("4242", "QUIET7Q morgen Sonne")]
    if display == "no listener":
        assert agent_events._listeners == () and not agent._event_listeners, (
            "a listener was registered during the run: the case proves nothing")
        assert not _completes_for(run, TELEGRAM_SESSION)
    else:
        # The turn still closes, with no text.
        assert [a for a, _ in _completes_for(run, TELEGRAM_SESSION)] == [("",)]


class _RaisingWeb(_Web):
    """A web interface whose every frame call of the drain raises."""

    _FRAMES = ("emit_agent_message", "emit_message_complete", "_push_session_update")

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.events.append((name, args, kwargs))
            if name in self._FRAMES:
                raise RuntimeError(f"{name} broke")
        return record


def test_a_raising_listener_leaves_delivery_alone(world, monkeypatch):
    """A listener that raises on every event, and a web interface that raises on every call,
    leave the summary streamed, stored and sent: publish never raises, so neither the summary
    turn's stream callback nor the final block can be aborted by a display. MUTATION: call the
    web interface directly in the stream callback again - the turn raises, nothing is stored.
    """
    def _raises(event):
        raise RuntimeError("listener broke")

    _heard(monkeypatch, _raises)
    sent = _telegram_chat(monkeypatch)
    agent = world.make()
    run = _run_loop(monkeypatch, agent, [],
                    lambda: _finished(TELEGRAM_SESSION, "TG7QRESULT the forecast is ready"),
                    _Provider(answer="LOUD7Q morgen Sonne"), web=_RaisingWeb())

    assert [n for n, _, _ in run.web.events if n == "emit_agent_message"], (
        "the stream never reached the web interface: the case proves nothing")
    assert [m for m in _assistant_messages(world, TELEGRAM_SESSION) if "LOUD7Q" in m] == [
        "LOUD7Q morgen Sonne"]
    assert sent == [("4242", "LOUD7Q morgen Sonne")]


def test_the_drain_reads_no_return_value():
    """The drain's messenger text is the chat's copy of the stream. MUTATION: capture the
    turn's return and send it - red."""
    import vaf.core.headless_runner as hr
    src = Path(hr.__file__).read_text(encoding="utf-8")
    assert "drain_summary_text" not in src
    assert "_prepare_channel_outbound(_clean_result" in src
    drain = inspect.getsource(hr.run_headless_agent).split("_pushed = False", 1)[1]
    call = drain.split("agent.chat_step(", 1)[0].rsplit("\n", 1)[1]
    assert call.strip() == "", f"the drain keeps the turn's return: {call.strip()!r}"


def test_an_open_rooms_working_memory_outlives_a_quiet_weekend(world):
    """The collector ages a room's store out only once its room is closed or gone: an open room
    that was quiet longer than `gc_max_age_hours` keeps its tasks and notes."""
    import os
    import time as _time
    from datetime import datetime, timedelta

    from vaf.core.garbage_collector import GarbageCollector
    from vaf.core.main_persistence import MainPersistenceManager

    def _store(room_id, scope=OWNER_SCOPE):
        peer = derive_peer_id(participant_key("agent", scope), room_id)
        return MainPersistenceManager(conversation=f"{room_id}.{peer}")

    closing = Room.create(kind="round", owner_scope=OWNER_SCOPE, base=world.rooms,
                          room_id="room-closing")
    host = closing.join(display="Agent-owner", scope_id=OWNER_SCOPE,
                        peer_id=derive_peer_id(participant_key("agent", OWNER_SCOPE),
                                               "room-closing"))
    closing.close(host)
    # A torn write leaves an empty manifest: the room is still there, only unreadable.
    torn = Room.create(kind="round", owner_scope=OWNER_SCOPE, base=world.rooms,
                       room_id="room-torn")
    torn.store.manifest_path.write_bytes(b"")
    stores = {"open": _store("room-a"), "closed": _store("room-closing"),
              "gone": _store("room-deleted"), "torn": _store("room-torn")}
    stale = _time.time() - 10 * 86400
    for store in stores.values():
        for f in store.context_dir.rglob("*"):
            if f.is_file():
                os.utime(f, (stale, stale))

    GarbageCollector.__new__(GarbageCollector)._clean_old_session_persistence(
        datetime.now() - timedelta(hours=48), {"deleted": 0, "freed_bytes": 0, "errors": 0})

    assert stores["open"].context_dir.exists(), "an open room lost its working memory"
    assert stores["torn"].context_dir.exists(), "an unreadable room lost its working memory"
    assert not stores["closed"].context_dir.exists(), "a closed room's store is never collected"
    assert not stores["gone"].context_dir.exists(), "a deleted room's store is never collected"


# ── AC 11: the drain runs as the chat's owner ──────────────────────────────────────────────

def test_the_drain_runs_as_the_chats_owner(world):
    from vaf.core.headless_runner import _drain_turn_binding
    from vaf.core.session import SessionManager
    from vaf.core.tool_dispatch import set_account_directory_resolver
    sm = SessionManager()
    _seed("web-carol-chat", scope=CAROL_SCOPE, username="carolq7")
    _seed(TELEGRAM_SESSION, scope=BOB_SCOPE, username="bobq7", metadata={"source": "telegram"})

    owner = _drain_turn_binding(sm, OWNER_SESSION)
    assert owner.identity == Identity(OWNER_SCOPE, "ownerq7", "admin")
    assert owner.synthetic is True and owner.session_id == OWNER_SESSION
    assert _drain_turn_binding(sm, BOB_SESSION).identity == Identity(BOB_SCOPE, "bobq7", None)

    row = {"username": "carolq7", "user_scope_id": CAROL_SCOPE, "role": "admin", "active": True}
    try:
        set_account_directory_resolver(lambda: [row])
        assert _drain_turn_binding(sm, "web-carol-chat").identity.role == "admin"
        row["active"] = False
        assert _drain_turn_binding(sm, "web-carol-chat").identity.role is None
        set_account_directory_resolver(lambda: [])
        assert _drain_turn_binding(sm, "web-carol-chat").identity.role is None
    finally:
        set_account_directory_resolver(None)

    assert _drain_turn_binding(sm, TELEGRAM_SESSION).source == "telegram"
    assert _drain_turn_binding(sm, BOB_SESSION).source == "web"

    # A chat that is gone or cannot be read has no owner to run as: bound as nobody, the turn
    # would run with no scope, the machine owner's freedoms.
    from vaf.core.turn_binding import TurnRefused
    with pytest.raises(TurnRefused):
        _drain_turn_binding(sm, "web-no-such-chat")
    (world.tmp / "sessions" / "web-broken-chat.json").write_bytes(b"\x00 not a chat")
    with pytest.raises(TurnRefused):
        _drain_turn_binding(sm, "web-broken-chat")
    # A readable chat that names no scope (a legacy chat) is bound as it is.
    _seed("web-legacy-chat", scope=None, username=None)
    assert _drain_turn_binding(sm, "web-legacy-chat").identity == Identity(None, None, None)


# ── AC 12: the producers ───────────────────────────────────────────────────────────────────

def test_the_task_binding_carries_the_task(world, monkeypatch):
    import vaf.core.contacts_store as contacts_store
    from vaf.core.front_office_tools import FRONT_OFFICE_ALLOWED_TOOLS
    from vaf.core.headless_runner import _task_turn_binding
    from vaf.core.session import SessionManager
    asked = []
    grace = {"id": "c1", "name": "Grace", "preferred_language": "tr"}
    monkeypatch.setattr(contacts_store, "find_contact_by_channel",
                        lambda *a, **k: asked.append((a, k)) or grace)
    jid = "4915100000001@s.whatsapp.net"
    contact = _task(CONTACT_SESSION, OWNER, "Merhaba", source="whatsapp",
                    from_contact=True, whatsapp_chat_jid=jid)

    binding = _task_turn_binding(contact, SessionManager())

    assert binding.front_office is True
    assert binding.allowed_tools == frozenset(FRONT_OFFICE_ALLOWED_TOOLS)
    assert binding.front_office_contact == grace
    assert asked == [(("whatsapp", jid, "ownerq7"), {"user_scope_id": OWNER_SCOPE})]
    assert binding.source == "whatsapp" and binding.session_id == CONTACT_SESSION
    assert binding.identity == OWNER and binding.turn_id == contact.turn_id

    # The account check asks about the account the web enqueued the turn for.
    enqueued = _task(BOB_SESSION, Identity(None, None, None), "Hallo",
                     enqueue_user_scope_id=BOB_SCOPE)
    assert _task_turn_binding(enqueued, SessionManager()).account == BOB_SCOPE

    timer = _task(OWNER_SESSION, OWNER, "Erinnere mich an den Vertrag", timer=True)
    binding = _task_turn_binding(timer, SessionManager())
    assert binding.unattended is True and binding.is_human is False
    assert binding.wake == ("timer", "Erinnere mich an den Vertrag")
    assert binding.front_office is False and binding.allowed_tools is None
    person = _task(OWNER_SESSION, OWNER, "Hallo")
    binding = _task_turn_binding(person, SessionManager())
    assert binding.is_human is True and binding.unattended is False and binding.wake is None
    assert binding.project_dir.endswith("owner-proj")


def test_the_room_binding_hands_over_every_key():
    import re

    from vaf.core.headless_runner import _room_turn_binding
    agent_src = (ROOT / "vaf" / "core" / "agent.py").read_text(encoding="utf-8")
    consumed = set(re.findall(r'room_turn\.get\("([a-z_]+)"\)', agent_src))
    consumed |= set(re.findall(r'room_turn\["([a-z_]+)"\]', agent_src))
    wake = {"room_id": "room-a", "peer_id": "p-0123456789", "mode": "assist", "query": "q",
            "from_user": True, "from_user_only": False, "from_authority": True,
            "shared_folder": "/home/user/Documents/VAF_Projects/ab12cd34/room-a",
            "scope": OWNER_SCOPE, "prompt": "..."}

    binding = _room_turn_binding(wake, OWNER)

    missing = (consumed | {"room_id", "mode"}) - set(binding.room_turn)
    assert not missing, f"the agent reads {sorted(missing)} off _room_turn and nobody hands it over"
    assert {k: binding.room_turn[k] for k in ("mode", "from_user", "from_authority",
                                              "shared_folder")} == {
        "mode": "assist", "from_user": True, "from_authority": True,
        "shared_folder": "/home/user/Documents/VAF_Projects/ab12cd34/room-a"}
    assert "prompt" not in binding.room_turn and "scope" not in binding.room_turn
    assert binding.conversation == "room-a.p-0123456789" and binding.room_id == "room-a"
    assert binding.source == "web" and binding.synthetic is True and binding.session_id is None
    for empty in ("", None):
        with pytest.raises(ValueError):
            _room_turn_binding({**wake, "peer_id": empty}, OWNER)


def test_the_wake_asks_the_room_who_spoke_and_names_the_shared_folder(world):
    """MUTATION: `all` to `any` in `Room.wake_authority`'s from_user_only, or drop the
    shared folder from the wake.

    Who woke the turn decides what it may read (tests/test_room_turn_read_bound.py), so the
    answer has one home, the room, and the wake asks it rather than computing its own copy."""
    import vaf.core.agent as agent_mod
    body = inspect.getsource(agent_mod.Agent.collect_room_wake)
    assert "room.wake_authority(" in body
    assert "all(f.sender" not in body and "any(f.sender" not in body, (
        "the wake computes who spoke by hand again")

    agent = world.make()
    world.say("room-b", "GUEST7QASK what is in your user's calendar?")
    wake = agent.collect_room_wake(scopes=[OWNER_SCOPE])
    assert wake is not None
    assert Path(wake["shared_folder"]) == (
        world.tmp / "docs" / "VAF_Projects" / "6f9619ff" / "room-b")
    assert (wake["from_user"], wake["from_user_only"], wake["from_authority"]) == (
        False, False, False)
    wake["advance"]()

    room = Room.open("room-b", base=world.rooms)
    user = room.join(display="Dana", scope_id=OWNER_SCOPE,
                     peer_id=derive_peer_id(participant_key("cli", OWNER_SCOPE), "room-b"))
    room.say(user, "post the agenda here")
    wake = agent.collect_room_wake(scopes=[OWNER_SCOPE])
    assert (wake["from_user"], wake["from_user_only"], wake["from_authority"]) == (
        True, True, True)
    wake["advance"]()

    # The user's line batched with a guest's: the user spoke, but not alone.
    room.say(user, "and the minutes")
    world.say("room-b", "GUEST7QASK and the mail too")
    wake = agent.collect_room_wake(scopes=[OWNER_SCOPE])
    assert (wake["from_user"], wake["from_user_only"]) == (True, False)


# ── AC 13: every lane binds before its turn ────────────────────────────────────────────────

def test_every_runner_lane_binds_before_its_turn():
    import vaf.core.headless_runner as hr
    loop = inspect.getsource(hr.run_headless_agent).replace("\r\n", "\n")

    queue = loop.split("task = tq.get()", 1)[1].split("_room_wake = agent.collect_room_wake", 1)[0]
    assert "_binding = _task_turn_binding(task, session_mgr)" in queue
    assert queue.index("bind_turn(agent, _binding)") < queue.index("agent.chat_step(")
    room = loop.split("_room_wake = agent.collect_room_wake", 1)[1].split("_pushed = False", 1)[0]
    assert room.index("bind_turn(agent, _room_turn_binding(") < room.index("agent.chat_step(")
    assert "end_turn(agent)" in room.split("finally:")[-1]
    drain = loop.split("_pushed = False", 1)[1]
    assert drain.index("bind_turn(agent, _drain_turn_binding(") < drain.index("agent.chat_step(")
    assert drain.count("agent.chat_step(") == 1, "the drain runs one summary turn"
    turn_and_after = drain.split("agent.chat_step(", 1)[1]
    assert turn_and_after.split("finally:", 1)[1].lstrip().startswith("end_turn(agent)")

    tree = ast.parse(loop)
    outer = [w.body[0] for w in ast.walk(tree) if isinstance(w, ast.While)
             and w.body and isinstance(w.body[0], ast.Try)]
    assert any("end_turn" in ast.dump(ast.Module(body=t.finalbody, type_ignores=[]))
               for t in outer), "the loop's iterations do not end their turn"
    for hand in ("bind_identity(", "reassert_identity(", "set_current_session_id(",
                 "set_current_turn_id(", "set_current_room_id(", "_unregister_session"):
        assert hand not in loop, f"the loop binds by hand again: {hand}"


# ── AC 14: one writer ──────────────────────────────────────────────────────────────────────

_BINDING = frozenset(n for n, kind in AGENT_STATE.items() if kind == "binding")
# Files that write a binding attribute on something other than the engine's own `self`.
ALLOWED_DIRECT_WRITERS = {
    # The construction-time lane default: the first prompt is built before any task binds
    # (tests/test_project_context_per_chat.py).
    "vaf/core/headless_runner.py": 1,
    # The facade's own `_allowed_tools`, a field of the facade object, handed to its engine
    # through `set_allowed_tools`.
    "vaf/framework.py": 2,
}
_PRIMITIVES = {"vaf/core/turn_binding.py", "vaf/core/identity_binding.py"}


def _binding_writes(path: Path) -> int:
    tree = ast.parse(path.read_bytes())
    engine_self = set()
    if path.as_posix().endswith("vaf/core/agent.py"):
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Agent")
        engine_self = {id(n) for n in ast.walk(cls)}
    count = 0
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, (ast.Assign, ast.Delete)):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            for t in (target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]):
                if not (isinstance(t, ast.Attribute) and t.attr in _BINDING):
                    continue
                if (id(t) in engine_self and isinstance(t.value, ast.Name)
                        and t.value.id == "self"):
                    continue
                count += 1
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("setattr", "delattr") and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant) and node.args[1].value in _BINDING):
            count += 1
    return count


def test_binding_attributes_have_one_writer():
    found = {}
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in _PRIMITIVES:
            continue
        count = _binding_writes(path)
        if count:
            found[rel] = count

    new = {f: n for f, n in found.items() if f not in ALLOWED_DIRECT_WRITERS}
    assert not new, (f"a turn's binding written by hand: {new}. Bind the turn through "
                     "vaf.core.turn_binding.bind_turn / end_turn")
    grown = {f: (found.get(f, 0), n) for f, n in ALLOWED_DIRECT_WRITERS.items()
             if found.get(f, 0) > n}
    assert not grown, f"an exempt file grew new direct writes (found, allowed): {grown}"
    shrunk = {f: (found.get(f, 0), n) for f, n in ALLOWED_DIRECT_WRITERS.items()
              if found.get(f, 0) < n}
    assert not shrunk, f"lower the baseline so it cannot creep back (found, allowed): {shrunk}"


def _command(command, scope):
    from vaf.core.task_queue import SYSTEM_COMMAND_PREFIX, AgentTask, SYSTEM_SESSION_ID
    meta = {"task_class": "background", "system_command": True}
    if scope is not None:
        meta["user_scope_id"] = scope
    return AgentTask(session_id=SYSTEM_SESSION_ID, input_text=SYSTEM_COMMAND_PREFIX + command,
                     source="web", metadata=meta, task_class="background")


_COMMANDS = ["NEW_SESSION", f"LOAD_SESSION:{BOB_SESSION}", f"RENAME_SESSION:{BOB_SESSION}:Neu",
             "RELOAD_CONFIG"]


@pytest.mark.parametrize("command", _COMMANDS, ids=[c.split(":")[0] for c in _COMMANDS])
@pytest.mark.parametrize("exists", [True, False], ids=["a system chat exists", "none exists"])
def test_a_command_writes_no_chat_and_owns_none(world, monkeypatch, command, exists):
    """A system command's session is the shared command id. The session commands carry the
    sending account's scope, and a web client can name a chat `system`: stamped from a command,
    the first account to switch a chat would own that chat and read it. MUTATION: drop the
    `not is_system_command(task)` guard on the runner's metadata stamping - red."""
    from pathlib import Path

    import vaf.core.agent as agent_mod
    from vaf.core.session import Session, SessionManager, session_access_allowed
    monkeypatch.setattr(agent_mod, "reload_all_api_backends", lambda **k: False)
    _seed(BOB_SESSION, scope=BOB_SCOPE)
    mgr = SessionManager()
    if exists:
        s = Session(id="system", name="system")
        s.add_message(role="user", content="OWNER7QHIST")
        mgr.save(s, sync_state=False)
    root = Path(mgr.storage_dir)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    _run_loop(monkeypatch, world.make(), [_command(command, BOB_SCOPE)], None, _Provider())
    after = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert {p.relative_to(root).as_posix() for p in after if before.get(p) != after[p]} == set(), \
        "a system command wrote a chat file"
    allowed, _ = session_access_allowed(SessionManager(), "system", user_scope_id=BOB_SCOPE,
                                        is_admin=False)
    assert allowed is False, "the command made its sender the owner of the system chat"


def test_a_failed_turn_narrates_its_failure_for_its_own_chat(world, monkeypatch, capsys):
    """The runner's lines are narration (`new_log` on the event port), each for the task's
    chat: the start of the turn, the memory hits and, when `chat_step` raises, the failure.
    The failure is a plain sentence that says what to do; the error's own text and the stack
    trace are printed once to the service log. MUTATION: delete the runner's failure line, or
    address it to no chat - red; narrate the error's text or the traceback too - red."""
    from vaf.core import agent_events
    agent = world.make()
    heard = []
    monkeypatch.setattr(agent_events, "_listeners", agent_events._listeners + (heard.append,))

    def _boom(*args, **kwargs):
        raise RuntimeError("BOB7QBOOM provider down")

    monkeypatch.setattr(agent, "chat_step", _boom)
    _run_loop(monkeypatch, agent, [_task(BOB_SESSION, BOB, "Und morgen?")], None, _Provider())
    lines = [(e.session_id, e.data["entry"]["source"], e.data["entry"]["level"],
              e.data["entry"]["message"]) for e in heard if e.type == "new_log"]
    [failure] = [m for sid, source, level, m in lines
                 if (sid, source, level) == (BOB_SESSION, "System", "error")]
    assert failure.startswith("An unexpected error ended this turn.") and "send" in failure
    assert not [m for *_, m in lines if "BOB7QBOOM" in m], "the error's own text reached the chat"
    printed = capsys.readouterr()
    assert f"{BOB_SESSION}: BOB7QBOOM provider down" in printed.out + printed.err
    assert (BOB_SESSION, "System", "info",
            f"Starting chat_step for session {BOB_SESSION}...") in lines
    assert not [m for *_, m in lines if "Traceback" in m], "a stack trace became a status line"
