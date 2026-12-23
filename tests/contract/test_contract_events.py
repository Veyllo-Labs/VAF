# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: showing what the agent does in your own UI (docs/EMBEDDING.md, "Showing what
the agent does in your own UI: `add_event_listener`").

What an embedder's UI is built on: the three facade names, the fields of `vaf.AgentEvent` in
their order, `add_event_listener` / `remove_event_listener` on the facade, on `vaf.Agent` and
on `vaf.CoreAgent` with one parameter `listener`, the registration rules (TypeError for what
cannot be called or is a coroutine function, twice is once, removing an absent one is
nothing), and the delivery: the `on_event` callback first, then the agent's listeners, then
the process's, each in the order added, each with its own copy, a raising one skipped.

And how a tool announces a file (the same section, "Announcing a file from your own tool"):
`vaf.announce_file` and `vaf.announce_document`, their two signatures, that resolving them loads
neither the engine nor the web stack, the two event types and their `data` keys in order,
nothing without a session or a path, that neither ever raises, and that `vaf.announce_file`
records the file on a VAF session of that id and on nothing else.

And that the live views of VAF's own agents (the coding agent's project state, research and
document progress, the browser's screenshots) reach the same listener, with the view's state
as `data`.

And that a reply the agent takes back (the empty-response retry) reaches the agent's listener
as `clear_last_assistant` with `data` `{"round": n}` and the agent's stamp, never during a
thinking run.

And the vocabulary as one set (the same section, "What arrives."): `vaf.UI_EVENT_TYPES`, a
frozenset holding every type the table names and none of the sink's, so a UI's switch is
written against a name instead of a copied list. A new type may join it; none of these leaves.

