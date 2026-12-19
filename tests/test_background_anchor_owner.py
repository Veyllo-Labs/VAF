# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A background lane writes only into a web chat the account owns.

An automation's `ask_user` could name the chat its question was written into, and nobody
checked who owned that chat: the model wrote `session_id` into the call, the dispatcher let the
undeclared key through, and the handoff appended the question to it, recorded it as the
request's anchor and published the bubble for it. Another account's chat included.

Four layers hold it now, and the tests below take them one at a time:
- the dispatcher removes an identity key a tool does not declare (tests in
  tests/test_identity_kwargs_declaration.py), and `ask_user` no longer reads `session_id`;
- `deliver_handoff` vets the anchor before anything is stored;
- `deliver_tracked_message` and the escalation reuse a stored anchor only while the account
  owns it (`_owned_anchor`), so a record written before the check is replaced and re-pinned;
- both writers (`emit_message_to_web_ui`, `_send_nudge`) ask `is_owned_web_chat` under the
  chat's lock (`only_if`), so an anchor from anywhere else cannot be written into either.

Everything runs on a real session store in a scratch folder.
"""
import os
import random
from types import SimpleNamespace

import pytest

import vaf.core.agent_events as agent_events
from vaf.core.channels import CHAT_CHANNELS, CHAT_SESSION_PREFIXES
from vaf.core.platform import Platform
from vaf.core.session import SessionManager, is_owned_web_chat

ADMIN = "ab12cd34-0000-4000-8000-0000000000ad"
ALICE = "0a0b0c0d-0000-4000-8000-00000000a11c"
BOB = "0a0b0c0d-0000-4000-8000-000000000b0b"


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A scratch store for sessions, requests, waiting states and bundles; the local admin
    named; no attached UI; no messenger; every published event recorded."""
    import vaf.core.session as session_mod
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: ADMIN)
    monkeypatch.setattr(agent_events, "_chat_in_view_resolver", None)
    monkeypatch.setattr("vaf.core.messaging_connections.send_to_main_messenger",
                        lambda *a, **k: (False, ""))
    store = SessionManager(storage_dir=str(tmp_path / "sessions"))
    monkeypatch.setattr(session_mod, "SessionManager", lambda *a, **k: store)
    # The created-file record goes through the process-wide manager (`get_manager`); one an
    # earlier test cached would point at another store and make "untouched" vacuous.
    monkeypatch.setattr(session_mod, "_manager", store)
    events = []
    monkeypatch.setattr(agent_events, "_listeners", (
        lambda e: events.append((e.type, e.session_id, e.user_scope_id)),))
    import vaf.core.thinking_mode as tm
    monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: False)
    # A background append leaves a process-wide "transcript changed" note per chat id; the
    # chats written here must not leave one behind for a later test with the same id.
    monkeypatch.setattr(session_mod, "_TRANSCRIPT_CHANGED", set())

    def chat(scope, age, sid=None, **meta):
        session = store.new(user_scope_id=scope)
        if sid:
            session.id = sid
        session.metadata.update(meta)
        path = store.save(session, sync_state=False)
        os.utime(path, (1_700_000_000 - age, 1_700_000_000 - age))
        return session.id

    return SimpleNamespace(store=store, chat=chat, events=events, tmp=tmp_path)


def _texts(world, sid):
    return [m.content for m in world.store.load(sid).messages]


def _event_chats(world):
    return {sid for _t, sid, _s in world.events}


# ── the handoff, end to end through the real dispatcher ─────────────────────

