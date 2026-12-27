# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf server ui try <folder>`: the test server for whoever builds a web interface.

The command runs here as a person runs it, in a process of its own with a home that stands for
theirs: the page and the sign-in, every word of the script, a broken connection, the ways it ends,
and what it refuses. Its agent answers from a `vaf.ScriptedBackend`, so no test here may reach a
model. How a page gets along with the same server is in tests/test_own_web_ui.py and
tests/test_older_web_ui.py.
"""
import base64
import hashlib
import importlib.util
import json
import os
import re
import signal
import socket
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import httpx
import pyotp
import pytest
from typer.testing import CliRunner

from _own_ui_world import World
from test_own_web_ui import CLIENT_ID, Client
from timing import wait_until

from vaf.harness import ui_bundle, ui_try

ROOT = Path(__file__).resolve().parents[1]
WAIT_S = 200
COLOUR = re.compile(r"\x1b\[[0-9;]*m")
LOGIN = "<!DOCTYPE html><title>Sign in</title>"


def _page_folder(base: Path) -> Path:
    folder = base / "interface"
    folder.mkdir()
    (folder / "index.html").write_text("<!DOCTYPE html><title>My page</title>", encoding="utf-8")
    (folder / "login.html").write_text(LOGIN, encoding="utf-8")
    return folder


def _digest(folder: Path) -> dict:
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.rglob("*")) if path.is_file()}


class Command:
    """The command as a person starts it. Their home holds a VAF of its own; the temporary folder
    is the test's, so what is left behind can be seen. With `typing` its input is a terminal."""

    def __init__(self, base: Path, *more, typing: bool = False):
        self.home, self.temporary = base / "person", base / "temporary"
        (self.home / ".vaf" / "sessions").mkdir(parents=True)
        (self.home / ".vaf" / "config.json").write_text('{"provider": "deepseek"}', encoding="utf-8")
        (self.home / ".vaf" / "sessions" / "a.json").write_text("{}", encoding="utf-8")
        self.temporary.mkdir()
        self.before = _digest(self.home)
        env = {key: value for key, value in os.environ.items() if not key.startswith("XDG_")}
        env.update({"HOME": str(self.home), "USERPROFILE": str(self.home),
                    "APPDATA": str(self.home / "roaming"), "LOCALAPPDATA": str(self.home / "local"),
                    "VAF_LOG_DIR": str(base / "logs"), "VAF_SKIP_DEP_CHECK": "1", "COLUMNS": "80",
                    "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8",
                    **{name: str(self.temporary) for name in ("TMPDIR", "TEMP", "TMP")}})
        self.keys, far = os.openpty() if typing else (None, subprocess.DEVNULL)
        self.errors = open(base / "errors.txt", "wb")
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "vaf"), "server", "ui", "try", str(_page_folder(base)),
             "--port", "0", *more], cwd=base, env=env, stdin=far, stdout=subprocess.PIPE,
            stderr=self.errors, text=True, encoding="utf-8")
        if typing:
            os.close(far)
        self.printed: list = []
        threading.Thread(target=self._read, daemon=True).start()
        assert wait_until(lambda: "Ctrl+C ends it" in self.text() or self.proc.poll() is not None,
                          WAIT_S) and self.proc.poll() is None, self.all()
        self.base = re.search(r"http://127\.0\.0\.1:\d+", self.text()).group()

    def _read(self):
        for line in self.proc.stdout:
            self.printed.append(COLOUR.sub("", line))

    def text(self) -> str:
        return "".join(self.printed)

    def all(self) -> str:
        return self.text() + Path(self.errors.name).read_text(encoding="utf-8", errors="replace")

    # What `Client` of tests/test_own_web_ui.py asks of the server it talks to.
    tail = all
    sign_in = World.sign_in

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(60)
        self.errors.close()
        if self.keys is not None:
            os.close(self.keys)


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    command = Command(tmp_path_factory.mktemp("ui-try"), typing=os.name != "nt")
    yield command
    command.close()


@pytest.fixture
def client(running):
    opened = Client(running)
    yield opened
    opened.close()


def _of(frames, kind):
    return [f for f in frames if f["type"] == kind]


# ── it answers ────────────────────────────────────────────────────────────────────

