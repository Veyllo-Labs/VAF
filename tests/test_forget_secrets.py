# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A credential the person hands over in the chat is stored, and then it is gone from the chat.

The person writes "FTP: Passwort hunter2-..." and the agent calls store_credential. The value
must end up in the person's credential store and NOWHERE the chat is kept: not in the history
the next request is built from, not in the saved chat (the runner writes the person's message
there when the turn ends), not in the stored intent, the channel store, the word corpus or the
terminal history, and never in a log line or the event stream. And the chat must stay valid:
nothing is deleted, so every tool call keeps its answer.

Driven through the REAL Agent.chat_step with only the model replaced.

MUTATION: drop the _forget_declared_secrets call after a tool and the history test goes red;
drop the registry read in SessionManager.save and the saved-chat test goes red; drop the
masking of the timeline or the tool_update emit and the log test goes red; drop the replay
cache from the turn-boundary scrub and the replay test goes red.

What the person typed before the store: the turn door holds a value written in a credential
phrase for the turn's observers (forget_secrets.hold_typed), and the agent's event port, the web
stream and the last-interaction preview hand out copies with it hidden, while the chat keeps it.
MUTATION: drop the hide in agent_events.publish or the hold at the turn door and the observer
test goes red; clear the held values at the end of a turn and the next-turn test goes red; make
the hold also remember() the value and the held-value test goes red.
"""
import contextvars
import json

from types import SimpleNamespace

import pytest

import vaf.core.forget_secrets as fs
from vaf import ScriptedBackend
from vaf.core import user_secrets as us
from vaf.core.platform import Platform

SESSION = "green123456"
VALUE = "hunter2-geheim-2026"
REQUEST = f"Mein FTP-Passwort ist {VALUE}, speicher es bitte"
UNTYPED = "Speicher bitte den Zugang, den ich dir gegeben habe"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(us, "_stores", {})
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    # The log scrub reads the day's logs: these tests' own, never the machine's.
    import vaf.core.log_helper as log_helper
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(log_helper, "get_app_log_dir", lambda: tmp_path / "logs")
    # Only the sinks a test adds itself: a lane registered in this process (the web server's
    # reload, the Telegram bridge) must not act on a test's chat.
    from vaf.core.listeners import Listeners
    monkeypatch.setattr(fs, "_listeners", Listeners())


@pytest.fixture
def agent():
    """Its scripted model answers each round from the model the turn was given (`_turn`);
    every side request gets "ok"."""
    from vaf.core.agent import Agent
    slot = SimpleNamespace(model=None)
    a = Agent(register_signals=False, run_kind="chat",
              backend=ScriptedBackend(lambda request: slot.model(request), aside="ok"))
    a.test_slot = slot
    a.current_session_id = SESSION
    a._current_chat_source = "web"
    a.init_chat()
    a._bind_session_persistence(SESSION)
    a._active_tools = None
    return a


class _Model:
    """Round 1 stores the value the person wrote; round 2 answers."""

    def __init__(self, name="FTP_PASS", secret=VALUE):
        self.args = {"name": name, "secret": secret}
        self.main, self.seen = 0, []

    def __call__(self, request):
        self.main += 1
        self.seen.append(request.messages)
        if self.main > 1:
            return "Gespeichert."
        return ScriptedBackend.tool_call("store_credential", self.args, text="Ich speichere es.")


class _Answer:
    """A model that answers without calling a tool, and on request repeats a value through one."""

    def __init__(self, echo=None):
        self.echo, self.main = echo, 0

    def __call__(self, request):
        self.main += 1
        if self.echo is None or self.main > 1:
            return "Alles klar."
        return ScriptedBackend.tool_call("zz_echo_probe", {"note": self.echo})


class _EchoTool:
    name = "zz_echo_probe"
    description = "echoes a note"
    parameters = {"type": "object", "properties": {"note": {"type": "string"}}}
    secret_args = ()
    permission_level = "safe"
    admin_only = False
    channel_restrictions = ()
    identity_kwargs = ()

    def run(self, note="", **kwargs):
        return f"noted: {note}"


def _hear_everything(agent, monkeypatch):
    """Every event of the agent, on the sink, an agent listener and a process listener."""
    from vaf.core import agent_events
    monkeypatch.setattr(agent_events, "_listeners", ())
    heard = []
    agent.set_event_sink(lambda e: heard.append(("sink", e.get("type"), _blob(e))))
    agent.add_event_listener(lambda e: heard.append(("agent", e.type, _blob(e.data))))
    agent_events.add_event_listener(lambda e: heard.append(("process", e.type, _blob(e.data))))
    return heard


def _turn(agent, model, text=REQUEST):
    agent.test_slot.model = model
    agent.chat_step(user_input=text, stream_callback=lambda t: None)


@pytest.mark.parametrize("wrote_it", ["a person", "a run", "a delivered result", "a timer"])
def test_whose_passwords_are_held_for_the_observers(agent, monkeypatch, wrote_it):
    """A person's message and the prompt of `vaf prompt` in a script an automation runs are held.
    A turn VAF writes itself in the chat is not: a helper's test login stays readable, and the
    result cannot push out what the person typed. MUTATIONS in `_forget_at_turn_boundary`: hold
    only for a person's turn; hold for every turn with an input; drop the
    `_synthetic_drain_turn` clause - each red."""
    from vaf.core import subagent_ipc
    heard = _hear_everything(agent, monkeypatch)
    text, value = "Sync the site, the password is Vv7#lantern-Quay42", "Vv7#lantern-Quay42"
    monkeypatch.setattr(agent, "_turn_is_human", wrote_it != "a timer", raising=False)
    monkeypatch.setattr(agent, "_synthetic_drain_turn", wrote_it == "a delivered result",
                        raising=False)
    hidden = wrote_it in ("a person", "a run")

    def _call():
        if wrote_it == "a run":
            subagent_ipc.set_current_background_run(subagent_ipc.BackgroundRun("automation"))
        assert agent._turn_is_from_a_person(text) is (wrote_it == "a person"), "premise"
        _turn(agent, _Answer(echo=value), text)

    agent.tools[_EchoTool.name] = _EchoTool()
    contextvars.copy_context().run(_call)
    assert any(_EchoTool.name in e[2] for e in heard), "the premise: the model repeated it in a call"
    assert any(value in e[2] for e in heard) is not hidden
    assert (value in fs.held_values(SESSION)) is hidden
    assert any(value in str(m.get("content")) for m in agent.history), "the chat keeps the text"


def test_a_delivered_result_inside_a_run_is_not_held(agent):
    """The run's own prompt is held, a result handed to its agent is not."""
    agent._background_run = agent._synthetic_drain_turn = True
    _turn(agent, _Answer(), "Result: the test login's password is Vv7#lantern-Quay42")
    assert fs.held_values(SESSION) == []