def _automation_agent(monkeypatch, tmp_path, scope, username):
    from vaf.core.agent import Agent
    from vaf.core.identity_binding import Identity, bind_identity
    monkeypatch.chdir(tmp_path)
    agent = Agent(register_signals=False, run_kind="automation",
                  config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    bind_identity(agent, Identity(scope=scope, username=username, role="user"))
    agent.current_session_id = None
    assert "ask_user" in agent.tools
    return agent


@pytest.mark.parametrize("busy", [False, True], ids=["delivered", "main-agent-busy"])
def test_an_automation_question_naming_another_accounts_chat_stays_in_its_own(
        monkeypatch, world, busy):
    """Alice's automation calls `ask_user` with Bob's chat (the newest on disk) as
    `session_id`. Bob's chat is untouched and nothing is published for it; the question is in
    Alice's chat; her request, waiting state and bundle name no chat of Bob's. With the main
    agent busy nothing is emitted, and the records still hold Alice's chat.

    Several layers hold this, each enough alone for the chat itself: the dispatcher's removal,
    `ask_user` not reading the key, the handoff's vetting and the writer's `only_if`. So this
    test stays green under any single-layer mutation; those are pinned one by one in
    tests/test_identity_kwargs_declaration.py (removal, declaration) and below (handoff,
    writers). MUTATION: revert the removal, put `session_id=kwargs.get("session_id")` back in
    `ask_user` and drop the handoff's vetting together - the records name Bob's chat, red."""
    import vaf.core.handoff_bundle as hb
    import vaf.core.thinking_mode as tm
    import vaf.core.thinking_requests as treq
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: busy)
    agent = _automation_agent(monkeypatch, world.tmp, ALICE, "alice")

    result = agent.execute_tool("ask_user", {"message": "Weiter?", "session_id": bobs})

    assert "Handoff" in str(result), result
    assert world.store.load(bobs).messages == []
    assert bobs not in _event_chats(world)
    assert _texts(world, alices) == ([] if busy else ["Weiter?"])
    reqs = treq.list_requests(ALICE)
    assert len(reqs) == 1 and reqs[0]["session_id"] == alices
    assert tm.get_waiting_for_reply(ALICE)["session_id"] == alices
    bundle = hb.load(ALICE, reqs[0]["bundle_id"])
    assert bundle and bundle.get("session_id") != bobs
    assert treq.list_requests(BOB) == []


def test_the_handoff_vets_the_chat_it_is_handed(monkeypatch, world):
    """`deliver_handoff` called directly with Bob's chat for Alice (the busy path, where
    nothing is emitted and the record is the only place the anchor lives): no record holds
    Bob's chat. MUTATION: drop the vetting in `deliver_handoff` - red."""
    import vaf.core.handoff_bundle as hb
    import vaf.core.thinking_mode as tm
    import vaf.core.thinking_requests as treq
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: True)
    req = hb.deliver_handoff(ALICE, message="Weiter?", session_id=bobs, username="alice")
    assert req["session_id"] == alices
    assert treq.get_request(ALICE, req["id"])["session_id"] == alices
    assert tm.get_waiting_for_reply(ALICE)["session_id"] == alices
    assert hb.load(ALICE, req["bundle_id"]).get("session_id") is None
    # The account's own chat, named, is kept.
    req2 = hb.deliver_handoff(ALICE, message="Und jetzt?", session_id=alices, username="alice")
    assert hb.load(ALICE, req2["bundle_id"]).get("session_id") == alices


def test_the_handoff_without_a_chat_picks_the_accounts_newest_own_chat(monkeypatch, world):
    """`ask_user` names no chat any more; `deliver_handoff` without one anchors to the
    account's newest web chat it owns, not to a newer chat of another account or the admin's
    newer ownerless legacy chat (which the raw `list()` shows every account). MUTATION: drop the
    owner comparison in `is_owned_web_chat` - the legacy chat, red."""
    import vaf.core.handoff_bundle as hb
    import vaf.core.thinking_requests as treq
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    legacy = world.chat(None, age=5)
    req = hb.deliver_handoff(ALICE, message="Weiter?", username="alice")
    assert req["delivered"] is True
    assert treq.get_request(ALICE, req["id"])["session_id"] == alices
    assert _texts(world, alices) == ["Weiter?"]
    assert world.store.load(bobs).messages == []
    assert world.store.load(legacy).messages == []


