# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The nine places that start a sub-agent or a workflow in a process of its own, each called
through the product code that starts it, and a program that is such a child.

Not a test module: tests/test_spawn_without_a_shell.py uses it in three ways.

- ``SITES[name](text, patch, work)`` runs one place with ``text`` as the task, the topic or
  the values.
- ``python spawn_sites.py child <vaf arguments>`` is VAF's own command line whose agents write
  down what they were handed (``PROBE_DIR``) and do nothing else. ``batch`` runs several such
  command lines in one process.
- ``python spawn_sites.py drive <file>`` is a parent: it runs places for real, each in the lanes
  asked for, and writes down what every child got. No window opens: no terminal program is
  started, only what it would run, without the parent's environment. ``all`` is the whole
  table, less than a second each.

    PROBE_DIR=<empty folder> HOME=<scratch> python tests/spawn_sites.py drive all

No process of this file reaches a VAF that runs on the machine: `_refuse_vaf_ports`; ``dial``
tries.
"""
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CHAT = "green123456"
SCOPE = "ab12cd34-0000-4000-8000-000000000001"      # synthetic account


# ── the nine places ──────────────────────────────────────────────────────────

def prepare(patch) -> None:
    """What every place asks before it starts a process."""
    from vaf.core.config import Config
    real_get = Config.get.__func__
    patch(Config, "get", classmethod(
        lambda cls, key, default=None: True if key == "sub_agents_in_separate_terminals"
        else real_get(cls, key, default)))
    for name in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_IN_WORKFLOW_TERMINAL"):
        os.environ.pop(name, None)


def recorded_starts(patch, folder):
    """A real task store under `folder`, and an opener that starts nothing: ``ipc`` and
    ``opened``, one ``(argv, title, extra_env)`` per start."""
    from vaf.core import subagent_ipc
    from vaf.core.platform import Platform
    patch(Platform, "vaf_dir", staticmethod(lambda: Path(folder) / "vaf"))
    ipc, opened = subagent_ipc.SubAgentIPC(), []
    patch(subagent_ipc, "get_ipc", lambda: ipc)
    patch(Platform, "open_new_terminal", staticmethod(
        lambda argv, title=None, extra_env=None: opened.append((argv, title, extra_env)) or True))
    prepare(patch)
    return SimpleNamespace(ipc=ipc, opened=opened)


def _coder(text, patch, work):
    from vaf.tools.coder import CodingAgentTool
    # A sentence before it, so that no word of the text reads as a question about history.
    return CodingAgentTool().run(task=f"Create a page. {text}")


def _librarian(text, patch, work):
    from vaf.tools.librarian import LibrarianTool
    return LibrarianTool().run(task=text)


def _browser(text, patch, work):
    import vaf.core.browser_interactive as browser
    from vaf.core import browser_pool
    from vaf.tools.browser_agent import BrowserAgentTool
    patch(browser_pool, "get_browser_pool", lambda: SimpleNamespace(resolve=lambda scope: None))
    patch(browser, "register_run_browser", lambda *a, **k: None)
    patch(browser, "stop_for_agent_run", lambda *a, **k: None)
    patch(browser, "agent_run_ended", lambda *a, **k: None)
    os.environ["VAF_SPAWN_BROWSER_SUBAGENT"] = "1"
    try:
        return BrowserAgentTool().run(task=text)
    finally:
        del os.environ["VAF_SPAWN_BROWSER_SUBAGENT"]


def _document(text, patch, work):
    from vaf.tools.document_agent import DocumentAgentTool
    return DocumentAgentTool().run(task=text)


def _research(text, patch, work):
    from vaf.tools.research_agent import ResearchAgentTool
    return ResearchAgentTool().run(topic=text)


def _learn(text, patch, work):
    from vaf.tools.learn_document import LearnDocumentTool
    source = work / "notes.md"
    source.write_text("notes", encoding="utf-8")
    patch(sys.modules["vaf.tools.filesystem"], "is_safe_path", lambda p, **k: (True, str(p)))
    return LearnDocumentTool().run(path=str(source), document_title=text, _agent=SimpleNamespace())


def _learn_button(text, patch, work):
    """The web interface's learn button, through the real /ws handler."""
    import jwt
    from server_app import shared_app
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    import vaf.auth.permissions as permissions
    from vaf.core.platform import Platform
    from vaf.core.session import get_session_attachments_dir
    import vaf.harness.web_server as server
    import vaf.tools.learn_job as learn_job

    async def _unknown(scope):
        return ("unknown", "")

    async def _not_learned(digest, scope):
        return None
    # A stored attachment lies in the account's own folder: the file is judged for the account.
    patch(Platform, "documents_dir", staticmethod(lambda: work))
    source = get_session_attachments_dir(CHAT, SCOPE) / "attachment.md"
    source.write_text("notes", encoding="utf-8")
    chat = SimpleNamespace(runtime_state={"sidebar_documents": [
        {"name": text.strip(), "path": str(source)}]})
    patch(permissions, "account_standing_async", _unknown)
    patch(crypto, "get_jwt_secret", lambda: "s" * 32)
    patch(learn_job, "find_completed_learn", _not_learned)
    patch(server, "_ws_session_owner_ok", lambda *a, **k: (True, chat))
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "alice", "user_scope_id": SCOPE, "username": "alice", "role": "user"},
                       "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("127.0.0.1", 40002)).websocket_connect(f"/ws?token={token}") as ws:
        ws.send_text(json.dumps({"type": "learn_document_start", "sessionId": CHAT, "name": text}))
        while True:
            frame = ws.receive_json()
            if str(frame.get("type", "")).startswith("learn_"):
                return json.dumps(frame)


