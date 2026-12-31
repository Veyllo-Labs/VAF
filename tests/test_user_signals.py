# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Account and chat signals on the event port: ``vaf.announce_change`` and the internal
``agent_events.announce_to_account``.

What a person's screens refresh or mark (the inbox, the room list, the calendar, the Veyllo
App room, the bell, the speaker question, the memory snippets, the learning banner, the unread
mark, a held draft) is published as events by VAF's stores and loops; VAF's web interface is
one listener (tests/test_agent_events_web_sink.py drives its routing and the wire). Here: the
announcers themselves, the producer rule through a REAL ``CoreAgent`` tool call, the port's
credential invariant, the deleted web functions, every converted site, and that a process
without a server loop still sends nothing for an account.

MUTATIONS, each turns the named test red:
- accept any signal -> test_an_unknown_signal_publishes_nothing;
- drop the strip in announce_to_account -> test_a_change_is_one_empty_event_for_the_account;
- drop the scope guard -> test_no_account_no_event;
- remove the outer ``try`` of announce_change -> test_announce_change_never_raises;
- pass ``session_id=_UNSET`` -> test_announce_to_account_stamps_no_chat;
- remove the ``producing(None)`` wrap -> test_an_event_for_another_account_reaches_only_the_process;
- compare unstripped scopes -> test_an_event_for_the_producers_account_reaches_its_agent;
- omit the explicit ``user_scope_id`` -> test_an_event_for_another_account_reaches_only_the_process;
- drop the pre-mask of a foreign account's event -> test_another_accounts_event_is_masked_by_the_producing_chat;
- keep ``notify_inbox_changed`` as an alias -> test_the_web_functions_are_gone;
- drop the ``rooms_changed`` line of the moved invitation -> test_the_invitation_lives_in_user_notifications;
- bring back one web import, or omit ``user_scope_id`` in a session publish -> test_every_site_converted;
- make the account branch post to /api/workflow/update -> test_without_a_loop_no_account_frame_and_no_post;
- send memory_learning with push_update_to_user -> test_memory_learning_without_a_loop_uses_the_fallback.
"""
import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import agent_events
from vaf.core import subagent_ipc as ipc
from vaf.core.platform import Platform

ROOT = Path(__file__).resolve().parents[1]
SESSION = "green123456"
SCOPE = "ab12cd34-0000-4000-8000-00000000000a"
OTHER_SCOPE = "ab12cd34-0000-4000-8000-00000000000b"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """Only the listeners a test adds, and a thread that declares no turn or step."""
    monkeypatch.setattr(agent_events, "_listeners", ())
    monkeypatch.delenv("VAF_TOOL_CALL_ID", raising=False)
    monkeypatch.delenv("VAF_TURN_ID", raising=False)
    t1 = ipc._tool_call_ctx.set(ipc._UNSET)
    t2 = ipc._turn_ctx.set(ipc._UNSET)
    yield
    ipc._turn_ctx.reset(t2)
    ipc._tool_call_ctx.reset(t1)


def _hear():
    heard = []
    agent_events.add_event_listener(heard.append)
    return heard


def _stamp(event):
    return (event.type, event.data, event.session_id, event.user_scope_id, event.room_id,
            event.run_kind, event.background)


# ── announce_change ─────────────────────────────────────────────────────────────

def test_the_closed_set():
    assert agent_events.CHANGE_SIGNALS == frozenset({
        "inbox_changed", "rooms_changed", "calendar_changed", "app_room_changed"})


def test_a_change_is_one_empty_event_for_the_account():
    heard = _hear()
    for signal in sorted(agent_events.CHANGE_SIGNALS):
        agent_events.announce_change(f" {SCOPE} ", signal)
    assert [_stamp(e) for e in heard] == [
        (s, {}, None, SCOPE, None, None, False) for s in sorted(agent_events.CHANGE_SIGNALS)]


def test_an_unknown_signal_publishes_nothing():
    heard = _hear()
    for signal in ("notification", "session_unread", "Inbox_changed", "rooms_changed ", "",
                   None, ["rooms_changed"], "tool_update"):
        agent_events.announce_change(SCOPE, signal)
    assert heard == []


def test_no_account_no_event():
    heard = _hear()
    for scope in (None, "", "  ", "\n"):
        agent_events.announce_change(scope, "inbox_changed")
        agent_events.announce_to_account(scope, "notification", {"notification": {"id": "n"}})
    assert heard == []


def test_announce_change_never_raises(monkeypatch):
    heard = _hear()

    def broken(*a, **k):
        raise RuntimeError("the port is down")

    monkeypatch.setattr(agent_events, "announce_to_account", broken)
    assert agent_events.announce_change(SCOPE, "rooms_changed") is None
    monkeypatch.undo()
    monkeypatch.setattr(agent_events, "_listeners", (heard.append,))
    monkeypatch.setattr(agent_events, "publish", broken)
    assert agent_events.announce_change(SCOPE, "rooms_changed") is None
    assert agent_events.announce_to_account(SCOPE, "notification", {}) is None

    class _Unprintable:
        def __str__(self):
            raise ValueError("no text")

    monkeypatch.undo()
    monkeypatch.setattr(agent_events, "_listeners", (heard.append,))
    assert agent_events.announce_change(_Unprintable(), "rooms_changed") is None
    assert heard == []


def test_announce_change_signature():
    params = list(inspect.signature(agent_events.announce_change).parameters.values())
    assert [(p.name, p.default) for p in params] == [
        ("user_scope_id", inspect.Parameter.empty), ("signal", inspect.Parameter.empty)]


# ── announce_to_account ─────────────────────────────────────────────────────────

def test_announce_to_account_stamps_no_chat():
    """Inside a tool call of an agent serving the same account the event is still nobody's
    chat: the account's screens, not one tab. The data is a copy of what was given."""
    heard = _hear()
    agent = SimpleNamespace(current_session_id=SESSION, _current_user_scope_id=SCOPE,
                            _run_kind="chat")
    data = {"sources": [{"text": "t"}]}
    with agent_events.producing(agent):
        agent_events.announce_to_account(SCOPE, "rag_results", data)
    [event] = heard
    assert (event.type, event.session_id, event.user_scope_id) == ("rag_results", None, SCOPE)
    assert event.data == data and event.data is not data
    assert event.run_kind == "chat", "the producing agent's own account: its stamp"


