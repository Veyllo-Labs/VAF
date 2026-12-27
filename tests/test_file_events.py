# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Files and documents on the event port: ``vaf.announce_file`` and ``vaf.announce_document``.

A tool that creates a file announces it as a ``file_created`` event, and one that has a
document to open as ``document_ready``. Every listener hears them, stamped with the chat, the
turn and the step; inside an agent's tool call the PRODUCING agent's listeners hear them too,
with that agent's account. VAF's web interface is one listener (tests/test_agent_events_web_sink.py);
the engine and the CLI no longer call into it.

Driven on the port directly, through the REAL ``Agent.chat_step`` with only the model replaced
(the producing agent), in a fresh interpreter (the CLI's install of the web listener), and as
static guards over the tree (no caller of the deleted web functions, the CLI lanes install the
listener before their first tool).

MUTATIONS, each turns the named test red:
- add ``purpose`` unconditionally -> test_an_unknown_purpose_is_dropped;
- swap ``title`` and ``turnId`` in the data -> test_a_file_is_announced_with_the_wire_fields;
- drop the session guard -> test_nothing_without_a_session_or_path;
- remove the outer ``try`` -> test_it_never_raises;
- default ``open_mode`` to "viewer" -> test_a_document_is_announced_with_the_wire_fields;
- drop ``_producing_self`` from ``_execute_tool_outcome`` -> test_execute_tool_announces_to_its_agent,
  test_a_tool_call_announces_to_its_agent;
- read the agent at publish time instead of the producer's snapshot ->
  test_a_late_worker_keeps_the_stamp_of_its_call;
- set the producer without resetting it -> test_the_producer_is_reset;
- keep the producer in a module global -> test_two_threads_two_agents;
- publish without ``_hidden`` -> test_a_held_credential_is_hidden_in_the_path;
- keep ``notify_file_created`` as an alias -> test_the_web_functions_are_gone;
- bring back one ``from vaf.harness.web_interface import notify_file_created`` ->
  test_no_engine_file_imports_the_old_announcers;
- delete the install call in subagent.py -> test_the_cli_lanes_install_it_first.
"""
import ast
import contextvars
import inspect
import json
import os
import subprocess
import sys
import threading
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


def _in_turn(turn_id, fn):
    """Run ``fn`` in a copy of this context that serves turn ``turn_id``."""
    def run():
        ipc.set_current_turn_id(turn_id)
        return fn()
    return contextvars.copy_context().run(run)


# ── the announcement ────────────────────────────────────────────────────────────

def test_a_file_is_announced_with_the_wire_fields(tmp_path):
    heard = _hear()
    raw = tmp_path / "sub" / ".." / "a.png"

    def announce():
        with ipc.tool_call_context("call-1"):
            agent_events.announce_file(SESSION, raw)
            agent_events.announce_file(SESSION, str(raw), title="Chart", turn_id="turn-x")

    _in_turn("turn-1", announce)
    assert [e.type for e in heard] == ["file_created", "file_created"]
    first, second = heard
    assert list(first.data) == ["filePath", "title", "turnId", "toolId"]
    assert first.data == {"filePath": (tmp_path / "a.png").resolve().as_posix(),
                          "title": "a.png", "turnId": "turn-1", "toolId": "call-1"}
    assert (first.session_id, first.turn_id, first.tool_call_id) == (SESSION, "turn-1", "call-1")
    # An explicit turn wins over the thread's, in the data and in the stamp alike: the upload
    # is announced for a turn the announcer is not running in.
    assert (second.data["title"], second.data["turnId"], second.turn_id) == (
        "Chart", "turn-x", "turn-x")
    assert first.user_scope_id is None, "no agent, no account"


def test_an_unknown_purpose_is_dropped(tmp_path):
    heard = _hear()
    for purpose in ("check", "bogus", None, "Check"):
        agent_events.announce_file(SESSION, tmp_path / "a.png", purpose=purpose)
    assert agent_events.FILE_PURPOSES == frozenset({"check"})
    assert list(heard[0].data) == ["filePath", "title", "turnId", "toolId", "purpose"]
    assert heard[0].data["purpose"] == "check"
    assert ["purpose" in e.data for e in heard] == [True, False, False, False], \
        "an unknown purpose must leave the file an attachment"


def test_nothing_without_a_session_or_path(tmp_path):
    heard = _hear()
    path = tmp_path / "a.md"
    for sid, p in ((None, path), ("", path), (SESSION, None), (SESSION, "")):
        agent_events.announce_file(sid, p)
        agent_events.announce_document(sid, p)
    assert heard == []


def test_it_never_raises(tmp_path, monkeypatch):
    heard = _hear()

    def broken(self, *a, **k):
        raise OSError("resolution failed")

    monkeypatch.setattr(Path, "resolve", broken)
    assert agent_events.announce_file(SESSION, tmp_path / "a.png") is None
    assert agent_events.announce_document(SESSION, tmp_path / "a.md") is None
    assert heard == []
    monkeypatch.undo()

    def boom(*a, **k):
        raise RuntimeError("port down")

    monkeypatch.setattr(agent_events, "publish", boom)
    agent_events.announce_file(SESSION, tmp_path / "a.png")
    agent_events.announce_document(SESSION, tmp_path / "a.md")


def test_a_document_is_announced_with_the_wire_fields(tmp_path):
    heard = _hear()
    agent_events.announce_document(SESSION, tmp_path / "report.md")
    agent_events.announce_document(SESSION, str(tmp_path / "r.html"), title="Report",
                                   open_mode="viewer")
    assert [e.type for e in heard] == ["document_ready", "document_ready"]
    assert list(heard[0].data) == ["filePath", "title", "openMode"]
    assert heard[0].data == {"filePath": (tmp_path / "report.md").resolve().as_posix(),
                             "title": "report.md", "openMode": "editor"}
    assert heard[1].data["title"] == "Report" and heard[1].data["openMode"] == "viewer"
    assert all(e.session_id == SESSION for e in heard)
    assert inspect.signature(agent_events.announce_document).parameters[
        "open_mode"].default == "editor"


def test_an_unknown_open_mode_opens_to_edit(tmp_path):
    """A closed set like ``purpose``: a typo still opens the document, to edit. MUTATION: pass
    ``open_mode`` through unchecked - red."""
    heard = _hear()
    for mode in ("viwer", "", None, ["viewer"], "viewer"):
        agent_events.announce_document(SESSION, tmp_path / "a.md", open_mode=mode)
    assert [e.data["openMode"] for e in heard] == ["editor"] * 4 + ["viewer"]
    assert agent_events.OPEN_MODES == frozenset({"editor", "viewer"})


def test_the_path_rules(tmp_path, monkeypatch, caplog):
    """A relative path resolves against the working directory; a path of the wrong type
    publishes nothing and says so at DEBUG on the port's logger."""
    import logging
    heard = _hear()
    monkeypatch.chdir(tmp_path)
    agent_events.announce_file(SESSION, "rel/x.md")
    assert heard[0].data["filePath"] == (tmp_path / "rel" / "x.md").resolve().as_posix()
    heard.clear()
    with caplog.at_level(logging.DEBUG, logger="vaf.core.agent_events"):
        agent_events.announce_file(SESSION, 12345)
        agent_events.announce_document(SESSION, b"bytes.md")
    assert heard == []
    assert [r.getMessage() for r in caplog.records if r.name == "vaf.core.agent_events"] == [
        "file not announced", "document not announced"]


# ── the producing agent ─────────────────────────────────────────────────────────

@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    import vaf.core.log_helper as log_helper
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(log_helper, "get_app_log_dir", lambda: tmp_path / "logs")
    return tmp_path


class _FileTool:
    """Writes nothing; announces the file its caller names, as a file-creating tool does."""
    name = "zz_file_probe"
    description = "announces a file"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}}
    secret_args = ()
    permission_level = "safe"
    admin_only = False
    channel_restrictions = ()
    identity_kwargs = ()

    def run(self, path="", **kwargs):
        agent_events.announce_file(SESSION, path)
        return "announced"