def _saved_workflow(text, patch, work):
    from vaf.workflows import background
    return background.start_saved("deep_research", {"topic": text}, name="Deep Research", session_id=CHAT,
                                  user_scope_id=SCOPE, user_role="user")


def _temporary_workflow(text, patch, work):
    from vaf.workflows import background
    # Its name is the title of its window, and one that starts with "-" is no option.
    return background.start_temp('-rf "R & D"\nü', [{"input": text, "tool": "web_search", "output": "a"}],
                                 {"topic": text}, session_id=CHAT, user_scope_id=SCOPE,
                                 user_role="user", user_intent=text)


#: name -> (the source file that starts it, the call)
SITES = {
    "coder": ("vaf/tools/coder.py", _coder),
    "librarian": ("vaf/tools/librarian.py", _librarian),
    "browser": ("vaf/tools/browser_agent.py", _browser),
    "document": ("vaf/tools/document_agent.py", _document),
    "research": ("vaf/tools/research_agent.py", _research),
    "learn": ("vaf/tools/learn_document.py", _learn),
    "learn button": ("vaf/harness/web_server.py", _learn_button),
    "saved workflow": ("vaf/workflows/background.py", _saved_workflow),
    "temporary workflow": ("vaf/workflows/background.py", _temporary_workflow),
}


def run_site(name, text, patch, work):
    import vaf.tools.filesystem     # noqa: F401 - patched by name in _learn
    from vaf.core.subagent_ipc import session_context
    with session_context(CHAT):
        return SITES[name][1](text, patch, Path(work))


# ── the child: VAF's command line, its agents write down what they got ─────────

def _be_a_child(heard) -> None:
    """Replace what the agents do; ``heard(value)`` gets what each was handed."""
    import vaf.cli.web_listener as web_listener
    import vaf.core.subagent_debug as subagent_debug
    web_listener.install_web_listener = lambda *a, **k: None      # nothing posts to a running VAF
    subagent_debug.get_debug_root_dir = lambda: Path(os.environ["PROBE_DIR"]) / "debug"

    import vaf.tools.learn_job as learn_job
    from vaf.tools.browser_agent import BrowserAgentTool
    from vaf.tools.coder import CodingAgentTool
    from vaf.tools.document_agent import DocumentAgentTool
    from vaf.tools.librarian import LibrarianTool
    from vaf.tools.research_agent import ResearchAgentTool

    # Each by the argument its tool reads: a text handed over under another name is not heard.
    def _tool(name):
        return lambda self, **kwargs: heard(kwargs[name]) or "done"
    for tool in (BrowserAgentTool, CodingAgentTool, DocumentAgentTool, LibrarianTool):
        tool.run = _tool("task")
    ResearchAgentTool.run = _tool("topic")
    learn_job.run_learn_job = lambda spec: heard(spec) or "done"

    import vaf.core.automation as automation
    import vaf.workflows.engine as engine
    import vaf.workflows.templates as templates
    import vaf.workflows.tool_overlay as tool_overlay
    templates.get_template = lambda workflow_id: {"name": "Deep Research", "variables": {"topic": "t"},
                                                  "steps": [{"input": "{topic}", "tool": "web_search",
                                                             "output": "a"}]}
    tool_overlay.workflow_primitives = lambda: {"web_search": object()}

    def _execute(self, steps, variables=None, **kwargs):
        heard({"variables": variables, "inputs": [s.input_template for s in steps], "name": self._workflow_name})
        return SimpleNamespace(success=True, paused=False, error=None, final_output="done", outputs={},
                               steps=steps, project_path=None, supplied_path_refused=False,
                               preexisting_files=())
    engine.WorkflowEngine.execute = _execute

    def _run_task(self, task, callback=None, new_terminal=True, on_outcome=None, **kwargs):
        heard(task.prompt)
        on_outcome(SimpleNamespace(completed=True, text="done"))
        return "done"
    automation.AutomationManager.run_task = _run_task


