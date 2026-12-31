# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The prompt interface (`_run_modern`: `tui_mode: modern`, or the fallback without Textual) reads
what is typed at it, and nothing else.

It has no web server in its process and takes nothing from the task queue. Typed text, commands,
`@file` references, a spoken line and a chat that cannot be read are driven through the REAL loop
with a recording terminal and a recording agent; nothing starts a server or a model. The two
session-command tests are about the web server's side, whose commands the service's runner takes.
"""
from __future__ import annotations

import contextlib
import io
import os
import re
import sys
import threading
import types
from pathlib import Path

import pytest

import vaf.cli.cmd.run as run_mod
from vaf.core.channel_ingress_policy import CHANNEL_TASK_SOURCES, MAIL_CHANNEL
from vaf.core.channels import CHAT_CHANNELS
from vaf.core.session import TurnStatus
from vaf.core.task_queue import TaskQueue, enqueue_system_command
from server_app import shared_app


ROOT = Path(__file__).resolve().parents[1]

SCOPE = "ab12cd34-0000-4000-8000-000000000001"


class _Stop(Exception):
    """Raised by the recorded os.execl, as the real one never returns."""


class _FakeTUI:
    """The terminal: records what the loop shows, answers the prompt from a script."""

    primary = "cyan"
    muted = "dim"
    accent = "magenta"

    def __init__(self, rec):
        self._rec = rec
        # A real Rich console: a markup error or an escape sequence behaves as on a terminal.
        self.console = rec["console"]

    def warning(self, msg, *a, **k):
        self._rec["warnings"].append(str(msg))

    def error(self, msg, *a, **k):
        self._rec["errors"].append(str(msg))

    def event(self, title, msg="", *a, **k):
        self._rec["events"].append((str(title), str(msg), k.get("style")))

    def confirm(self, *a, **k):
        return False

    def spinner(self, *a, **k):
        return contextlib.nullcontext()

    def listen_overlay(self, *a, **k):
        self._rec["mic_opened"] += 1
        return None

    def input_box(self, *a, **k):
        self._rec["prompts"] += 1
        script = self._rec["script"]
        step = script.pop(0) if script else None
        return step() if callable(step) else step

    def __getattr__(self, name):
        def _record(*a, **k):
            self._rec["other"].append(name)
        return _record


class _FakeAgent:
    provider = "deepseek"
    _event_listeners = ()      # `__getattr__` below would make it a function
    state_registry = None
    use_server = False
    api_backend = object()
    history: list = []
    LANGUAGE_NAMES_NATIVE: dict = {}

    def __init__(self, rec):
        self._rec = rec
        self.config = {}
        self._session_id = "cli-start"
        self.last_turn = TurnStatus()
        # The claim and the history, as Agent.load_session_context keeps them: a load of the
        # chat the agent already claims returns early and keeps what it holds.
        self.current_session_id = None
        self.history = []

    def chat_step(self, text, *a, **k):
        self._rec["chat_steps"].append(text)
        self._rec["turn_history"].append(list(self.history))
        if self._rec.get("chat_raises"):
            raise self._rec.pop("chat_raises")
        return "ok"

    def load_session_context(self, sid, *a, force=False, **k):
        self._rec["loaded"].append(sid)
        if not force and self.current_session_id == sid:
            return
        self.current_session_id = sid
        self.history = [{"role": "system", "content": f"history of {sid}"}]

    def get_token_usage(self):
        return (0, 0)

    def init_chat(self, *a, **k):
        self._rec["init_chat"] += 1
        self.history = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


class _NoThread:
    """No heartbeat or notifier may outlive the test."""

    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


@pytest.fixture
def modern_lane(monkeypatch, tmp_path):
    screen = io.StringIO()
    from rich.console import Console
    rec = {"screen": screen,
           "console": Console(file=screen, force_terminal=False, color_system=None, width=200),
           "warnings": [], "errors": [], "events": [], "other": [], "chat_steps": [],
           "turn_history": [],
           "loaded": [], "prompts": 0, "script": [], "mic_opened": 0, "init_chat": 0,
           "menu": 0, "execl": [], "repair": 0}

    import vaf.core.session as session_mod
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions_dir)
    monkeypatch.setattr(TaskQueue, "_instance", None)

    import vaf.cli.gate as gate_mod
    monkeypatch.setattr(gate_mod, "require_admin_password", lambda *a, **k: True)
    import vaf.core.at_rest_migration as at_rest
    monkeypatch.setattr(at_rest, "run_once", lambda *a, **k: None)
    import vaf.memory.reembed as reembed
    monkeypatch.setattr(reembed, "ensure_embedding_model_current", lambda *a, **k: None)
    monkeypatch.setattr(reembed, "read_status", lambda *a, **k: None)
    import vaf.cli.tui as tui_mod
    monkeypatch.setattr(tui_mod, "TUI", lambda *a, **k: _FakeTUI(rec))
    from vaf.cli.themes import ThemeManager
    monkeypatch.setattr(ThemeManager, "set_theme", staticmethod(lambda *a, **k: None))
    import vaf.core.subagent_ipc as ipc_mod
    monkeypatch.setattr(ipc_mod, "set_current_session_id", lambda *a, **k: None)
    monkeypatch.setattr(ipc_mod, "cleanup_other_sessions", lambda *a, **k: None)
    import vaf.vendor.langid as langid_mod
    monkeypatch.setattr(langid_mod, "classify", lambda *a, **k: ("en", 1.0))
    import vaf.core.speech as speech_mod
    monkeypatch.setattr(speech_mod, "get_speech_manager",
                        lambda: types.SimpleNamespace(stop=lambda: None))

    monkeypatch.setattr(run_mod, "threading",
                        types.SimpleNamespace(Thread=_NoThread, Event=threading.Event))
    monkeypatch.setattr(run_mod, "_check_and_install_git", lambda tui: True)
    monkeypatch.setattr(run_mod, "_check_subagent_results", lambda tui, agent: [])
    monkeypatch.setattr(run_mod, "_make_cli_agent", lambda *a, **k: _FakeAgent(rec))

    import vaf.cli.cmd.settings as settings_mod

    def _menu(*a, **k):
        rec["menu"] += 1
        return False
    monkeypatch.setattr(settings_mod, "main_menu", _menu)
    # The settings branch resets sys.stdout to the raw stream; give it back afterwards.
    monkeypatch.setattr(sys, "stdout", sys.stdout)

    import vaf.core.service_health as health_mod

    def _repair(*a, **k):
        rec["repair"] += 1
        return {"ok": True}
    monkeypatch.setattr(health_mod, "repair_service_stack", _repair)

    def _execl(*a, **k):
        rec["execl"].append(a)
        raise _Stop("execl")
    monkeypatch.setattr(os, "execl", _execl)

    # A loop that broke its console falls back to input(); here that ends the run instead of
    # reading the test runner's stdin forever.
    def _no_stdin(*a, **k):
        raise EOFError
    monkeypatch.setattr("builtins.input", _no_stdin)

    import vaf.core.instance as instance_mod
    monkeypatch.setattr(instance_mod, "find_service", lambda: None)

    def run(console_breaks=False):
        run_mod._run_modern(None, False, "vaf", session_id=None)
        if not console_breaks:
            # A loop that broke its console runs on in the fallback and proves nothing.
            assert rec["errors"] == [], rec["errors"]
            assert not [w for w in rec["warnings"] if "standard input" in w], rec["warnings"]
        return rec

    lane = types.SimpleNamespace(run=run, rec=rec, tmp=tmp_path, monkeypatch=monkeypatch,
                                 instance=instance_mod)
    return lane


def _owner_scope() -> str:
    from vaf.core.config import get_local_admin_scope_id
    return str(get_local_admin_scope_id())


def test_typed_settings_still_opens_the_menu(modern_lane):
    modern_lane.rec["script"] = ["settings", None]
    rec = modern_lane.run()
    assert rec["menu"] == 1 and rec["chat_steps"] == []


def test_typed_quit_still_ends_the_loop(modern_lane):
    modern_lane.rec["script"] = ["quit", "never read"]
    rec = modern_lane.run()
    assert rec["prompts"] == 1 and rec["chat_steps"] == []


def test_typed_file_reference_is_still_expanded(modern_lane):
    (modern_lane.tmp / "secret.txt").write_text("SECRET-LINE-0001\n", encoding="utf-8")
    modern_lane.rec["script"] = [f"@{(modern_lane.tmp / 'secret.txt').as_posix()} hi", None]
    rec = modern_lane.run()
    assert len(rec["chat_steps"]) == 1 and "SECRET-LINE-0001" in rec["chat_steps"][0]


def test_typed_quit_after_the_prompt_broke_still_ends_the_loop(modern_lane):
    """The prompt fails (no console); the fallback reads typed input, commands included.
    MUTATION: hand the fallback's line to the agent - red."""
    def _breaks():
        raise RuntimeError("console gone")
    modern_lane.rec["script"] = [_breaks]
    typed = ["quit"]

    def _typed(*a, **k):
        if typed:
            return typed.pop(0)
        raise EOFError
    modern_lane.monkeypatch.setattr("builtins.input", _typed)
    rec = modern_lane.run(console_breaks=True)
    assert any("standard input" in w for w in rec["warnings"])
    assert rec["chat_steps"] == [], "typed quit was handed to the agent as chat text"
    assert typed == [], "the fallback never read the typed input"


