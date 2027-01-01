# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A VAF without a model, for whoever builds a web interface: ``vaf server ui try <folder>``.

It serves the folder the way VAF would, on 127.0.0.1, and answers from a script. It is no
imitation: the server instance (``create_app()``), the chat runner and the sign-in are VAF's own,
so what it answers is what VAF answers. What is different, each through a seam: the model is a
``vaf.ScriptedBackend`` (with ``pace``, so the text grows), the agent is built by
``run_headless_agent(make_agent=...)`` and has four tools of its own, the accounts live in memory
(``vaf.auth.database.use_auth_store``), and a folder without a ``login.html`` gets a small page of
this server's (``vaf/harness/ui_try_sign_in.py``) instead of VAF's own.

Two processes. ``TryServer`` is the parent's side, used by the command and by VAF's own tests: it
makes a folder with a throwaway home, starts the child in it and removes it at the end.
``run_child`` is the child: the hidden command ``vaf server ui try-child``. The person's VAF, its
settings, keys and chats are never opened, so both can run at the same time.

What keeps it apart from the machine it runs on, in this order:

1. The child runs only where VAF's home, data, configuration and cache lie in its own folder.
2. ``GuideOnly`` answers the messages and requests docs/BUILD_YOUR_OWN_UI.md names. Everything else
   VAF's server can do is closed here, for everybody: a page that is tried may hold scripts of
   others. No account is an admin, and the agent has the script's tools only.
3. An audit hook (``refuse_the_outside``) refuses connections to anything but this process, other
   names' lookups, process starts, writes outside the folder and running code that lies in it.
   It is the net under the second line and stops VAF's own lanes, which go through Python's
   ``socket``, ``os``, ``open`` and ``subprocess``. It is no sandbox: foreign code in the process
   could get around it, through ``ctypes`` for one, or with a name relative to a directory handle
   (``dir_fd``), which is not judged: Python does not tell the hook the handle of an opened file.

What the agent does is chosen by the first word of the message (``SCRIPT``).

Named boundaries:

- The first setup of a new VAF cannot be tried, because the accounts exist already.
- Rooms, voice, memory, mail, the calendar and every setting are not answered: a page that sends
  such a message gets an ``error`` with the code ``unavailable``, a request 403.
- Everything is gone when it ends.
- No name on the facade: a page needs a server a browser can open, and the command is that.
  Nobody has needed it as a Python object yet.
- When the parent is killed on Windows, files the child still has open (its logs) can stay behind
  in the temporary folder, because Windows deletes no open file.

Importing this module loads nothing heavy; the web server and the database layer are imported by
the child only.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import signal
import site
import socket
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path
from typing import Optional

ADDRESS = "127.0.0.1"
FOLDER_PREFIX = "vaf-ui-try-"
NEEDED_PACKAGES = ("fastapi", "uvicorn", "websockets", "sqlalchemy", "pgvector")
START_SECONDS = 180

# Name -> password. alice and bob sign in with the password alone, carol sets up the second step,
# and dave has a password somebody else set, which he replaces first.
USERS = {"alice": "alice", "bob": "bob", "carol": "carol", "dave": "dave"}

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
    # `@name` in a message starts a saved workflow without asking the model.
    "workflows_enabled": False,
    # Named, not "auto": that would ask for the machine's graphics card, by starting a program
    # (nvidia-smi, sysctl on a Mac, PowerShell on Windows).
    "model": "scripted",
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
        # Compiled modules would go beside the installed ones, outside the folder.
        "PYTHONDONTWRITEBYTECODE": "1",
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