def _child(arguments) -> None:
    folder = Path(os.environ["PROBE_DIR"])

    def heard(value):
        got = {"heard": value, "cwd": os.getcwd(), "pid": os.getpid(),
               "session": os.environ.get("VAF_SESSION_ID"), "task_id": os.environ.get("VAF_TASK_ID"),
               "quoted": os.environ.get("PROBE_VALUE"), "title": os.environ.get("VAF_TERMINAL_TITLE")}
        (folder / f"heard-{os.getpid()}.json").write_text(json.dumps(got), encoding="utf-8")
    _be_a_child(heard)
    sys.argv = ["vaf", *arguments]
    from vaf.main import main
    main()


def _batch(cases_file) -> None:
    """Every case is a command line and the text of its task, ``{"args", "text"}``; without
    ``text`` nothing is stored. A case that raises says so in its own row and the next one runs;
    the report is written after every case, so one that ends the process hides no earlier one."""
    got = []
    _be_a_child(got.append)
    from vaf.core.subagent_ipc import get_ipc
    from vaf.main import app
    report = []
    for case in json.loads(Path(cases_file).read_text(encoding="utf-8")):
        got.clear()
        ipc = get_ipc()
        task_id = ipc.create_task("probe", "a task")
        if "text" in case:
            assert ipc.store_task_payload(task_id, case["text"])
        code = crash = None
        try:
            # The command's own exit code comes back as the value (typer.Exit), or as SystemExit.
            code = app([*case["args"], "--task-id", task_id], standalone_mode=False)
        except SystemExit as exc:
            code = exc.code
        except BaseException as exc:                    # noqa: BLE001 - belongs to this case
            crash = f"{type(exc).__name__}: {exc}"
        task = ipc.find_task(task_id)
        report.append({"heard": list(got), "exit": code, "crash": crash,
                       "status": getattr(task, "status", None), "error": getattr(task, "error", None)})
        Path(cases_file).with_name("report.json").write_text(json.dumps(report), encoding="utf-8")


# ── the parent: places for real, in every lane ──────────────────────────────

LANES = ("piped", "linux", "macos", "windows")

