# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A whole VAF for a web interface to talk to, without a model: a program, not a test.

The real server instance (`create_app()`, on a free loopback port), the real chat runner and the
real accounts code (tests/auth_harness.py, on SQLite in memory), with an agent that answers from
`vaf.ScriptedBackend` and three tools of its own. tests/test_own_web_ui.py starts it as a
subprocess, because the runner's loop has no end of its own: `World` ends its process group.

    python tests/_own_ui_world.py

It prints one JSON line, `{"port": ..., "users": {...}}`, when it answers, and then obeys one
word per line on its input: `drop` closes every socket the way a lost connection does.

What the agent does is chosen by the first word of the message (`_reply`): "read" calls a tool,
"twice" calls it in two rounds under ONE call id (a provider whose calls carry no id gets one
made of the tool's name), "file" makes a file, "ask" plans and then calls a tool that needs a
yes, "hold" calls one that runs until it is stopped, "nobody" fails. Every turn ends with
`Answer to: <message>`.

Nothing leaves the process: every connection but the one to its own port and every child
process is refused by an audit hook and named on stderr, so a lane that would reach a database,
a model server, pip or the network fails here instead of touching the machine that runs the
suite. The two places that look at the machine's processes are answered with none.
"""
import functools
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# alice signs in with a password alone, bob is a second account.
USERS = {"alice": "correct horse battery", "bob": "staple staple staple"}
CONFIG = {
    "inference_profile": "api", "provider": "openai", "secure_store_kek_backend": "file",
    "memory_enabled": False, "thinking_enabled": False, "local_network_enabled": False,
}


def environment(home: Path) -> dict:
    """The world's environment: every per-user directory under `home`, no key store, no local
    model, no display."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("VAF_")
           or key in ("VAF_SIMULATED_WINDOWS_HOME",) or key.startswith("VAF_HOSTILE_")}
    env.update({
        "HOME": str(home), "USERPROFILE": str(home),
        "XDG_DATA_HOME": str(home / "data"), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"), "XDG_STATE_HOME": str(home / "state"),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "VAF_LOG_DIR": str(home / "logs"), "PYTHONPATH": str(ROOT),
        "PYTHONIOENCODING": "utf-8", "VAF_NO_LOCAL_INFERENCE": "1", "VAF_SKIP_DEP_CHECK": "1",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        "DISPLAY": "", "WAYLAND_DISPLAY": "",
    })
    return env


