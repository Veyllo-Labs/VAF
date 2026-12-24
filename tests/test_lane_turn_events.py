# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The turns of VAF's terminal, an automation's result and a thinking pass's messages on the
event port (vaf/core/agent_events.py, "a chat turn").

The terminal (`_process_agent_message`: the prompt interfaces and the in-process terminal app)
publishes its turn state, its text, its end and its context figures for the turn's chat; the
automation and thinking lanes publish their standalone bubbles for the chat they stored them
in. VAF's web interface is one listener and turns each event into the frame those lanes used
to send themselves, byte for byte, through a real manager with sockets that keep the raw text
(the `web` fixture of test_agent_events_web_sink.py). The three stats frames of the terminal
are the runner's now (one builder, `agent_events.context_stats`).
"""
import ast
import contextvars
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.harness.web_interface as web_interface
from test_agent_events_web_sink import ALICE, BOB, CHAT_A, CHAT_B, _take, web  # noqa: F401
from test_proactive_bubbles_stand_alone import _emit_sites
from test_tui_agent_bridge import FakeWeb, quiet_run_module  # noqa: F401  (fixture)
from vaf.core import agent_events
from vaf.core.agent_events import AgentEvent
from vaf.core.session import SessionManager, TurnStatus
from vaf.markers import ASYNC_ACK

ROOT = Path(__file__).resolve().parents[1]
RUN_PY = ROOT / "vaf" / "cli" / "cmd" / "run.py"
AUTOMATION_PY = ROOT / "vaf" / "core" / "automation.py"
THINKING_PY = ROOT / "vaf" / "core" / "thinking_mode.py"
OWN_CHAT = "web-chat-own"
_USAGE = {"input_tokens": 12, "output_tokens": 7}
_STATS = {"used": 300, "total": 1000, "percent": 30.0, "api": True, "input_tokens": 12,
          "output_tokens": 7}


def _tree(path: Path):
    return ast.parse(path.read_bytes().decode("utf-8"))


# ── no direct call left ─────────────────────────────────────────────────────────

def _web_imports(tree) -> list:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in (
                "vaf.harness.web_interface", "vaf.harness.web_server"):
            out.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module == "vaf.harness" and any(
                a.name in ("web_interface", "web_server") for a in node.names):
            out.append(node.lineno)
        elif isinstance(node, ast.Import) and any(
                a.name in ("vaf.harness.web_interface", "vaf.harness.web_server")
                for a in node.names):
            out.append(node.lineno)
    return out


def _getter_calls(tree) -> set:
    """The attribute names called on `get_web_interface()` or on a variable assigned from it."""
    def is_getter(node):
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "get_web_interface")

    instances = {t.id for node in ast.walk(tree) if isinstance(node, ast.Assign)
                 and is_getter(node.value) for t in node.targets if isinstance(t, ast.Name)}
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            target = node.func.value
            if is_getter(target) or (isinstance(target, ast.Name) and target.id in instances):
                names.add(node.func.attr)
    return names


def test_the_lanes_call_no_web_module():
    """The automation and thinking lanes import nothing of the web interface, and the terminal
    calls its getter only for what moves later: the agent's registration and the session
    list (its log lines are narration on the event port). MUTATION: put `get_web_interface().emit_stats(stats)` back into run.py,
    or the web import back into thinking_mode.py - red."""
    for path in (AUTOMATION_PY, THINKING_PY):
        tree = _tree(path)
        assert _web_imports(tree) == [], path.name
        assert "get_web_interface" not in {n.id for n in ast.walk(tree)
                                           if isinstance(n, ast.Name)}, path.name
    assert _getter_calls(_tree(RUN_PY)) == {"register_agent", "push_update_to_user"}


def _publishes(tree) -> list:
    """(event type, call) of every `agent_events.publish(...)` / `publish(...)` in a tree."""
    out = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and ((isinstance(node.func, ast.Attribute) and node.func.attr == "publish")
                     or (isinstance(node.func, ast.Name) and node.func.id == "publish"))):
            out.append((node.args[1].value, node))
    return out


def _function(tree, name):
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def test_the_terminal_turn_takes_nothing_back():
    """What the terminal's turn publishes, and nothing that erases text the person already
    saw: no `clear_last_assistant`, and every publish names its chat. MUTATION: publish a
    `clear_last_assistant` in the except path, or drop `session_id=` from one publish - red."""
    turn = _function(_tree(RUN_PY), "_process_agent_message")
    sites = _publishes(turn)
    assert sorted(t for t, _ in sites) == sorted(
        ["status_update", "agent_message_update", "agent_message_update",
         "agent_message_update", "status_update", "message_complete", "stats",
         "status_update", "message_complete"])
    for event_type, call in sites:
        assert "session_id" in {k.arg for k in call.keywords}, (event_type, call.lineno)


# ── the terminal's turn ─────────────────────────────────────────────────────────

class _Agent:
    """A scripted agent whose own chat differs from the turn's, as the terminal's agent does
    after `session <id>` switched the chat the turns run in."""

    def __init__(self, chunks=("Hallo", " Welt."), result=None, raises=None):
        self.chunks = chunks
        self.result = "".join(chunks) if result is None else result
        self.raises = raises
        self.current_session_id = OWN_CHAT
        self._current_user_scope_id = ALICE
        self.last_turn = TurnStatus()
        self.api_backend = SimpleNamespace(last_request_usage=dict(_USAGE))

    def chat_step(self, user_input, stream_callback=None, **kwargs):
        for chunk in self.chunks:
            stream_callback(chunk)
        if self.raises:
            raise self.raises
        return self.result

    def get_token_usage(self):
        return 300, 1000


class _Session:
    id = CHAT_A
    metadata = {}

    def __init__(self):
        self.messages = []

    def add_message(self, role, content, **kwargs):
        self.messages.append((role, content))


_TUI = SimpleNamespace(console=SimpleNamespace(print=lambda *a, **k: None),
                       spinner=lambda *a, **k: __import__("contextlib").nullcontext(),
                       newline=lambda: None, error=lambda *a, **k: None, primary="cyan")


@pytest.fixture
def heard(monkeypatch):
    events = []
    monkeypatch.setattr(agent_events, "_listeners", (events.append,))
    return events


def _turn(agent, session=None):
    import vaf.cli.cmd.run as run_mod
    session = session or _Session()
    run_mod._process_agent_message(agent, "Hallo?", _TUI, session)
    return session


def _rows(events):
    return [(e.type, e.data, e.session_id, e.user_scope_id) for e in events]


def test_the_terminal_turn_publishes_its_frames(quiet_run_module, heard):
    """One turn, two chunks: the turn state, one update per chunk with the text so far, the
    end with the stored copy and the runner's context figures, each for the turn's chat and
    the agent's account. MUTATION: drop `session_id=` from the stream publish (the agent's own
    chat differs here), or publish `message_complete` before the idle state - red."""
    session = _turn(_Agent())
    stored = session.messages[-1][1]
    assert stored == "Hallo Welt."
    assert _rows(heard) == [
        ("status_update", {"status": "thinking"}, CHAT_A, ALICE),
        ("agent_message_update", {"role": "assistant", "content": "Hallo"}, CHAT_A, ALICE),
        ("agent_message_update", {"role": "assistant", "content": "Hallo Welt."}, CHAT_A, ALICE),
        ("status_update", {"status": "idle"}, CHAT_A, ALICE),
        ("message_complete", {"content": stored}, CHAT_A, ALICE),
        ("stats", {"stats": _STATS}, CHAT_A, ALICE),
    ]
    assert not any(e.background for e in heard)


def test_an_async_ack_is_published(quiet_run_module, heard):
    """A delegation's acknowledgement is not streamed by the engine; the terminal publishes it
    as the turn's text. MUTATION: delete the ack publish - red."""
    _turn(_Agent(chunks=(), result=f"{ASYNC_ACK}Ich habe den Auftrag gestartet."))
    assert [(t, d) for t, d, _, _ in _rows(heard) if t == "agent_message_update"] == [
        ("agent_message_update", {"role": "assistant",
                                  "content": "Ich habe den Auftrag gestartet."})]