The delivery pins run one real tool call on a real engine (an API provider with a dummy key,
no network: the call is `execute_tool`, not a model turn), in a temporary working directory.
"""
import dataclasses
import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

import vaf

ZZ_TOOL = "zz_contract_events_probe"


class _Probe(vaf.BaseTool):
    name = ZZ_TOOL
    description = "Probe tool for the event contract"
    parameters = {"type": "object", "properties": {"note": {"type": "string"}}}

    def run(self, note: str = "", **kwargs) -> str:
        return f"NOTE: {note}"


def test_the_three_names_are_on_the_facade():
    for name in ("AgentEvent", "add_event_listener", "remove_event_listener"):
        assert name in vaf.__all__
        assert getattr(vaf, name) is not None


def test_the_event_fields_and_that_it_is_frozen():
    assert [f.name for f in dataclasses.fields(vaf.AgentEvent)] == [
        "type", "data", "session_id", "user_scope_id", "turn_id", "tool_call_id", "room_id",
        "run_kind", "background"]
    event = vaf.AgentEvent("tool_start", {}, None, None, None, None, None, None, False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        event.data = {}


@pytest.mark.parametrize("fn", [
    vaf.add_event_listener, vaf.remove_event_listener,
    vaf.Agent.add_event_listener, vaf.Agent.remove_event_listener,
    vaf.CoreAgent.add_event_listener, vaf.CoreAgent.remove_event_listener,
])
def test_one_parameter_named_listener(fn):
    params = [p for p in inspect.signature(fn).parameters.values() if p.name != "self"]
    assert [(p.name, p.kind) for p in params] == [
        ("listener", inspect.Parameter.POSITIONAL_OR_KEYWORD)]


async def _coroutine_listener(event):
    return None


@pytest.mark.parametrize("bad", [None, 3, _coroutine_listener])
def test_what_cannot_be_called_synchronously_is_refused(bad):
    with pytest.raises(TypeError):
        vaf.add_event_listener(bad)
    with pytest.raises(TypeError):
        vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"}) \
            .add_event_listener(bad)


def test_removing_an_absent_listener_is_nothing():
    vaf.remove_event_listener(lambda e: None)
    vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"}) \
        .remove_event_listener(lambda e: None)


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = vaf.Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-test"})
    a.add_tool(_Probe())
    return a


def test_delivery_order_copies_and_errors(agent):
    """Sink first, then the agent's listeners, then the process's, each in the order added;
    each with its own copy; a raising listener is skipped and the call goes on."""
    order = []

    def sink(evt):
        if evt.get("tool") == ZZ_TOOL:
            order.append(("sink", evt["type"]))

    def mine(tag, mutate=False, boom=False):
        def listener(event):
            if event.data.get("tool") != ZZ_TOOL:
                return
            order.append((tag, event.type, dict(event.data.get("args") or {})))
            if mutate and event.type == "tool_start":
                event.data["args"]["note"] = "edited"
            if boom:
                raise RuntimeError("broken listener")
        return listener

    first = mine("agent-1", mutate=True, boom=True)
    process = mine("process")
    agent.on_event(sink)
    agent.add_event_listener(first)                 # before the engine exists: replayed
    agent.add_event_listener(first)                 # twice is once
    vaf.add_event_listener(process)
    try:
        agent.add_event_listener(mine("agent-2"))  # after: reaches the live engine
        result = agent.core.execute_tool(ZZ_TOOL, {"note": "hi"})
    finally:
        vaf.remove_event_listener(process)
    assert result == "NOTE: hi"
    starts = [o for o in order if o[1] == "tool_start"]
    assert [o[0] for o in starts] == ["sink", "agent-1", "agent-2", "process"]
    assert all(o[2] == {"note": "hi"} for o in starts[1:]), "a listener saw another's edit"
    assert [o[0] for o in order if o[1] == "tool_end"] == ["sink", "agent-1", "agent-2",
                                                           "process"]


def test_a_removed_listener_hears_nothing_more(agent):
    heard = []

    def listener(event):
        if event.data.get("tool") == ZZ_TOOL:
            heard.append(event.type)

    agent.add_event_listener(listener)
    agent.core.execute_tool(ZZ_TOOL, {"note": "1"})
    agent.remove_event_listener(listener)
    agent.core.execute_tool(ZZ_TOOL, {"note": "2"})
    assert heard == ["tool_start", "tool_end"]


def test_a_typed_credential_never_reaches_a_listener(tmp_path, monkeypatch):
    """An application's agent serves no session: what the person typed in a credential phrase
    is hidden from the `on_event` callback and every listener all the same, from the turn's
    first event, while the answer and the conversation keep it (docs/EMBEDDING.md, "Route by
    the stamp")."""
    monkeypatch.chdir(tmp_path)
    value = "Tr0ub4dor&3x"
    heard = []
    agent = vaf.Agent(backend=vaf.ScriptedBackend(lambda request: "Noted."))

    agent.on_event(lambda evt: heard.append(("sink", evt.get("type"), repr(evt))))
    agent.add_event_listener(lambda e: heard.append(("agent", e.type, repr(e.data))))

    def process(event):
        heard.append(("process", event.type, repr(event.data)))

    vaf.add_event_listener(process)
    try:
        assert getattr(agent.core, "current_session_id", None) is None
        agent.run(f"my password is {value}, keep it")
    finally:
        vaf.remove_event_listener(process)
    assert {"agent", "process", "sink"} <= {who for who, _, _ in heard}, heard
    assert [(who, t) for who, t, data in heard if value in data] == []
    assert value in repr(agent.core.history), "the conversation keeps what was typed"


# ── announcing a file ───────────────────────────────────────────────────────────

def test_the_file_announcers_are_on_the_facade(tmp_path):
    """In a fresh interpreter: the two names resolve, and announce to a listener, without the
    engine or the web stack."""
    code = ("import sys, vaf\n"
            "assert 'announce_file' in vaf.__all__ and 'announce_document' in vaf.__all__\n"
            "heard = []\n"
            "vaf.add_event_listener(heard.append)\n"
            "vaf.announce_file('chat-1', 'a.png')\n"
            "vaf.announce_document('chat-1', 'a.md')\n"
            "assert [e.type for e in heard] == ['file_created', 'document_ready'], heard\n"
            "print(','.join(m for m in ('vaf.core.agent', 'vaf.harness.web_interface', 'fastapi')\n"
            "               if m in sys.modules))\n")
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=env, timeout=120, cwd=str(Path(__file__).resolve().parents[2]))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == ""


def test_announcer_signatures():
    def shape(fn):
        return [(p.name, p.default) for p in inspect.signature(fn).parameters.values()]

    empty = inspect.Parameter.empty
    assert shape(vaf.announce_file) == [
        ("session_id", empty), ("file_path", empty), ("title", None), ("turn_id", None),
        ("purpose", None)]
    assert shape(vaf.announce_document) == [
        ("session_id", empty), ("file_path", empty), ("title", None), ("open_mode", "editor")]


@pytest.fixture
def heard():
    events = []
    vaf.add_event_listener(events.append)
    yield events
    vaf.remove_event_listener(events.append)