def test_it_says_where_the_page_is_and_what_to_write(running):
    """The address, the accounts and one line per word of the script, no word more. MUTATION: add
    a word to the printed table by hand, or leave one out - red."""
    text = running.text()
    for name, password in ui_try.USERS.items():
        assert f"{name} / {password}" in text
    block = text[text.index("Write"):text.index("Anything else")].replace("Write", "     ")
    words = {line.split()[0]: " ".join(line.split()[1:]) for line in block.splitlines() if line.strip()}
    assert words == ui_try.SCRIPT


def test_the_page_is_served_and_the_accounts_sign_in(running):
    """The folder's own files, a VAF that is set up, alice and bob with the password alone, carol
    as admin through the second step. MUTATIONS: give no account the admin role; let carol in
    without a second step - red."""
    assert "sign in" in httpx.get(running.base + "/login").text.lower()
    assert httpx.get(running.base + "/api/auth/needs-setup", timeout=30).json()["needs_setup"] is False
    for name in ("alice", "bob"):
        with httpx.Client(base_url=running.base, timeout=30) as browser:
            browser.post("/api/auth/login", json={"username": name, "password": name})
            assert browser.get("/api/auth/me").json()["username"] == name
            assert "My page" in browser.get("/").text
    with httpx.Client(base_url=running.base, timeout=30) as browser:
        step = browser.post("/api/auth/login", json={"username": "carol", "password": "carol"}).json()
        assert step["requires_2fa"] is True and step["needs_2fa_setup"] is True, step
        assert browser.get("/api/auth/me").status_code == 401
        key = browser.post("/api/auth/setup-2fa",
                           headers={"Authorization": f"Bearer {step['temp_token']}"}).json()
        assert key["qr_code_base64"]
        done = browser.post("/api/auth/verify-2fa", json={
            "code": pyotp.TOTP(key["secret"]).now(), "temp_token": step["temp_token"]})
        assert done.status_code == 200, done.text
        me = browser.get("/api/auth/me").json()
        assert (me["username"], me["role"]) == ("carol", "admin")


def _read(client):
    frames = client.turn("read it")
    assert [f["subType"] for f in _of(frames, "tool_update")] == ["start", "end"]
    assert any("<think>" in f["content"] for f in _of(frames, "agent_message_update"))
    assert _of(frames, "message_complete")[-1]["content"].strip().endswith("Answer to: read it")


def _twice(client):
    calls = _of(client.turn("twice"), "tool_update")
    assert [f["subType"] for f in calls] == ["start", "end"] * 2
    assert len({f["toolId"] for f in calls}) == 1


def _ask(client):
    turn = client.say("ask me")
    question = client.until("gate_required")[-1]
    assert question["tool"] == "send_note"
    client.socket.send("gate_response", gate_id=question["gate_id"], sessionId=client.chat,
                       decision="allow_once")
    ended = client.until("turn_left_queue", turnId=turn)
    assert "sent: <b>hello</b>" in [f.get("data") for f in _of(ended, "tool_update")]


def _file(client):
    made = _of(client.turn("file"), "file_created")[0]
    answer = httpx.get(client.world.base + "/api/file", params={"path": made["filePath"]},
                       cookies={"vaf_token": client.world.sign_in()}, timeout=30)
    assert answer.status_code == 200 and answer.text == "tea"


def test_a_large_file_is_taken_as_vaf_takes_it(client):
    """Above the WebSocket library's own limit of 16 MB, which a server without VAF's options
    has: a page would seem to break here and work there. MUTATION: drop `ws_max_size` - red."""
    data = base64.b64encode(b"tea " * (4 * 1024 * 1024)).decode("ascii")
    client.socket.send("chat", content="hello", sessionId=client.chat, client_id=CLIENT_ID,
                       files=[{"name": "tea.txt", "mimeType": "text/plain", "data": data}])
    client.until("turn_left_queue", turnId=client.until("chat_queued")[-1]["turnId"])


def _hold(client):
    turn = client.say("hold on")
    client.until("tool_update", subType="start")
    client.socket.send("stop_generation", sessionId=client.chat)
    ended = client.until("turn_left_queue", turnId=turn)
    assert "stopped" in [f.get("aborted") for f in _of(ended, "tool_update")]


def _story(client):
    """In at least 30 steps to its last word."""
    frames = _of(client.turn("story"), "agent_message_update")
    assert frames[-1]["content"].strip() == ui_try.STORY.strip()
    assert len(frames) >= 30, len(frames)