def test_a_failed_terminal_turn_closes_with_an_empty_completion(quiet_run_module, heard):
    """A turn whose `chat_step` raises still ends in the browser: idle, then an empty
    completion, and no stats. MUTATION: delete the except path's `message_complete` - red."""
    _turn(_Agent(chunks=("Teil",), raises=RuntimeError("model gone")))
    assert _rows(heard) == [
        ("status_update", {"status": "thinking"}, CHAT_A, ALICE),
        ("agent_message_update", {"role": "assistant", "content": "Teil"}, CHAT_A, ALICE),
        ("status_update", {"status": "idle"}, CHAT_A, ALICE),
        ("message_complete", {"content": ""}, CHAT_A, ALICE),
    ]


_TYPED = "Qx7#tiger-Long99"


@pytest.fixture
def typed(monkeypatch):
    """A password typed in the turn's chat, which the masking hides once it is whole."""
    from vaf.core import forget_secrets as fs
    monkeypatch.setattr(fs, "_held_by_session", {})
    fs.hold_typed(CHAT_A, f"pw: {_TYPED}")


def _updates(events):
    return [e.data["content"] for e in events if e.type == "agent_message_update"]


def test_the_terminal_stream_never_shows_the_start_of_a_typed_password(
        quiet_run_module, heard, typed):
    """A reply that ends in the first characters of a password typed in the chat holds them
    back until the next chunk shows the value, which the masking hides whole; what was shown
    is never taken back. MUTATION: publish the whole text per chunk again - `Qx7` reaches a
    listener."""
    _turn(_Agent(chunks=("Dein Passwort ist Qx7", _TYPED[3:] + " und gespeichert.")))
    shown = _updates(heard)
    assert shown == ["Dein Passwort ist ", "Dein Passwort ist [redacted] und gespeichert."]
    assert not [s for s in shown if "Qx7" in s]