def test_a_queued_task_stays_in_the_queue(modern_lane):
    """This loop runs what is typed at it and nothing from the queue: a task that is there before
    the first prompt, or arrives while the loop runs, is neither run nor taken, and what is typed
    runs in the terminal's own chat. MUTATION: put a poll of the queue back before the prompt -
    red."""
    def _task(sid, text):
        TaskQueue().add(session_id=sid, input_text=text, source="web",
                        metadata={"enqueue_session_id": sid, "user_scope_id": _owner_scope()})
    _task("web-chat-0001", "queued before")

    def _arrives():
        _task("web-chat-0002", "queued meanwhile")
        return "typed"
    modern_lane.rec["script"] = [_arrives, None]
    rec = modern_lane.run()
    assert rec["chat_steps"] == ["typed"] and rec["prompts"] == 2
    assert not {"web-chat-0001", "web-chat-0002"} & set(rec["loaded"])
    tq = TaskQueue()
    assert tq.get_queue_size() == 2 and tq._session_inflight == {}
    assert rec["warnings"] == []


def test_channel_task_sources_is_the_one_composition():
    assert CHANNEL_TASK_SOURCES == CHAT_CHANNELS + (MAIL_CHANNEL,)
    pattern = re.compile(r"""\+\s*\(\s*["']email["']\s*,\s*\)""")
    offenders = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(path.relative_to(ROOT).as_posix())
    assert offenders == [], f"compose CHANNEL_TASK_SOURCES instead: {offenders}"
    runner = (ROOT / "vaf" / "core" / "headless_runner.py").read_text(encoding="utf-8")
    # The history window, the workflow switch, and what may be held back before it is sent.
    assert runner.count("in CHANNEL_TASK_SOURCES") == 3