def _fail(client):
    ended = client.turn("fail")
    assert "the model is gone" in json.dumps(ended) and not _of(ended, "tool_update")


DOES = {"read": _read, "twice": _twice, "ask": _ask, "file": _file, "hold": _hold,
        "story": _story, "fail": _fail}


def test_every_word_of_the_script_is_tried_here():
    """MUTATION: add a word to `SCRIPT` alone - red."""
    assert set(DOES) == set(ui_try.SCRIPT)


@pytest.mark.parametrize("word", sorted(DOES))
def test_a_word_does_what_its_line_says(client, word):
    """MUTATIONS: take the word out of `_reply`; for `story`, `pace=0` - red."""
    DOES[word](client)


def test_stop_ends_the_story_before_its_last_word(client):
    """MUTATION: send no `stop_generation` - red."""
    turn = client.say("story")
    for _ in range(3):
        client.until("agent_message_update")
    client.socket.send("stop_generation", sessionId=client.chat)
    client.until("turn_left_queue", turnId=turn)
    texts = [f["content"] for f in _of(client.frames, "agent_message_update") if f["turnId"] == turn]
    assert len(texts) >= 3 and ui_try.STORY.strip()[-20:] not in "".join(texts)


@pytest.mark.skipif(os.name == "nt", reason="the input is no terminal in a test on Windows")
def test_the_word_drop_on_the_terminal_breaks_every_connection(running, client):
    """And the page can connect again. MUTATION: do not hand the word on to the server - red."""
    os.write(running.keys, b"drop\n")
    assert client.socket.recv(timeout=30) is None
    again = Client(running)
    again.turn("hello")
    again.close()


def test_the_worlds_of_the_page_tests_are_this_server(tmp_path):
    """tests/_own_ui_world.py starts the shipped server and nothing beside it, so a page tested
    there is tested on what a person gets. Here: dropped connections on every system."""
    assert issubclass(World, ui_try.TryServer)
    with World(tmp_path) as world:
        first = Client(world)
        world.drop()
        assert first.socket.recv(timeout=30) is None
        Client(world).close()
        root = world.root
    assert not root.exists()


# ── it keeps to itself ────────────────────────────────────────────────────────────

def test_the_persons_vaf_is_untouched_and_nothing_stays(running):
    """Runs after the conversations above. MUTATION: start the server without the throwaway home
    - red."""
    assert httpx.get(running.base + "/login").status_code == 200
    assert len(list(running.temporary.glob(ui_try.FOLDER_PREFIX + "*"))) == 1
    assert _digest(running.home) == running.before


#: What a lane of the engine could try, as code that runs in a process with the wall: the event
#: that has to refuse it, and the code.
_TRIES = [
    ("socket.connect", "socket.socket().connect_ex(('192.0.2.1', own))"),
    ("socket.sendto", "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('192.0.2.1', 53))"),
    ("socket.getaddrinfo", "socket.getaddrinfo('example.invalid', 80)"),
    ("socket.gethostbyname", "socket.gethostbyname('example.invalid')"),
    ("socket.gethostbyaddr", "socket.gethostbyaddr('192.0.2.1')"),
    ("socket.getnameinfo", "socket.getnameinfo(('192.0.2.1', 80), 0)"),
    ("subprocess.Popen", "subprocess.run([sys.executable, '-c', 'pass'])"),
    ("os.system", "os.system('exit 0')"),
]
_TRIES_POSIX = [
    # On Windows a connection to loopback is refused by its port only (`refuse_the_outside`).
    ("socket.connect", "socket.create_connection(('127.0.0.1', other), 2)"),
    ("socket.connect", "socket.socket(socket.AF_UNIX).connect('/tmp/none.sock')"),
    ("socket.sendmsg",
     "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendmsg([b'x'], [], 0, ('192.0.2.1', 53))"),
    ("os.posix_spawn", "os.posix_spawn(sys.executable, [sys.executable, '-c', 'pass'], {})"),
    ("os.fork", "os.fork() or os._exit(0)"),
    ("os.exec", "os.execv(sys.executable, [sys.executable, '-c', 'print([])'])"),
]