def test_an_event_for_the_producers_account_reaches_its_agent():
    """The producer serves account SCOPE (as the agent holds it, whitespace included): the
    agent's listeners hear the event, then the process's."""
    order = []
    agent = SimpleNamespace(current_session_id=SESSION, _current_user_scope_id=f"{SCOPE} ")
    agent_events.add_agent_listener(agent, lambda e: order.append(("agent", e.user_scope_id)))
    agent_events.add_event_listener(lambda e: order.append(("process", e.user_scope_id)))
    with agent_events.producing(agent):
        agent_events.announce_change(SCOPE, "rooms_changed")
    assert order == [("agent", SCOPE), ("process", SCOPE)]


def test_another_account_and_the_producer_survives_it():
    """A unit view of the producer rule: an event for another account is nobody's work (no
    room, run kind or background of the producer), and the producer is back afterwards."""
    mine, process = [], _hear()
    agent = SimpleNamespace(current_session_id=SESSION, _current_user_scope_id=SCOPE,
                            _room_turn={"room_id": "room-7"}, _run_kind="automation",
                            _background_run=True)
    agent_events.add_agent_listener(agent, mine.append)
    with agent_events.producing(agent):
        agent_events.announce_change(OTHER_SCOPE, "rooms_changed")
        agent_events.announce_file(SESSION, "after.md")
    assert [e.type for e in mine] == ["file_created"]
    assert [_stamp(e)[2:] for e in process] == [
        (None, OTHER_SCOPE, None, None, False),
        (SESSION, SCOPE, "room-7", "automation", True)]
    assert agent_events._producer.get() is None


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    import vaf.core.log_helper as log_helper
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(log_helper, "get_app_log_dir", lambda: tmp_path / "logs")
    return tmp_path