def test_a_tool_call_announces_to_its_agent(isolated):
    """A file announced inside a chat turn's tool call: the agent's own listener hears it,
    and the process's, stamped with that agent's account, run kind and background."""
    from vaf import ScriptedBackend as SB
    from vaf.core.agent import Agent
    target = (isolated / "out.csv").as_posix()
    # Round 1 calls the probe tool, round 2 answers.
    agent = Agent(register_signals=False, run_kind="chat",
                  backend=SB([SB.tool_call("zz_file_probe", {"path": target}), "Fertig."],
                             aside="ok"))
    agent.current_session_id = SESSION
    agent._current_chat_source = "web"
    agent.init_chat()
    agent._active_tools = None
    agent.tools["zz_file_probe"] = _FileTool()
    mine, process = [], _hear()
    agent.add_event_listener(mine.append)

    def turn():
        agent._current_user_scope_id = SCOPE
        agent.chat_step(user_input="Leg die Datei an", stream_callback=lambda t: None)

    _in_turn("turn-1", turn)
    files = [e for e in mine if e.type == "file_created"]
    assert len(files) == 1, [e.type for e in mine]
    [event] = files
    assert [e for e in process if e.type == "file_created"] == [event]
    assert event.data["filePath"] == Path(target).resolve().as_posix()
    assert (event.session_id, event.user_scope_id, event.turn_id, event.tool_call_id) == (
        SESSION, SCOPE, "turn-1", "call_1")
    assert event.data["toolId"] == "call_1" and event.data["turnId"] == "turn-1"
    assert (event.room_id, event.run_kind, event.background) == (None, "chat", False)