def test_the_end_of_the_stream_shows_what_it_held_back(quiet_run_module, heard, typed):
    """A stream that ends on a held start shows it once the turn's stream is over, as the
    runner's last update does: the bubble is never left shorter than the reply. MUTATION:
    drop `_publish_rest` after `chat_step` - red."""
    _turn(_Agent(chunks=("Fertig, Q",)))
    assert _updates(heard) == ["Fertig, ", "Fertig, Q"]
    assert [e.type for e in heard].index("status_update", 1) > len(_updates(heard))


def test_a_closing_file_link_does_not_open_the_hold(quiet_run_module, heard, typed):
    """VAF's own file link closes in the chunk that also starts the password: the browser's
    copy gets shorter there (the link becomes its path), so the cut is taken on the reply as
    streamed, which only grows. MUTATION: take the cut on the browser's copy again - the
    start of the password reaches a listener."""
    from vaf.core.terminal_text import file_link
    link = file_link("/home/user/VAF_Projects/report.md")
    opening, closing = link[:link.index("[/link]")], link[link.index("[/link]"):]
    _turn(_Agent(chunks=(f"Siehe {opening}", f"{closing} - Passwort ist Qx7#ti",
                         "ger-Long99 fertig.")))
    shown = _updates(heard)
    assert not [s for s in shown if "Qx7" in s], shown
    assert shown[-1] == ("Siehe /home/user/VAF_Projects/report.md - Passwort ist [redacted] "
                         "fertig.")


class _HeldMidTurn(_Agent):
    """The person's password becomes known to the chat between two chunks (a credential
    phrase handled mid-turn), after its first characters were already shown."""

    def chat_step(self, user_input, stream_callback=None, **kwargs):
        from vaf.core import forget_secrets as fs
        stream_callback("Schluessel: Qx7")
        fs.hold_typed(CHAT_A, f"pw: {_TYPED}")
        stream_callback("#ti")
        stream_callback("ger-Long99 ok.")
        return "Schluessel: " + _TYPED + " ok."


def test_what_the_terminal_showed_is_never_taken_back(quiet_run_module, heard, monkeypatch):
    """An update never shows less than the one before it, also when a start becomes held
    after it was shown. MUTATION: pass 0 instead of the shown length - red."""
    from vaf.core import forget_secrets as fs
    monkeypatch.setattr(fs, "_held_by_session", {})
    _turn(_HeldMidTurn())
    shown = _updates(heard)
    assert shown[:2] == ["Schluessel: Qx7", "Schluessel: Qx7"], shown
    assert all(len(a) <= len(b) for a, b in zip(shown, shown[1:])), shown


def test_a_terminal_turn_without_a_chat_reaches_no_connection(web, quiet_run_module):
    """A turn with no chat (the session could not be opened) names none: its text, its state
    and its end go to nobody, where the old direct calls sent the state and the end to every
    connection. MUTATION: let the listener send a chatless `status_update` - red."""
    _turn(_Agent(), session=SimpleNamespace(id=None, metadata={}, add_message=lambda *a, **k: (
        _ for _ in ()).throw(RuntimeError("no chat"))))
    assert all(v == [] for v in _take(web).values())


def _old_turn_frames(m, stored):
    """The direct calls the terminal made for the same turn before it published."""
    m.update_status("thinking", session_id=CHAT_A)
    m.emit_agent_message("assistant", "Hallo", session_id=CHAT_A)
    m.emit_agent_message("assistant", "Hallo Welt.", session_id=CHAT_A)
    m.update_status("idle", session_id=CHAT_A)
    m.emit_message_complete(stored, session_id=CHAT_A)
    m.emit_stats(dict(_STATS), session_id=CHAT_A)


def _in_turn(call):
    def run():
        from vaf.core.subagent_ipc import set_current_turn_id
        set_current_turn_id("turn-9")
        call()
    return lambda: contextvars.copy_context().run(run)


def test_the_terminal_frames_are_the_old_ones(web, quiet_run_module, monkeypatch):
    """The REAL turn through the real web listener: every socket receives what the old direct
    calls sent (type, fields and their order, `sessionId`, `turnId`, the owner lane of
    `message_complete`), and the status ends where it ended. The stats frame is the old call
    with the runner's figures (the turn-end fix). MUTATION: map `status_update` to `log` in the
    listener, or publish `role` "agent" - red."""
    monkeypatch.setattr(web, "_session_owner_scope", lambda sid: ALICE)
    stored = "Hallo Welt."
    for wrap in (lambda f: f, _in_turn):
        wrap(lambda: _old_turn_frames(web, stored))()
        before = _take(web)
        old_status = web.latest_state["status"]
        web.latest_state["status"] = "unknown"
        wrap(lambda: _turn(_Agent()))()
        after = _take(web)
        assert before["a"] and before["a2"], "the old calls reached nobody: the case proves nothing"
        assert after == before, (before, after)
        assert web.latest_state["status"] == old_status == "idle"
    status = [json.loads(raw) for raw in before["a"] if '"status_update"' in raw]
    assert status[0] == {"type": "status_update", "status": "thinking", "sessionId": CHAT_A}


# ── stats: one builder ──────────────────────────────────────────────────────────

def _stats_dicts(tree) -> list:
    keys = {"used", "total", "percent", "api"}
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Dict)
            and keys <= {k.value for k in n.keys if isinstance(k, ast.Constant)}]