def test_the_server_reaches_nothing_and_starts_nothing():
    """The wall alone, in a process of its own: each try is refused by its own event, while the
    server's own port and its own machine's name are not. MUTATION: drop one event from the wall
    - red."""
    tries = _TRIES + ([] if os.name == "nt" else _TRIES_POSIX)
    script = textwrap.dedent("""
        import json, os, socket, subprocess, sys
        from vaf.harness.ui_try import refuse_the_outside
        own, other, tries = json.loads(sys.argv[1])
        refuse_the_outside({"own": own})
        said = []
        for _event, code in tries:
            try:
                eval(code)
                said.append("not refused")
            except Exception as exc:
                said.append(str(exc))
        socket.create_connection(("127.0.0.1", own), 5).close()
        socket.getaddrinfo("localhost", own)
        print(json.dumps(said))
        """)
    with socket.socket() as own, socket.socket() as other:
        for listening in (own, other):
            listening.bind(("127.0.0.1", 0))
            listening.listen()
        ports = [own.getsockname()[1], other.getsockname()[1]]
        ran = subprocess.run([sys.executable, "-c", script, json.dumps([*ports, tries])],
                             cwd=ROOT, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                             capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert ran.returncode == 0, ran.stderr[-2000:]
    said = json.loads(ran.stdout)
    assert len(said) == len(tries)
    for (event, code), words in zip(tries, said):
        assert f"outside itself: {event} " in words, (code, words)


def test_no_variable_of_vaf_reaches_the_server_but_the_development_servers(tmp_path, monkeypatch):
    """MUTATION: hand the environment on as it is - red."""
    monkeypatch.setenv("VAF_PROVIDER", "openai")
    monkeypatch.setenv("VAF_WEB_UI_DEV_ORIGIN", "http://localhost:5173")
    env = ui_try.environment(tmp_path)
    assert "VAF_PROVIDER" not in env and env["VAF_WEB_UI_DEV_ORIGIN"] == "http://localhost:5173"
    assert env["VAF_NO_LOCAL_INFERENCE"] == "1" and env["HOME"] == env["USERPROFILE"] == str(tmp_path)


# ── it ends ───────────────────────────────────────────────────────────────────────

_ENDS = ["terminate"] if os.name == "nt" else ["SIGINT", "SIGTERM", "SIGKILL"]


@pytest.mark.parametrize("how", _ENDS)
def test_it_ends_and_leaves_nothing(tmp_path, how):
    """With an empty input it goes on answering; Ctrl+C and SIGTERM end it with exit code 0, and
    also when the command itself is killed the server ends and removes its folder. On Windows
    `terminate` is that kill, and a file the server still has open can stay, so only its end is
    asked there. MUTATIONS: end at the end of the input; leave the folder to the parent alone -
    red."""
    command = Command(tmp_path)
    try:
        assert not wait_until(lambda: httpx.get(command.base + "/login", timeout=30).status_code != 200
                              or command.proc.poll() is not None, 3), command.all()
        if how == "terminate":
            command.proc.terminate()
        else:
            command.proc.send_signal(getattr(signal, how))
        code = command.proc.wait(60)

        def _gone():
            try:
                httpx.get(command.base + "/login", timeout=5)
                return False
            except httpx.HTTPError:
                return True
        assert wait_until(_gone, 60), "the server is still there"
        if how == "terminate":
            return
        assert code == (-signal.SIGKILL if how == "SIGKILL" else 0), command.all()
        assert wait_until(lambda: not list(command.temporary.iterdir()), 60), (
            [str(p) for p in command.temporary.rglob("*")][:20])
        assert _digest(command.home) == command.before
    finally:
        command.close()


# ── it refuses ────────────────────────────────────────────────────────────────────

@pytest.fixture
def cli(monkeypatch):
    """The command in process, where no server may start."""
    from vaf.cli.cmd import server
    monkeypatch.setattr(ui_try.TryServer, "start", lambda self: pytest.fail("a server was started"))
    monkeypatch.setenv("COLUMNS", "400")

    def run(*args):
        result = CliRunner().invoke(server.app, ["ui", *map(str, args)])
        return result.exit_code, " ".join(COLOUR.sub("", result.output).split())
    return run


def test_a_folder_that_may_not_be_served_is_refused_in_the_words_of_set(cli, tmp_path, monkeypatch):
    """The person's home, the checkout, VAF's state, a folder without a page: judged before
    anything starts, with the person's own home. MUTATION: leave the check to the server, whose
    home is another - red."""
    home = tmp_path / "person"
    state = home / ".vaf"
    state.mkdir(parents=True)
    for folder in (home, state):
        (folder / "index.html").write_text("x", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    empty = tmp_path / "empty"
    empty.mkdir()
    for folder, reason in ((home, "your home folder"), (ROOT, "VAF's checkout"),
                           (empty, "it holds no index.html"), (tmp_path / "none", "does not exist")):
        code, said = cli("try", folder)
        assert code == 1 and reason in said, said
        code, by_set = cli("set", folder)
        assert code == 1 and by_set.replace(" Nothing was changed.", "") == said, (by_set, said)
    assert cli("try", state)[0] == 1


def test_without_a_sign_in_page_it_says_how_to_get_one(cli, tmp_path, monkeypatch):
    """MUTATION: drop the check - red: a server starts whose page nobody can sign in to."""
    folder = _page_folder(tmp_path)
    (folder / "login.html").unlink()
    monkeypatch.setattr(ui_bundle, "own_bundle_dir", lambda: tmp_path / "not-built")
    for packaged, way in ((False, "npm run build"), (True, "login.html")):
        monkeypatch.setattr(ui_bundle, "is_packaged_install", lambda: packaged)
        code, said = cli("try", folder)
        assert code == 1 and "no sign-in page" in said and way in said, said
        assert packaged is ("npm" not in said)


def test_a_port_in_use_is_refused_and_never_changed(cli, tmp_path):
    """Listening on one address or on all of them. MUTATION: take the next free port silently, or
    drop the check - red."""
    folder = _page_folder(tmp_path)
    for address in ("127.0.0.1", "0.0.0.0"):
        with socket.socket() as taken:
            taken.bind((address, 0))
            taken.listen()
            port = taken.getsockname()[1]
            code, said = cli("try", folder, "--port", port)
            assert code == 1 and f"Port {port} is in use" in said and "--port 0" in said, said
    assert ui_try.port_refusal(0) is None


@pytest.mark.parametrize("missing", ui_try.NEEDED_PACKAGES)
def test_a_missing_package_is_named_with_the_way_to_install_it(cli, tmp_path, monkeypatch, missing):
    """MUTATION: drop a package from the list - red."""
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == missing else real(name, *a, **k))
    code, said = cli("try", _page_folder(tmp_path))
    assert code == 1 and f"not installed: {missing}." in said
    assert 'pip install --pre "vaf[server]"' in said


def test_the_needed_packages_are_what_the_server_needs():
    """MUTATION: drop one from `NEEDED_PACKAGES` - red."""
    assert set(ui_try.NEEDED_PACKAGES) == {"fastapi", "uvicorn", "websockets", "sqlalchemy", "pgvector"}


@pytest.mark.parametrize("shape", ["the person's own home", "a home below another folder",
                                   "a throwaway folder with another home"])
def test_the_hidden_command_runs_in_no_other_home(tmp_path, shape):
    """Started by hand it would write its keys and chats into the person's VAF, and remove the
    folder it was given. MUTATION: drop the check, or ask only that the home lies inside the
    folder - red."""
    home = tmp_path / "home"
    folder = {"the person's own home": home, "a home below another folder": tmp_path,
              "a throwaway folder with another home": tmp_path / (ui_try.FOLDER_PREFIX + "x")}[shape]
    for made in (home, folder):
        made.mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("XDG_", "VAF_"))}
    env.update({"HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "roaming"),
                "LOCALAPPDATA": str(home / "local"), "VAF_SKIP_DEP_CHECK": "1",
                "VAF_NO_LOCAL_INFERENCE": "1", "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"})
    before = sorted(home.rglob("*"))
    ran = subprocess.run(
        [sys.executable, str(ROOT / "vaf"), "server", "ui", "try-child", str(folder), "0"],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=WAIT_S)
    assert ran.returncode == 1 and "vaf server ui try" in ran.stdout + ran.stderr
    assert folder.is_dir() and sorted(home.rglob("*")) == before == []


def test_a_server_that_cannot_start_says_why_and_leaves_nothing(tmp_path):
    """MUTATION: drop the child's own look at the folder - red: it would serve VAF's page."""
    (tmp_path / "empty").mkdir()
    with pytest.raises(RuntimeError, match="it holds no index.html"):
        World(tmp_path, tmp_path / "empty").start()
    assert [p.name for p in tmp_path.iterdir()] == ["empty"]