class _SignalTool:
    """Announces a change for the account its caller names, then a file of the chat: what a
    tool that invites another account into a room does."""
    name = "zz_signal_probe"
    description = "announces a change"
    parameters = {"type": "object", "properties": {"scope": {"type": "string"}}}
    secret_args = ()
    permission_level = "safe"
    admin_only = False
    channel_restrictions = ()
    identity_kwargs = ()

    def run(self, scope="", **kwargs):
        agent_events.announce_change(scope, "rooms_changed")
        agent_events.announce_file(SESSION, "after.md")
        return "announced"


def _real_agent():
    from vaf.core.agent import Agent
    agent = Agent(register_signals=False, run_kind="chat",
                  config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    agent.init_chat()
    agent._active_tools = None
    agent.tools["zz_signal_probe"] = _SignalTool()
    agent._current_user_scope_id = SCOPE
    return agent


def test_an_event_for_another_account_reaches_only_the_process(isolated):
    """A real tool call of an agent serving SCOPE announces a change for OTHER_SCOPE: the
    agent's own listeners never hear it, the process's hear it stamped with OTHER_SCOPE and
    nothing of the agent; the file the same call announces next is still the agent's."""
    agent = _real_agent()
    mine, process = [], _hear()
    agent.add_event_listener(mine.append)
    assert agent.execute_tool("zz_signal_probe", {"scope": OTHER_SCOPE}) == "announced"
    assert [e for e in mine if e.type == "rooms_changed"] == []
    assert [e.type for e in mine if e.type == "file_created"] == ["file_created"]
    [change] = [e for e in process if e.type == "rooms_changed"]
    assert _stamp(change) == ("rooms_changed", {}, None, OTHER_SCOPE, None, None, False)
    [file_event] = [e for e in process if e.type == "file_created"]
    assert (file_event.user_scope_id, file_event.run_kind) == (SCOPE, "chat")


def test_an_event_for_the_producers_account_reaches_its_agent_in_a_tool_call(isolated):
    agent = _real_agent()
    mine, process = [], _hear()
    agent.add_event_listener(mine.append)
    agent.execute_tool("zz_signal_probe", {"scope": SCOPE})
    [change] = [e for e in mine if e.type == "rooms_changed"]
    assert [e for e in process if e.type == "rooms_changed"] == [change]
    assert _stamp(change) == ("rooms_changed", {}, None, SCOPE, None, "chat", False)


# ── the port's credential invariant ─────────────────────────────────────────────

@pytest.fixture
def held(tmp_path, monkeypatch):
    import vaf.core.forget_secrets as fs
    from vaf.core import user_secrets as us
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(us, "_stores", {})
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "Zz8qqLm2xy"
    assert fs.hold_typed(SESSION, f"Mein Passwort ist {value}") == 1
    return value


def test_a_held_credential_is_hidden_in_a_notification(held):
    """A bell entry, snippets and a speaker question written inside a tool call of a chat
    that holds a credential carry it as [redacted], and their other fields as they were."""
    from vaf.core.user_notifications import append_notification
    heard = _hear()
    agent = SimpleNamespace(current_session_id=SESSION, _current_user_scope_id=SCOPE)
    with agent_events.producing(agent):
        item = append_notification(SCOPE, "thinking", f"Login {held} works", summary="ok")
        agent_events.announce_to_account(SCOPE, "rag_results",
                                         {"sources": [{"text": f"pw {held}", "score": 0.9}]})
        agent_events.announce_to_account(SCOPE, "speaker_confirm_pending", {
            "confirmId": "c1", "question": f"Said {held}?", "audioPath": "/a.wav",
            "score": 0.5})
    assert [e.type for e in heard] == ["notification", "rag_results", "speaker_confirm_pending"]
    assert all(held not in repr(e.data) for e in heard)
    note = heard[0].data["notification"]
    assert note["title"] == "Login [redacted] works"
    assert (note["id"], note["kind"], note["summary"]) == (item["id"], "thinking", "ok")
    assert heard[1].data["sources"][0]["score"] == 0.9
    assert heard[2].data["confirmId"] == "c1"


def test_another_accounts_event_is_masked_by_the_producing_chat(held):
    """An event for another account leaves the producing agent's listeners out, but not its
    chat's masking: a credential of that chat never travels to the other account."""
    heard = _hear()
    agent = SimpleNamespace(current_session_id=SESSION, _current_user_scope_id=SCOPE)
    with agent_events.producing(agent):
        agent_events.announce_to_account(OTHER_SCOPE, "notification",
                                         {"notification": {"id": "n1", "title": held}})
    [event] = heard
    assert event.user_scope_id == OTHER_SCOPE
    assert event.data == {"notification": {"id": "n1", "title": "[redacted]"}}


def test_a_late_event_is_masked_by_the_chat_of_its_call(held):
    """A worker abandoned after its deadline announces for the call's account after the agent
    moved on to another chat of another account: the data is masked by the chat of the call
    that produced it, for the agent's listeners and the process's alike. MUTATION: mask only
    in the foreign branch (the agent's current chat decides) - red."""
    mine, process = [], _hear()
    agent = SimpleNamespace(current_session_id=SESSION, _current_user_scope_id=SCOPE)
    agent_events.add_agent_listener(agent, mine.append)
    with agent_events.producing(agent):
        agent.current_session_id, agent._current_user_scope_id = "chat-z", OTHER_SCOPE
        agent_events.announce_to_account(SCOPE, "notification",
                                         {"notification": {"id": "n1", "title": f"pw {held}"}})
    assert [e.user_scope_id for e in mine] == [SCOPE], "the call's own account: its agent"
    assert [e.data for e in mine + process] == [
        {"notification": {"id": "n1", "title": "pw [redacted]"}}] * 2


def test_a_chatless_call_masks_with_the_agents_own_values(tmp_path, monkeypatch):
    """A call that started with no chat (an application's agent, which holds a typed value on
    itself) announces after the agent moved on to a chat that holds nothing: the value is
    still hidden, for the agent's listeners and the process's. MUTATION: mask with
    _hidden(agent, payload, fields[0]) again (the chat the agent serves NOW decides) - red."""
    import vaf.core.forget_secrets as fs
    from vaf.core import user_secrets as us
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(us, "_stores", {})
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "Zz8qqLm2xy"
    agent = SimpleNamespace(current_session_id=None, _current_user_scope_id=SCOPE)
    assert fs.hold_typed(None, f"Mein Passwort ist {value}", agent=agent) == 1
    mine, process = [], _hear()
    agent_events.add_agent_listener(agent, mine.append)
    with agent_events.producing(agent):
        agent.current_session_id = "chat-z"
        agent_events.announce_to_account(SCOPE, "notification",
                                         {"notification": {"id": "n1", "title": f"pw {value}"}})
    assert [e.data for e in mine + process] == [
        {"notification": {"id": "n1", "title": "pw [redacted]"}}] * 2


# ── the web functions are gone ──────────────────────────────────────────────────

_OLD = ("notify_user_signal", "notify_rooms_changed", "notify_calendar_changed",
        "notify_inbox_changed", "emit_session_unread")


def test_the_web_functions_are_gone():
    import vaf.harness.web_interface as web_interface
    for name in _OLD + ("announce_room_invitation",):
        assert not hasattr(web_interface, name), name
    assert not hasattr(web_interface.WebInterfaceManager, "emit_session_unread")
    named, invitation_defs = [], []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name) and node.id in _OLD:
                named.append(f"{rel}:{node.lineno}")
            elif isinstance(node, ast.Attribute) and node.attr in _OLD:
                named.append(f"{rel}:{node.lineno}")
            elif isinstance(node, (ast.FunctionDef, ast.alias)) and getattr(
                    node, "name", None) in _OLD:
                named.append(f"{rel}:{getattr(node, 'lineno', 0)}")
            elif isinstance(node, ast.FunctionDef) and node.name == "announce_room_invitation":
                invitation_defs.append(rel)
            elif (isinstance(node, ast.ImportFrom) and node.module == "vaf.harness.web_interface"
                  and any(a.name == "announce_room_invitation" for a in node.names)):
                named.append(f"{rel}:{node.lineno}")
    assert named == []
    assert invitation_defs == ["vaf/core/user_notifications.py"]