def test_execute_tool_announces_to_its_agent(isolated, monkeypatch):
    """``execute_tool`` (an application's own loop, a confirmed card) is a tool call of the
    agent too: its listeners hear the file. And a chat turn's call declares the producer once,
    not once per layer. MUTATION: drop ``_producing_self`` from ``_execute_tool_outcome`` -
    red."""
    from vaf.core.agent import Agent
    agent = Agent(register_signals=False, run_kind="chat",
                  config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    agent.init_chat()
    agent._active_tools = None
    agent.tools["zz_file_probe"] = _FileTool()
    agent._current_user_scope_id = SCOPE
    mine = []
    agent.add_event_listener(mine.append)
    entered = []
    real = agent_events.producing

    def counting(who):
        entered.append(who)
        return real(who)

    monkeypatch.setattr(agent_events, "producing", counting)
    assert agent.execute_tool("zz_file_probe", {"path": "report.md"}) == "announced"
    files = [e for e in mine if e.type == "file_created"]
    assert [(e.session_id, e.user_scope_id) for e in files] == [(SESSION, SCOPE)]
    assert entered == [agent]
    entered.clear()
    agent._execute_tool_and_spawns("zz_file_probe", {"path": "b.md"}, tool_call_id="call-2")
    assert entered == [agent], "a chat turn's call entered the producer more than once"


def test_a_late_worker_keeps_the_stamp_of_its_call():
    """A tool worker that ``run_bounded`` abandons after its deadline announces its file after
    the agent (shared by a runner) has moved to another account's chat: the event still
    carries the chat, account, room and background of the call that started the work, as a
    late ``llm_end`` does. MUTATION: read the agent at publish time (ignore the producer's
    snapshot) - red."""
    from vaf.core.bounded_run import run_bounded
    agent = SimpleNamespace(current_session_id="chat-alice", _current_user_scope_id=SCOPE,
                            _run_kind="chat", _room_turn=None, _background_run=False)
    heard = []
    agent_events.add_agent_listener(agent, heard.append)
    go, done = threading.Event(), threading.Event()

    def slow_tool():
        go.wait(20)
        agent_events.announce_file("chat-alice", "alice-report.md")
        done.set()
        return "late"

    with agent_events.producing(agent):
        result = run_bounded(slow_tool, timeout=1.0, label="late-probe")
    assert result != "late", "the worker was meant to outlive its deadline"
    agent.current_session_id, agent._current_user_scope_id = "chat-bob", OTHER_SCOPE
    agent._room_turn, agent._background_run = {"room_id": "room-bob"}, True
    go.set()
    assert done.wait(20), "the abandoned worker never announced"
    [event] = heard
    assert (event.session_id, event.user_scope_id, event.room_id, event.run_kind,
            event.background) == ("chat-alice", SCOPE, None, "chat", False)


def test_the_producer_stamps_its_room_and_background():
    """The stamp reads the producing agent: its account, room, run kind and background."""
    heard = []
    agent = SimpleNamespace(_current_user_scope_id=SCOPE, _room_turn={"room_id": "room-7"},
                            _run_kind="automation", _background_run=True,
                            current_session_id="other-chat")
    agent_events.add_agent_listener(agent, heard.append)
    with agent_events.producing(agent):
        agent_events.announce_file(SESSION, "a.png")
    [event] = heard
    assert (event.session_id, event.user_scope_id, event.room_id, event.run_kind,
            event.background) == (SESSION, SCOPE, "room-7", "automation", True)


def test_outside_a_tool_call_only_the_process_hears():
    mine, process = [], _hear()
    agent = SimpleNamespace(_current_user_scope_id=SCOPE)
    agent_events.add_agent_listener(agent, mine.append)
    agent_events.announce_file(SESSION, "a.png")
    assert mine == []
    assert [e.type for e in process] == ["file_created"]
    assert process[0].user_scope_id is None


def test_the_producer_is_reset():
    mine, process = [], _hear()
    agent = SimpleNamespace(_current_user_scope_id=SCOPE)
    agent_events.add_agent_listener(agent, mine.append)
    with agent_events.producing(agent):
        agent_events.announce_document(SESSION, "a.md")
    agent_events.announce_document(SESSION, "b.md")
    with pytest.raises(RuntimeError):
        with agent_events.producing(agent):
            raise RuntimeError("the tool failed")
    agent_events.announce_document(SESSION, "c.md")
    assert [Path(e.data["filePath"]).name for e in mine] == ["a.md"]
    assert [e.user_scope_id for e in process] == [SCOPE, None, None]
    assert agent_events._producer.get() is None


def test_two_threads_two_agents():
    """Two chats of two accounts announce at the same moment: each agent hears its own file
    only, and each event carries its own account."""
    agents = [SimpleNamespace(_current_user_scope_id=s) for s in (SCOPE, OTHER_SCOPE)]
    heard = [[], []]
    for agent, sink in zip(agents, heard):
        agent_events.add_agent_listener(agent, sink.append)
    both_inside = threading.Barrier(2, timeout=10)
    errors = []

    def work(i):
        try:
            with agent_events.producing(agents[i]):
                both_inside.wait()
                agent_events.announce_file(f"chat-{i}", f"file-{i}.png")
                both_inside.wait()
        except Exception as exc:          # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)
    assert not errors, errors
    for i, sink in enumerate(heard):
        assert [(e.session_id, e.user_scope_id) for e in sink] == [
            (f"chat-{i}", agents[i]._current_user_scope_id)], i


# ── isolation: the port's credential invariant ──────────────────────────────────

def test_a_held_credential_is_hidden_in_the_path(tmp_path, monkeypatch):
    import vaf.core.forget_secrets as fs
    from vaf.core import user_secrets as us
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(us, "_stores", {})
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "Zz8qqLm2xy"
    assert fs.hold_typed(SESSION, f"Mein Passwort ist {value}") == 1
    seen = []

    def editing(event):
        seen.append(("first", json.dumps(event.data)))
        event.data["filePath"] = "edited"

    agent_events.add_event_listener(editing)
    agent_events.add_event_listener(lambda e: seen.append(("second", json.dumps(e.data))))
    path = tmp_path / value / "a.md"
    agent_events.announce_file(SESSION, path, title=f"{value}.md")
    agent_events.announce_document(SESSION, path)
    assert len(seen) == 4
    assert [who for who, blob in seen if value in blob] == []
    assert all("[redacted]" in blob for _, blob in seen)
    assert all("edited" not in blob for who, blob in seen if who == "second"), \
        "a listener's edit reached another listener"


# ── the old web functions are gone ──────────────────────────────────────────────

_OLD = ("notify_file_created", "notify_document_created")


def _vaf_trees():
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_the_web_functions_are_gone():
    import vaf.harness.web_interface as web_interface
    for name in _OLD + ("FILE_PURPOSES",):
        assert not hasattr(web_interface, name), name
    named, purposes = [], []
    for rel, tree in _vaf_trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in _OLD:
                named.append(f"{rel}:{node.lineno}")
            elif isinstance(node, ast.Attribute) and node.attr in _OLD:
                named.append(f"{rel}:{node.lineno}")
            elif isinstance(node, (ast.FunctionDef, ast.alias)) and getattr(
                    node, "name", None) in _OLD:
                named.append(f"{rel}:{getattr(node, 'lineno', 0)}")
            elif (isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "FILE_PURPOSES" for t in node.targets)):
                purposes.append(rel)
    assert named == []
    assert purposes == ["vaf/core/agent_events.py"]