_EVERY_START = "Minted new data key"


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
        self._said: list = []           # what the child printed before its port
        # Called once, from a thread, with the address of a page that was turned away.
        self.on_refused_origin = lambda _origin: None
        self.root: Optional[Path] = None

    def start(self) -> "TryServer":
        from vaf.core.python_start import child_env, vaf_command
        self.root = Path(tempfile.mkdtemp(prefix=FOLDER_PREFIX, dir=self._parent)).resolve()
        self._said = []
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
                raise RuntimeError("the test server did not start:\n" + self.tail()
                                   + "\nIt said:\n" + "".join(self._said[-20:]))
            self.port = json.loads(lines[0])["port"]
        except BaseException:
            self.stop(0)
            raise
        return self

    def _ready_line(self) -> str:
        """The line that says the port; what VAF's own printer writes before it is no JSON."""
        for line in self._proc.stdout:
            self._said.append(line)
            if line.startswith('{"port"'):
                threading.Thread(target=self._drain, daemon=True).start()
                return line
        return ""

    def _drain(self) -> None:
        for line in self._proc.stdout:
            if line.startswith('{"refused_origin"'):
                try:
                    self.on_refused_origin(str(json.loads(line)["refused_origin"]))
                except (ValueError, KeyError, TypeError):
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
        """The end of the child's log, without what every start writes about the throwaway home:
        its keys read like news about the person's own."""
        text = self.log.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join([line for line in text if not line.startswith(_EVERY_START)][-lines:])

    def drop(self) -> None:
        """Close every connection, the way a restart or a lost network does."""
        self._proc.stdin.write("drop\n")
        self._proc.stdin.flush()


# ── the child ─────────────────────────────────────────────────────────────────────

_OWN_NAMES = frozenset({None, "", "localhost", "127.0.0.1", "::1"})
_SENDS = frozenset({"socket.connect", "socket.sendto", "socket.sendmsg"})
_LOOKUPS = frozenset({"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
                      "socket.getnameinfo"})
_STARTS = frozenset({
    "subprocess.Popen", "os.system", "os.posix_spawn", "os.spawn", "os.exec", "os.fork",
    "os.forkpty", "os.startfile", "os.startfile/2", "pty.spawn", "_winapi.CreateProcess"})
# Event -> which of its arguments name what is written, made, moved or removed.
_WRITES = {
    "open": (0,), "os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.truncate": (0,),
    "os.chmod": (0,), "os.chown": (0,), "os.utime": (0,), "os.rename": (0, 1), "os.link": (0, 1), "os.symlink": (1,),
    "sqlite3.connect": (0,)}
_WITH_DIR_FD = frozenset({"os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.utime",
                          "os.rename", "os.link", "os.symlink"})
_FOR_WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def refuse_the_outside(root: Path) -> None:
    """From here on this process connects and sends only to sockets it listens on itself, looks up
    only its own machine's names, starts no program, writes only below ``root`` and runs no code
    that lies there. For good: an audit hook cannot be taken out. What it does not do stands in
    the module's docstring."""
    top = os.path.realpath(root)
    listening: "weakref.WeakSet" = weakref.WeakSet()

    def _refuse(what: str) -> None:
        print(f"[test server] refused {what}", file=sys.stderr, flush=True)
        raise PermissionError(f"the test server reaches nothing outside itself: {what}")

    def _below(path) -> bool:
        try:
            full = os.path.realpath(os.fsdecode(path))
        except (OSError, TypeError, ValueError):
            return False
        return full == top or os.path.normcase(full).startswith(os.path.normcase(top + os.sep))

    def _own_port(port) -> bool:
        # Asked of the sockets, not remembered by number: a closed one is nobody's, or somebody
        # else's by now. This takes in the pair of sockets every event loop builds on Windows, by
        # connecting to a listener of its own.
        for sock in list(listening):
            try:
                if sock.getsockname()[1] == port:
                    return True
            except (OSError, IndexError):
                continue
        return False

    def _hook(event, args):
        if event == "socket.bind":
            listening.add(args[0])
        elif event in _SENDS:
            address = args[1]
            if address is not None and not (        # None: a socket that is connected already
                    isinstance(address, tuple) and address[0] in _OWN_NAMES and _own_port(address[1])):
                _refuse(f"{event} {address!r}")
        elif event in _LOOKUPS:
            name = args[0][0] if event == "socket.getnameinfo" else args[0]
            if isinstance(name, (bytes, bytearray)):
                name = bytes(name).decode("ascii", "replace")
            if name not in _OWN_NAMES:
                _refuse(f"{event} {name!r}")
        elif event in _STARTS:
            # Windows names no program of its own, only the command line.
            _refuse(f"{event} {(args[1:2] if args[:1] == (None,) else args[:1])!r}")
        elif event in _WRITES:
            if event == "open" and not (args[2] or 0) & _FOR_WRITING:
                return
            for place in _WRITES[event]:
                path = args[place]
                # A number is a file that is open already. A name relative to a directory handle
                # is not judged (the module's docstring): removing a folder works with them.
                if (isinstance(path, int) or path in (os.devnull, ":memory:")
                        or event in _WITH_DIR_FD and args[-1] != -1 and not os.path.isabs(path)):
                    continue
                # SQLite reads an address ("file:...") as well as a path; nothing here uses one.
                if (not _below(path) or event == "sqlite3.connect"
                        and os.fsdecode(path).lower().startswith("file:")):
                    _refuse(f"{event} {path!r}")
        elif event == "exec":
            # Code made in memory names no file ("<string>", which dataclasses write).
            name = getattr(args[0], "co_filename", "")
            if (os.path.isabs(name) or os.path.exists(name)) and _below(name):
                _refuse(f"running {name!r}")
    sys.addaudithook(_hook)