def test_the_invitation_lives_in_user_notifications(monkeypatch, tmp_path):
    """One security event, one bell entry for the invitee, one rooms_changed for the invitee;
    without an invitee only the security event."""
    import vaf.core.security_events as security_events
    from vaf.core import user_notifications
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    logged = []
    monkeypatch.setattr(security_events, "log_security_event",
                        lambda kind, **kw: logged.append((kind, kw)))
    heard = _hear()
    room = SimpleNamespace(room_id="room-7", manifest={"topic": "Plan"})
    invitation = {"id": "inv-1", "display": "bob", "tenant": "t"}
    user_notifications.announce_room_invitation(
        room, invitation, inviter_scope=SCOPE, invitee_scope=OTHER_SCOPE, inviter_name="alice")
    assert [k for k, _ in logged] == ["room_account_invited"]
    assert logged[0][1]["path"] == "room-7" and logged[0][1]["username"] == "alice"
    assert [(e.type, e.user_scope_id, e.session_id) for e in heard] == [
        ("notification", OTHER_SCOPE, None), ("rooms_changed", OTHER_SCOPE, None)]
    note = heard[0].data["notification"]
    assert (note["kind"], note["title"], note["room_id"], note["invitation_id"]) == (
        "room_invite", 'alice invited you into "Plan"', "room-7", "inv-1")
    assert [n["id"] for n in user_notifications.get_notifications(OTHER_SCOPE)] == [note["id"]]
    logged.clear(), heard.clear()
    user_notifications.announce_room_invitation(room, invitation, inviter_scope=SCOPE,
                                                invitee_scope=None)
    assert [k for k, _ in logged] == ["room_account_invited"] and heard == []