# Whose session commands this lane follows. LOAD_SESSION appends the named chat's messages to
# this terminal's agent, whose next turn then runs in that chat as the owner; NEW_SESSION and
# RENAME_SESSION move and rename this terminal's session. The web server stamps each with the
# connection's scope, and only the owner's are followed. RELOAD_CONFIG moves no session.
_BOB_SID = "web-chat-0010"


def _ws_commands(monkeypatch, tmp_path, frames):
    """Drive the real WebSocket handler as a signed-in account (Bob) and return what it
    queued through enqueue_system_command."""
    import json
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    import vaf.auth.permissions as permissions
    import vaf.core.session as session_mod
    import vaf.core.task_queue as tq_mod
    import vaf.harness.web_server as real_server

    sessions_dir = tmp_path / "ws-sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions_dir)
    mgr = session_mod.SessionManager(storage_dir=str(sessions_dir))
    monkeypatch.setattr(real_server, "session_mgr", mgr)
    s = mgr.new(name="Bobs Chat", user_scope_id=SCOPE)
    s.id = _BOB_SID
    mgr.save(s)

    async def _unknown(scope):
        return ("unknown", "")
    monkeypatch.setattr(permissions, "account_standing_async", _unknown)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    queued = []
    monkeypatch.setattr(tq_mod, "enqueue_system_command",
                        lambda command, **k: queued.append((command, k.get("user_scope_id"))))
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "2", "user_scope_id": SCOPE, "username": "bob", "role": "user"},
                       "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("127.0.0.1", 40001)).websocket_connect(
            f"/ws?token={token}") as ws:
        for frame in frames:
            ws.send_text(json.dumps(frame))
        import time
        deadline = time.monotonic() + 10
        while len(queued) < len(frames) and time.monotonic() < deadline:
            time.sleep(0.05)
    return queued


