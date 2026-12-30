# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Sessions on the facade: the engine load that keeps the caller, the facade's switch, new
chat and current id, the chat a `run()` declares on its own thread, and the dead or
redundant session code the terminal lanes no longer carry.

Real `CoreAgent`s on a scratch store (the provider is never asked: a turn is faked by
patching `chat_step`), so what is asserted is the engine's own behaviour.

MUTATIONS, each turns the named tests red:
- drop the `keep_identity` re-assert in `CoreAgent.load_session_context` ->
  test_keep_identity_keeps_the_caller, test_bind_turn_keeps_the_task_identity_on_a_foreign_chat;
- make that re-assert a full `bind_identity` -> test_keep_identity_keeps_the_caller (None name);
- drop `keep_identity=True` in `turn_binding.bind_turn` -> the bind_turn test;
- skip `_checked_session` in `Agent.load_session_context` -> test_facade_switch_refuses_*;
- pass `keep_identity=True` unconditionally in the facade -> test_facade_switch_identity_*
  (the case without a scope);
- drop the load in `Agent.new_session` -> test_new_session_creates_an_owned_chat_and_moves_onto_it;
- drop the scope in the create path -> the same test (owner);
- remove the declaration in `Agent.run` -> test_run_declares_the_chat_on_its_thread (worker);
- declare there only when the chat is not None -> the same test (chatless case);
- restore one of the terminal lanes' register blocks -> test_no_product_file_touches_*;
- re-add a declaration before a load -> test_one_session_declaration_per_lane;
- restore `agent.init_chat()` on the runner's NEW_SESSION ->
  test_new_session_command_keeps_the_workers_chat;