# What a `chat` message may hold: the fields the guide names. The others (files named by path, the
# state of VAF's own windows) are dropped before VAF reads the message.
_CHAT_FIELDS = frozenset({"type", "content", "sessionId", "client_id", "files"})


class GuideOnly:
    """The outermost layer of the test server: of what VAF's server answers, it lets through the
    messages (``CLIENT_FIELD_TYPES``) and the requests (``HTTP_ROUTES``) docs/BUILD_YOUR_OWN_UI.md
    names, and the pages of the folder. A list of what may pass and not of what may not, so a
    message VAF learns tomorrow does not pass either."""

    def __init__(self, app):
        self.app = app
        self._told = False

    def _tell_a_refused_origin(self, scope) -> None:
        """Tell the terminal, once, that a page from another address was turned away: with a
        development server the page itself sees only that the connection fails."""
        from starlette.datastructures import Headers

        from vaf.network.binding import foreign_request_reason
        if self._told or scope["type"] not in ("http", "websocket"):
            return
        headers = Headers(scope=scope)
        if foreign_request_reason(headers, scheme=scope.get("scheme", "http"),
                                  method=scope.get("method", "GET")) == "origin":
            self._told = True
            _tell_the_parent({"refused_origin": headers.get("origin")})

    async def __call__(self, scope, receive, send):
        from starlette.datastructures import Headers

        from vaf.auth.middleware import is_ui_path
        from vaf.harness.ws_protocol import HTTP_ROUTES
        self._tell_a_refused_origin(scope)
        path = scope.get("path") or "/"
        if scope["type"] == "http":
            method = scope["method"]
            if method == "OPTIONS":
                # A browser asks first before a page of the named development server calls a route
                # itself. VAF's CORS layer answers, as it would for the request that follows.
                method = Headers(scope=scope).get("access-control-request-method", "")
            if not (f"{method} {path}" in HTTP_ROUTES or method in ("GET", "HEAD") and is_ui_path(path)):
                from starlette.responses import JSONResponse
                await JSONResponse({"detail": _NOT_HERE, "error": _NOT_HERE}, status_code=403)(
                    scope, receive, send)
                return
        elif scope["type"] == "websocket":
            if path != "/ws":
                await receive()
                await send({"type": "websocket.close", "code": 4003})
                return
            receive = self._named_only(receive, send)
        await self.app(scope, receive, send)

    @staticmethod
    def _named_only(receive, send):
        from vaf.harness.ws_protocol import (CLIENT_FIELD_TYPES, error_frame, read_command,
                                             refusal_frame)

        async def _answer(frame):
            await send({"type": "websocket.send", "text": json.dumps(frame)})

        async def _receive():
            while True:
                message = await receive()
                if message["type"] != "websocket.receive":
                    return message
                # What is not read here is answered here and never passed on. The handler uses the
                # same parser, and on older Pythons it reads deeper nesting than this place can,
                # because the parser's limit counts the calls around it.
                command, refused = read_command(message.get("text") or "")
                if refused is not None:
                    await _answer(refusal_frame(refused))
                    continue
                kind = command["type"]
                if kind not in CLIENT_FIELD_TYPES:
                    await _answer(error_frame("unavailable", _NOT_HERE, command=kind))
                    continue
                if kind == "chat" and set(command) - _CHAT_FIELDS:
                    try:
                        text = json.dumps({field: command[field] for field in command
                                           if field in _CHAT_FIELDS})
                    except RecursionError:
                        await _answer(refusal_frame("bad_frame"))
                        continue
                    message = {"type": "websocket.receive", "text": text}
                return message
        return _receive