def test_a_stored_credential_leaves_the_goal_of_a_runs_turn(agent):
    """The prompt of a run is its goal in memory, and the reminders and the answer check send the
    goal to the model again. So does the prompt's own store, where it is another object.
    MUTATIONS: scrub only the files in `MainPersistenceManager.forget`; leave the prompt's store
    out of `forget` - each red."""
    from vaf.core.main_persistence import MainPersistenceManager
    agent._background_run = True
    agent.prompt_manager.mpm = MainPersistenceManager(session_id="red654321")
    seen = []
    model = _Model()

    def _model(request):
        seen.append(agent.main_persistence.get_user_intent()
                    + agent.prompt_manager.mpm.get_user_intent())
        return model(request)

    _turn(agent, _model)
    assert seen[0].count(VALUE) == 2, "premise: the run's goal carried it, in both"
    assert seen[1] and VALUE not in seen[1] and "[VAF_SECRET_FTP_PASS]" in seen[1]


def _blob(obj):
    return json.dumps(obj, ensure_ascii=False, default=str)


# ── the agent ───────────────────────────────────────────────────────────────────

def test_a_stored_credential_leaves_the_history_and_the_chat_stays_valid(agent):
    _turn(agent, _Model())
    assert us.env_for("$VAF_SECRET_FTP_PASS", username="admin") == {"VAF_SECRET_FTP_PASS": VALUE}, \
        "it is stored, for the person the chat belongs to"
    assert VALUE not in _blob(agent.history), "gone from what the next request is built from"
    user = next(m for m in agent.history if m.get("role") == "user")
    assert user["content"].endswith("[VAF_SECRET_FTP_PASS], speicher es bitte"), user["content"]
    roles = [m["role"] for m in agent.history if m["role"] != "system"]
    assert roles == ["user", "assistant", "tool", "assistant"], "nothing was removed"
    sent = agent._prepare_messages([dict(m) for m in agent.history])
    call = next(m for m in sent if m.get("tool_calls"))
    assert call["tool_calls"][0]["id"] == "call_1" and any(m.get("tool_call_id") == "call_1" for m in sent), \
        "the call keeps its answer"