- revert one CLI listing to `session_mgr.list(` -> test_cli_listings_read_the_facade_list.
"""
import ast
import contextvars
import threading
from pathlib import Path

import pytest

from vaf.core.identity_binding import Identity, bind_identity
from vaf.core.platform import Platform

_REPO = Path(__file__).resolve().parents[1]

ADMIN = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
ALICE = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
BOB = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"

ALICE_CHAT = "green123456"
ALICE_OTHER = "yellow012345"
BOB_CHAT = "red654321"
LEGACY_CHAT = "legacy-ab12cd34"


def _seed(session_id, *, scope=None, username=None, messages=()):
    from vaf.core.session import Session, SessionManager
    session = Session(id=session_id, name=session_id)
    if scope is not None:
        session.metadata["user_scope_id"] = scope
    if username is not None:
        session.metadata["username"] = username
    for role, content in messages:
        session.add_message(role=role, content=content)
    SessionManager().save(session, sync_state=False)


@pytest.fixture
def store(monkeypatch, tmp_path):
    """A scratch session store and VAF home; the machine owner is ADMIN."""
    import vaf.core.config as config_mod
    import vaf.core.session as session_module
    import vaf.core.subagent_ipc as ipc
    import vaf.framework as fw
    from vaf.core.context import ContextManager

    # The loader declares the session in the context variable, which outlives the test on
    # this thread; a later test resolving "the current session" would read ours.
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    token = ipc._session_ctx.set(ipc._UNSET)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "docs"))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)
    monkeypatch.setattr(ContextManager, "ARCHIVE_DIR", tmp_path / "context_archive")
    monkeypatch.setattr(config_mod, "get_local_admin_scope_id", lambda: ADMIN)
    # The facade resolves its scope's account name once; offline and deterministic here.
    names = {ALICE: "alice", BOB: "bob", ADMIN: "admin"}
    monkeypatch.setattr(fw, "resolve_scope_identity",
                        lambda scope: Identity(scope=scope, username=names.get(str(scope))))

    _seed(ALICE_CHAT, scope=ALICE, username="alice",
          messages=[("user", "ALICE7Q first"), ("assistant", "ok")])
    _seed(ALICE_OTHER, scope=ALICE, username="alice",
          messages=[("user", "ALICE7Q second chat"), ("assistant", "ok"),
                    ("user", "and more"), ("assistant", "sure")])
    _seed(BOB_CHAT, scope=BOB, username="bob",
          messages=[("user", "BOB7Q private"), ("assistant", "ok")])
    _seed(LEGACY_CHAT, messages=[("user", "LEGACY7Q owner's old chat"), ("assistant", "ok")])
    yield sessions
    ipc._session_ctx.reset(token)


_CONFIG = {"provider": "deepseek", "api_key_deepseek": "sk-test"}


def _core():
    from vaf.core.agent import Agent
    agent = Agent(register_signals=False, run_kind="chat", config_overrides=dict(_CONFIG))
    agent.init_chat()
    return agent


def _texts(agent):
    return [str(m.get("content")) for m in agent.history if m.get("role") != "system"]


# ── D1: the engine load keeps the caller ─────────────────────────────────────────────

def test_keep_identity_keeps_the_caller(store, monkeypatch):
    agent = _core()

    # Without the keyword the load names the session's owner, as before.
    bind_identity(agent, Identity(scope=ALICE, username="alice", role="user"))
    agent.load_session_context(BOB_CHAT)
    assert (agent._current_user_scope_id, agent._current_username) == (BOB, "bob")

    # With it the caller bound before the load stays; the role is untouched.
    bind_identity(agent, Identity(scope=ALICE, username="alice", role="user"))
    agent.load_session_context(ALICE_CHAT)            # leave Bob's chat, so the next load runs
    bind_identity(agent, Identity(scope=ALICE, username="alice", role="user"))
    agent.load_session_context(BOB_CHAT, keep_identity=True)
    assert (agent._current_user_scope_id, agent._current_username) == (ALICE, "alice")
    assert agent._current_user_role == "user"
    assert agent.current_session_id == BOB_CHAT

    # Forward only: a name the caller left None keeps the session's.
    agent.load_session_context(ALICE_CHAT)
    bind_identity(agent, Identity(scope=ALICE, username=None))
    agent.load_session_context(BOB_CHAT, keep_identity=True)
    assert (agent._current_user_scope_id, agent._current_username) == (ALICE, "bob")

    # A load that raises gives the caller's identity back and claims no chat (unchanged).
    agent.load_session_context(ALICE_CHAT)
    bind_identity(agent, Identity(scope=ALICE, username="alice"))

    def broken(session_id, *, same_chat, stored=None):
        agent._current_user_scope_id, agent._current_username = BOB, "bob"
        raise RuntimeError("the load failed")

    monkeypatch.setattr(agent, "_enter_session", broken)
    with pytest.raises(RuntimeError):
        agent.load_session_context(BOB_CHAT, keep_identity=True)
    assert (agent._current_user_scope_id, agent._current_username) == (ALICE, "alice")
    assert agent.current_session_id is None


def test_bind_turn_keeps_the_task_identity_on_a_foreign_chat(store, monkeypatch):
    import vaf.core.revocation as revocation
    from vaf.core.turn_binding import TurnBinding, bind_turn

    monkeypatch.setattr(revocation, "account_stands", lambda scope: True)
    agent = _core()
    alice = Identity(scope=ALICE, username="alice", role="user")
    # bind_turn declares the turn, the room and the conversation on this thread as well; a
    # copied context keeps them from reaching the tests that run after this one.
    contextvars.copy_context().run(
        bind_turn, agent, TurnBinding(identity=alice, source="web", session_id=BOB_CHAT))
    assert agent.current_session_id == BOB_CHAT
    assert (agent._current_user_scope_id, agent._current_username) == (ALICE, "alice")


# ── D3: the facade switch, the new chat and the current id ───────────────────────────

def _facade(**kwargs):
    import vaf
    return vaf.Agent(config=dict(_CONFIG), **kwargs)


def test_facade_switch_moves_history_session_id_and_the_event_stamp(store):
    from vaf.core.agent_events import publish

    agent = _facade(user_scope=ALICE, session=ALICE_CHAT)
    seen = []
    agent.add_event_listener(seen.append)
    assert agent.session_id == ALICE_CHAT
    assert any("ALICE7Q first" in t for t in _texts(agent.core))

    agent.load_session_context(ALICE_OTHER)
    assert agent.session_id == ALICE_OTHER
    texts = _texts(agent.core)
    assert any("ALICE7Q second chat" in t for t in texts)
    assert not any("ALICE7Q first" in t for t in texts), "the chat left behind is still loaded"
    publish(agent.core, "status_update", {"status": "idle"})
    assert seen and seen[-1].session_id == ALICE_OTHER


@pytest.mark.parametrize("target, scope, match", [
    ("nope123", ALICE, "not found"),
    (BOB_CHAT, ALICE, "different user_scope"),
    # A chat without an owner is the machine owner's, not another account's.
    (LEGACY_CHAT, ALICE, "has no owner"),
    ("   ", ALICE, "must not be empty"),
])
def test_facade_switch_refuses_and_changes_nothing(store, target, scope, match):
    agent = _facade(user_scope=scope, session=ALICE_CHAT)
    before = list(agent.core.history)
    with pytest.raises(ValueError, match=match):
        agent.load_session_context(target)
    assert agent.session_id == ALICE_CHAT
    assert agent.core.history == before
    assert agent.core.current_session_id == ALICE_CHAT


def test_the_constructor_applies_the_same_owner_rule(store):
    import vaf
    with pytest.raises(ValueError, match="has no owner"):
        vaf.Agent(config=dict(_CONFIG), user_scope=ALICE, session=LEGACY_CHAT)
    # The machine owner's scope resumes its own legacy chat.
    assert vaf.Agent(config=dict(_CONFIG), user_scope=ADMIN,
                     session=LEGACY_CHAT).session_id == LEGACY_CHAT


def test_facade_switch_before_the_build_only_records_the_id(store):
    agent = _facade(user_scope=ALICE)
    assert agent.session_id is None
    agent.load_session_context(ALICE_OTHER)
    assert agent._agent is None, "the switch built the engine"
    assert agent.session_id == ALICE_OTHER

    asked = {}

    def chat_step(prompt, stream_callback=None, **kw):
        asked["session"] = agent.core.current_session_id
        asked["history"] = _texts(agent.core)
        return "fine"

    agent.core.chat_step = chat_step
    assert agent.run("hi") == "fine"
    assert asked["session"] == ALICE_OTHER
    assert any("ALICE7Q second chat" in t for t in asked["history"])


def test_facade_switch_identity_with_and_without_a_scope(store):
    scoped = _facade(user_scope=ALICE, session=ALICE_CHAT)
    scoped.load_session_context(ALICE_OTHER)
    core = scoped.core
    assert (core._current_user_scope_id, core._current_username) == (ALICE, "alice")

    # Without a scope the agent takes the chat's stored owner, as Agent(session=) does,
    # and a previous chat's owner never carries over to a chat without one.
    plain = _facade(session=BOB_CHAT)
    assert (plain.core._current_user_scope_id, plain.core._current_username) == (BOB, "bob")
    plain.load_session_context(LEGACY_CHAT)
    assert plain.session_id == LEGACY_CHAT
    assert (plain.core._current_user_scope_id, plain.core._current_username) == (None, None)


def test_a_failed_engine_load_names_no_chat(store, monkeypatch):
    """The engine fails closed with an empty history; still naming the chat it left, the
    next save_session() would write that empty history over it."""
    agent = _facade(user_scope=ALICE, session=ALICE_CHAT)
    core = agent.core

    def broken(session_id, *, same_chat, stored=None):
        raise RuntimeError("the load failed")

    monkeypatch.setattr(core, "_enter_session", broken)
    with pytest.raises(RuntimeError):
        agent.load_session_context(ALICE_OTHER)
    assert agent.session_id is None
    from vaf.core.session import SessionManager
    assert any("ALICE7Q first" in m.content
               for m in SessionManager().load(ALICE_CHAT, restore_state=False).messages)


def test_new_session_creates_an_owned_chat_and_moves_onto_it(store):
    import vaf
    from vaf.core.agent_events import publish
    from vaf.core.session import SessionManager

    agent = _facade(user_scope=ALICE, session=ALICE_CHAT)
    seen = []
    agent.add_event_listener(seen.append)
    sid = agent.new_session()
    assert sid and sid != ALICE_CHAT
    assert agent.session_id == sid
    stored = SessionManager().load(sid, restore_state=False)
    assert stored.metadata.get("user_scope_id") == ALICE
    assert stored.messages == []
    assert agent.core.current_session_id == sid
    assert _texts(agent.core) == [], "the new chat carries the old chat's history"
    publish(agent.core, "status_update", {"status": "idle"})
    assert seen[-1].session_id == sid

    agent.core.history.append({"role": "user", "content": "NEW7Q hello"})
    assert agent.save_session() == sid
    assert vaf.list_sessions(ALICE)[0]["id"] == sid


def test_a_switch_back_restores_the_saved_context_state(store):
    """`save_session()` keeps the engine's context state (the compressed summary, the goal)
    beside the history, so leaving a chat and coming back restores it. Before, the facade
    saved the history only: after a compression the summary of the older turns was gone."""
    agent = _facade(user_scope=ALICE, session=ALICE_CHAT)
    cm = agent.core.context_manager
    cm.state.narrative_summary = "SUMMARY7Q of the first chat"
    cm.intent.primary_goal = "GOAL7Q"
    agent.save_session()
    agent.new_session()
    assert cm.state.narrative_summary != "SUMMARY7Q of the first chat"
    agent.load_session_context(ALICE_CHAT)
    cm = agent.core.context_manager
    assert cm.state.narrative_summary == "SUMMARY7Q of the first chat"
    assert cm.intent.primary_goal == "GOAL7Q"


class _NotesProvider:
    """A tool's own state provider (`BaseTool.create_state_provider`): notes per chat."""

    state_version = "1.0"

    def __init__(self):
        self.notes = []

    def get_state(self):
        return {"notes": list(self.notes)}

    def restore_state(self, state):
        self.notes = list((state or {}).get("notes") or [])

    def validate_state(self, state):
        return isinstance(state, dict)

    def migrate_state(self, state, from_version):
        return state