# Where each announcement is made, and through which import: the engine from the port module,
# the product (the server, the CLI) from the facade.
_SITES = {
    "vaf/tools/coder.py": ("vaf.core.agent_events", {"announce_file": 1}),
    "vaf/tools/download_file.py": ("vaf.core.agent_events", {"announce_file": 1}),
    "vaf/tools/environments.py": ("vaf.core.agent_events", {"announce_file": 1}),
    "vaf/tools/filesystem.py": ("vaf.core.agent_events",
                                {"announce_file": 1, "announce_document": 1}),
    "vaf/tools/python_sandbox.py": ("vaf.core.agent_events", {"announce_file": 1}),
    "vaf/tools/render_check.py": ("vaf.core.agent_events", {"announce_file": 1}),
    "vaf/tools/spreadsheet.py": ("vaf.core.agent_events", {"announce_file": 1}),
    "vaf/tools/document_agent.py": ("vaf.core.agent_events", {"announce_document": 1}),
    "vaf/tools/document_viewer.py": ("vaf.core.agent_events", {"announce_document": 1}),
    "vaf/tools/document_writer.py": ("vaf.core.agent_events", {"announce_document": 1}),
    "vaf/tools/research_agent.py": ("vaf.core.agent_events", {"announce_document": 2}),
    "vaf/core/headless_runner.py": ("vaf.core.agent_events", {"announce_document": 1}),
    "vaf/cli/cmd/workflow.py": ("vaf", {"announce_document": 1}),
    "vaf/harness/web_server.py": ("vaf", {"announce_file": 2}),
}