@pytest.mark.parametrize("run_kind", ["thinking", "automation"])
def test_ask_user_gets_the_running_accounts_identity_in_a_background_run(monkeypatch, world,
                                                                          run_kind):
    """The name branch that set scope and name for a background `ask_user` is gone; the
    declaration delivers the running account's own, over what the model wrote. MUTATION:
    remove `identity_kwargs` from AskUserTool - the scope is None (removed), red."""
    from vaf.core.agent import Agent
    from vaf.core.identity_binding import Identity, bind_identity
    monkeypatch.chdir(world.tmp)
    agent = Agent(register_signals=False, run_kind=run_kind,
                  config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    bind_identity(agent, Identity(scope=ALICE, username="alice", role="user"))
    agent.current_session_id = None
    agent._current_turn_thinking_mode = run_kind == "thinking"
    seen = []
    tool = agent.tools["ask_user"]
    monkeypatch.setattr(tool, "run", lambda **kw: seen.append(kw) or "ok")
    agent.execute_tool("ask_user", {"message": "Weiter?", "user_scope_id": BOB,
                                    "username": "bob"})
    assert seen, "ask_user never ran"
    assert seen[-1].get("user_scope_id") == ALICE
    assert seen[-1].get("username") == "alice"
    assert seen[-1].get("_agent") is agent


# ── a lane without the chat hook cannot name a chat either ──────────────────

@pytest.fixture
def documents(monkeypatch, world, tmp_path_factory):
    """Documents outside the data directory (`world.tmp`), which the file tools never write."""
    docs = tmp_path_factory.mktemp("Documents")
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: docs))
    return docs


def _hookless(tools, session_id):
    """The funnel as the workflow engine, the librarian and the coder build it: no chat hook."""
    from vaf.core.tool_dispatch import ToolCaller
    return ToolCaller(tools, user_scope_id=ALICE, username="alice", user_role="user",
                      session_id=session_id, gate_enabled=False)


def _project_state(world, sid):
    session = world.store.load(sid)
    return (session.project_path, dict(session.runtime_state or {}))


@pytest.mark.parametrize("own_chat", [True, False], ids=["with-a-chat", "without-a-chat"])
def test_write_file_in_a_lane_without_the_hook_names_no_foreign_chat(world, documents,
                                                                      own_chat):
    """Alice's write_file in a hook-less lane, the model naming Bob's chat as `_session_id`
    and `session_id`: Bob's record, project path and events are untouched; the file is
    announced to the lane's own chat (Alice's) or to none. MUTATIONS: drop `LANE_KEYS` from the
    removal AND read `_session_id` in write_file again (the code before) - Bob's chat gets the
    record, red; drop `session_id` from write_file's declaration - Alice's chat gets none
    (with-a-chat), red."""
    from vaf.tools.filesystem import WriteFileTool
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    before = _project_state(world, bobs)
    target = documents / "VAF_Projects" / ALICE[:8] / "note.md"
    result = _hookless({"write_file": WriteFileTool()}, alices if own_chat else None).execute(
        "write_file", {"path": str(target), "content": "hallo",
                       "_session_id": bobs, "session_id": bobs})
    assert target.is_file(), result
    assert target.read_text(encoding="utf-8") == "hallo"
    assert _project_state(world, bobs) == before
    assert bobs not in _event_chats(world)
    created = (world.store.load(alices).runtime_state or {}).get("created_files") or []
    assert bool(created) is own_chat, created


def test_document_writer_in_a_lane_without_the_hook_writes_into_no_foreign_workspace(
        world, documents):
    """Alice's document_writer in a hook-less lane with Bob's chat as the model's `_session_id`:
    nothing lands in Bob's workspace and nothing is published for Bob's chat; the document is
    in the workspace of the lane's own chat. MUTATIONS: drop `LANE_KEYS` from the removal AND
    read `_session_id` in document_writer again - the file is in Bob's workspace, red; drop
    `session_id` from its declaration - it lands in the legacy folder, red."""
    from vaf.core.session import get_session_workspace_dir
    from vaf.tools.document_writer import DocumentWriterTool
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    result = _hookless({"document_writer": DocumentWriterTool()}, alices).execute(
        "document_writer", {"filename": "doc.md", "content": "# Hallo",
                            "document_type": "message",
                            "_session_id": bobs, "session_id": bobs})
    assert "Tool Error" not in str(result), result
    found = sorted(p.relative_to(documents).as_posix() for p in documents.rglob("doc.md"))
    bobs_ws = get_session_workspace_dir(bobs, create=False)
    alices_ws = get_session_workspace_dir(alices, create=False)
    assert alices_ws is not None
    assert found == [(alices_ws / "doc.md").relative_to(documents).as_posix()], found
    assert bobs_ws is None or not (bobs_ws / "doc.md").exists()
    assert bobs not in _event_chats(world)