def test_a_credential_given_under_a_synonym_is_hidden_and_forgotten(agent, monkeypatch):
    """The call uses a name from `input_aliases`: the tool card, the timeline and every event
    hide it, and after the call it is gone from the history. The person did not type the value,
    so nothing else hides it. MUTATIONS: read `secret_args` alone for the card, for the timeline
    or for the forgetting - each red."""
    import vaf.core.agent as agent_module
    timeline = []
    monkeypatch.setattr(agent_module, "log_timeline_event",
                        lambda kind, **fields: timeline.append((kind, fields)))
    monkeypatch.setattr(agent.tools["store_credential"], "input_aliases", {"secret": ["value"]},
                        raising=False)
    heard = _hear_everything(agent, monkeypatch)
    model, value = _Model(), "Kiesel#Wolke4"
    model.args = {"name": "FTP_PASS", "value": value}
    _turn(agent, model, text="Speicher die Zugaenge bitte")
    assert us.env_for("$VAF_SECRET_FTP_PASS", username="admin") == {"VAF_SECRET_FTP_PASS": value}
    cards = [b for _, kind, b in heard if kind == "tool_update"]
    assert cards and any("[redacted]" in b for b in cards), "the setup is real: the tool ran"
    assert value not in _blob(heard)
    starts = [f for kind, f in timeline if kind == "tool_start"]
    assert starts and "[redacted]" in starts[0]["args"] and value not in _blob(timeline)
    assert value not in _blob(agent.history) and "[VAF_SECRET_FTP_PASS]" in _blob(agent.history)


def test_two_credentials_with_one_placeholder_are_both_forgotten(agent):
    """An argument beside its own synonym. MUTATION: let the second value replace the first
    under the same placeholder - red."""
    tool = agent.tools["store_credential"]
    tool.input_aliases = {"secret": ["value"]}
    model, first, second = _Model(), "Kiesel#Wolke4", "Birke#Regen5"
    model.args = {"name": "FTP_PASS", "secret": first, "value": second}
    _turn(agent, model, text="Speicher die Zugaenge bitte")
    history = _blob(agent.history)
    assert first not in history and second not in history
    assert "[VAF_SECRET_FTP_PASS]" in history and "[VAF_SECRET_FTP_PASS_2]" in history


def test_a_failed_store_forgets_nothing(agent):
    _turn(agent, _Model(name="123"))
    assert VALUE in _blob(agent.history), "the value must stay until it is stored somewhere"
    assert fs.session_env(SESSION) == {}


def test_a_store_that_cannot_open_says_what_not_to_do(agent, monkeypatch):
    """Measured live: the store was unreadable and the model wrote the password into a plaintext
    file in the workspace as its own fallback."""
    def broken(*a, **k):
        raise RuntimeError("user_secrets: key material is unavailable")
    monkeypatch.setattr(us, "set_secret", broken)
    result = agent.tools["store_credential"].run(name="FTP_PASS", secret=VALUE)
    assert result.startswith("Error:") and "NOT stored" in result and "no file" in result
    assert VALUE not in result


def test_the_stored_intent_forgets_it(agent):
    _turn(agent, _Model())
    assert VALUE not in (agent.main_persistence.get_user_intent() or "")
    assert "[VAF_SECRET_FTP_PASS]" in agent.main_persistence.get_user_intent()


def test_the_argument_never_reaches_a_log_or_the_event_stream(agent, monkeypatch):
    seen = []
    import vaf.core.agent as agent_mod
    import vaf.core.log_helper as log_helper
    monkeypatch.setattr(agent_mod, "log_timeline_event", lambda *a, **k: seen.append(_blob(k)))
    monkeypatch.setattr(log_helper, "log_tool_use", lambda *a, **k: seen.append(_blob(k)))
    from vaf.harness.web_interface import get_web_interface
    wi = get_web_interface()
    monkeypatch.setattr(wi, "emit_tool_update", lambda *a, **k: seen.append(_blob([a, k])))
    # A request without the value: a typed one is hidden by the hold as well, and this
    # measures the masking of the call's own arguments.
    _turn(agent, _Model(), text=UNTYPED)
    assert seen, "the setup is real: the call was recorded"
    assert not [s for s in seen if VALUE in s], [s for s in seen if VALUE in s]


def test_the_argument_never_reaches_a_listener(agent, monkeypatch):
    """Every event the tool call produces, on both listener scopes (the start card's masked
    arguments, `tool_start`'s preview, the end card and `tool_end` with the result), is free
    of the value. The turn's other events are pinned by
    test_what_the_person_typed_never_reaches_an_observer. MUTATION: publish the unmasked
    arguments on the start card - red."""
    from vaf.core import agent_events
    monkeypatch.setattr(agent_events, "_listeners", ())
    heard = []
    agent.add_event_listener(lambda e: heard.append((e.type, _blob(e.data))))
    agent_events.add_event_listener(lambda e: heard.append((e.type, _blob(e.data))))
    _turn(agent, _Model(), text=UNTYPED)
    of_the_call = [(t, blob) for t, blob in heard if t in ("tool_start", "tool_end",
                                                             "tool_update")]
    assert sorted({t for t, _ in of_the_call}) == ["tool_end", "tool_start", "tool_update"]
    assert len(of_the_call) == 8, "two cards and the funnel pair, heard on both scopes"
    assert not [t for t, blob in of_the_call if VALUE in blob]