def test_context_stats_has_one_home():
    """`context_stats` is defined once, in the port, and no host builds the dict by hand.
    MUTATION: paste a stats dict back into run.py - red."""
    homes = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        tree = _tree(path)
        homes += [path.relative_to(ROOT).as_posix() for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name.lstrip("_") == "context_stats"]
        if path.name in ("run.py", "headless_runner.py"):
            assert _stats_dicts(tree) == [], path
    assert homes == ["vaf/core/agent_events.py"]


@pytest.mark.parametrize("agent, request_tokens, expected", [
    (SimpleNamespace(get_token_usage=lambda: (5, 0)), True,
     {"used": 5, "total": 0, "percent": 0.0, "api": False, "input_tokens": 0,
      "output_tokens": 0}),
    (SimpleNamespace(get_token_usage=lambda: (1, 3), api_backend=None), True,
     {"used": 1, "total": 3, "percent": 33.3, "api": False, "input_tokens": 0,
      "output_tokens": 0}),
    (SimpleNamespace(get_token_usage=lambda: (1, 3),
                     api_backend=SimpleNamespace(last_request_usage={})), True,
     {"used": 1, "total": 3, "percent": 33.3, "api": True, "input_tokens": 0,
      "output_tokens": 0}),
    (SimpleNamespace(get_token_usage=lambda: (1, 3),
                     api_backend=SimpleNamespace(last_request_usage={"input_tokens": "4"})),
     True, {"used": 1, "total": 3, "percent": 33.3, "api": True, "input_tokens": 4,
            "output_tokens": 0}),
    (SimpleNamespace(get_token_usage=lambda: (1, 3), api_backend=SimpleNamespace()), False,
     {"used": 1, "total": 3, "percent": 33.3, "api": True}),
], ids=["no-backend-attribute", "no-backend", "empty-usage", "partial-usage",
        "no-usage-without-tokens"])
def test_context_stats_edges(agent, request_tokens, expected):
    """The edges of the runner's builder, unchanged by its move: no backend, an empty or
    partial usage, a zero context size, and no usage read without the request's tokens.
    MUTATION: read `usage["input_tokens"]` without its default, or divide by a zero total -
    red."""
    assert agent_events.context_stats(agent, request_tokens=request_tokens) == expected


@pytest.mark.parametrize("agent", [
    SimpleNamespace(get_token_usage=lambda: 1 / 0, api_backend=None),
    SimpleNamespace(get_token_usage=lambda: (1, 3), api_backend=SimpleNamespace()),
], ids=["usage-raises", "backend-without-usage"])
def test_context_stats_raises_what_the_agent_raises(agent):
    """Every caller sends nothing then (the runner's and the terminal's sites are inside a
    try). MUTATION: swallow the error and return a dict - red."""
    with pytest.raises((ZeroDivisionError, AttributeError)):
        agent_events.context_stats(agent)


def test_terminal_stats_are_the_runners(quiet_run_module, heard):
    """The three terminal sites send the runner's figures: the turn end `context_stats(agent)`
    (a percentage, not a fraction), the prompt and the classic lane without the request's
    tokens, the percentage in API mode too, an `api` bool that serializes, and the classic
    frame only for the agent's own chat, never with its stamp cleared. MUTATION: send `percent`
    as a fraction at the turn end, send `session_id=None, user_scope_id=None` with the classic
    frame, or drop its chat condition - red."""
    _turn(_Agent())
    end = [e.data["stats"] for e in heard if e.type == "stats"]
    assert end == [_STATS] and json.dumps(end[0])

    api = _Agent()
    pre = agent_events.context_stats(api, request_tokens=False)
    assert pre == {"used": 300, "total": 1000, "percent": 30.0, "api": True}
    assert json.dumps(pre)

    tree = _tree(RUN_PY)
    modern = _function(tree, "_run_modern")
    classic = _function(tree, "_run_classic")
    for scope, condition in ((modern, "current_session"), (classic, "current_session_id")):
        assigned = [n for n in ast.walk(scope) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "stats" for t in n.targets)]
        assert [ast.unparse(n.value) for n in assigned] == [
            "agent_events.context_stats(agent, request_tokens=False)"]
        sites = [call for t, call in _publishes(scope) if t == "stats"]
        assert len(sites) == 1
        assert ast.unparse(sites[0].args[2]) == "{'stats': stats}"
        guards = [n for n in ast.walk(scope) if isinstance(n, ast.If)
                  and condition in ast.unparse(n.test)
                  and any(c is sites[0] for c in ast.walk(n))]
        assert guards, f"{scope.name}: the stats frame is not limited to a chat"
    modern_kw = {k.arg: ast.unparse(k.value) for k in
                 [c for t, c in _publishes(modern) if t == "stats"][0].keywords}
    assert modern_kw == {"session_id": "current_session.id"}
    classic_kw = [c for t, c in _publishes(classic) if t == "stats"][0].keywords
    assert classic_kw == [], "the classic frame carries the agent's own chat and account"


# ── an automation's result ──────────────────────────────────────────────────────