# ── every converted site ────────────────────────────────────────────────────────

# Per file: the module the names are imported from, and the calls with their type argument.
_SITES = {
    "vaf/api/inbox_routes.py": ("vaf", {("announce_change", "inbox_changed"): 2}),
    "vaf/api/mail_routes.py": ("vaf", {("announce_change", "inbox_changed"): 3}),
    "vaf/harness/web_server.py": ("vaf", {("announce_change", "inbox_changed"): 1,
                                       ("announce_change", "calendar_changed"): 1,
                                       ("announce_change", "rooms_changed"): 2}),
    "vaf/core/channel_message_store.py": ("vaf.core.agent_events",
                                          {("announce_change", "inbox_changed"): 1}),
    "vaf/core/headless_runner.py": ("vaf.core.agent_events",
                                    {("announce_change", "inbox_changed"): 1}),
    "vaf/core/calendar_sync.py": ("vaf.core.agent_events",
                                  {("announce_change", "calendar_changed"): 1}),
    "vaf/core/inbox.py": ("vaf.core.agent_events", {("announce_change", "rooms_changed"): 2}),
    "vaf/tools/room_tools.py": ("vaf.core.agent_events",
                                {("announce_change", "rooms_changed"): 1}),
    "vaf/core/app_link/room.py": ("vaf.core.agent_events",
                                  {("announce_change", "app_room_changed"): 1}),
    "vaf/core/user_notifications.py": ("vaf.core.agent_events",
                                       {("announce_to_account", "notification"): 1,
                                        ("announce_change", "rooms_changed"): 1}),
    "vaf/core/speaker_confirm.py": ("vaf.core.agent_events",
                                    {("announce_to_account", "speaker_confirm_pending"): 1}),
    "vaf/memory/rag.py": ("vaf.core.agent_events", {("announce_to_account", "rag_results"): 1,
                                                    ("publish", "memory_learning"): 2}),
    "vaf/core/agent.py": ("vaf.core.agent_events", {("publish", "outbound_held"): 1,
                                                    ("publish", "session_unread"): 1}),
    "vaf/core/automation.py": ("vaf.core.agent_events", {("publish", "session_unread"): 1}),
    "vaf/core/thinking_mode.py": ("vaf.core.agent_events", {("publish", "session_unread"): 2}),
}
_SESSION_TYPES = ("session_unread", "memory_learning", "outbound_held")
# The data of each payload site, keys in the order the frame always had them.
_DATA_KEYS = {
    ("vaf/core/user_notifications.py", "notification"): [["notification"]],
    ("vaf/core/speaker_confirm.py", "speaker_confirm_pending"): [
        ["confirmId", "question", "audioPath", "score"]],
    ("vaf/memory/rag.py", "rag_results"): [["sources"]],
    ("vaf/memory/rag.py", "memory_learning"): [
        ["status", "session_id", "memories_saved", "message"],
        ["status", "session_id", "message"]],
    ("vaf/core/agent.py", "outbound_held"): [[]],
    ("vaf/core/agent.py", "session_unread"): [[]],
}
_INVITERS = ("vaf/tools/room_tools.py", "vaf/cli/cmd/a2a.py", "vaf/harness/web_server.py")