def test_the_web_server_stamps_the_connections_scope_on_session_commands(monkeypatch, tmp_path):
    queued = _ws_commands(monkeypatch, tmp_path, [
        {"type": "load_session", "id": _BOB_SID},
        {"type": "rename_session", "id": _BOB_SID, "newName": "Neu"},
        {"type": "new_session"},
    ])
    by_name = {c.split(":", 1)[0]: scope for c, scope in queued}
    assert by_name == {"LOAD_SESSION": SCOPE, "RENAME_SESSION": SCOPE, "NEW_SESSION": SCOPE}, queued


def test_the_terminal_lane_does_not_import_the_service_runner():
    """Importing `vaf.core.headless_runner` hides the GPU from in-process torch for the rest
    of the process (its module-level `hide_gpu_from_inprocess_torch()`), and the terminal
    runs speech and speaker id in-process. Comments do not count, only import statements.
    MUTATION: `from vaf.core.headless_runner import answer_failed_load` in `_open_chat` -
    red."""
    import ast
    tree = ast.parse((ROOT / "vaf" / "cli" / "cmd" / "run.py").read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.startswith("vaf.core.headless_runner")]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith("vaf.core.headless_runner") or (
                    module == "vaf.core" and any(a.name == "headless_runner"
                                                 for a in node.names)):
                found.append(module)
    assert found == [], found


def test_a_session_command_counts_as_nobodys_turn_in_the_queue(monkeypatch):
    """Scoped or not, a system command is housekeeping for the queue's fairness and for the
    revocation's stop: counted as the account's, revoking it would stop the shared command
    session and drop every account's queued commands."""
    from vaf.core.trust import _scope_key
    monkeypatch.setattr(TaskQueue, "_instance", None)
    enqueue_system_command(f"LOAD_SESSION:{_BOB_SID}", user_scope_id=SCOPE)
    tq = TaskQueue()
    assert tq.sessions_for_scope(SCOPE) == set()
    assert tq.is_busy_for_scope(_scope_key(SCOPE), _scope_key) is False
    tq.add(session_id=_BOB_SID, input_text="Hallo", source="web", metadata={"user_scope_id": SCOPE})
    assert tq.sessions_for_scope(SCOPE) == {_BOB_SID}
    assert tq.is_busy_for_scope(_scope_key(SCOPE), _scope_key) is True


def _unreadable_terminal_chat(lane):
    """Every session the run did not create in the test reads; the chat this terminal opened
    at start cannot be read any more (a damaged file, a key that no longer opens it)."""
    from vaf.core.session import SessionManager
    real_load = SessionManager.load
    readable = set()

    def load(self, session_id, *a, **k):
        if session_id not in readable:
            raise ValueError("cannot decrypt")
        return real_load(self, session_id, *a, **k)
    lane.monkeypatch.setattr(SessionManager, "load", load)
    lane.monkeypatch.setattr(_FakeTUI, "confirm", lambda self, *a, **k: True)
    return readable


