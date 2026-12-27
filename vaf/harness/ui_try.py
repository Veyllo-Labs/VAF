# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A VAF without a model, for whoever builds a web interface: ``vaf server ui try <folder>``.

It serves the folder the way VAF would, on 127.0.0.1, and answers from a script. It is no
imitation: the server instance (``create_app()``), the chat runner and the sign-in are VAF's own,
so it cannot say anything VAF would not say. Three things are different, each through a seam of
the engine: the model is a ``vaf.ScriptedBackend`` (with ``pace``, so the text grows), the
agent is built by ``run_headless_agent(make_agent=...)`` and has four tools of its own, and the
accounts live in memory (``vaf.auth.database.use_auth_store``).

Two processes. ``TryServer`` is the parent's side, used by the command and by VAF's own tests: it
makes a folder with a throwaway home, starts the child in it and removes it at the end.
``run_child`` is the child: the hidden command ``vaf server ui try-child``. The person's VAF, its
settings, keys and chats are never opened, so both can run at the same time.

What keeps it apart from the machine it runs on: the child refuses any home but the one inside
its own folder, and an audit hook refuses it every connection but the one to its own port, every
lookup of another name and every process start, so a lane that would reach a database, a model
server, a messenger or the network fails in its log instead.

What the agent does is chosen by the first word of the message (``SCRIPT``).

Named boundaries:

- The first setup of a new VAF cannot be tried, because the accounts exist already.
- Rooms, voice, memory, mail and the calendar are not answered: they need services.
- Everything is gone when it ends.
- No name on the facade: a page needs a server a browser can open, and the command is that.
  Nobody has needed it as a Python object yet.
- When the parent is killed on Windows, the folder the child works in and files it still has open
  (its logs) can stay behind in the temporary folder, because Windows deletes neither.

Importing this module loads nothing heavy; the web server and the database layer are imported by
the child only.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import site
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

ADDRESS = "127.0.0.1"
FOLDER_PREFIX = "vaf-ui-try-"
NEEDED_PACKAGES = ("fastapi", "uvicorn", "websockets", "sqlalchemy", "pgvector")
START_SECONDS = 180

# Name -> password. alice and bob sign in with the password alone. carol is the admin (a VAF
# without one would ask for its first setup) and sets up the second step.
USERS = {"alice": "alice", "bob": "bob", "carol": "carol"}

# The first word of a message -> what the agent then does. Every other message is answered at
# once with "Answer to: <message>", which also ends every turn here but `story` and `fail`.
SCRIPT = {
    "read": "reasoning, a tool, an answer",
    "twice": "the same tool twice, under one id",
    "ask": "a question before a tool runs",
    "file": "a file to download",
    "hold": "a tool that runs for a minute: press Stop",
    "story": "a long answer, written slowly",
    "fail": "the model fails",
}

CONFIG = {
    "inference_profile": "api", "provider": "openai", "secure_store_kek_backend": "file",
    "memory_enabled": False, "thinking_enabled": False, "local_network_enabled": False,
}

STORY = """# The tea shop at the end of the pier

Alice opened the shop every morning before the first boat came in. She put the kettle on, wiped \
the counter and read the note her brother Bob had left there the evening before. He never wrote \
much. A list was enough:

- buy more ginger
- mend the blue cup
- ask the captain about the letter

The letter was the reason she got up so early. It had arrived in a tin box, wet at the edges, and \
all it held was a recipe nobody in the village could read. The first line was simple, and the \
rest looked like something a machine would say:

```python
def tea(water, leaves):
    return water.boil().pour(leaves).wait(minutes=4)
```

"Four minutes," said the captain, who had come in without a sound. "Not three, and not five." He \
sat down by the window and told her about a harbour far in the south, where the kettles sing and \
nobody owns a clock. People there count the waves instead.

In his notebook he had drawn a sign for the door. He was proud of it, and he had even written \
down how it should look on a page: <b onclick="alert('tea')">Open until the last boat</b>. Alice \
smiled and told him that a sign is only words, and that words are all she would ever hang there.

So they made the tea the way the letter asked. It tasted of smoke and oranges. Bob came in from \
the rain, drank a whole cup without a word, and then took his pencil and added one more line to \
the list: *write back*.
"""