def _type_arg(call):
    for index in (1, 0):
        if len(call.args) > index and isinstance(call.args[index], ast.Constant):
            return call.args[index].value
    return None


def test_every_site_converted():
    for rel, (module, expected) in _SITES.items():
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        calls, imported, session_publishes = {}, set(), []
        names = {name for name, _ in expected}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in ("announce_change", "announce_to_account"):
                    key = (name, _type_arg(node))
                    calls[key] = calls.get(key, 0) + 1
                elif name == "publish" and _type_arg(node) in _SESSION_TYPES:
                    key = (name, _type_arg(node))
                    calls[key] = calls.get(key, 0) + 1
                    session_publishes.append(node)
            elif isinstance(node, ast.ImportFrom) and node.module == module:
                imported |= {a.name for a in node.names} & names
        assert calls == expected, (rel, calls)
        assert imported == names, (rel, imported)
        for call in session_publishes:
            keywords = {k.arg for k in call.keywords}
            assert {"session_id", "user_scope_id"} <= keywords, (
                f"{rel}:{call.lineno} a chat event names its chat and account explicitly")
        for (path, event_type), shapes in _DATA_KEYS.items():
            if path != rel:
                continue
            found = []
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and _type_arg(node) == event_type
                        and len(node.args) >= 3 and isinstance(node.args[2], ast.Dict)):
                    found.append([k.value for k in node.args[2].keys])
                elif (isinstance(node, ast.Call) and _type_arg(node) == event_type
                      and len(node.args) == 2 and getattr(node.func, "id", "") == "publish"):
                    found.append([])
            assert found == shapes, (rel, event_type, found)
    for rel in _INVITERS:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        sources = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                   and any(a.name == "announce_room_invitation" for a in n.names)]
        assert sources == ["vaf.core.user_notifications"], (rel, sources)