def _notes_tool():
    from vaf.tools.base import BaseTool

    class _NotesTool(BaseTool):
        name = "notes_tool"
        description = "keeps notes per chat"

        def __init__(self):
            super().__init__()
            self.provider = _NotesProvider()

        def create_state_provider(self):
            return self.provider

        def run(self, **kwargs):
            return "ok"

    return _NotesTool()


def _stored_runtime_state(sid):
    from vaf.core.session import SessionManager
    return SessionManager().load(sid, restore_state=False).runtime_state or {}


def test_a_switch_carries_no_tool_state_into_the_next_chat(store):
    """A tool's own provider holds per-chat state too. A switch to another chat starts it
    from its state when the agent was built, like the context state, and the chat's own
    saved state comes back with the chat; nothing of the chat left reaches the next one or
    its file. Here the trusted no-scope lane, which may enter another account's chat."""
    tool = _notes_tool()
    agent = _facade(session=ALICE_CHAT)
    agent.add_tool(tool)
    agent.core
    tool.provider.notes = ["NOTE7Q about the first chat"]
    agent.save_session()

    agent.load_session_context(BOB_CHAT)
    assert tool.provider.notes == [], "the tool state of the chat left came along"
    agent.save_session()
    stored = _stored_runtime_state(BOB_CHAT)
    assert "NOTE7Q" not in str(stored), "the chat left's tool state was saved into this one"

    agent.load_session_context(ALICE_CHAT)
    assert tool.provider.notes == ["NOTE7Q about the first chat"]