def test_the_two_events_and_their_fields(heard, tmp_path):
    path = tmp_path / "chart.png"
    vaf.announce_file("chat-1", path, purpose="check")
    vaf.announce_file("chat-1", path, title="Chart", turn_id="turn-1")
    vaf.announce_document("chat-1", tmp_path / "notes.md", open_mode="viewer")
    mine = [e for e in heard if e.session_id == "chat-1"]
    assert [e.type for e in mine] == ["file_created", "file_created", "document_ready"]
    assert list(mine[0].data) == ["filePath", "title", "turnId", "toolId", "purpose"]
    assert list(mine[1].data) == ["filePath", "title", "turnId", "toolId"]
    assert list(mine[2].data) == ["filePath", "title", "openMode"]
    assert mine[0].data["filePath"] == path.resolve().as_posix()
    assert mine[0].data["title"] == "chart.png" and mine[0].data["purpose"] == "check"
    assert mine[1].data["title"] == "Chart" and mine[1].turn_id == "turn-1"
    assert mine[1].data["turnId"] == "turn-1"
    assert mine[2].data["openMode"] == "viewer"


def test_nothing_without_a_session_and_never_raises(heard, tmp_path):
    for sid, path in ((None, tmp_path / "a.png"), ("", tmp_path / "a.png"), ("chat-2", None)):
        vaf.announce_file(sid, path)
        vaf.announce_document(sid, path)
    assert [e for e in heard if e.type in ("file_created", "document_ready")] == []
    assert vaf.announce_file("chat-2", object()) is None
    assert vaf.announce_document("chat-2", object()) is None


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The documented session store, in a scratch folder (the seam the repository's own
    conftest redirects), with no store object cached from an earlier test."""
    import vaf.core.session as session_module
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    return sessions


def test_announce_file_records_on_a_vaf_session(agent, store, tmp_path):
    """A file announced for a VAF session (here one `save_session` made) is in that session's
    record of created files, with the path as written; for an id the store does not know,
    nothing is recorded and no session is created."""
    from vaf.core.session import CREATED_FILES_KEY, SessionManager
    sid = agent.save_session()
    path = tmp_path / "out.csv"
    path.write_text("a,b\n", encoding="utf-8")
    vaf.announce_file(sid, path, title="Table")
    files = SessionManager().load(sid).runtime_state.get(CREATED_FILES_KEY) or []
    assert [(f["path"], f["name"]) for f in files] == [(path.resolve().as_posix(), "Table")]
    before = sorted(p.name for p in store.iterdir())
    vaf.announce_file("not-a-vaf-chat", path)
    assert sorted(p.name for p in store.iterdir()) == before


def test_a_live_view_reaches_the_listener(heard):
    """A live view of VAF's own agents (the coding agent's project state, published by its
    internal publisher) is one event of its type, the view's state as `data`, its chat as
    `session_id`."""
    from vaf.core.progress import StatePublisher
    state = {"fileTree": [{"name": "main.py", "size": 12, "status": "A"}],
             "taskProgress": "Task 1/2"}
    assert StatePublisher("coder_state").publish(state, session_id="chat-views") is True
    mine = [e for e in heard if e.session_id == "chat-views"]
    assert [(e.type, e.data) for e in mine] == [("coder_state", state)]


# ── a reply taken back ──────────────────────────────────────────────────────────

def _retrying_model():
    """A model whose first turn generation produces nothing but reasoning, which the agent
    retries; the retry answers. Requests outside the turn's rounds (the intent) get a word."""
    return vaf.ScriptedBackend(["<think>I wonder what to say here.</think>",
                                "Here is the answer you asked for."], aside="ok")


def _retraction_run(tmp_path, monkeypatch, run=None):
    monkeypatch.chdir(tmp_path)
    agent = vaf.Agent(backend=_retrying_model())
    heard = []
    agent.add_event_listener(lambda e: heard.append(e)
                             if e.type in ("round_start", "clear_last_assistant") else None)
    answer = (run or (lambda fn: fn()))(lambda: agent.run("Say something."))
    return answer, heard