class _Store:
    """The session store as the result delivery uses it, recording into `order`. Its rows
    go through the real owner rule (`SessionManager.newest_web_chat` and the
    `list_conversations` it asks, whose `where` this `list` applies before the limit, as
    the real one does); a store's own `list` narrows by account first, this one hands
    every row over, as `list(None)` does."""

    newest_web_chat = SessionManager.newest_web_chat
    list_conversations = SessionManager.list_conversations

    def __init__(self, order, sessions=(), refuse=False):
        self.order, self.sessions, self.refuse = order, list(sessions), refuse

    def __call__(self, *a, **k):
        return self

    def list(self, limit=10, user_scope_id=None, where=None):
        rows = [r for r in self.sessions
                if where is None or where(r.get("id") or "", r.get("metadata") or {})]
        return rows[:limit]

    def new(self, name=None, user_scope_id=None, **k):
        return SimpleNamespace(id="chat-created", name=name,
                               metadata={"user_scope_id": user_scope_id})

    def save(self, session, **k):
        self.order.append(("created", session.metadata.get("user_scope_id"),
                           session.metadata.get("source")))

    def append_background_message(self, sid, content, kind=None, only_if=None):
        # A writer's own owner check is asked as the real store asks it, with the chat as
        # loaded: a row of `sessions` carries its metadata, any other chat is a web chat of
        # Alice, the account every case here writes for.
        if only_if is not None:
            meta = next((r.get("metadata") or {} for r in self.sessions if r.get("id") == sid),
                        {"user_scope_id": ALICE})
            if not only_if(SimpleNamespace(id=sid, metadata=meta)):
                self.order.append(("refused", sid))
                return None
        self.order.append(("stored", sid, content, kind))
        return None if self.refuse else object()


def _quiet_delivery(monkeypatch):
    monkeypatch.setattr("vaf.core.messaging_connections.send_to_main_messenger",
                        lambda *a, **k: (False, ""))
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda *a, **k: {})


def _record(monkeypatch, order):
    monkeypatch.setattr(agent_events, "_listeners", (
        lambda e: order.append((e.type, e.session_id, e.user_scope_id, e.data)),))


_TASK = SimpleNamespace(name="Report", user_scope_id=ALICE)
_RESULT = "✅ **Automation: Report**\n\nFertig."


def test_an_automation_result_is_stored_then_published(monkeypatch):
    """Stored first, then the bubble for that chat and the task's account, then the unread
    mark. MUTATION: publish before `append_background_message`, or drop `kind` - red."""
    import vaf.core.automation as auto
    import vaf.core.session as session_mod
    order = []
    monkeypatch.setattr(session_mod, "SessionManager", _Store(order))
    monkeypatch.setattr(agent_events, "_chat_in_view_resolver", lambda scope: "chat-1")
    _quiet_delivery(monkeypatch)
    _record(monkeypatch, order)
    assert auto._push_result_to_web_ui(_TASK, "success", "Fertig.") is True
    assert order == [
        ("stored", "chat-1", _RESULT, "automation"),
        ("agent_message_append", "chat-1", ALICE,
         {"role": "assistant", "content": _RESULT, "kind": "automation"}),
        ("session_unread", "chat-1", ALICE, {}),
    ]


_MINE = [{"id": "newest", "metadata": {"user_scope_id": ALICE}}]


@pytest.mark.parametrize("resolver, sessions, chat", [
    (lambda scope: " chat-x " if scope == ALICE else None, _MINE, "chat-x"),
    (lambda scope: None, _MINE, "newest"),
    (lambda scope: "", _MINE, "newest"),
    (lambda scope: 1 / 0, _MINE, "newest"),
    (None, _MINE, "newest"),
    (None, [{"id": "tg", "metadata": {"source": "telegram", "user_scope_id": ALICE}}],
     "chat-created"),
], ids=["answer", "none", "empty", "raises", "no-resolver", "no-web-chat"])
def test_the_result_goes_to_the_chat_in_view(monkeypatch, resolver, sessions, chat):
    """The attached UI's chat for the task's account; else the newest web chat; else a new
    one. MUTATION: let `chat_in_view` re-raise, or skip the strip - red."""
    import vaf.core.automation as auto
    import vaf.core.session as session_mod
    order = []
    monkeypatch.setattr(session_mod, "SessionManager", _Store(order, sessions))
    monkeypatch.setattr(agent_events, "_chat_in_view_resolver", resolver)
    _quiet_delivery(monkeypatch)
    _record(monkeypatch, order)
    assert auto._push_result_to_web_ui(_TASK, "success", "Fertig.") is True
    assert [row[1] for row in order if row[0] == "stored"] == [chat]
    assert [row[1] for row in order if row[0] == "agent_message_append"] == [chat]


@pytest.fixture
def disk_store(monkeypatch, tmp_path):
    """A real session store in a scratch folder, the local admin named, and no attached UI:
    the result and the question fall back to the store."""
    import os

    import vaf.core.session as session_mod
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: ADMIN)
    monkeypatch.setattr(agent_events, "_chat_in_view_resolver", None)
    store = SessionManager(storage_dir=str(tmp_path / "sessions"))
    monkeypatch.setattr(session_mod, "SessionManager", lambda *a, **k: store)
    _quiet_delivery(monkeypatch)

    def chat(scope, age):
        session = store.new(user_scope_id=scope)
        path = store.save(session, sync_state=False)
        os.utime(path, (1_700_000_000 - age, 1_700_000_000 - age))
        return session.id
    return store, chat