# Per file, every announcement with the account (and for a chat event, the agent and the chat)
# it names, as source text: the account is the CALLER's, taken where the site has it.
_ACCOUNTS = {
    "vaf/api/inbox_routes.py": ["announce_change inbox_changed | user['user_scope_id']"] * 2,
    "vaf/api/mail_routes.py": ["announce_change inbox_changed | _user['user_scope_id']",
                               "announce_change inbox_changed | scope",
                               "announce_change inbox_changed | scope"],
    "vaf/harness/web_server.py": [
        "announce_change calendar_changed | scope",
        "announce_change inbox_changed | scope",
        "announce_change rooms_changed | owner_tenant(room.manifest.get('owner_scope'))",
        "announce_change rooms_changed | user_scope_id",
        "announce_room_invitation | user_scope_id | scope"],
    "vaf/core/channel_message_store.py": ["announce_change inbox_changed | scope"],
    "vaf/core/headless_runner.py": ["announce_change inbox_changed | scope"],
    "vaf/core/calendar_sync.py": ["announce_change calendar_changed | scope"],
    "vaf/core/inbox.py": ["announce_change rooms_changed | user_scope_id"] * 2,
    "vaf/tools/room_tools.py": ["announce_change rooms_changed | user_scope_id",
                                "announce_room_invitation | inviter_scope | scope"],
    "vaf/cli/cmd/a2a.py": ["announce_room_invitation | _scope() | scope"],
    "vaf/core/app_link/room.py": ["announce_change app_room_changed | scope"],
    "vaf/core/user_notifications.py": [
        "announce_change rooms_changed | str(invitee_scope)",
        "announce_to_account notification | push_user_scope_id"],
    "vaf/core/speaker_confirm.py": ["announce_to_account speaker_confirm_pending | rec['scope_id']"],
    "vaf/memory/rag.py": [
        "announce_to_account rag_results | user_scope_id",
        "publish memory_learning | agent | session_id | "
        "str(user_scope_id) if user_scope_id else None"] + [
        "publish memory_learning | agent | session_id | "
        "str(user_scope_id) if user_scope_id else None"],
    "vaf/core/agent.py": ["publish outbound_held | self | sid or None | scope",
                          "publish session_unread | self | str(sid) | scope"],
    "vaf/core/automation.py": [
        "publish session_unread | None | sid | str(task.user_scope_id or '') or None"],
    "vaf/core/thinking_mode.py": [
        "publish session_unread | None | sid | str(user_scope_id or '') or None"] * 2,
}


def _announcements(tree):
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        keywords = {k.arg: ast.unparse(k.value) for k in node.keywords}
        if name in ("announce_change", "announce_to_account"):
            out.append(f"{name} {_type_arg(node)} | {ast.unparse(node.args[0])}")
        elif name == "publish" and _type_arg(node) in _SESSION_TYPES:
            out.append(f"{name} {_type_arg(node)} | {ast.unparse(node.args[0])} | "
                       f"{keywords.get('session_id')} | {keywords.get('user_scope_id')}")
        elif name == "announce_room_invitation":
            out.append(f"{name} | {keywords.get('inviter_scope')} | "
                       f"{keywords.get('invitee_scope')}")
    return sorted(out)


def test_every_site_names_the_callers_account():
    """The account (and for a chat event its agent and chat) each site passes, as written:
    a site that drops the account, takes another one or stops calling fails here.
    MUTATION: pass None at web_server's rooms_changed, at mail_routes' discarded draft or at
    speaker_confirm; announce the notification with the raw argument instead of the local
    admin fallback; replace the a2a invitation call with a no-op; publish the compaction
    banner with no agent - red."""
    for rel, expected in _ACCOUNTS.items():
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        assert _announcements(tree) == sorted(expected), rel


def test_a_notification_without_an_account_goes_to_the_local_admin(monkeypatch, tmp_path):
    """A thinking run without an account writes into the shared bucket, which the local
    admin's browsers read: the event names that account. MUTATION: announce with the raw
    argument - red."""
    import vaf.core.config as config
    from vaf.core.user_notifications import append_notification
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: SCOPE)
    heard = _hear()
    append_notification(None, "thinking", "t")
    append_notification("  ", "thinking", "t")
    append_notification(OTHER_SCOPE, "thinking", "t")
    assert [(e.type, e.user_scope_id) for e in heard] == [
        ("notification", SCOPE), ("notification", SCOPE), ("notification", OTHER_SCOPE)]