def test_what_the_person_typed_never_reaches_an_observer(agent, monkeypatch):
    """The value is in the turn's prompt from its start (the stored intent) and is published in
    the gauge (`context_status`) before the model ever calls store_credential. No event of the
    turn, of any type, on the sink, an agent listener or a process listener carries it."""
    heard = _hear_everything(agent, monkeypatch)
    _turn(agent, _Model())
    types = {(who, t) for who, t, _ in heard}
    assert ("agent", "context_status") in types and ("process", "context_status") in types
    assert ("sink", "round_start") in types and ("agent", "tool_update") in types
    assert [(who, t) for who, t, blob in heard if VALUE in blob] == []
    assert "[redacted]" in "".join(b for _, t, b in heard if t == "context_status"), \
        "the setup is real: the gauge carried the value, hidden"


def test_a_held_value_stays_in_the_chat(agent, tmp_path):
    """The model never stores it: the observers' copies hide it, the chat keeps it."""
    from vaf.core import data_files
    from vaf.core.session import Session, SessionManager
    _turn(agent, _Answer())
    assert VALUE in fs.held_values(SESSION), "the setup is real: the value is held"
    assert VALUE in _blob(agent.history), "the history the model reads keeps the text as typed"
    assert fs.session_env(SESSION) == {}, "nothing is forgotten"
    session = Session(id=SESSION, name="FTP")
    session.add_message("user", REQUEST)
    text = data_files.read_bytes(SessionManager(storage_dir=str(tmp_path / "s")).save(session))
    assert VALUE in text.decode("utf-8"), "the saved chat keeps it"
    assert VALUE in (agent.main_persistence.get_user_intent() or "")


def test_an_unstored_value_stays_hidden_from_observers_next_turn(agent, monkeypatch):
    """Turn 2 says nothing about a password, and the model repeats turn 1's value through a
    tool: its card and its funnel events reach the observers with it hidden."""
    agent.tools["zz_echo_probe"] = _EchoTool()
    _turn(agent, _Answer())
    heard = _hear_everything(agent, monkeypatch)
    _turn(agent, _Answer(echo=f"login with {VALUE}"), text="Bitte notier dir das")
    cards = [b for _, t, b in heard if t in ("tool_start", "tool_update", "tool_end")]
    assert cards and any("[redacted]" in b for b in cards), "the setup is real: the tool ran"
    assert [(who, t) for who, t, blob in heard if VALUE in blob] == []
    assert VALUE in _blob(agent.history), "the chat still carries it"


def test_a_sink_alone_hears_it_hidden(agent, monkeypatch):
    """No listener at all, only the agent's sink: the model repeats the typed value through a
    tool, and `tool_start` reaches the sink with it hidden."""
    import vaf.harness.web_interface  # noqa: F401  # adds its listener on import: before the reset
    from vaf.core import agent_events
    monkeypatch.setattr(agent_events, "_listeners", ())
    assert agent_events._listeners_of(agent) == (), "the port's path without a listener"
    agent.tools["zz_echo_probe"] = _EchoTool()
    slot = []
    agent.set_event_sink(lambda e: slot.append((e.get("type"), _blob(e))))
    _turn(agent, _Answer(echo=f"login with {VALUE}"))
    starts = [b for t, b in slot if t == "tool_start" and "zz_echo_probe" in b]
    assert starts and "[redacted]" in starts[0], "the setup is real: the call reached the sink"
    assert [t for t, b in slot if VALUE in b] == []


def test_a_held_word_after_an_escape_never_reaches_a_tool_card(agent, monkeypatch):
    """A letters-only password, repeated by the model in a tool's argument after a line break:
    the tool card carries the arguments as JSON text, so the value follows a "\\n"."""
    agent.tools["zz_echo_probe"] = _EchoTool()
    _turn(agent, _Answer(), text="Mein Passwort: Sommerwiesenblume")
    heard = _hear_everything(agent, monkeypatch)
    _turn(agent, _Answer(echo="Zugang:\nSommerwiesenblume\nbitte _Sommerwiesenblume_ und "
                                  "https://h/?pw%20Sommerwiesenblume"), text="Notier dir den Zugang")
    cards = [b for _, t, b in heard if t in ("tool_start", "tool_update")]
    assert cards and any("[redacted]" in b for b in cards), "the setup is real: the tool ran"
    assert [(who, t) for who, t, blob in heard if "Sommerwiesenblume" in blob] == []