# ── each writer has its own check ───────────────────────────────────────────

def test_the_emit_checks_the_owner(world):
    """MUTATION: remove `only_if` from the anchor append in `emit_message_to_web_ui` - Bob's
    chat holds Alice's question, red."""
    import vaf.core.thinking_mode as tm
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    assert tm.emit_message_to_web_ui(ALICE, "Soll ich?", session_id=bobs) == alices
    assert world.store.load(bobs).messages == []
    assert _texts(world, alices) == ["Soll ich?"]
    assert bobs not in _event_chats(world)


def test_the_nudge_checks_the_owner(world):
    """MUTATION: remove `only_if` from the anchor append in `_send_nudge` - Bob's chat holds
    the nudge, red."""
    import vaf.core.thinking_mode as tm
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    assert tm._send_nudge(ALICE, "alice", "Alice", session_id=bobs, channel="web") is True
    assert world.store.load(bobs).messages == []
    assert len(_texts(world, alices)) == 1
    assert bobs not in _event_chats(world)


def test_without_an_owned_chat_nothing_is_written(world):
    """An anchor Alice does not own and no web chat of hers: the emit returns None and the
    nudge False, and Bob's chat stays empty."""
    import vaf.core.thinking_mode as tm
    bobs = world.chat(BOB, age=10)
    assert tm.emit_message_to_web_ui(ALICE, "Soll ich?", session_id=bobs) is None
    assert tm._send_nudge(ALICE, "alice", "Alice", session_id=bobs, channel="web") is False
    assert world.store.load(bobs).messages == []
    assert world.events == []


# ── stored anchors are vetted where they are reused ─────────────────────────

def test_a_stale_request_anchor_is_replaced_and_re_pinned(monkeypatch, world):
    """A request of Alice written before the owner check names Bob's chat. A follow-up on it
    (the busy path: nothing is emitted, so the anchor alone decides the record) re-pins the
    request and the waiting state to Alice's chat; delivered, the follow-up lands there.
    MUTATION: make `_owned_anchor` return the stored id unchecked - the request keeps Bob's
    chat, red."""
    import vaf.core.thinking_mode as tm
    import vaf.core.thinking_requests as treq
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    tm.set_proactive_mode(ALICE, "open")
    stale = treq.add_request(ALICE, "Erinnerung?", run_seq=-100, session_id=bobs)
    tm.set_followup_context(ALICE, stale["id"])
    try:
        monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: True)
        req = tm.deliver_tracked_message(ALICE, "Erinnerung - ja oder nein?", username="alice")
        assert req and req["id"] == stale["id"]
        assert treq.get_request(ALICE, stale["id"])["session_id"] == alices
        assert tm.get_waiting_for_reply(ALICE)["session_id"] == alices

        treq.set_request_session(ALICE, stale["id"], bobs)
        monkeypatch.setattr(tm, "_main_agent_busy", lambda scope: False)
        monkeypatch.setattr(tm, "run_has_open_request", lambda scope: False)
        req = tm.deliver_tracked_message(ALICE, "Erinnerung - ja?", username="alice")
        assert req["delivered"] is True
        assert treq.get_request(ALICE, stale["id"])["session_id"] == alices
        assert _texts(world, alices) == ["Erinnerung - ja?"]
        assert world.store.load(bobs).messages == []
    finally:
        tm.clear_followup_context(ALICE)
        tm.set_proactive_mode(ALICE, "off")