class World:
    """The program as a running subprocess: `with World(tmp_path, ui_dir) as world:`."""

    def __init__(self, base: Path, ui_dir: Path = None):
        self.home, self.cwd = base / "home", base / "cwd"
        (self.home / ".vaf").mkdir(parents=True)
        self.cwd.mkdir()
        config = dict(CONFIG, **({"web_ui_dir": str(ui_dir)} if ui_dir else {}))
        (self.home / ".vaf" / "config.json").write_text(json.dumps(config), encoding="utf-8")
        self.log = base / "world.log"
        self.port = 0
        self.users = {}

    def __enter__(self) -> "World":
        with open(self.log, "wb") as log:
            self._proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve())], cwd=self.cwd,
                env=environment(self.home), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=log, text=True, encoding="utf-8", start_new_session=(os.name != "nt"))
        lines = []
        reader = threading.Thread(target=lambda: lines.append(self._first_line()), daemon=True)
        reader.start()
        reader.join(180)
        if not lines or not lines[0]:
            self.__exit__()
            raise AssertionError("the world did not start:\n" + self.tail())
        ready = json.loads(lines[0])
        self.port, self.users = ready["port"], ready["users"]
        return self

    def _first_line(self) -> str:
        """The ready line; what VAF's own printer writes to stdout before it is no JSON."""
        for line in self._proc.stdout:
            if line.startswith('{"port"'):
                threading.Thread(target=self._drain, daemon=True).start()
                return line
        return ""

    def _drain(self) -> None:
        for _line in self._proc.stdout:
            pass

    def __exit__(self, *_exc) -> None:
        try:
            if os.name == "nt":
                self._proc.kill()
            else:
                os.killpg(self._proc.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
        self._proc.wait(30)

    def tail(self, lines: int = 60) -> str:
        return "\n".join(self.log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def drop(self) -> None:
        """Close every socket, the way a restart or a lost network does."""
        self._proc.stdin.write("drop\n")
        self._proc.stdin.flush()

    def sign_in(self, username: str = "alice") -> str:
        """The account's token, out of the cookie a real sign-in sets."""
        import httpx
        answer = httpx.post(f"{self.base}/api/auth/login", timeout=30, json={
            "username": username, "password": USERS[username]})
        assert answer.status_code == 200, answer.text
        return answer.cookies["vaf_token"]


# ── the program ───────────────────────────────────────────────────────────────────

# VAF's own ports, its databases' and the model servers', which may run on this machine.
_SERVICE_PORTS = frozenset({3000, 5432, 6333, 6379, 8000, 8001, 8002, 8005, 8080, 8443})


def _refuse_the_outside(port: dict) -> None:
    def _hook(event, args):
        if event == "socket.connect":
            address = args[1]
            # Windows builds a socket pair (every event loop has one) by connecting to a fresh
            # port of its own on loopback.
            pair = (os.name == "nt" and isinstance(address, tuple) and address[0] == "127.0.0.1"
                    and address[1] not in _SERVICE_PORTS)
            if not pair and not (isinstance(address, tuple) and address[1] == port.get("own")):
                print(f"[world] refused a connection to {address}", file=sys.stderr)
                raise PermissionError(f"the world connects to nothing: {address}")
        elif event in ("subprocess.Popen", "os.posix_spawn", "os.system"):
            print(f"[world] refused {event} {args[:2]}", file=sys.stderr)
            raise PermissionError(f"the world starts no process: {args[:1]}")
    sys.addaudithook(_hook)


def _tools(vaf):
    from vaf.core.session import get_session_workspace_dir
    from vaf.core.subagent_ipc import get_current_session_id

    class ReadNote(vaf.BaseTool):
        name = "read_note"
        description = "Read a note."
        permission_level = "read"
        parameters = {"type": "object", "properties": {"title": {"type": "string"}}}

        def run(self, title: str = "", **kwargs) -> str:
            return f"The note {title}: buy tea"

    class MakeFile(vaf.BaseTool):
        name = "make_file"
        description = "Make a file."
        permission_level = "read"
        parameters = {"type": "object", "properties": {}}

        def run(self, **kwargs) -> str:
            # In the chat's own folder, where the account may load it from the link.
            folder = get_session_workspace_dir(get_current_session_id(), create=True)
            path = Path(tempfile.mkdtemp(dir=folder)) / "tea list.txt"
            path.write_text("tea", encoding="utf-8")
            vaf.announce_file(get_current_session_id(), str(path))
            return "made"

    class SendNote(vaf.BaseTool):
        name = "send_note"
        description = "Send a note."
        permission_level = "dangerous"
        parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

        def run(self, text: str = "", **kwargs) -> str:
            return f"sent: {text}"

    class HoldOn(vaf.BaseTool):
        name = "hold_on"
        description = "Wait."
        permission_level = "read"
        parameters = {"type": "object", "properties": {}}

        def run(self, **kwargs) -> str:
            time.sleep(60)
            return "waited"

    return [ReadNote(), MakeFile(), SendNote(), HoldOn()]


def _reply(sb, holder: dict):
    """One step per round, chosen by the person's message and by how many tool results the
    turn already holds."""
    def _asked(request) -> tuple:
        said, results = "", 0
        for message in request.messages:
            content = message.get("content")
            if message.get("role") == "user" and isinstance(content, str) and (
                    not content.lstrip().startswith("<turn")):
                # Once the chat has a folder, the runner's note about it stands before the words.
                note = content.startswith("[SESSION WORKSPACE]")
                said, results = content.partition("\n\n")[2] if note else content, 0
            elif message.get("role") == "tool":
                results += 1
        return said.strip().splitlines()[0] if said.strip() else "", results

    def reply(request):
        said, results = _asked(request)
        words = said.lower().split()
        first = words[0] if words else ""
        if first == "nobody":
            return sb.failure("the model is gone")
        if results == 0:
            # The engine ends a turn after ten tool calls in five seconds, counted over turns: a
            # script answers in milliseconds, so three quick turns would be a runaway loop.
            holder["agent"]._tool_exec_times = []
            if first == "read":
                return sb.tool_call("read_note", {"title": "Tea"},
                                    text="<think>Look it up.</think>Let me read it. ")
            if first == "file":
                return sb.tool_call("make_file", {})
            if first == "ask":
                return sb.tool_call("update_working_memory", {"plan": ["Send the note to Alice"]})
            if first == "hold":
                return sb.tool_call("hold_on", {}, text="Holding. ")
        if first == "ask" and results == 1:
            return sb.tool_call("send_note", {"text": "<b>hello</b>"}, text="I will send it. ")
        if first == "twice" and results < 2:
            if results:
                holder["backend"]._calls -= 1           # the next call gets the id of the last one
            return sb.tool_call("read_note", {"title": ("One", "Two")[results]})
        return f"Answer to: {said}"

    return reply


def main() -> None:
    port: dict = {}
    _refuse_the_outside(port)
    sys.path.insert(0, str(HERE))
    import asyncio

    import uvicorn
    from pytest import MonkeyPatch

    import vaf
    import vaf.auth.crypto as crypto
    import vaf.core.headless_runner as runner
    from auth_harness import JWT_SECRET, Harness
    from door_harness import serving
    from vaf.core.agent import Agent
    from vaf.core.platform import Platform
    from vaf.harness import web_server
    from vaf.harness.web_interface import get_web_interface

    patch = MonkeyPatch()
    accounts = Harness(patch)
    # Beside `_get_jwt_secret`, which the harness patches: the socket's handler asks this one.
    patch.setattr(crypto, "get_jwt_secret", lambda: JWT_SECRET)
    patch.setattr(web_server, "get_jwt_secret", lambda: JWT_SECRET, raising=False)
    patch.setattr(Platform, "stop_webui_subagent_processes", staticmethod(lambda session_id=None: 0))
    patch.setattr(Agent, "_check_other_vaf_processes", lambda self: 0)
    for name, password in USERS.items():
        accounts.add_user(name, password, no_second_factor=True)

    def _agent(*args, **kwargs):
        holder: dict = {}
        holder["backend"] = vaf.ScriptedBackend(_reply(vaf.ScriptedBackend, holder))
        agent = holder["agent"] = Agent(*args, backend=holder["backend"], **kwargs)
        for tool in _tools(vaf):
            agent.tools[tool.name] = tool
        return agent

    patch.setattr(runner, "Agent", _agent)
    loops = []

    def _loop():
        loops.append(asyncio.new_event_loop())
        return loops[-1]

    manager = get_web_interface()
    ready = threading.Event()
    config = uvicorn.Config(web_server.create_app(), lifespan="off", log_level="error")
    with serving(config, _loop) as (own, _server):
        port["own"] = own
        manager.set_server_loop(loops[0])
        threading.Thread(target=functools.partial(runner.run_headless_agent,
                                                  on_ready=lambda _agent: ready.set()),
                         daemon=True).start()
        if not ready.wait(150):
            raise SystemExit("the runner did not get ready")
        print(json.dumps({"port": own, "users": USERS}), flush=True)
        for line in sys.stdin:
            if line.strip() == "drop":
                for socket in list(manager.active_connections):
                    asyncio.run_coroutine_threadsafe(socket.close(code=1012), loops[0])
    os._exit(0)


if __name__ == "__main__":
    main()