def test_a_new_session_and_a_runner_switch_reset_tool_state(store):
    """The same for `new_session()` and for an engine moved by the runner's loads."""
    tool = _notes_tool()
    agent = _facade(user_scope=ALICE, session=ALICE_CHAT)
    agent.add_tool(tool)
    agent.core
    tool.provider.notes = ["NOTE7Q"]
    agent.new_session()
    assert tool.provider.notes == []

    core = agent.core
    tool.provider.notes = ["NOTE7Q"]
    core.load_session_context(ALICE_OTHER)
    assert tool.provider.notes == []


def test_a_provider_without_a_baseline_is_held_back_until_restored(caplog):
    """Fail closed: a provider whose state could not be read when it was registered keeps
    the previous conversation's state after a reset, so no save captures it until a chat's
    own state is restored into it."""
    from vaf.core.session_state import StateRegistry, StateSnapshot

    class _Late(_NotesProvider):
        ready = False

        def get_state(self):
            if not self.ready:
                raise RuntimeError("not ready")
            return super().get_state()

    registry = StateRegistry()
    provider = _Late()
    with caplog.at_level("WARNING", logger="vaf.core.session_state"):
        registry.register("tool_late", provider)
    assert any("tool_late" in r.getMessage() and "held back" in r.getMessage()
               for r in caplog.records), "the provider without a baseline was held back silently"
    provider.ready = True
    provider.notes = ["NOTE7Q"]
    registry.reset_providers(keep=("context",))
    assert "tool_late" not in registry.capture_snapshot().providers
    registry.restore_snapshot(StateSnapshot(providers={
        "tool_late": {"version": "1.0", "state": {"notes": ["own"]}}}))
    assert registry.capture_snapshot().providers["tool_late"]["state"] == {"notes": ["own"]}


def _registry_with(provider, name="tool_x"):
    from vaf.core.session_state import StateRegistry
    registry = StateRegistry()
    registry.register(name, provider)
    return registry


class _LiveListProvider(_NotesProvider):
    """Hands out its live list and keeps the list it is given: aliasing both ways."""

    def get_state(self):
        return {"notes": self.notes}

    def restore_state(self, state):
        self.notes = state["notes"]