def test_a_stale_waiting_anchor_is_not_used_by_the_escalation(world):
    """A waiting state naming Bob's chat: the one-time web re-ask of an unanswered messenger
    question goes to Alice's chat."""
    import vaf.core.thinking_mode as tm
    alices = world.chat(ALICE, age=30)
    bobs = world.chat(BOB, age=10)
    w = {"question_text": "Erinnerung?", "session_id": bobs, "username": "alice"}
    assert tm._escalate_question_to_web(ALICE, w, "telegram") == alices
    assert world.store.load(bobs).messages == []
    assert len(_texts(world, alices)) == 1


@pytest.mark.parametrize("kind", ["messenger", "thinking", "hidden"])
def test_wrong_type_anchors_are_not_used(world, kind):
    """Alice's own messenger chat (built by an outbound message, so it has no `source`), a
    thinking chat and a hidden chat are not web chats. MUTATION: drop the id-prefix check from
    `is_owned_web_chat` (messenger, thinking red), or the hidden check (hidden red)."""
    import vaf.core.thinking_mode as tm
    alices = world.chat(ALICE, age=30)
    if kind == "messenger":
        anchor = "telegram_1"
        world.store.append_background_message(anchor, "hallo", create=True,
                                              user_scope_id=ALICE)
    elif kind == "thinking":
        anchor = world.chat(ALICE, age=5, sid="thinking_x")
    else:
        anchor = world.chat(ALICE, age=5, hidden_from_list=True)
    before = _texts(world, anchor)
    assert tm.emit_message_to_web_ui(ALICE, "Soll ich?", session_id=anchor) == alices
    assert _texts(world, anchor) == before
    assert _texts(world, alices) == ["Soll ich?"]


def test_the_admin_keeps_its_legacy_anchor(world):
    """The local admin (no scope) with an ownerless legacy chat as the anchor, and a newer web
    chat stamped with the admin's scope: the anchor is used. MUTATION: compare owners strictly
    (a missing owner is nobody) - the newer chat gets it, red."""
    import vaf.core.thinking_mode as tm
    legacy = world.chat(None, age=50)
    world.chat(ADMIN, age=10)
    assert tm.emit_message_to_web_ui(None, "Soll ich?", session_id=legacy) == legacy
    assert _texts(world, legacy) == ["Soll ich?"]


# ── newest_web_chat matches the session list ────────────────────────────────

def test_a_messenger_session_is_never_the_newest_web_chat(world):
    """A messenger session an outbound message created has an owner and no `source`; only its
    id says what it is. MUTATION: drop the prefix check - red."""
    alices = world.chat(ALICE, age=30)
    world.store.append_background_message("telegram_42", "hallo", create=True,
                                          user_scope_id=ALICE)
    assert world.store.newest_web_chat(ALICE) == alices


def test_twenty_newer_rows_do_not_hide_an_owned_chat(world):
    """25 newer legacy chats (the admin's) above Bob's only web chat. MUTATION: apply the owner
    rule after a `list(limit=20)` - None, red."""
    bobs = world.chat(BOB, age=100)
    for i in range(25):
        world.chat(None, age=50 - i)
    assert world.store.newest_web_chat(BOB) == bobs
    assert world.store.newest_web_chat(None) != bobs


# ── a suggestion is stored for the caller's account ─────────────────────────