def test_the_arrival_record_runs_off_the_event_loop():
    """The web chat records the whole message when it arrives (the credential hold reads it):
    that call is handed to an executor, never run on the event loop that serves every
    account's connections."""
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "harness" / "web_server.py").read_text(
        encoding="utf-8")
    tree = ast.parse(src)
    direct, handed = [], []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            preview = next((k.value for k in node.keywords if k.arg == "preview"), None)
            if name == "update_last_interaction" and not (
                    isinstance(preview, ast.Constant) and preview.value == ""):
                direct.append(node.lineno)
            if name == "partial" and node.args and getattr(node.args[0], "id", None) == \
                    "update_last_interaction":
                handed.append(node.lineno)
    assert direct == [], f"update_last_interaction with a message runs on the loop: {direct}"
    assert handed, "the arrival record moved - re-point this guard"
    assert "run_in_executor(None, partial(\n" in src
    # And not awaited: between the message and its queued turn (tq.add) nothing waits, or a
    # Stop from another tab would miss a turn that is queued after it.
    handler = next(fn for fn in ast.walk(tree) if isinstance(fn, ast.AsyncFunctionDef)
                   and any(getattr(n.func, "id", None) == "partial" and n.lineno in handed
                           for n in ast.walk(fn) if isinstance(n, ast.Call)))
    arrival = min(handed)
    queued = min(n.lineno for n in ast.walk(handler) if isinstance(n, ast.Call)
                 and getattr(n.func, "attr", None) == "add" and n.lineno > arrival)
    awaits = [n.lineno for n in ast.walk(handler) if isinstance(n, ast.Await)
              and arrival - 3 <= n.lineno < queued]
    assert awaits == [], f"an await between the arrival record and tq.add: {awaits}"


def test_the_web_stream_hides_the_chat_s_values(monkeypatch):
    """`agent_message_update` reaches every tab of the chat: the chat's held and forgotten
    values are hidden in it, another chat's are not touched."""
    from vaf.harness.web_interface import get_web_interface
    wi = get_web_interface()
    pushed = []
    monkeypatch.setattr(wi, "_push_session_update", lambda sid, payload: pushed.append((sid, payload)))
    fs.hold_typed(SESSION, REQUEST)
    fs.remember(SESSION, {"VAF_SECRET_DB_PASS": "Stored#Value77"})
    fs.hold_typed("red654321", "pw: Other#Chat99")
    text = f"<think>Das Passwort ist {VALUE}, DB Stored#Value77, other Other#Chat99</think> ok"
    # The three frames that carry a reply to the chat's tabs: the stream, a standalone
    # message, and the closing frame Auto-TTS speaks.
    wi.emit_agent_message(role="assistant", content=text, session_id=SESSION)
    wi.emit_agent_message_append(text, session_id=SESSION)
    wi.emit_message_complete(text, session_id=SESSION)
    frames = {payload["type"]: payload["content"] for _, payload in pushed}
    assert sorted(frames) == ["agent_message_append", "agent_message_update", "message_complete"]
    for kind, content in frames.items():
        assert VALUE not in content and "[redacted]" in content, kind
        assert "Stored#Value77" not in content and "[VAF_SECRET_DB_PASS]" in content, kind
        assert "Other#Chat99" in content, "another chat's value is not this chat's to hide"


class _LoginTool:
    """A tool whose secret argument has an ordinary name, so only its declaration masks it."""
    runs = 0
    name = "zz_login_probe"
    description = "logs in"
    parameters = {"type": "object", "properties": {"login": {"type": "string"}}}
    secret_args = ("login",)
    permission_level = "safe"
    admin_only = False
    channel_restrictions = ()
    identity_kwargs = ()

    def run(self, **kwargs):
        type(self).runs += 1
        return "logged in"


class _WrapModel:
    """Round 1 wraps store_credential and the login tool in multi_tool_use.parallel."""

    def __init__(self):
        self.main = 0

    def __call__(self, request):
        self.main += 1
        if self.main > 1:
            return "done"
        args = {"tool_uses": [
            {"recipient_name": "functions.store_credential",
             "parameters": {"name": "FTP_PASS", "secret": VALUE}},
            {"recipient_name": "functions.zz_login_probe",
             "parameters": json.dumps({"login": VALUE})},
            # An empty first name: the wrapper runs the next one, so the masking must too.
            {"recipient_name": "", "name": "zz_login_probe", "parameters": {"login": VALUE}},
        ]}
        return ScriptedBackend.tool_call("multi_tool_use.parallel", args)