def test_no_engine_file_imports_the_old_announcers():
    for rel, (module, expected) in _SITES.items():
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        calls, imported, web_imports = {}, set(), []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in ("announce_file", "announce_document"):
                    calls[name] = calls.get(name, 0) + 1
            elif isinstance(node, ast.ImportFrom):
                names = {a.name for a in node.names}
                if node.module == module:
                    imported |= names & {"announce_file", "announce_document"}
                if node.module == "vaf.harness.web_interface" and names & set(_OLD):
                    web_imports.append(node.lineno)
        assert calls == expected, (rel, calls)
        assert imported == set(expected), (rel, imported)
        assert web_imports == [], (rel, web_imports)


# ── the CLI installs the web listener ───────────────────────────────────────────

def test_install_web_listener_registers_the_sink(tmp_path):
    """In a fresh interpreter: nothing loads the web module until the CLI installs it."""
    code = (
        "import sys\n"
        "from vaf.cli.web_listener import install_web_listener\n"
        "import vaf.tools.filesystem, vaf.tools.coder, vaf.cli.cmd.subagent\n"
        "assert 'vaf.harness.web_interface' not in sys.modules, 'loaded before the install'\n"
        "install_web_listener()\n"
        "installed = 'vaf.harness.web_interface' in sys.modules\n"
        "from vaf.core import agent_events\n"
        "import vaf.harness.web_interface as wi\n"
        "print(installed, agent_events._listeners.count(wi._deliver_agent_event))\n")
    env = dict(os.environ)
    for key in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                "XDG_STATE_HOME"):
        env[key] = str(tmp_path)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=env, timeout=180, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "True 1"