def test_the_speaker_question_goes_to_its_account():
    """MUTATION: announce it for None - red. (Dropping the site's own scope guard changes
    nothing: the announcer refuses an empty account by itself.)"""
    from vaf.core.speaker_confirm import _emit_web_card
    heard = _hear()
    rec = {"id": "c1", "scope_id": SCOPE, "audio_path": "/a.wav", "score": 0.4}
    _emit_web_card(rec, "Bist du Alice?")
    _emit_web_card(dict(rec, scope_id=None), "Bist du Alice?")
    assert [(e.type, e.user_scope_id, e.session_id) for e in heard] == [
        ("speaker_confirm_pending", SCOPE, None)]
    assert heard[0].data == {"confirmId": "c1", "question": "Bist du Alice?",
                             "audioPath": "/a.wav", "score": 0.4}


# ── no browser-reach regression ─────────────────────────────────────────────────

@pytest.fixture
def loopless(monkeypatch):
    """A real manager in a process without a server loop, and VAF's web listener on the port."""
    import vaf.harness.web_interface as web_interface
    m = object.__new__(web_interface.WebInterfaceManager)
    m.initialized = False
    m.__init__()
    m._server_loop = None
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: m)
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    return m


def test_without_a_loop_no_account_frame_and_no_post(loopless, monkeypatch):
    """The account frames reached a browser only from the process that serves it, and still
    do: the listener hands them to push_update_to_user, which sends nothing and posts
    nothing without a loop."""
    import requests
    m = loopless
    asked = []
    real = m.push_update_to_user
    monkeypatch.setattr(m, "push_update_to_user",
                        lambda uid, data: (asked.append((uid, data["type"])), real(uid, data)))
    monkeypatch.setattr(m, "broadcast_to_user",
                        lambda *a, **k: pytest.fail("an account frame was broadcast"))
    monkeypatch.setattr(m, "_http_fallback_push",
                        lambda data: pytest.fail("an account frame was posted"))
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("an account frame was posted"))
    monkeypatch.setattr(requests.Session, "post",
                        lambda *a, **k: pytest.fail("an account frame was posted"))
    for signal in sorted(agent_events.CHANGE_SIGNALS):
        agent_events.announce_change(SCOPE, signal)
    for t, data in (("notification", {"notification": {"id": "n"}}),
                    ("speaker_confirm_pending", {"confirmId": "c"}),
                    ("rag_results", {"sources": []})):
        agent_events.announce_to_account(SCOPE, t, data)
    assert [t for _, t in asked] == sorted(agent_events.CHANGE_SIGNALS) + [
        "notification", "speaker_confirm_pending", "rag_results"]
    assert {uid for uid, _ in asked} == {SCOPE}


def test_memory_learning_without_a_loop_uses_the_fallback(loopless, monkeypatch):
    """The learning banner of a CLI lane posts to the server, as it did."""
    m = loopless
    posted = []
    monkeypatch.setattr(m, "_http_fallback_push", lambda data: posted.append(data))
    monkeypatch.setattr(m, "push_update_to_user",
                        lambda *a, **k: pytest.fail("the banner went to the account"))
    monkeypatch.setattr(m, "room_route_for_session", lambda sid: None)
    agent_events.publish(None, "memory_learning", {"status": "started", "session_id": SESSION,
                                                   "message": "m"},
                         session_id=SESSION, user_scope_id=SCOPE)
    assert posted == [{"type": "memory_learning", "status": "started", "session_id": SESSION,
                       "message": "m", "sessionId": SESSION}]


# ── the module's text ───────────────────────────────────────────────────────────

def test_the_module_docstring_fits_its_lines():
    """MUTATION: join the wrapped docstring line again (the module's, or announce_file's)
    - red."""
    doc = ast.get_docstring(ast.parse((ROOT / "vaf/core/agent_events.py").read_text(
        encoding="utf-8")), clean=False)
    assert [line for line in doc.splitlines() if len(line) > 100] == []
    # And every docstring and line of the module, the announcers' included.
    text = (ROOT / "vaf/core/agent_events.py").read_text(encoding="utf-8")
    assert [n for n, line in enumerate(text.splitlines(), 1) if len(line) > 100] == []