def missing_packages() -> list:
    """The packages the test server needs and this installation does not have."""
    import importlib.util
    return [name for name in NEEDED_PACKAGES if importlib.util.find_spec(name) is None]


def _listen(port: int) -> socket.socket:
    """A socket bound to ``port`` on this machine only; OSError when it cannot be had."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != "nt":     # there it would share a port that somebody listens on
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((ADDRESS, port))
        return sock
    except BaseException:
        sock.close()
        raise


def port_refusal(port: int) -> Optional[str]:
    """Why the server cannot have ``port``, or None. Asked by a connection too: macOS lets a
    second program listen on 127.0.0.1 beside one that listens on every address."""
    if not port:
        return None
    try:
        with socket.create_connection((ADDRESS, port), timeout=0.5):
            return "is in use"
    except OSError:
        pass
    try:
        _listen(port).close()
        return None
    except PermissionError:     # below 1024 on Linux; on Windows also a port another holds
        return "is in use, or not open to your account"
    except OSError:
        return "is in use"


def environment(home: Path, extra: Optional[dict] = None) -> dict:
    """The child's environment: every per-user folder under ``home``, no key store, no local
    model, no display, and of VAF's own variables only the development server's address."""
    from vaf.network.binding import WEB_UI_DEV_ORIGIN_ENV
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("VAF_") or key == WEB_UI_DEV_ORIGIN_ENV}
    for name in ("TMPDIR", "TEMP", "TMP"):
        env[name] = str(home / "tmp")
    env.update({
        "HOME": str(home), "USERPROFILE": str(home),
        "XDG_DATA_HOME": str(home / "data"), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"), "XDG_STATE_HOME": str(home / "state"),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        # A `pip install --user` lies in the person's home and would be gone with it.
        "PYTHONUSERBASE": site.getuserbase(),
        "VAF_LOG_DIR": str(home / "logs"), "PYTHONIOENCODING": "utf-8",
        "VAF_NO_LOCAL_INFERENCE": "1", "VAF_SKIP_DEP_CHECK": "1",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        "DISPLAY": "", "WAYLAND_DISPLAY": "",
    })
    env.update(extra or {})
    return env


def _remove(folder: Path) -> None:
    """Remove the throwaway folder, also while a thread still writes its last line into it."""
    for _ in range(20):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.1)


class TryServer:
    """The test server as a running child process: ``with TryServer(folder) as server:``.

    ``folder`` is the interface it serves (checked by the caller, with the person's real home:
    ``ui_bundle.custom_dir_refusal``), ``port`` 0 takes a free one, ``parent`` is where its
    throwaway folder is made (the system's temporary folder), ``extra_env`` is added to the
    child's environment. RuntimeError with the end of the log when it does not start."""

    def __init__(self, folder: Optional[Path] = None, *, port: int = 0,
                 parent: Optional[Path] = None, extra_env: Optional[dict] = None):
        self.folder, self.port, self.users = folder, port, dict(USERS)
        self._parent, self._extra_env = parent, extra_env
        self._proc: Optional[subprocess.Popen] = None
        self.root: Optional[Path] = None

    def start(self) -> "TryServer":
        from vaf.core.python_start import child_env, vaf_command
        self.root = Path(tempfile.mkdtemp(prefix=FOLDER_PREFIX, dir=self._parent)).resolve()
        try:
            self.home, cwd = self.root / "home", self.root / "cwd"
            for made in (self.home / ".vaf", self.home / "tmp", cwd):
                made.mkdir(parents=True)
            config = dict(CONFIG, **({"web_ui_dir": str(self.folder)} if self.folder else {}))
            (self.home / ".vaf" / "config.json").write_text(json.dumps(config), encoding="utf-8")
            self.log = self.root / "server.log"
            # A group of its own, so a Ctrl+C in the terminal reaches this process alone, which
            # then ends the child in order.
            apart = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                     else {"start_new_session": True})
            with open(self.log, "wb") as log:
                self._proc = subprocess.Popen(
                    vaf_command("server", "ui", "try-child", self.root, self.port), cwd=cwd,
                    env=child_env(environment(self.home, self._extra_env)),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True,
                    encoding="utf-8", errors="replace", **apart)
            lines: list = []
            reader = threading.Thread(target=lambda: lines.append(self._ready_line()), daemon=True)
            reader.start()
            reader.join(START_SECONDS)
            if not lines or not lines[0]:
                raise RuntimeError("the test server did not start:\n" + self.tail())
            self.port = json.loads(lines[0])["port"]
        except BaseException:
            self.stop(0)
            raise
        return self

    def _ready_line(self) -> str:
        """The line that says the port; what VAF's own printer writes before it is no JSON."""
        for line in self._proc.stdout:
            if line.startswith('{"port"'):
                threading.Thread(target=self._drain, daemon=True).start()
                return line
        return ""

    def _drain(self) -> None:
        for _line in self._proc.stdout:
            pass

    def stop(self, wait: float = 5) -> None:
        """End the child, by closing its input and then by force, and remove its folder."""
        if self._proc is not None:
            try:
                self._proc.stdin.close()
            except OSError:
                pass
            try:
                self._proc.wait(wait)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(30)
        _remove(self.root)

    __enter__ = start

    def __exit__(self, *_exc) -> None:
        self.stop()

    @property
    def base(self) -> str:
        return f"http://{ADDRESS}:{self.port}"

    def ended(self) -> bool:
        return self._proc.poll() is not None

    def tail(self, lines: int = 60) -> str:
        """The end of the child's log."""
        text = self.log.read_text(encoding="utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])

    def drop(self) -> None:
        """Close every connection, the way a restart or a lost network does."""
        self._proc.stdin.write("drop\n")
        self._proc.stdin.flush()


# ── the child ─────────────────────────────────────────────────────────────────────

# VAF's own ports, its databases' and the model servers', which may run on this machine.
_SERVICE_PORTS = frozenset({3000, 5432, 6333, 6379, 8000, 8001, 8002, 8005, 8080, 8443})
_OWN_NAMES = frozenset({None, "", "localhost", "127.0.0.1", "::1"})
_SENDS = frozenset({"socket.connect", "socket.sendto", "socket.sendmsg"})
_LOOKUPS = frozenset({"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
                      "socket.getnameinfo"})
_STARTS = frozenset({
    "subprocess.Popen", "os.system", "os.posix_spawn", "os.spawn", "os.exec", "os.fork",
    "os.forkpty", "os.startfile", "os.startfile/2", "pty.spawn", "_winapi.CreateProcess"})


def refuse_the_outside(port: dict) -> None:
    """From here on this process connects and sends only to ``port["own"]``, looks up only its
    own machine's name, and starts no program. For good: an audit hook cannot be taken out."""
    def _refuse(what: str) -> None:
        print(f"[test server] refused {what}", file=sys.stderr, flush=True)
        raise PermissionError(f"the test server reaches nothing outside itself: {what}")

    def _hook(event, args):
        if event in _SENDS:
            address = args[1]
            if address is None:         # a socket that is connected already
                return
            here = isinstance(address, tuple) and address[0] in _OWN_NAMES
            # Windows builds a socket pair (every event loop has one) by connecting to a fresh
            # port of its own on loopback.
            pair = (os.name == "nt" and event == "socket.connect" and here
                    and address[1] not in _SERVICE_PORTS)
            if not pair and not (here and address[1] == port.get("own")):
                _refuse(f"{event} {address!r}")
        elif event in _LOOKUPS:
            name = args[0][0] if event == "socket.getnameinfo" else args[0]
            if isinstance(name, (bytes, bytearray)):
                name = bytes(name).decode("ascii", "replace")
            if name not in _OWN_NAMES:
                _refuse(f"{event} {name!r}")
        elif event in _STARTS:
            _refuse(f"{event} {args[:1]!r}")
    sys.addaudithook(_hook)


class AsyncSessionShim:
    """The AsyncSession surface the auth code uses, over a sync Session."""

    def __init__(self, session):
        self._s = session

    async def execute(self, *a, **k):
        return self._s.execute(*a, **k)

    async def commit(self):
        self._s.commit()

    async def rollback(self):
        self._s.rollback()

    async def refresh(self, obj, *a, **k):
        # The keywords too: `with_for_update` reaches the statement as it does on PostgreSQL
        # (SQLite renders no FOR UPDATE, a test can still read it off the statement).
        self._s.refresh(obj, *a, **k)

    async def delete(self, obj):
        self._s.delete(obj)

    async def flush(self):
        self._s.flush()

    async def get(self, *a, **k):
        return self._s.get(*a, **k)

    def add(self, obj):
        self._s.add(obj)

    async def close(self):
        self._s.close()


def accounts_in_memory() -> tuple:
    """(engine, store): the account tables on an SQLite in memory, and the store factory that
    reads them (``vaf.auth.database.use_auth_store``). The seal's mapper hook and every query
    run as they do against PostgreSQL."""
    import contextlib

    from sqlalchemy import create_engine
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from vaf.auth.models import LocalUser, UserSession

    @compiles(JSONB, "sqlite")
    def _jsonb_on_sqlite(_type, _compiler, **_kw):
        return "JSON"

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    LocalUser.__table__.create(engine)
    UserSession.__table__.create(engine)

    @contextlib.asynccontextmanager
    async def _store():
        with Session(engine, expire_on_commit=False, autoflush=False) as session:
            try:
                yield AsyncSessionShim(session)
                session.commit()
            except Exception:
                session.rollback()
                raise

    return engine, _store


def _open_accounts() -> None:
    from sqlalchemy.orm import Session

    from vaf.auth.crypto import hash_password
    from vaf.auth.database import use_auth_store
    from vaf.auth.models import LocalUser
    engine, store = accounts_in_memory()
    with Session(engine) as session:
        for name, password in USERS.items():
            admin = name == "carol"
            session.add(LocalUser(username=name, password_hash=hash_password(password),
                                  role="admin" if admin else "user", is_active=True,
                                  requires_2fa_setup=admin))
        session.commit()
    use_auth_store(store)


def _tools(vaf) -> list:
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
        first = (said.lower().split() or [""])[0]
        if first not in SCRIPT:
            return f"Answer to: {said}"
        if first == "fail":
            return sb.failure("the model is gone")
        if first == "story":
            return STORY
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


def _make_agent(**kwargs):
    import vaf
    holder: dict = {}
    # 40 milliseconds a word: slow enough to see the text grow and to press Stop in it.
    holder["backend"] = vaf.ScriptedBackend(_reply(vaf.ScriptedBackend, holder), pace=0.04)
    agent = holder["agent"] = vaf.CoreAgent(backend=holder["backend"], **kwargs)
    for tool in _tools(vaf):
        agent.tools[tool.name] = tool
    return agent


def home_refusal(root: Path) -> Optional[str]:
    """Why this process may not be the test server, or None. Started by hand it would write its
    keys, accounts and chats into the person's VAF, and it removes ``root`` at the end."""
    try:
        root, home = Path(root).resolve(strict=True), Path.home().resolve(strict=True)
    except (OSError, RuntimeError):
        return "its folder or its home does not exist"
    if not root.name.startswith(FOLDER_PREFIX) or home != root / "home":
        return "its home is not the throwaway one that `vaf server ui try` makes"
    return None


def run_child(root: Path, port: int) -> None:
    """The child's whole life. It never returns: it ends the process without the engine's exit
    handlers, which would look for other VAF processes and for a model server to stop."""
    own: dict = {}
    refuse_the_outside(own)
    root = Path(root).resolve()
    try:
        _serve(root, port, own)
    except BaseException as exc:
        # The parent shows the end of the log.
        import traceback
        traceback.print_exc()
        print(f"the test server ended: {exc}", file=sys.stderr, flush=True)
        os._exit(1)
    # The input ended: the parent stops, or it is gone and nobody else cleans up. Windows deletes
    # no open file, so the log, which is this process's stderr, is let go of first.
    os.dup2(os.open(os.devnull, os.O_WRONLY), 2)
    _remove(root)
    os._exit(0)


def _serve(root: Path, port: int, own: dict) -> None:
    """Answer on ``port`` until the input ends."""
    import asyncio

    import uvicorn

    from vaf.core.headless_runner import run_headless_agent
    from vaf.core.log_helper import WS_MAX_SIZE_BYTES, redacted_uvicorn_log_config
    from vaf.harness import ui_bundle, web_server
    from vaf.harness.web_interface import get_web_interface
    from vaf.network.door import WS_PROTOCOL

    refused = ui_bundle.current_bundle(quiet=True).refused
    if refused:
        raise RuntimeError(f"the folder is not served: {refused}")
    _open_accounts()
    listening = _listen(port)
    own["own"] = listening.getsockname()[1]
    loop = asyncio.new_event_loop()
    # The tray's options for VAF's own listener, so a large file is taken here too.
    server = uvicorn.Server(uvicorn.Config(
        web_server.create_app(), lifespan="off", log_level="error", use_colors=False,
        log_config=redacted_uvicorn_log_config(), ws_max_size=WS_MAX_SIZE_BYTES, ws=WS_PROTOCOL))
    threading.Thread(target=lambda: (asyncio.set_event_loop(loop),
                                     loop.run_until_complete(server.serve(sockets=[listening]))),
                     daemon=True).start()
    manager = get_web_interface()
    manager.set_server_loop(loop)
    ready = threading.Event()
    threading.Thread(target=run_headless_agent, daemon=True,
                     kwargs={"on_ready": lambda _agent: ready.set(),
                             "make_agent": _make_agent}).start()
    deadline = time.monotonic() + START_SECONDS - 30
    while not (server.started and ready.is_set()):
        if time.monotonic() > deadline:
            raise RuntimeError("the server or the agent did not get ready")
        time.sleep(0.02)
    print(json.dumps({"port": own["own"]}), flush=True)
    for line in sys.stdin:
        if line.strip() == "drop":
            for connection in list(manager.active_connections):
                asyncio.run_coroutine_threadsafe(connection.close(code=1012), loop)


# ── the command's side ────────────────────────────────────────────────────────────

def has_a_terminal() -> bool:
    """Whether a person can type into this process."""
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except ValueError:          # closed
        return False


def wait_for_the_end(server: TryServer) -> bool:
    """Until Ctrl+C or SIGTERM (True), or until the server ended by itself (False). When this
    process has a terminal, the word `drop` and Enter there breaks every connection; an input
    that is closed or empty ends nothing, so it can run in a job of a build server."""
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_a: stop.set())
    if hasattr(signal, "SIGTTIN"):
        # In the background of a shell a read from the terminal would stop this process.
        signal.signal(signal.SIGTTIN, signal.SIG_IGN)

    def _listen_to_the_person():
        try:
            for line in sys.stdin:
                if line.strip().lower() == "drop":
                    server.drop()
        except (OSError, ValueError):
            pass

    if has_a_terminal():
        threading.Thread(target=_listen_to_the_person, daemon=True).start()
    while not stop.wait(0.25):
        if server.ended():
            return False
    return True