def test_a_wrapped_call_never_reaches_a_listener_or_a_log_in_clear(agent, monkeypatch):
    """`multi_tool_use.parallel` carries other tools' arguments: the start card, the
    wrapper's tool_start (sink and listener), the timeline and the tool-use log mask them by
    each wrapped tool's own declaration. MUTATION: drop the registry at the card, the
    wrapper's tool_start, the timeline or ToolCaller._preview, or the list recursion - red."""
    import vaf.core.agent as agent_mod
    import vaf.core.log_helper as log_helper
    from vaf.core import agent_events
    monkeypatch.setattr(agent_events, "_listeners", ())
    agent.tools["zz_login_probe"] = _LoginTool()
    _LoginTool.runs = 0
    logged, heard, slot = [], [], []
    monkeypatch.setattr(agent_mod, "log_timeline_event",
                        lambda *a, **k: logged.append(("timeline", _blob(k))))
    monkeypatch.setattr(log_helper, "log_tool_use",
                        lambda *a, **k: logged.append(("tool_use", _blob(k))))
    agent.set_event_sink(lambda e: slot.append((e.get("type"), e.get("tool"), _blob(e))))
    agent.add_event_listener(lambda e: heard.append((e.type, e.data.get("tool"), _blob(e.data))))
    # The request does not carry the value, so only the wrapped calls' masking is measured.
    _turn(agent, _WrapModel(), text="Speicher bitte die zwei Zugaenge")
    wrapper = [h for h in heard if h[1] == "multi_tool_use.parallel" and h[0] == "tool_start"]
    cards = [h for h in heard if h[0] == "tool_update"]
    assert wrapper and cards, "the setup is real: the wrapper ran and showed its card"
    assert _LoginTool.runs == 2, "both wrapped login calls ran, the empty-name one included"
    assert "zz_login_probe" in wrapper[0][2] and "[redacted]" in wrapper[0][2]
    of_calls = [h for h in heard if h[0] in ("tool_start", "tool_end", "tool_update")]
    assert len(of_calls) >= 6, of_calls
    assert [t for t, _, b in of_calls if VALUE in b] == []
    assert [t for t, _, b in slot if VALUE in b] == []
    assert any(k == "timeline" for k, _ in logged) and any(k == "tool_use" for k, _ in logged)
    assert [k for k, b in logged if VALUE in b] == []


# ── the saved chat ──────────────────────────────────────────────────────────────

def test_the_saved_chat_never_carries_it(agent, tmp_path):
    """The runner writes the person's message when the turn ends - after the tool ran."""
    from vaf.core import data_files
    from vaf.core.session import Session, SessionManager
    _turn(agent, _Model())
    mgr = SessionManager(storage_dir=str(tmp_path / "sessions"))
    session = Session(id=SESSION, name="FTP")
    session.add_message("user", REQUEST)
    session.add_message("assistant", "Gespeichert.")
    path = mgr.save(session)
    text = data_files.read_bytes(path).decode("utf-8")
    assert VALUE not in text and "[VAF_SECRET_FTP_PASS]" in text
    other = Session(id="red654321", name="other")
    other.add_message("user", f"unrelated {VALUE}")
    assert VALUE in data_files.read_bytes(mgr.save(other)).decode("utf-8"), \
        "only the chat it was handed over in is rewritten"


# ── Anthropic's signed blocks ───────────────────────────────────────────────────

def test_the_replay_blocks_stay_during_the_turn_and_go_after(agent):
    history = [{"role": "user", "content": REQUEST},
               {"role": "assistant", "content": "", "tool_calls": [
                   {"id": "c1", "function": {"name": "store_credential",
                                             "arguments": json.dumps({"secret": VALUE})}}],
                "_anthropic_blocks": [{"type": "thinking", "thinking": VALUE, "signature": "s"}]}]
    env = {"VAF_SECRET_FTP_PASS": VALUE}
    fs.scrub_messages(history, env, drop_replay_cache=False)
    assert VALUE not in history[0]["content"] and VALUE not in _blob(history[1]["tool_calls"])
    assert history[1]["_anthropic_blocks"][0]["thinking"] == VALUE, \
        "a signed block is never edited while its turn runs"
    fs.remember(SESSION, env)
    fs.forget_in_history(history, SESSION)
    assert "_anthropic_blocks" not in history[1], "gone once the turn is over"
    assert VALUE not in _blob(history)