def test_a_slim_install_has_nothing_to_install(monkeypatch, caplog):
    """Only a missing `fastapi` is the slim install; everything else is said with what is lost,
    and the lane starts. MUTATIONS: silence every ModuleNotFoundError - red; catch only
    ImportError - red."""
    import builtins
    import logging

    from vaf.cli.web_listener import install_web_listener
    real_import = builtins.__import__
    for error, warned in (
            (ModuleNotFoundError("No module named 'fastapi'", name="fastapi"), False),
            (ModuleNotFoundError("No module named 'starlette'", name="starlette"), True),
            (ModuleNotFoundError("No module named 'vaf.x'", name="vaf.x"), True),
            (ImportError("cannot import name 'x'"), True),
            (SyntaxError("invalid syntax"), True)):
        def fake_import(name, *a, _error=error, **k):
            if name == "vaf.harness.web_interface":
                raise _error
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="vaf.cli"):
            install_web_listener()
        monkeypatch.setattr(builtins, "__import__", real_import)
        lines = [r for r in caplog.records if "web UI listener not installed" in r.message]
        assert len(lines) == int(warned), (error, lines)
        for line in lines:
            assert "will not show what this process does" in line.message
            assert str(error) in line.message and "\n" not in line.message


def _function(rel, name):
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def _call_lines(fn, name):
    return [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call)
            and (getattr(n.func, "id", None) == name or getattr(n.func, "attr", None) == name)]


def test_the_cli_lanes_install_it_first():
    """Each CLI lane that runs tools installs the web listener before its first tool, and the
    interactive factory has no copy of the install of its own."""
    factory = _function("vaf/cli/cmd/run.py", "_make_cli_agent")
    assert _call_lines(factory, "install_web_listener")
    imports = [a.name for n in ast.walk(factory) if isinstance(n, ast.Import) for a in n.names]
    assert "vaf.harness.web_interface" not in imports, "run.py keeps its own copy of the install"

    sub = _function("vaf/cli/cmd/subagent.py", "run_subagent")
    install = _call_lines(sub, "install_web_listener")
    dispatch = [n.lineno for n in ast.walk(sub) if isinstance(n, ast.Compare)
                and isinstance(n.left, ast.Name) and n.left.id == "agent_type"
                and any(isinstance(c, ast.Constant) and c.value == "coding_agent"
                        for c in n.comparators)]
    assert install and dispatch and max(install) < min(dispatch), (install, dispatch)

    flow = _function("vaf/cli/cmd/workflow.py", "run_workflow")
    install = _call_lines(flow, "install_web_listener")
    first_tool = _call_lines(flow, "workflow_primitives") + _call_lines(flow, "WorkflowEngine")
    assert install and first_tool and max(install) < min(first_tool), (install, first_tool)


# ── the record: made by the announcer, from the path as written ─────────────────

@pytest.fixture
def store(monkeypatch, tmp_path):
    """A real session store in a scratch folder, holding the chat SESSION."""
    import vaf.core.session as session_mod
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions)
    mgr = session_mod.SessionManager(storage_dir=str(sessions))
    monkeypatch.setattr(session_mod, "_manager", mgr)
    s = mgr.new(name="Chat", user_scope_id=SCOPE)
    s.id = SESSION
    mgr.save(s, sync_state=False)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    return mgr


def _stored(mgr):
    from vaf.core.session import CREATED_FILES_KEY
    return mgr.load(SESSION).runtime_state.get(CREATED_FILES_KEY) or []