def _owner_of(store, sid):
    return store.load(sid).metadata.get("user_scope_id")


def test_a_root_result_goes_to_the_admins_own_chat(disk_store):
    """A root task (no account) with another account's chat newest on disk: the result lands
    in the local admin's own chat, a legacy one included, never in Bob's; the thinking lane's
    question too. Two layers hold it, each enough alone: `list()` is asked with the local
    admin's account, and the owner filter skips Bob's row. MUTATION: drop both in
    `newest_web_chat`, or read the thinking fallback without the owner rule - red."""
    import vaf.core.automation as auto
    import vaf.core.thinking_mode as tm
    store, chat = disk_store
    legacy = chat(None, age=50)
    bobs = chat(BOB, age=10)
    assert tm._latest_web_session_id(None) == legacy
    assert tm.emit_message_to_web_ui(None, "Soll ich?") == legacy
    task = SimpleNamespace(name="Report", user_scope_id=None)
    assert auto._push_result_to_web_ui(task, "success", "Fertig.") is True
    assert [m.content for m in store.load(legacy).messages] == ["Soll ich?", _RESULT]
    assert store.load(bobs).messages == []


def test_a_tenant_never_writes_into_the_admins_legacy_chat(disk_store):
    """Bob's task when the only web chat is the admin's legacy one: Bob's question finds no
    chat, his result gets a new chat of his, and his next question goes there.
    MUTATION: drop the owner filter of `newest_web_chat` - red."""
    import vaf.core.automation as auto
    import vaf.core.thinking_mode as tm
    store, chat = disk_store
    legacy = chat(None, age=10)
    assert tm._latest_web_session_id(BOB) is None
    assert tm.emit_message_to_web_ui(BOB, "Soll ich?") is None
    task = SimpleNamespace(name="Report", user_scope_id=BOB)
    assert auto._push_result_to_web_ui(task, "success", "Fertig.") is True
    assert store.load(legacy).messages == []
    created = tm._latest_web_session_id(BOB)
    assert created and created != legacy and _owner_of(store, created) == BOB
    assert store.load(created).metadata.get("source") == "automation_result"
    assert [m.content for m in store.load(created).messages][-1].endswith("Fertig.")
    assert tm.emit_message_to_web_ui(BOB, "Soll ich?") == created
    assert store.load(legacy).messages == []


def test_the_new_automation_chat_is_named_after_the_task(disk_store):
    """An account without a web chat gets one for the result, and the sidebar names it after
    the task (the person's own text, stripped) rather than by a timestamp; owner and source
    as before. A task without a name keeps the default name. MUTATION: drop `name=` from the
    `new` call in `_push_result_to_web_ui` - red."""
    import vaf.core.automation as auto
    import vaf.core.thinking_mode as tm
    store, _chat = disk_store
    task = SimpleNamespace(name="  Wetterbericht ", user_scope_id=BOB)
    assert auto._push_result_to_web_ui(task, "success", "Fertig.") is True
    created = tm._latest_web_session_id(BOB)
    session = store.load(created)
    assert session.name == "Wetterbericht"
    assert session.metadata.get("user_scope_id") == BOB
    assert session.metadata.get("source") == "automation_result"

    nameless = SimpleNamespace(name="  ", user_scope_id=ALICE)
    assert auto._push_result_to_web_ui(nameless, "success", "Fertig.") is True
    assert store.load(tm._latest_web_session_id(ALICE)).name.startswith("Session ")


def test_chat_in_view_asks_the_resolver_with_the_account_as_text(monkeypatch):
    asked = []
    monkeypatch.setattr(agent_events, "_chat_in_view_resolver",
                        lambda scope: asked.append(scope) or "c")
    assert agent_events.chat_in_view(None) == "c"
    assert agent_events.chat_in_view(ALICE) == "c"
    assert asked == ["", ALICE]
    agent_events.set_chat_in_view_resolver(None)
    assert agent_events.chat_in_view(ALICE) is None


def test_the_web_interface_registers_its_resolver():
    """Importing the web module names the chat in view. MUTATION: remove the registration -
    red."""
    assert agent_events._chat_in_view_resolver is web_interface._chat_in_view


ADMIN = "ab12cd34-0000-4000-8000-0000000000ad"


def _viewing(rows):
    """A manager whose connections are `rows` of (user, chat, chat owner, subscribed at)."""
    socks = [object() for _ in rows]
    owners = {chat: owner for _, chat, owner, _ in rows}
    return SimpleNamespace(
        connection_sessions={s: row[1] for s, row in zip(socks, rows)},
        connection_users={s: row[0] for s, row in zip(socks, rows) if row[0]},
        connection_subscribed={s: row[3] for s, row in zip(socks, rows)},
        _session_owner_scope=owners.get)


# Alice's first socket switched to chat-7 last; the dict still lists it first.
_ROWS = [(ALICE, "chat-7", ALICE, 7), (BOB, "chat-2", BOB, 2), (ALICE, "chat-3", ALICE, 3),
         (None, "chat-4", ADMIN, 4), (ADMIN, "chat-5", BOB, 5), (ALICE, "chat-6", BOB, 6)]