#: What a window has here without VAF's help: where this probe lives. What VAF has to hand over
#: is missing there, as in a real window.
_OF_THE_PROBE = ("PATH", "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                 "XDG_STATE_HOME", "PYTHON_KEYRING_BACKEND", "PROBE_DIR", "VAF_LOG_DIR")


def _as_the_terminal_program_would(command):
    """What xterm and osascript start, and where: in an environment of their own and in another
    folder. ``(command, options)`` for Popen; neither program is started here."""
    if command[0] == "xterm":
        program = command[command.index("-e") + 1:]
    else:
        assert command[0] == "osascript", command
        program = ["/bin/sh", "-c", command[-1]]        # `do script` types its line into a shell
    return program, {"cwd": "/", "env": {k: os.environ[k] for k in _OF_THE_PROBE if k in os.environ}}


def open_in_lane(opener, lane, started):
    """`opener` (the real Platform.open_new_terminal) as it is on another system. Every process
    it starts is appended to `started`."""
    from test_restart_reexec_argv import crt_parse

    from vaf.core.platform import Platform

    real = subprocess.Popen

    def _popen(command, *args, **kwargs):
        assert isinstance(command, list) and "shell" not in kwargs, command
        if lane == "windows":
            # One line for CreateProcess, split by the C runtime; the console flag means
            # nothing on this system.
            kwargs.pop("creationflags", None)
            command = crt_parse(subprocess.list2cmdline(command))
        elif lane != "piped":
            command, kwargs = _as_the_terminal_program_would(command)
        started.append(real(command, *args, **kwargs))
        return started[-1]

    def _open(argv, title=None, extra_env=None):
        saved = {name: Platform.__dict__[name] for name in ("is_windows", "is_macos", "has_command")}
        mode = os.environ.get("VAF_WEBUI_ACTIVE")
        try:
            Platform.is_windows = staticmethod(lambda: lane == "windows")
            Platform.is_macos = staticmethod(lambda: lane == "macos")
            Platform.has_command = staticmethod(lambda name: name == "xterm")
            os.environ["VAF_WEBUI_ACTIVE"] = "1" if lane == "piped" else ""
            subprocess.Popen = _popen
            return opener(argv, title=title, extra_env=extra_env)
        finally:
            subprocess.Popen = real
            for name, value in saved.items():
                setattr(Platform, name, value)
            if mode is None:
                del os.environ["VAF_WEBUI_ACTIVE"]
            else:
                os.environ["VAF_WEBUI_ACTIVE"] = mode
    return _open


def _automation(text, work):
    from vaf.core.automation import AutomationManager, AutomationTask
    manager = AutomationManager()
    task = AutomationTask(id="ab12cd34", name=f"daily {text[:80]}", prompt=text)
    manager.tasks[task.id] = task
    manager._save_task(task)
    return manager.run_task(task, new_terminal=True)


def _drive(spec_file) -> None:
    """``{"text", "runs": [[place, lane], ...]}``, or the word ``all``. Writes report.json into
    PROBE_DIR: for every run what the parent stored and what the child was handed."""
    work = Path(os.environ["PROBE_DIR"])
    if spec_file == "all":
        spec = {"text": AWKWARD + "x" * 100_000,
                "runs": [[site, lane] for site in [*SITES, "automation"] for lane in LANES]}
    else:
        spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        os.environ.pop(name, None)

    import vaf.core.python_start as python_start
    import vaf.core.subagent_spawn as spawn
    from vaf.core.platform import Platform
    from vaf.core.subagent_ipc import get_ipc

    def _command(*args, **kwargs):
        return [sys.executable, str(Path(__file__).resolve()), "child", *[str(a) for a in args]]
    spawn.vaf_command = python_start.vaf_command = _command
    prepare(setattr)
    here = work / "a folder it's \"R&D\" ü"
    here.mkdir()
    os.chdir(here)
    real, report = Platform.open_new_terminal, []
    for place, lane in spec["runs"]:
        started = []
        Platform.open_new_terminal = staticmethod(
            open_in_lane(real, lane, started))
        answer = (_automation(spec["text"], here) if place == "automation"
                  else run_site(place, spec["text"], setattr, here))
        row = {"place": place, "lane": lane, "answer": str(answer)[:200], "started": len(started)}
        if started:
            started[0].wait(120)
            # Taken by its new file, not by the pid: a venv's python can be a launcher (Windows).
            files = list(work.glob("heard-*.json"))
            row["child"] = json.loads(files[0].read_text(encoding="utf-8")) if files else None
            for file in files:
                file.unlink()
            row["exit"] = started[0].returncode
            if row["child"] and place != "automation":
                task_id = row["child"]["task_id"]
                row["stored"] = get_ipc().get_task_payload(task_id)
                row["known"] = task_id in str(answer)
                found = get_ipc().find_task(task_id)
                row["status"] = found.status if found else None
        report.append(row)
        print(place, lane, row.get("exit"), row.get("status"), flush=True)
    (work / "report.json").write_text(json.dumps(report), encoding="utf-8")


#: Lines, what cmd.exe, a POSIX shell and AppleScript each act on, umlauts and control characters.
AWKWARD = ("R & D report\nline two: say \"hi\" & it's 50% of %USERNAME% ^ | <x> $HOME `id` $(id)\r\n"
           "tab\tback\\slash\\\" end\\\n\x15\x01\x7fÄÖÜ ß 日本 \U0001f600 -rf --task ")


# ── VAF's own ports ─────────────────────────────────────────────────────────

def _refuse_vaf_ports() -> tuple:
    """Refuse the ports of a running VAF in this process: a finished sub-agent posts to the
    server's, and the suite's guard (tests/conftest.py) holds in the pytest process only.
    Returns the ports, the list of scripts/hostile_env.py."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from hostile_env import _VAF_SERVICE_PORTS as ports, local_address
    finally:
        sys.path.pop(0)
    plain = socket.socket.connect

    def connect(self, address):
        if (self.family in (socket.AF_INET, socket.AF_INET6) and address[1] in ports
                and local_address(address)):
            raise ConnectionRefusedError(f"never dialed: port {address[1]}")
        return plain(self, address)
    socket.socket.connect = connect
    return tuple(ports)


def _dial(spec_file, ports) -> None:
    """What a connection to each of the ports ends in, over IPv4 and IPv6."""
    said = []
    for host, port in [(host, port) for host in ("127.0.0.1", "::1") for port in ports]:
        try:
            socket.create_connection((host, port), timeout=2).close()
            said.append("reached")
        except OSError as exc:
            said.append(str(exc))
    Path(spec_file).with_name("report.json").write_text(json.dumps(said), encoding="utf-8")


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    refused = _refuse_vaf_ports()
    mode, rest = sys.argv[1], sys.argv[2:]
    {"child": lambda: _child(rest), "batch": lambda: _batch(rest[0]), "drive": lambda: _drive(rest[0]),
     "dial": lambda: _dial(rest[0], refused)}[mode]()