def test_the_baseline_is_a_copy_at_registration_and_at_every_reset():
    """A provider that shares its live objects must not move its own baseline: not through
    the state it handed over at registration, nor through the state a reset handed it."""
    provider = _LiveListProvider()
    registry = _registry_with(provider)
    provider.notes.append("NOTE7Q in the first chat")
    registry.reset_providers(keep=("context",))
    assert provider.notes == []
    provider.notes.append("NOTE7Q in the second chat")
    registry.reset_providers(keep=("context",))
    assert provider.notes == []


class _MergingProvider(_NotesProvider):
    """A restore that merges into the old state (dict.update) instead of replacing it."""

    def __init__(self):
        super().__init__()
        self.extra = {}

    def get_state(self):
        return {"notes": list(self.notes), **self.extra}

    def restore_state(self, state):
        self.notes = list(state.get("notes") or [])
        self.extra.update({k: v for k, v in state.items() if k != "notes"})


class _SwallowingProvider(_NotesProvider):
    """A restore that catches and logs its own failure, as both in-tree providers do."""

    broken = False

    def restore_state(self, state):
        try:
            if self.broken:
                raise RuntimeError("cannot restore")
            super().restore_state(state)
        except Exception:
            pass


def test_a_merging_restore_is_held_back_from_every_save():
    provider = _MergingProvider()
    registry = _registry_with(provider)
    provider.extra["secret"] = "NOTE7Q of the first chat"
    registry.reset_providers(keep=("context",))
    assert "tool_x" not in registry.capture_snapshot().providers


def test_a_swallowed_restore_failure_is_held_back_from_every_save():
    provider = _SwallowingProvider()
    registry = _registry_with(provider)
    provider.notes = ["NOTE7Q of the first chat"]
    provider.broken = True
    registry.reset_providers(keep=("context",))
    assert provider.notes == ["NOTE7Q of the first chat"]       # live: the named boundary
    assert "tool_x" not in registry.capture_snapshot().providers


class _RaisesOnce(_NotesProvider):
    fail = True

    def restore_state(self, state):
        if self.fail:
            self.fail = False
            raise RuntimeError("cannot restore")
        super().restore_state(state)


def test_a_failed_baseline_restore_holds_back_until_a_snapshot_is_restored():
    from vaf.core.session_state import StateSnapshot
    provider = _RaisesOnce()
    registry = _registry_with(provider)
    provider.notes = ["NOTE7Q"]
    registry.reset_providers(keep=("context",))
    assert "tool_x" not in registry.capture_snapshot().providers
    registry.restore_snapshot(StateSnapshot(providers={
        "tool_x": {"version": "1.0", "state": {"notes": ["own"]}}}))
    assert registry.capture_snapshot().providers["tool_x"]["state"] == {"notes": ["own"]}


def test_an_update_releases_a_held_back_provider_only_when_it_succeeds():
    provider = _RaisesOnce()
    registry = _registry_with(provider)
    provider.notes = ["NOTE7Q"]
    registry.reset_providers(keep=("context",))           # the restore raises: held back
    provider.fail = True
    registry.update_provider_state("tool_x", {"notes": ["own"]})     # raises again
    assert "tool_x" not in registry.capture_snapshot().providers
    registry.update_provider_state("tool_x", {"notes": ["own"]})     # succeeds
    assert registry.capture_snapshot().providers["tool_x"]["state"] == {"notes": ["own"]}


class _NoBool:
    def __bool__(self):
        raise ValueError("the truth value of this comparison is ambiguous")


class _Arrayish:
    """Compares like an array: `==` answers with something that has no truth value."""

    def __eq__(self, other):
        return _NoBool()

    __hash__ = None


class _ArrayishProvider(_NotesProvider):
    def get_state(self):
        return _Arrayish()

    def restore_state(self, state):
        pass


def test_a_state_without_a_truth_value_holds_back_and_the_reset_goes_on(caplog):
    """One provider's comparison that cannot be judged must not stop the reset of the
    providers after it: the next one is still reset, and the first one is held back."""
    from vaf.core.session_state import StateRegistry
    registry = StateRegistry()
    odd, plain = _ArrayishProvider(), _NotesProvider()
    registry.register("tool_odd", odd)
    registry.register("tool_plain", plain)
    plain.notes = ["NOTE7Q of the first chat"]
    with caplog.at_level("WARNING", logger="vaf.core.session_state"):
        registry.reset_providers(keep=("context",))
    assert plain.notes == []
    captured = registry.capture_snapshot().providers
    assert "tool_odd" not in captured and captured["tool_plain"]["state"] == {"notes": []}
    assert any("tool_odd" in r.getMessage() for r in caplog.records)