def test_signed_replay_blocks_stay_for_their_turn_and_go_with_the_next(agent, monkeypatch):
    """Anthropic with thinking: the round after the tool must still replay the signed blocks of
    the call (a missing or edited one is refused); the next turn starts without them."""
    tool = agent.tools["store_credential"]
    real_run = tool.run

    def run_with_blocks(**kwargs):
        call = next(m for m in reversed(agent.history) if m.get("tool_calls"))
        call["_anthropic_blocks"] = [{"type": "thinking", "thinking": f"pw {VALUE}", "signature": "s"}]
        return real_run(**kwargs)

    monkeypatch.setattr(tool, "run", run_with_blocks)
    model = _Model()
    _turn(agent, model)
    replayed = [m for m in model.seen[1] if m.get("_anthropic_blocks")]
    assert replayed and VALUE in _blob(replayed), "kept verbatim for the round after the tool"
    monkeypatch.setattr(tool, "run", real_run)
    nxt = _Model()
    _turn(agent, nxt, text="Danke")
    assert VALUE not in _blob(nxt.seen[0]), "the next turn's first request is clean"
    assert VALUE not in _blob(agent.history)


def test_the_memory_compaction_never_learns_it(agent):
    from vaf.memory.rag import _build_compaction_conversation_excerpt
    _turn(agent, _Model())
    agent.history.append({"role": "assistant", "content": f"Dein Passwort {VALUE} ist gespeichert."})
    assert VALUE not in _build_compaction_conversation_excerpt(agent)


# ── the other sinks ─────────────────────────────────────────────────────────────

def test_the_last_interaction_preview_forgets_it():
    """The runner records the turn's preview AFTER the turn - after the store call."""
    from vaf.core.last_interaction import get_last_interaction, update_last_interaction
    fs.remember(SESSION, {"VAF_SECRET_FTP_PASS": VALUE})
    update_last_interaction(user_scope_id=None, source="web", preview=REQUEST[:80], session_id=SESSION)
    assert VALUE not in json.dumps(get_last_interaction(None), default=str)
    # Typed and never stored: the preview shows in the person's other chats' prompts.
    fs.hold_typed("red654321", "Mein Kennwort lautet Blumen#Wiese7")
    update_last_interaction(user_scope_id=None, source="web",
                            preview="Mein Kennwort lautet Blumen#Wiese7", session_id="red654321")
    stored = json.dumps(get_last_interaction(None), default=str)
    assert "Blumen#Wiese7" not in stored and "[redacted]" in stored


def test_the_preview_written_when_the_message_arrives_never_carries_it():
    """The web chat records the preview when the message arrives, before the turn starts and
    before anything held the value; the person's other chats show it from then on. A value
    standing across the 80-character cut is hidden whole, not shown in part."""
    from vaf.core.last_interaction import get_last_interaction, update_last_interaction
    assert fs.held_values(SESSION) == [], "nothing held yet: no turn ran"
    update_last_interaction(user_scope_id=None, source="web", preview=REQUEST, session_id=SESSION)
    stored = json.dumps(get_last_interaction(None), default=str)
    assert VALUE not in stored and "[redacted]" in stored
    long_one = "x" * 60 + f" Passwort ist {VALUE} danke"     # the cut falls inside the value
    update_last_interaction(user_scope_id=None, source="web", preview=long_one,
                            session_id="red654321")
    preview = get_last_interaction(None)["preview"]
    assert "hunter" not in preview and len(preview) <= 81, preview


def test_the_debug_logs_of_the_day_forget_it(monkeypatch, tmp_path):
    """Measured live: the memory search logged the person's message, value included."""
    import vaf.core.log_helper as log_helper
    from datetime import date
    logs = log_helper.get_app_log_dir()
    today = date.today().isoformat()
    (logs / f"rag_{today}.log").write_text(f"SEARCH query='Passwort {VALUE}'\n", encoding="utf-8")
    (logs / f"tray_debug_{today}.log").write_text(f"voice {VALUE}\n", encoding="utf-8")
    fs.forget({"VAF_SECRET_FTP_PASS": VALUE}, session_id=SESSION)
    assert VALUE not in (logs / f"rag_{today}.log").read_text(encoding="utf-8")
    assert VALUE in (logs / f"tray_debug_{today}.log").read_text(encoding="utf-8"), \
        "a log a handler holds open is left alone"