@pytest.mark.parametrize("rows, scope, chat", [
    (_ROWS, ALICE, "chat-7"),
    (_ROWS, BOB, "chat-2"),
    (_ROWS, ADMIN, "chat-4"),
    (_ROWS, "", "chat-4"),
    (_ROWS, "ab12cd34-0000-4000-8000-0000000000ff", None),
    ([(ADMIN, "chat-5", BOB, 1)], ADMIN, None),
    ([(ALICE, "chat-6", BOB, 1)], ALICE, None),
    ([(ALICE, "chat-9", None, 1)], ALICE, None),
], ids=["newest-subscription", "own-connection-only", "admin-own-chat", "no-account-is-admin",
        "unknown", "admin-viewing-another-accounts-chat", "foreign-chat", "unprovable-owner"])
def test_chat_in_view_is_per_account(monkeypatch, rows, scope, chat):
    """Among the account's connections whose chat the account owns, the one subscribed last;
    a missing account, user or owner is the local admin's. An admin who has another account's
    chat open does not get a result written there. MUTATION: drop the owner check, drop the
    user check, or rank by the dict's order instead of the subscription - red."""
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: ADMIN)
    manager = _viewing(rows)
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: manager)
    assert web_interface._chat_in_view(scope) == chat
    manager.connection_sessions = {}
    assert web_interface._chat_in_view(scope) is None


def test_a_new_subscription_is_the_newest(monkeypatch):
    """The real manager: a socket that switches chats ranks by that switch, not by when it
    connected. MUTATION: stop recording the subscription in `subscribe_to_session` - red."""
    m = object.__new__(web_interface.WebInterfaceManager)
    m.initialized = False
    m.__init__()
    first, second = object(), object()
    for sock, chat in ((first, "chat-1"), (second, "chat-2"), (first, "chat-3")):
        m.subscribe_to_session(sock, chat)
        m.set_connection_user(sock, ALICE)
    monkeypatch.setattr(m, "_session_owner_scope", lambda sid: ALICE)
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: m)
    assert web_interface._chat_in_view(ALICE) == "chat-3"
    m.disconnect(first)
    assert web_interface._chat_in_view(ALICE) == "chat-2"
    assert first not in m.connection_subscribed


# ── a thinking pass's question and reminder ─────────────────────────────────────

def test_thinking_messages_are_published(monkeypatch):
    """The question and the web reminder are published for the chat they were stored in,
    after they were stored, with `kind` thinking and nudge. MUTATION: drop `kind` from the
    thinking publish, or publish before the append - red."""
    import vaf.core.messaging_connections as mc
    import vaf.core.session as session_mod
    import vaf.core.thinking_mode as tm
    order = []
    monkeypatch.setattr(session_mod, "SessionManager", _Store(order))
    monkeypatch.setattr(mc, "send_to_main_messenger", lambda *a, **k: (False, ""))
    _record(monkeypatch, order)
    assert tm.emit_message_to_web_ui(ALICE, "Soll ich?", session_id="chat-q") == "chat-q"
    assert tm._send_nudge(ALICE, "alice", "Alice", session_id="chat-q") is True
    nudge = order[3][2]
    assert nudge
    assert order == [
        ("stored", "chat-q", "Soll ich?", "thinking"),
        ("agent_message_append", "chat-q", ALICE,
         {"role": "assistant", "content": "Soll ich?", "kind": "thinking"}),
        ("session_unread", "chat-q", ALICE, {}),
        ("stored", "chat-q", nudge, "nudge"),
        ("agent_message_append", "chat-q", ALICE,
         {"role": "assistant", "content": nudge, "kind": "nudge"}),
        ("session_unread", "chat-q", ALICE, {}),
    ]


def _bubble_cases(m, monkeypatch):
    """(the old direct calls, the real lane that replaces them), one per proactive bubble."""
    import vaf.core.automation as auto
    import vaf.core.thinking_mode as tm

    def unread(sid):
        m.push_update({"type": "session_unread", "sessionId": sid})

    def old(content, sid, kind):
        def run():
            m.emit_agent_message_append(content, session_id=sid, kind=kind)
            unread(sid)
        return run

    monkeypatch.setattr("vaf.core.vocab.pick", lambda *a, **k: "Hey?")
    return [
        # Alice's newest connection is on Bob's CHAT_B (the fixture's third socket): the
        # result goes to her own CHAT_A, the chat she has open that she owns.
        (old(_RESULT, CHAT_A, "automation"),
         lambda: auto._push_result_to_web_ui(_TASK, "success", "Fertig.")),
        (old("Soll ich?", CHAT_A, "thinking"),
         lambda: tm.emit_message_to_web_ui(ALICE, "Soll ich?", session_id=CHAT_A)),
        (old("Hey?", CHAT_A, "nudge"),
         lambda: tm._send_nudge(ALICE, "alice", "Alice", session_id=CHAT_A)),
    ]