def test_an_update_to_a_state_without_a_truth_value_holds_back_and_does_not_raise():
    """`update_provider_state` asks the same check outside any loop: a comparison without a
    truth value is a "no" there too, never an exception for the caller."""
    from vaf.core.session_state import StateRegistry
    registry = StateRegistry()
    odd = _ArrayishProvider()
    registry.register("tool_odd", odd)
    registry.reset_providers(keep=("context",))
    registry.update_provider_state("tool_odd", {"notes": ["own"]})
    assert "tool_odd" not in registry.capture_snapshot().providers


def _snapshot(name, state):
    from vaf.core.session_state import StateSnapshot
    return StateSnapshot(providers={name: {"version": "1.0", "state": state}})


@pytest.mark.parametrize("how", ["snapshot", "update"])
def test_the_destinations_own_state_releases_only_a_provider_that_takes_it(how, caplog):
    """The chat switched to has its OWN stored state for the provider. A merging or
    swallowing provider still holds the previous chat's state after that restore, so it
    stays held back; the plain provider takes the state and is saved again."""
    from vaf.core.session_state import StateRegistry
    registry = StateRegistry()
    merging, swallowing, plain = _MergingProvider(), _SwallowingProvider(), _RaisesOnce()
    registry.register("tool_merging", merging)
    registry.register("tool_swallowing", swallowing)
    registry.register("tool_plain", plain)
    merging.extra["secret"] = "NOTE7Q of the first chat"
    swallowing.notes = ["NOTE7Q of the first chat"]
    swallowing.broken = True
    plain.notes = ["NOTE7Q of the first chat"]
    registry.reset_providers(keep=("context",))        # all three held back now

    own = {"notes": ["the destination's own note"]}
    with caplog.at_level("WARNING", logger="vaf.core.session_state"):
        for name in ("tool_merging", "tool_swallowing", "tool_plain"):
            if how == "snapshot":
                registry.restore_snapshot(_snapshot(name, dict(own)))
            else:
                registry.update_provider_state(name, dict(own))
    captured = registry.capture_snapshot().providers
    assert "tool_merging" not in captured
    assert "tool_swallowing" not in captured
    assert captured["tool_plain"]["state"] == own
    assert "NOTE7Q" not in str(captured)
    named = " ".join(r.getMessage() for r in caplog.records)
    assert "tool_merging" in named and "tool_swallowing" in named


class _EditsItsArgument(_NotesProvider):
    """A restore that fills its ARGUMENT with the keys it held and keeps that dict: compared
    with the same object afterwards, it would always agree."""

    def __init__(self):
        super().__init__()
        self.data = {"notes": []}

    def get_state(self):
        return {k: list(v) if isinstance(v, list) else v for k, v in self.data.items()}

    def restore_state(self, state):
        for key, value in self.data.items():
            state.setdefault(key, value)
        self.data = state


@pytest.mark.parametrize("how", ["snapshot", "update"])
def test_a_restore_that_edits_its_argument_is_not_released(how):
    from vaf.core.session_state import StateRegistry
    registry = StateRegistry()
    provider = _EditsItsArgument()
    registry.register("tool_x", provider)
    provider.data["secret"] = "NOTE7Q of the first chat"
    registry.reset_providers(keep=("context",))        # keeps "secret": held back
    own = {"notes": ["the destination's own note"]}
    if how == "snapshot":
        registry.restore_snapshot(_snapshot("tool_x", own))
    else:
        registry.update_provider_state("tool_x", own)
    assert "tool_x" not in registry.capture_snapshot().providers
    assert own == {"notes": ["the destination's own note"]}, "the caller's state was edited"


class _BadStr(Exception):
    def __str__(self):
        raise RuntimeError("no text for this error")


class _RaisesBadStr(_NotesProvider):
    def restore_state(self, state):
        raise _BadStr()


def test_an_error_without_text_does_not_stop_the_reset():
    """Logging the failure must not raise: the providers after it are still reset."""
    from vaf.core.session_state import StateRegistry
    registry = StateRegistry()
    bad, plain = _RaisesBadStr(), _NotesProvider()
    registry.register("tool_bad", bad)
    registry.register("tool_plain", plain)
    plain.notes = ["NOTE7Q of the first chat"]
    registry.reset_providers(keep=("context",))
    assert plain.notes == []
    captured = registry.capture_snapshot().providers
    assert "tool_bad" not in captured and captured["tool_plain"]["state"] == {"notes": []}


class _Stop(BaseException):
    pass


class _StopsTheLoop(_NotesProvider):
    def restore_state(self, state):
        raise _Stop()