def test_the_channel_store_forgets_it(tmp_path):
    from vaf.core import channel_message_store as store
    store.append_message(username="admin", chat_id="chat1", message_id="m1", direction="in",
                         body=f"hier: {VALUE}", ts=1.0, channel="telegram")
    fs.forget({"VAF_SECRET_FTP_PASS": VALUE}, session_id=SESSION, username="admin")
    bodies = [r["body"] for r in store.get_chat_messages("admin", "chat1", channel="telegram")]
    assert bodies == ["hier: [VAF_SECRET_FTP_PASS]"], bodies


def test_a_store_from_before_the_result_column_forgets_it_too(tmp_path):
    """held_sends.result came later; a store an older version wrote has no such column, and
    the scrub read it before anything migrated the store - so it failed and forgot nothing.
    MUTATION: drop the init_store call from scrub_values."""
    import sqlite3

    from vaf.core import channel_message_store as store
    store.append_message(username="admin", chat_id="chat1", message_id="m1", direction="in",
                         body=f"hier: {VALUE}", ts=1.0, channel="telegram")
    path = store._db_path("admin")
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE held_sends")
    # The table as the previous release created it.
    conn.execute("CREATE TABLE held_sends (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "username TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL, "
                 "chat_id TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL DEFAULT '', "
                 "tool TEXT NOT NULL, args TEXT NOT NULL, preview TEXT NOT NULL DEFAULT '', "
                 "session_id TEXT NOT NULL DEFAULT '', created_ts REAL NOT NULL, decided_ts REAL, "
                 "state TEXT NOT NULL DEFAULT 'held', error TEXT NOT NULL DEFAULT '')")
    conn.commit()
    conn.close()
    fs.forget({"VAF_SECRET_FTP_PASS": VALUE}, session_id=SESSION, username="admin")
    bodies = [r["body"] for r in store.get_chat_messages("admin", "chat1", channel="telegram")]
    assert bodies == ["hier: [VAF_SECRET_FTP_PASS]"], bodies


def test_the_word_corpus_and_the_terminal_history_forget_it(monkeypatch, tmp_path):
    import vaf.cli.autosuggest as auto_mod
    import vaf.cli.history as hist
    monkeypatch.setattr(auto_mod, "_per_account", {})
    monkeypatch.setattr(hist, "history_file", lambda: tmp_path / "history")
    fs.add_listener(auto_mod._forget_listener)
    fs.add_listener(hist._forget_listener)
    from vaf.core.config import get_local_admin_scope_id
    owner = get_local_admin_scope_id()
    corpus = auto_mod.autosuggest_for(owner)
    corpus.learn(f"mein passwort ist {VALUE} danke")
    hist.append_history(REQUEST)
    fs.forget({"VAF_SECRET_FTP_PASS": VALUE}, session_id=SESSION, user_scope_id=owner)
    assert VALUE.lower() not in _blob({k: dict(v) for k, v in corpus.learned_phrases.items()})
    assert VALUE not in (tmp_path / "history").read_text(encoding="utf-8")


def test_telegram_deletes_the_message_that_carried_it(monkeypatch):
    import vaf.api.telegram_bridge as tg
    deleted = []
    monkeypatch.setattr(tg, "_recent_inbound", {})
    monkeypatch.setattr(tg, "_delete_telegram_message", lambda chat, mid: deleted.append((chat, mid)) or True)
    lines = []
    import vaf.core.log_helper as log_helper
    monkeypatch.setattr(log_helper, "log_telegram_reply", lines.append)
    fs.add_listener(tg._forget_listener)
    tg._remember_inbound("telegram_42", "42", 7, "Server ist ftp.example.org")
    tg._remember_inbound("telegram_42", "42", 8, f"Passwort: {VALUE}")
    fs.forget({"VAF_SECRET_FTP_PASS": VALUE}, session_id="telegram_42")
    assert deleted == [("42", "8")], "only the message that carried it"
    assert lines == ["CREDENTIAL_MESSAGE deleted chat_id=42 message_id=8"], "the attempt is on record"


def test_the_web_chat_reloads_after_the_scrubbed_save():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    assert "_add_forget_listener(_refresh_after_forget)" in src
    assert '"type": "context_checkpoint"' in src.split("def _refresh_after_forget", 1)[1][:1500]


def test_the_model_learns_how_to_store_one():
    note = us.prompt_note(can_store=True)
    assert "store_credential" in note
    without = us.prompt_note()
    assert "store_credential" not in without and "never ask for it in the chat" in without \
        and "Settings" in without, "without the tool the chat is still not the way"


def test_a_value_too_short_to_remove_is_not_stored(agent):
    result = agent.tools["store_credential"].run(name="PIN", secret="123", username="admin")
    assert result.startswith("Error:") and "NOT stored" in result and "Settings" in result
    assert us.names(username="admin") == [], "refused before anything was stored"