_NOT_HERE = ("The test server answers only the messages and requests docs/BUILD_YOUR_OWN_UI.md "
             "names. Try this one on a VAF with a model.")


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
    from sqlalchemy.dialects.postgresql import JSONB, UUID
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from vaf.auth.models import LocalUser, UserSession

    @compiles(JSONB, "sqlite")
    def _jsonb_on_sqlite(_type, _compiler, **_kw):
        return "JSON"

    # A column of the type "UUID" is a number to SQLite where the value has only digits: the
    # scope VAF works under before the first account came back as 1.
    @compiles(UUID, "sqlite")
    def _uuid_on_sqlite(_type, _compiler, **_kw):
        return "CHAR(32)"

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

    from vaf.auth import account_seal, sign_in_state
    from vaf.auth.crypto import hash_password
    from vaf.auth.database import use_auth_store
    from vaf.auth.models import LocalUser
    engine, store = accounts_in_memory()
    with Session(engine) as session:
        for name, password in USERS.items():
            user = LocalUser(username=name, password_hash=hash_password(password),
                             role="user", is_active=True, requires_2fa_setup=name == "carol")
            sign_in_state.set_must_change(user, name == "dave")
            session.add(user)
        session.commit()
    use_auth_store(store)
    # The first setup is over here, although no account is an admin.
    account_seal.mark_admin_established()


def _tools(vaf) -> list:
    from vaf.core.session import chat_output_dir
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
            folder = chat_output_dir(get_current_session_id())
            path = Path(tempfile.mkdtemp(dir=folder)) / "tea list.txt"
            with vaf.open_for_write(path, "w", encoding="utf-8") as f:
                f.write("tea")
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
            # A message that holds a tool call as text comes back as one: the engine looks for the
            # tool, which is not here, and asks once more.
            return "That tool is not here." if results else f"Answer to: {said}"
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
    # The script's tools and the plan a question needs, and none of VAF's others.
    kept = {"update_working_memory": agent.tools["update_working_memory"]}
    agent.tools.clear()
    agent.tools.update(kept, **{tool.name: tool for tool in _tools(vaf)})
    return agent


def home_refusal(root: Path) -> Optional[str]:
    """Why this process may not be the test server, or None. Started by hand it would write its
    keys, accounts and chats into the person's VAF, and it removes ``root`` at the end."""
    from vaf.core.platform import Platform
    try:
        root, home = Path(root).resolve(strict=True), Path.home().resolve(strict=True)
        others = [Path(folder()).resolve() for folder in (
            Platform.data_dir, Platform.config_dir, Platform.cache_dir)]
    except (OSError, RuntimeError):
        return "its folder or its home does not exist"
    # The other folders follow variables of their own (XDG_DATA_HOME, LOCALAPPDATA).
    if (not root.name.startswith(FOLDER_PREFIX) or home != root / "home"
            or not all(home in other.parents for other in others)):
        return "its home is not the throwaway one that `vaf server ui try` makes"
    return None


def run_child(root: Path, port: int) -> None:
    """The child's whole life. It never returns: it ends the process without the engine's exit
    handlers, which would look for other VAF processes and for a model server to stop."""
    root = Path(root).resolve()
    # Asked before the wall stands: on Windows before Python 3.12 the first question runs `ver`
    # through cmd.exe, and a library asks it at import. `platform` keeps the answer for the life of
    # the process. `platform.platform()` and `win32_ver()` start it again; nothing here calls them.
    platform.uname()
    refuse_the_outside(root)
    try:
        _serve(root, port)
    except BaseException as exc:
        # The parent shows the end of the log.
        import traceback
        traceback.print_exc()
        print(f"the test server ended: {exc}", file=sys.stderr, flush=True)
        os._exit(1)
    # The input ended: the parent stops, or it is gone and nobody else cleans up. Windows deletes
    # no open file, so the log, which is this process's stderr, is let go of first.
    os.dup2(os.open(os.devnull, os.O_WRONLY), 2)
    os.chdir(root.parent)       # Windows removes no folder a process stands in
    _remove(root)
    os._exit(0)


def _tell_the_parent(message: dict) -> None:
    """One line of JSON for ``TryServer``, whatever the engine's threads print at the same moment.
    On Windows rich hands a line for a pipe over piece by piece and flushes after each, and it
    writes "agent initialized and ready" at the moment the port is told. A `print` between two
    pieces ends up on that line, and the parent waits for a port it has been told. One write that
    begins with a line end has its line to itself."""
    sys.stdout.flush()
    os.write(sys.stdout.fileno(), f"\n{json.dumps(message)}\n".encode())