def test_a_reset_that_is_cut_short_leaves_no_provider_released():
    """Whatever stops the loop, a provider it never reached is held back, not saved with
    the previous chat's state."""
    from vaf.core.session_state import StateRegistry
    registry = StateRegistry()
    stopper, plain = _StopsTheLoop(), _NotesProvider()
    registry.register("tool_stop", stopper)
    registry.register("tool_plain", plain)
    plain.notes = ["NOTE7Q of the first chat"]
    with pytest.raises(_Stop):
        registry.reset_providers(keep=("context",))
    assert "NOTE7Q" not in str(registry.capture_snapshot().providers)


def test_a_merging_tool_writes_nothing_of_the_chat_left_into_the_next(store):
    """The same through the facade: a tool whose provider merges on restore."""
    from vaf.tools.base import BaseTool

    class _MergeTool(BaseTool):
        name = "merge_tool"
        description = "merges on restore"

        def __init__(self):
            super().__init__()
            self.provider = _MergingProvider()

        def create_state_provider(self):
            return self.provider

        def run(self, **kwargs):
            return "ok"

    tool = _MergeTool()
    agent = _facade(session=ALICE_CHAT)
    agent.add_tool(tool)
    agent.core
    tool.provider.extra["secret"] = "NOTE7Q of the first chat"
    agent.load_session_context(BOB_CHAT)
    agent.save_session()
    assert "NOTE7Q" not in str(_stored_runtime_state(BOB_CHAT))


# ── Agent.run declares its chat on the thread it runs on ─────────────────────────────

def _run_on_a_new_thread(agent, declare=None):
    from vaf.core.subagent_ipc import get_current_session_id, set_current_session_id
    seen = {}

    def chat_step(prompt, stream_callback=None, **kw):
        seen["inside"] = get_current_session_id()
        return "ok"

    agent.core.chat_step = chat_step

    def worker():
        if declare is not None:
            set_current_session_id(declare)
        agent.run("hi")
        seen["after"] = get_current_session_id()

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=30)
    assert not t.is_alive()
    return seen


def test_run_declares_the_chat_on_its_thread(store):
    agent = _facade(user_scope=ALICE, session=ALICE_CHAT)
    agent.core                                          # built on this (the main) thread
    seen = _run_on_a_new_thread(agent)
    assert seen["inside"] == ALICE_CHAT

    # A chatless agent on a thread that declared another chat runs with none, and the
    # thread gets its own declaration back afterwards.
    chatless = _facade(user_scope=ALICE)
    seen = _run_on_a_new_thread(chatless, declare=BOB_CHAT)
    assert seen["inside"] is None
    assert seen["after"] == BOB_CHAT


def test_the_first_run_hands_a_borrowed_thread_its_own_chat_back(store, monkeypatch):
    """The first `run()` builds the engine, and the build's load declares the agent's chat
    on the calling thread for good. A thread the host lent, holding chat B, must hold B
    again after the turn, not the agent's chat."""
    from vaf.core.agent import Agent as EngineAgent
    from vaf.core.subagent_ipc import get_current_session_id, set_current_session_id

    seen = {}

    def chat_step(self, prompt, stream_callback=None, **kw):
        seen["inside"] = get_current_session_id()
        return "ok"

    monkeypatch.setattr(EngineAgent, "chat_step", chat_step)
    agent = _facade(user_scope=ALICE, session=ALICE_CHAT)        # no engine yet

    def worker():
        set_current_session_id(BOB_CHAT)
        agent.run("hi")
        seen["after"] = get_current_session_id()

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=60)
    assert not t.is_alive()
    assert seen["inside"] == ALICE_CHAT
    assert seen["after"] == BOB_CHAT


# ── the terminal app's switch keeps the machine owner ────────────────────────────────

def test_the_terminal_apps_switch_keeps_the_owner_on_a_foreign_chat(store):
    """`session <id>` on a chat whose file names another owner: the agent moves onto it and
    stays the machine owner bound at boot, for the next turn's memory and files."""
    from vaf.cli.tui_app.agent_bridge import AgentBridge
    from vaf.core.session import SessionManager

    class _Events:
        def __getattr__(self, name):
            return lambda *args: None

    agent = _core()
    bind_identity(agent, Identity(scope=ADMIN, username="admin"))
    mgr = SessionManager()
    agent.load_session_context(ALICE_CHAT, keep_identity=True)
    bridge = AgentBridge(agent, mgr.load(ALICE_CHAT), mgr, _Events())
    try:
        bridge.load_session(BOB_CHAT)
        # The lane is FIFO: a job submitted after the switch runs once the whole switch has
        # (the history rebuilt, the identity kept), not merely once the chat is declared.
        done = threading.Event()
        bridge._submit(done.set)
        assert done.wait(timeout=30), "the lane never finished the switch"
        assert agent.current_session_id == BOB_CHAT
        assert any("BOB7Q private" in t for t in _texts(agent))
        assert (agent._current_user_scope_id, agent._current_username) == (ADMIN, "admin")
    finally:
        bridge.shutdown()