def test_a_suggestion_lands_under_the_callers_account(monkeypatch, world):
    """A thinking agent's `save_thinking_suggestion` with a model-written
    `user_scope_id="../../escaped"`: the file is under Alice's folder and nowhere else.
    MUTATION: remove the tool's `identity_kwargs` declaration - the file lands in `_default`,
    red."""
    from vaf.core.agent import Agent
    from vaf.core.identity_binding import Identity, bind_identity
    monkeypatch.chdir(world.tmp)
    agent = Agent(register_signals=False, run_kind="thinking",
                  config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    bind_identity(agent, Identity(scope=ALICE, username="alice", role="user"))
    agent.current_session_id = None
    agent._current_turn_thinking_mode = True
    assert "save_thinking_suggestion" in agent.tools
    result = agent.execute_tool("save_thinking_suggestion", {
        "category": "todo_note", "suggestion": "Pflanzen giessen",
        "user_scope_id": "../../escaped"})
    assert "Suggestion saved" in str(result), result
    root = world.tmp / "thinking_suggestions"
    assert [p.relative_to(root).as_posix() for p in root.rglob("suggestions.json")] == [
        f"{ALICE}/suggestions.json"]
    assert not (world.tmp.parent / "escaped").exists()
    assert not (world.tmp / "escaped").exists()


def test_the_suggestions_store_refuses_a_path_as_scope(world):
    """MUTATION: drop `safe_entry_name` in `_suggestions_dir` - no refusal, red."""
    from vaf.core.path_jail import PathEscape
    from vaf.core.thinking_suggestions import _suggestions_dir
    for scope in ("../x", "a/b", "a\\b", ".."):
        with pytest.raises(PathEscape):
            _suggestions_dir(scope)
    assert _suggestions_dir(f" {ALICE} ").name == ALICE


# ── the classifier, fuzzed against the rule's words ─────────────────────────

def _reference(sid, meta, account):
    """`is_owned_web_chat` written out from its rule, independently of the code."""
    sid = str(sid or "").strip()
    if not sid or sid.startswith("thinking_"):
        return False
    if any(sid.startswith(f"{c}_") for c in CHAT_CHANNELS):
        return False
    meta = meta if isinstance(meta, dict) else {}
    if meta.get("source") == "thinking" or meta.get("source") in CHAT_CHANNELS:
        return False
    if meta.get("hidden_from_list"):
        return False

    # The account is stripped; a stored owner that is not blank is taken exactly as stored,
    # as the web's ownership gate compares it (a padded owner is nobody's there).
    owner = str(meta.get("user_scope_id") or "")
    owner = owner if owner.strip() else ADMIN
    return owner == (str(account or "").strip() or ADMIN)


def _old_newest_filter(meta, account):
    """What `newest_web_chat` admitted before: the source and owner checks, nothing else."""
    meta = meta if isinstance(meta, dict) else {}
    if meta.get("source") in ("thinking",) + CHAT_CHANNELS:
        return False
    owner = str(meta.get("user_scope_id") or "").strip() or ADMIN
    return owner == (str(account or "").strip() or ADMIN)


def _draw(rng):
    sid = rng.choice(["4f0c2a", " 4f0c2a ", "thinking_1", "", "  "]
                     + [p + "9" for p in CHAT_SESSION_PREFIXES])
    scopes = [None, "", "   ", ADMIN, f" {ADMIN} ", ALICE, BOB]
    if rng.random() < 0.1:
        meta = None
    else:
        meta = {}
        if rng.random() < 0.8:
            meta["user_scope_id"] = rng.choice(scopes)
        source = rng.choice([None, "thinking", "automation_result", "web"] + list(CHAT_CHANNELS))
        if source is not None:
            meta["source"] = source
        hidden = rng.choice(["absent", True, False])
        if hidden != "absent":
            meta["hidden_from_list"] = hidden
    return sid, meta, rng.choice(scopes)


def _check(draws, seed, monkeypatch):
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: ADMIN)
    rng = random.Random(seed)
    mismatches = []
    for _ in range(draws):
        sid, meta, account = _draw(rng)
        got = is_owned_web_chat(sid, meta, account)
        if got != _reference(sid, meta, account):
            mismatches.append((sid, meta, account, got))
            continue
        # Where the old filter said yes, the new rule agrees, except for the cases it now
        # adds: a chat-channel or thinking id, a hidden chat, and an owner stored with
        # padding, which the web's gate refuses its account.
        _owner = str((meta or {}).get("user_scope_id") or "") if isinstance(meta, dict) else ""
        new_cases = (str(sid).strip().startswith(("thinking_",) + CHAT_SESSION_PREFIXES)
                     or not str(sid).strip()
                     or (isinstance(meta, dict) and meta.get("hidden_from_list"))
                     or (_owner.strip() and _owner != _owner.strip()))
        if _old_newest_filter(meta, account) and not new_cases and not got:
            mismatches.append(("old", sid, meta, account, got))
    return mismatches


def test_the_owner_rule_agrees_with_its_words(monkeypatch):
    """400 seeded draws over the id, the metadata and the account."""
    assert _check(400, 615, monkeypatch) == []