def test_the_background_bubbles_are_the_old_frames(web, monkeypatch):
    """Through the real listener and the real resolver: the bubble and the unread mark every
    socket receives are those of the old direct calls, and an automation result lands in the
    account's own open chat, never in another account's chat it has open. MUTATION: drop the
    owner check of `_chat_in_view` (the result lands in Bob's chat), or publish `role` "agent"
    - red."""
    import vaf.core.messaging_connections as mc
    import vaf.core.session as session_mod
    order = []
    monkeypatch.setattr(session_mod, "SessionManager",
                        _Store(order, [{"id": "web-chat-newest"}]))
    monkeypatch.setattr(mc, "send_to_main_messenger", lambda *a, **k: (False, ""))
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda *a, **k: {})
    monkeypatch.setattr(agent_events, "_chat_in_view_resolver", web_interface._chat_in_view)
    # Alice's chat is CHAT_A; CHAT_B is Bob's, which Alice's second socket has open.
    monkeypatch.setattr(web, "_session_owner_scope", {CHAT_A: ALICE, CHAT_B: BOB}.get)
    _add_unknown(web)
    for old_call, new_call in _bubble_cases(web, monkeypatch):
        old_call()
        before = _take(web)
        new_call()
        after = _take(web)
        assert any(before.values()), "the old call reached nobody: the case proves nothing"
        assert after == before, (before, after)


def _add_unknown(m):
    """A connection without a user, subscribed last: a task with an account never takes it."""
    from test_agent_events_web_sink import _Sock
    sock = _Sock()
    m.active_connections.append(sock)
    m.subscribe_to_session(sock, "web-chat-nobody")
    m.socks["n"] = sock


def test_a_background_bubble_is_still_shown(web):
    """A bubble published inside a thinking run's tool call is stamped `background`, and the
    listener still shows it: only a retraction of such a run is dropped. MUTATION: drop a
    background `agent_message_append` in the listener - red."""
    thinking = SimpleNamespace(current_session_id=None, _current_user_scope_id=ALICE,
                               _run_kind="thinking")
    stamps = []
    agent_events.add_agent_listener(thinking, stamps.append)
    with agent_events.producing(thinking):
        agent_events.publish(None, "agent_message_append",
                             {"role": "assistant", "content": "Soll ich?", "kind": "thinking"},
                             session_id=CHAT_A, user_scope_id=ALICE)
    assert [e.background for e in stamps] == [True]
    frames = [json.loads(raw) for raw in _take(web)["a"]]
    assert [(f["type"], f["content"], f["kind"]) for f in frames] == [
        ("agent_message_append", "Soll ich?", "thinking")]


def test_the_proactive_guard_finds_the_lane_publishes():
    """The bubble guard scans the publishes of both lanes, each with its kind."""
    found = sorted((rel, kind) for rel, _, args in _emit_sites()
                   for kind in ("automation", "thinking", "nudge")
                   if rel in ("vaf/core/automation.py", "vaf/core/thinking_mode.py")
                   and "agent_message_append" in args and f'"kind": "{kind}"' in args)
    assert found == [("vaf/core/automation.py", "automation"),
                     ("vaf/core/thinking_mode.py", "nudge"),
                     ("vaf/core/thinking_mode.py", "thinking")]


# ── the CLI lanes that run automations ──────────────────────────────────────────

def test_the_automation_cli_lanes_install_the_web_listener(monkeypatch):
    """`vaf automation run` and `start` install the web UI's listener, nothing else does, and
    the group is registered with that callback. MUTATION: remove the callback from
    `add_typer`, or install for every subcommand - red."""
    import vaf.cli.web_listener as web_listener
    import vaf.main as main
    installs = []
    monkeypatch.setattr(web_listener, "install_web_listener", lambda: installs.append(1))
    for name, expected in (("run", 1), ("start", 1), ("list", 0), ("create", 0),
                           ("delete", 0), (None, 0)):
        installs.clear()
        main._automation_lanes(SimpleNamespace(invoked_subcommand=name))
        assert len(installs) == expected, name
    group = [g for g in main.app.registered_groups if g.name == "automation"]
    assert len(group) == 1 and group[0].callback is main._automation_lanes


# ── status_update in the web listener ───────────────────────────────────────────

def _event(event_type, data, session_id=CHAT_A):
    return AgentEvent(event_type, data, session_id, ALICE, "t1", None, None, "chat", False)


def test_status_update_needs_a_chat_and_a_status(monkeypatch):
    """Sent only for a chat and only with its `status`; nothing is logged as undelivered.
    MUTATION: send it without a chat, or drop `status_update` from `_REQUIRED_FIELD` (the
    withheld event then fails in the listener) - red."""
    calls, logged = [], []
    fake = SimpleNamespace(update_status=lambda status, session_id=None: calls.append(
        (status, session_id)))
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: fake)
    monkeypatch.setattr(web_interface, "append_domain_log", lambda *a, **k: logged.append(a))
    deliver = web_interface._deliver_agent_event
    deliver(_event("status_update", {"status": "thinking"}))
    deliver(_event("status_update", {"status": "idle"}, session_id=None))
    deliver(_event("status_update", {}))
    assert calls == [("thinking", CHAT_A)]
    assert logged == []