# ── the terminal lanes: dead and redundant session code is gone ──────────────────────

def test_the_old_sync_block_never_set_the_chat(store):
    """What the four deleted blocks did, on a real engine: `_register_session` draws a
    fresh id, so the chat id written just before it never survived. The tracking id is
    the line this process keeps in active_sessions.txt, never a chat."""
    agent = _core()
    agent._unregister_session()
    agent._session_id = ALICE_CHAT
    agent._register_session()
    assert agent._session_id != ALICE_CHAT
    agent._unregister_session()


_PRODUCT = ("vaf/cli", "vaf/api", "vaf/main.py", "vaf/tray.py")
# The workflow engine's own field of that name, not the agent's tracking id.
_OTHER_SESSION_ID_FIELDS = {("vaf/cli/cmd/workflow.py", "engine")}


def _product_files():
    for entry in _PRODUCT:
        path = _REPO / entry
        if path.is_file():
            yield path
        else:
            yield from sorted(path.rglob("*.py"))


def test_no_product_file_touches_the_session_tracking_id():
    hits = []
    for path in _product_files():
        rel = path.relative_to(_REPO).as_posix()
        for node in ast.walk(ast.parse(path.read_bytes().decode("utf-8"))):
            name = None
            if isinstance(node, ast.Attribute):
                name = node.attr
                owner = node.value.id if isinstance(node.value, ast.Name) else None
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                name, owner = node.value, None
            if name in ("_register_session", "_unregister_session"):
                hits.append((rel, node.lineno, name))
            elif name == "_session_id" and (rel, owner) not in _OTHER_SESSION_ID_FIELDS:
                hits.append((rel, node.lineno, name))
    assert not hits, f"the agent's session tracking id is touched by hand again: {hits}"


def _declaration_calls(rel):
    tree = ast.parse((_REPO / rel).read_bytes().decode("utf-8"))
    return [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == "set_current_session_id"]


def test_one_session_declaration_per_lane():
    """Every load declares its session itself (CoreAgent.load_session_context), so a
    declaration right before one is redundant. What stays: the classic lane's startup,
    and the terminal app's lane-thread stamp and its boot."""
    assert len(_declaration_calls("vaf/cli/cmd/run.py")) == 1
    assert len(_declaration_calls("vaf/cli/tui_app/agent_bridge.py")) == 2


def _calls_in(rel, func_names):
    tree = ast.parse((_REPO / rel).read_bytes().decode("utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in func_names:
                found.append(("name", f.id, node.lineno))
            elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                    and f"{f.value.id}.{f.attr}" in func_names:
                found.append(("attr", f"{f.value.id}.{f.attr}", node.lineno))
    return found


def test_cli_listings_read_the_facade_list():
    """`vaf run` (history, sessions, sessions list) and `vaf chat`'s `session list` show
    the owner's conversations; the plain store listing stays in `vaf session list`."""
    run_calls = _calls_in("vaf/cli/cmd/run.py", {"list_sessions", "session_mgr.list"})
    assert len([c for c in run_calls if c[0] == "name"]) == 3, run_calls
    assert not [c for c in run_calls if c[1] == "session_mgr.list"], run_calls
    chat_calls = _calls_in("vaf/main.py", {"list_sessions", "manager.list"})
    assert [c[1] for c in chat_calls] == ["list_sessions"], chat_calls
    # The store tool is unchanged: every stored session, export and delete beside it.
    store_cmd = _calls_in("vaf/core/session.py", {"manager.list"})
    assert store_cmd, "`vaf session list` no longer lists the whole store"


# ── the runner's NEW_SESSION keeps a worker's chat ───────────────────────────────────

def test_new_session_command_keeps_the_workers_chat(store):
    from vaf.core.headless_runner import _handle_command
    from vaf.core.session import SessionManager

    agent = _core()
    agent.load_session_context(ALICE_OTHER)
    full = _texts(agent)
    assert len(full) == 4
    _handle_command("__CMD__:NEW_SESSION", agent, SessionManager())
    agent.load_session_context(ALICE_OTHER)
    assert _texts(agent) == full, "the worker's chat lost its history to the reset"