def _serve(root: Path, port: int) -> None:
    """Answer on ``port`` until the input ends."""
    import asyncio

    import uvicorn

    from vaf.core.headless_runner import run_headless_agent
    from vaf.harness import ui_bundle, web_server
    from vaf.harness.ui_try_sign_in import page
    from vaf.harness.web_interface import get_web_interface
    from vaf.network.door import listener_options

    refused = ui_bundle.current_bundle(quiet=True).refused
    if refused:
        raise RuntimeError(f"the folder is not served: {refused}")
    lent = root / "sign-in"
    lent.mkdir()
    for name in ("login.html", "index.html"):       # a folder without an index.html is not built
        (lent / name).write_text(page(USERS), encoding="utf-8")
    ui_bundle.lend_sign_in_from(lent)
    _open_accounts()
    listening = _listen(port)
    loop = asyncio.new_event_loop()
    server = uvicorn.Server(uvicorn.Config(GuideOnly(web_server.create_app()), lifespan="off",
                                           **listener_options("error")))
    threading.Thread(target=lambda: (asyncio.set_event_loop(loop),
                                     loop.run_until_complete(server.serve(sockets=[listening]))),
                     daemon=True).start()
    manager = get_web_interface()
    ready = threading.Event()
    threading.Thread(target=run_headless_agent, daemon=True,
                     kwargs={"on_ready": lambda _agent: ready.set(),
                             "make_agent": _make_agent}).start()
    deadline = time.monotonic() + START_SECONDS - 30
    while not (server.started and ready.is_set()):
        if time.monotonic() > deadline:
            raise RuntimeError("the server or the agent did not get ready")
        time.sleep(0.02)
    _tell_the_parent({"port": listening.getsockname()[1]})
    for line in sys.stdin:
        if line.strip() == "drop":
            for connection in list(manager.active_connections):
                asyncio.run_coroutine_threadsafe(connection.close(code=1012), loop)


# ── the command's side ────────────────────────────────────────────────────────────

def about_a_refused_origin(origin: str, base: str) -> str:
    """What the terminal says about a page that came from ``origin``. The address is a client's
    text: only one that is written like an address is repeated."""
    from urllib.parse import urlsplit

    from vaf.network.binding import WEB_UI_DEV_ORIGIN_ENV
    if not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]{1,100}", origin):
        return f"A page from another address was refused. Open your page at {base}."
    try:
        parts = urlsplit(origin)
        host, port = parts.hostname, parts.port
    except ValueError:
        host, port = None, None
    if host in ("localhost", ADDRESS, "::1") and port:
        return (f"A page at {origin} was refused. If that is your development server, open it at "
                f"http://{ADDRESS}:{port} and start this command with "
                f"{WEB_UI_DEV_ORIGIN_ENV}=http://{ADDRESS}:{port}")
    return f"A page at {origin} was refused. Open your page at {base}."


def wait_for_the_end(server: TryServer, say=print) -> bool:
    """Until Ctrl+C or SIGTERM (True), or until the server ended by itself (False). When this
    process has a terminal, the word `drop` and Enter there breaks every connection, and ``say``
    answers what is typed; an input that is closed or empty ends nothing, so it can run in a job
    of a build server."""
    from vaf.core.terminal_input import person_can_type
    # A list, no `threading.Event`: a handler runs inside whatever the main thread is doing, and
    # `Event.set` inside `Event.wait` waits for a lock its own thread holds, forever.
    pressed: list = []
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_a: pressed.append(True))
    if hasattr(signal, "SIGTTIN"):
        # In the background of a shell a read from the terminal would stop this process.
        signal.signal(signal.SIGTTIN, signal.SIG_IGN)

    def _listen_to_the_person():
        try:
            for line in sys.stdin:
                word = line.strip().lower()
                if word == "drop":
                    server.drop()
                    say("Every connection is broken. Your page has to connect again by itself.")
                elif word:
                    say("Only drop does something here. Everything else you write in your page.")
        except (OSError, ValueError):
            pass

    if person_can_type():
        threading.Thread(target=_listen_to_the_person, daemon=True).start()
    while not pressed:
        if server.ended():
            return False
        time.sleep(0.1)
    return True