def test_an_unreadable_terminal_chat_still_switches_and_quits(modern_lane):
    """The terminal's chat cannot be read: a message is not run, and the commands still are,
    so `session <id>` switches away, the next message runs and is saved in the chat switched
    to, and `quit` ends the loop. MEASURED BEFORE THE FIX: the chat was opened before the
    command dispatch and raised, so the switch and quit failed the same way and the loop
    never ended on its own. MUTATION: open the chat without catching its failure - red; run
    the message although the chat could not be opened - red."""
    from vaf.core.session import SessionManager
    readable = _unreadable_terminal_chat(modern_lane)
    mgr = SessionManager()
    other = mgr.new(name="Other", user_scope_id=_owner_scope())
    other.add_message("user", "LINE-OF-OTHER")
    mgr.save(other)
    readable.add(other.id)
    modern_lane.rec["script"] = ["Erste Frage", f"/session {other.id}", "Zweite Frage", "quit",
                                 "never read"]
    rec = modern_lane.run(console_breaks=True)
    assert rec["chat_steps"] == ["Zweite Frage"]
    assert rec["prompts"] == 4, "the loop did not end at quit"
    assert rec["loaded"][-1] == other.id
    held = [m.content for m in mgr.load(other.id).messages]
    assert held[:2] == ["LINE-OF-OTHER", "Zweite Frage"], held
    failures = [e for e in rec["errors"] if e.startswith("This chat cannot be opened")]
    assert len(failures) == 2 and rec["errors"] == failures, rec["errors"]
    assert not [w for w in rec["warnings"] if "standard input" in w], rec["warnings"]


def test_a_spoken_turn_runs_in_the_terminal_chat(modern_lane):
    """`listen` runs what was said as a turn of the terminal's chat, like a typed one, and stores
    it there. MUTATION: run the spoken line without binding the terminal's chat - red."""
    modern_lane.monkeypatch.setattr(_FakeTUI, "listen_overlay", lambda self, *a, **k: "Sprachfrage")
    modern_lane.rec["script"] = ["listen", None]
    from vaf.core.session import SessionManager
    mgr = SessionManager()
    rec = modern_lane.run()
    assert rec["chat_steps"] == ["Sprachfrage"]
    [terminal] = [p.stem for p in Path(mgr.storage_dir).glob("*.json")]
    assert rec["loaded"] == [terminal]
    assert [(m.role, m.content) for m in mgr.load(terminal).messages] == [
        ("user", "Sprachfrage"), ("assistant", "")]


def _damage_the_terminal_chat(lane, then):
    """A script step: the chat this run opened at start (the only one in the store) is
    damaged on disk, so it cannot be read any more; the step then types `then`."""
    from vaf.core.session import SessionManager
    damaged = {}

    def step():
        [path] = list(Path(SessionManager().storage_dir).glob("*.json"))
        path.write_bytes(b"\x00 damaged, not a chat \x00")
        damaged["path"] = path
        return then
    return step, damaged


def test_quit_never_saves_over_a_terminal_chat_that_cannot_be_read(modern_lane):
    """Quit with the default answer, save: the stale copy held in memory must not overwrite
    the file that could not be read. MEASURED BEFORE THE FIX: the loop kept that copy as
    its session after the failed open, and quit's save wrote it over the file. MUTATION:
    keep the previous session when the open fails - red; drop the guard in `_handle_exit` -
    red."""
    modern_lane.monkeypatch.setattr(_FakeTUI, "confirm", lambda self, *a, **k: True)
    step, damaged = _damage_the_terminal_chat(modern_lane, "quit")
    # A first turn, so the copy in memory holds messages and quit would offer to save it.
    modern_lane.rec["script"] = ["Erste Frage", step, "never read"]
    rec = modern_lane.run(console_breaks=True)
    assert damaged["path"].read_bytes() == b"\x00 damaged, not a chat \x00"
    assert rec["prompts"] == 2 and rec["chat_steps"] == ["Erste Frage"]
    assert len(rec["errors"]) == 1 and rec["errors"][0].startswith("This chat cannot be opened")


def test_export_of_a_terminal_chat_that_cannot_be_read_writes_nothing(modern_lane):
    """MUTATION: drop the guard in `/export` - red (it exported a stale or a foreign chat,
    or failed with a loop error)."""
    target = modern_lane.tmp / "export.md"
    step, damaged = _damage_the_terminal_chat(modern_lane, f"/export {target.as_posix()}")
    modern_lane.rec["script"] = ["Erste Frage", step, None]
    rec = modern_lane.run(console_breaks=True)
    assert not target.exists()
    assert [w for w in rec["warnings"] if "nothing to export" in w], rec["warnings"]
    assert len(rec["errors"]) == 1 and rec["errors"][0].startswith("This chat cannot be opened")