def test_a_listener_hears_a_retracted_round(tmp_path, monkeypatch):
    """The agent takes back what it streamed for a round (the empty-response retry): one
    `clear_last_assistant` whose `data` is `{"round": n}`, n the round being taken back,
    stamped with the agent's chat and account like that round's `round_start`. Drop that
    round's text from your view."""
    answer, heard = _retraction_run(tmp_path, monkeypatch)
    assert answer == "Here is the answer you asked for."
    clears = [e for e in heard if e.type == "clear_last_assistant"]
    assert [e.data for e in clears] == [{"round": 1}]
    start = [e for e in heard if e.type == "round_start" and e.data["round"] == 1][0]
    assert (clears[0].session_id, clears[0].user_scope_id) == (start.session_id,
                                                               start.user_scope_id)
    assert heard.index(clears[0]) > heard.index(start)


def test_nothing_is_taken_back_during_a_thinking_run(tmp_path, monkeypatch):
    """A thinking run only ever appends: even with its empty-response retry switched on, no
    `clear_last_assistant` is published."""
    import contextvars

    from vaf.core.config import Config
    from vaf.core.subagent_ipc import BackgroundRun, set_current_background_run
    real_get = Config.get
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: True if k == "empty_response_retry_enabled" else real_get(k, d)))

    def thinking(fn):
        def run():
            set_current_background_run(BackgroundRun(kind="thinking"))
            return fn()
        return contextvars.copy_context().run(run)

    answer, heard = _retraction_run(tmp_path, monkeypatch, run=thinking)
    assert answer == "Here is the answer you asked for.", "the retry did not run"
    assert [e for e in heard if e.type == "clear_last_assistant"] == []


# ── telling an account that something changed ──────────────────────────────────

def test_announce_change_is_on_the_facade(tmp_path):
    """In a fresh interpreter: the name resolves, and announces to a listener, without the
    engine or the web stack."""
    code = ("import sys, vaf\n"
            "assert 'announce_change' in vaf.__all__\n"
            "heard = []\n"
            "vaf.add_event_listener(heard.append)\n"
            "vaf.announce_change('account-1', 'rooms_changed')\n"
            "assert [(e.type, e.user_scope_id) for e in heard] == "
            "[('rooms_changed', 'account-1')], heard\n"
            "print(','.join(m for m in ('vaf.core.agent', 'vaf.harness.web_interface', 'fastapi')\n"
            "               if m in sys.modules))\n")
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=env, timeout=120, cwd=str(Path(__file__).resolve().parents[2]))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == ""