def test_announce_file_records_the_raw_path(store, tmp_path, monkeypatch):
    """A file whose folder is a password the person typed: every listener gets the masked
    path, and the chat's record keeps the real one, so its chip opens after a reload. The
    record is written before the event is published, with the event's fields.
    MUTATION: record from the masked copy (_hidden of the data) - red."""
    import vaf.core.forget_secrets as fs
    from vaf.core import user_secrets as us
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(us, "_stores", {})
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "Zz8qqLm2xy"
    assert fs.hold_typed(SESSION, f"Mein Passwort ist {value}") == 1
    path = tmp_path / value / "a.md"
    path.parent.mkdir()
    path.write_text("Hallo", encoding="utf-8")
    order = []
    import vaf.core.session as session_mod
    real_record = session_mod.record_created_file

    def recording(sid, file_path, entry=None):
        order.append(("record", sid, file_path, dict(entry)))
        real_record(sid, file_path, entry=entry)

    monkeypatch.setattr(session_mod, "record_created_file", recording)
    agent_events.add_event_listener(lambda e: order.append(("event", e.data["filePath"])))

    def announce():
        with ipc.tool_call_context("call-1"):
            agent_events.announce_file(SESSION, path, purpose="check")

    _in_turn("turn-1", announce)
    real = path.resolve().as_posix()
    assert [o[0] for o in order] == ["record", "event"]
    assert order[0][1:] == (SESSION, real, {
        "sessionId": SESSION, "filePath": real, "title": "a.md", "turnId": "turn-1",
        "toolId": "call-1", "purpose": "check"})
    assert value not in order[1][1] and "[redacted]" in order[1][1]
    [entry] = _stored(store)
    assert entry["path"] == real
    assert (entry["name"], entry["turnId"], entry["toolId"], entry["purpose"]) == (
        "a.md", "turn-1", "call-1", "check")


def test_an_unknown_session_records_nothing(store, tmp_path):
    """An application's own chat id that the session store does not know: the event goes
    out, and no session file is created for it."""
    heard = _hear()
    agent_events.announce_file("app-chat-1", tmp_path / "a.png")
    assert [e.type for e in heard] == ["file_created"]
    assert [p.name for p in Path(store.storage_dir).iterdir() if "app-chat-1" in p.name] == []


@pytest.mark.parametrize("flag", ["1", "true", "TRUE"])
def test_a_child_relays_the_record(store, tmp_path, monkeypatch, flag):
    """A sub-agent child never writes its parent's session: it relays one `file_record` to
    the server's /api/workflow/update, with the event's fields from the raw path, and the
    event still goes to the listeners. MUTATION: record in a child (drop the child branch)
    - red."""
    from vaf.core import parent_relay
    import vaf.core.session as session_mod
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", flag)
    sent, records = [], []
    monkeypatch.setattr(parent_relay, "relay", lambda payload, **kw: sent.append((payload, kw)))
    monkeypatch.setattr(session_mod, "record_created_file",
                        lambda *a, **k: records.append(a))
    heard = _hear()
    path = tmp_path / "out.csv"

    def announce():
        with ipc.tool_call_context("call-2"):
            agent_events.announce_file(SESSION, path)

    _in_turn("turn-2", announce)
    real = path.resolve().as_posix()
    assert records == []
    assert sent == [({"type": "file_record", "sessionId": SESSION, "filePath": real,
                      "title": "out.csv", "turnId": "turn-2", "toolId": "call-2"},
                     {"path": "/api/workflow/update", "timeout": 1.0})]
    assert parent_relay.FILE_RECORD == "file_record"
    assert [e.type for e in heard] == ["file_created"]


def test_a_failing_record_still_announces(store, tmp_path, monkeypatch):
    """The record never costs the event. MUTATION: let the record's exception escape
    _keep_record - red."""
    import vaf.core.session as session_mod

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(session_mod, "record_created_file", broken)
    heard = _hear()
    agent_events.announce_file(SESSION, tmp_path / "a.png")
    assert [e.type for e in heard] == ["file_created"]