def test_announce_change_signature():
    params = list(inspect.signature(vaf.announce_change).parameters.values())
    assert [(p.name, p.kind, p.default) for p in params] == [
        ("user_scope_id", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
        ("signal", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty)]


def test_the_four_signals_and_their_stamp(heard):
    from vaf.core.agent_events import CHANGE_SIGNALS
    assert CHANGE_SIGNALS == frozenset({"inbox_changed", "rooms_changed", "calendar_changed",
                                        "app_room_changed"})
    for signal in sorted(CHANGE_SIGNALS):
        vaf.announce_change("account-1", signal)
    mine = [e for e in heard if e.user_scope_id == "account-1"]
    assert [(e.type, e.data, e.session_id, e.room_id, e.run_kind, e.background)
            for e in mine] == [(s, {}, None, None, None, False) for s in sorted(CHANGE_SIGNALS)]


def test_nothing_without_an_account_or_for_another_signal(heard):
    for scope, signal in ((None, "rooms_changed"), ("", "inbox_changed"),
                          ("  ", "calendar_changed"), ("account-2", "notification"),
                          ("account-2", "tool_update"), ("account-2", None)):
        assert vaf.announce_change(scope, signal) is None
    assert [e for e in heard if e.type in ("rooms_changed", "inbox_changed", "calendar_changed",
                                           "notification", "tool_update")] == []


def test_another_accounts_change_is_not_the_agents(agent):
    """A tool of an agent serving one account announces a change for another: the agent's
    own listeners never hear it; the process's do, stamped with that other account."""
    class _Inviter(vaf.BaseTool):
        name = "zz_contract_inviter"
        description = "Announces a change for another account"
        parameters = {"type": "object", "properties": {}}

        def run(self, **kwargs) -> str:
            vaf.announce_change("account-b", "rooms_changed")
            return "done"

    agent.add_tool(_Inviter())
    agent.core._current_user_scope_id = "account-a"
    mine, process = [], []
    agent.add_event_listener(mine.append)
    vaf.add_event_listener(process.append)
    try:
        assert agent.core.execute_tool("zz_contract_inviter", {}) == "done"
    finally:
        vaf.remove_event_listener(process.append)
    assert [e for e in mine if e.type == "rooms_changed"] == []
    assert [(e.user_scope_id, e.session_id) for e in process if e.type == "rooms_changed"] == [
        ("account-b", None)]


# ── a stop tells what it dropped ───────────────────────────────────────────────

def test_a_stop_announces_every_turn_it_dropped(heard):
    """`vaf.stop_session` on a chat with waiting turns: a listener hears one `turn_left_queue`
    per dropped turn, oldest first, with `dropped` True and the turn's own stamp, and the
    return value still counts them. The queue is VAF's documented one for a loop of your own.
    MUTATION: no publish in `TaskQueue.stop_chat` - red."""
    from vaf.core.task_queue import TaskQueue
    turns = [TaskQueue().add("chat-with-a-line", f"message {n}").turn_id for n in range(3)]
    answer = vaf.stop_session("chat-with-a-line")
    assert answer["dropped"] == 3 and set(answer) == {"dropped", "killed", "subagents_kept",
                                                      "gate_cancelled"}
    ends = [e for e in heard if e.type == "turn_left_queue"]
    assert [(e.session_id, e.turn_id, e.user_scope_id, e.data) for e in ends] == [
        ("chat-with-a-line", turn, None, {"turnId": turn, "dropped": True}) for turn in turns]
    assert "turn_left_queue" in vaf.UI_EVENT_TYPES
    vaf.stop_session("chat-with-a-line")
    assert len([e for e in heard if e.type == "turn_left_queue"]) == 3


# ── the vocabulary as one set ──────────────────────────────────────────────────

# The rows of the table in docs/EMBEDDING.md, "What arrives.": a promise, so spelled out.
TABLED_UI_TYPES = frozenset({
    "tool_update", "context_status", "context_checkpoint", "real_context_payload",
    "cross_chat_hints", "file_created", "document_ready", "inbox_changed", "rooms_changed",
    "calendar_changed", "app_room_changed", "notification", "speaker_confirm_pending",
    "rag_results", "memory_learning", "session_unread", "outbound_held", "coder_state",
    "subagent_update", "subagent_output", "research_state", "document_state",
    "librarian_state", "learn_state", "browser_state", "browser_frame_update",
    "browser_step_update", "browser_interactive_state", "clear_last_assistant",
    "agent_message_update", "agent_message_append", "message_complete", "stats", "model_state",
    "model_download_progress", "model_download_done", "turn_left_queue", "status_update",
    "workflow_start", "workflow_update", "workflow_output_stream", "workflow_done",
    "workflow_created", "workflows_list", "sidebar_documents_set", "editor_apply_edit",
    "cursor_animation", "subagent_output_stream", "new_log", "coder_output"})


def test_the_ui_event_types_are_one_set_on_the_facade(tmp_path):
    """In a fresh interpreter: the name resolves to a frozenset without the engine or the web
    stack, holds every tabled type and none of the sink's."""
    code = ("import sys, vaf\n"
            "assert 'UI_EVENT_TYPES' in vaf.__all__\n"
            "assert isinstance(vaf.UI_EVENT_TYPES, frozenset)\n"
            "assert not {'round_start', 'tool_start', 'tool_end', 'gate_required',\n"
            "            'gate_decision', 'gate_bypassed', 'llm_start', 'llm_end'} & vaf.UI_EVENT_TYPES\n"
            "print(','.join(m for m in ('vaf.core.agent', 'vaf.harness.web_interface', 'fastapi')\n"
            "               if m in sys.modules))\n")
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=env, timeout=120, cwd=str(Path(__file__).resolve().parents[2]))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == ""
    assert TABLED_UI_TYPES <= vaf.UI_EVENT_TYPES, sorted(TABLED_UI_TYPES - vaf.UI_EVENT_TYPES)


def test_what_a_listener_hears_for_a_screen_is_in_the_set(heard, tmp_path):
    """The announcers' types are members: a switch over the set sees them."""
    path = tmp_path / "out.csv"
    path.write_text("a,b\n", encoding="utf-8")
    vaf.announce_file("web-chat-1", str(path))
    vaf.announce_document("web-chat-1", str(path))
    vaf.announce_change("account-1", "inbox_changed")
    types = {e.type for e in heard}
    assert {"file_created", "document_ready", "inbox_changed"} <= types
    assert types <= vaf.UI_EVENT_TYPES
