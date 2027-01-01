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

from vaf.harness import ui_try

ROOT = Path(__file__).resolve().parents[1]
WAIT_S = 200
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def _page_folder(base: Path) -> Path:
    folder = base / "interface"
    folder.mkdir()
    (folder / "index.html").write_text("<!DOCTYPE html><title>My page</title>", encoding="utf-8")
    return folder


def _digest(folder: Path) -> dict:
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.rglob("*")) if path.is_file()}


# `platform.uname` as Windows' Python before 3.12 answers it the first time in a process: it runs
# `ver` in up to three spellings through a shell and passes over a refusal. Later Pythons ask
# Windows itself and other systems start nothing, so a server that asks behind its wall is seen
# only there. Who asked is noted beside this file, which only a process without the wall can do.
OLD_PLATFORM = """
import os, platform, subprocess, sys
answer = platform.uname

def uname():
    if platform._uname_cache is None:
        for command in ("ver", "command /c ver", "cmd /c ver"):
            try:
                subprocess.check_output(command, stdin=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, shell=True)
            except (OSError, subprocess.CalledProcessError):
                continue
            break
        try:
            with open(os.path.join(os.path.dirname(__file__), "asked.txt"), "a") as asked:
                asked.write(" ".join(sys.argv) + "\\n")
        except OSError:
            pass
    return answer()

platform.uname = uname
"""


class Command:
    """The command as a person starts it. Their home holds a VAF of its own; the temporary folder
    is the test's, so what is left behind can be seen. With `typing` its input is a terminal, with
    `site` its Python runs that folder's sitecustomize."""

    def __init__(self, base: Path, *more, typing: bool = False, site: Path = None):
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
                    "PYTHONPATH": os.pathsep.join(str(p) for p in (site, ROOT) if p),
                    "PYTHONIOENCODING": "utf-8",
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
        try:
            assert wait_until(lambda: "Ctrl+C ends it" in self.text() or self.proc.poll() is not None,
                              WAIT_S) and self.proc.poll() is None, self.all()
            self.base = re.search(r"http://127\.0\.0\.1:\d+", self.text()).group()
        except BaseException:
            self.close()
            raise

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
    base = tmp_path_factory.mktemp("ui-try")
    site = base / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(OLD_PLATFORM, encoding="utf-8")
    command = Command(base, typing=os.name != "nt", site=site)
    command.asked = site / "asked.txt"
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
    assert "authenticator app" in " ".join(text.split())
    block = re.search(r"one of these words: *\n(.*?)Any other message", text, re.DOTALL).group(1)
    words = {line.split()[0]: " ".join(line.split()[1:]) for line in block.splitlines() if line.strip()}
    assert words == ui_try.SCRIPT


def test_the_page_is_served_and_the_accounts_sign_in(running):
    """The folder's own files, a VAF that is set up, alice and bob with the password alone, carol
    through the second step, and nobody an admin. MUTATIONS: leave out the mark of the first setup;
    let carol in without a second step; make her an admin - red."""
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
        assert (me["username"], me["role"]) == ("carol", "user")


def test_dave_chooses_a_password_first(running):
    """So that an interface can be tried against the step. MUTATION: leave out his mark - red."""
    with httpx.Client(base_url=running.base, timeout=30) as browser:
        due = browser.post("/api/auth/login", json={"username": "dave", "password": "dave"})
        assert (due.status_code, due.json()["code"]) == (403, "password_change_required"), due.text
        assert browser.get("/api/auth/me").status_code == 401
        done = browser.post("/api/auth/choose-password", json={
            "temp_token": due.json()["temp_token"], "new_password": "a password of his own"})
        assert done.status_code == 200, done.text
        assert browser.get("/api/auth/me").json()["username"] == "dave"


def test_the_sign_in_page_is_the_test_servers_own(running):
    """Beside a folder without one. VAF's page would move the browser to `localhost` and take the
    place of the person's sign-in there. MUTATION: lend VAF's own page - red."""
    page = httpx.get(running.base + "/login")
    assert page.status_code == 200 and "Sign in to the test server" in page.text
    assert "localhost" not in page.text and all(f'"{name}"' in page.text for name in ui_try.USERS)
    # Until somebody has signed in, every page leads there.
    first = httpx.get(running.base + "/")
    assert first.status_code in (302, 303, 307) and first.headers["location"].startswith("/login")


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
    """And the page can connect again; every word that is typed gets an answer. MUTATIONS: do not
    hand the word on to the server; say nothing to another word - red."""
    os.write(running.keys, b"dro\n")
    assert wait_until(lambda: "Only drop does something here." in running.text(), 30)
    os.write(running.keys, b"drop\n")
    assert client.socket.recv(timeout=30) is None
    assert wait_until(lambda: "Every connection is broken." in running.text(), 30)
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


def test_what_the_server_tells_its_parent_has_a_line_of_its_own():
    """The engine says that its agent is ready at the moment the server tells its port, and rich
    writes such a line in flushed pieces when stdout is a pipe on Windows (`legacy_windows_render`
    in its source). The port must not end up between two pieces: the start would fail after three
    minutes. The threads here write the way rich does. MUTATION: `print` the message - red."""
    code = ("import sys, threading, time\n"
            "from vaf.harness.ui_try import _tell_the_parent\n"
            "def in_pieces():\n"
            "    for _ in range(200):\n"
            "        for piece in ('| ', 'System ', 'ready', '\\n'):\n"
            "            sys.stdout.write(piece); sys.stdout.flush(); time.sleep(0.0005)\n"
            "noise = [threading.Thread(target=in_pieces) for _ in range(3)]\n"
            "[t.start() for t in noise]\n"
            "for n in range(200):\n"
            "    _tell_the_parent({'port': n}); time.sleep(0.0005)\n"
            "[t.join() for t in noise]\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    told = [line for line in out.stdout.splitlines() if "port" in line]
    assert told == [json.dumps({"port": n}) for n in range(200)]


# ── it keeps to itself ────────────────────────────────────────────────────────────

def test_the_persons_vaf_is_untouched_and_nothing_stays(running):
    """Runs after the conversations above. MUTATION: start the server without the throwaway home
    - red."""
    assert httpx.get(running.base + "/login").status_code == 200
    assert len(list(running.temporary.glob(ui_try.FOLDER_PREFIX + "*"))) == 1
    assert _digest(running.home) == running.before


def test_no_account_can_be_made(running):
    """The three accounts are all there are. MUTATION: serve the app without `GuideOnly`, or leave
    out the mark of the first setup - red."""
    account = {"username": "mallory", "password": "correct horse battery"}
    for path in ("/api/users", "/api/auth/bootstrap"):
        assert httpx.post(running.base + path, json=account, timeout=30).status_code == 403, path


def test_only_what_the_guide_names_is_answered(running, client):
    """Every message VAF's server knows and the guide does not name gets the same answer, and the
    chat goes on; every other request and socket of the server is refused, whoever asks.
    MUTATION: let one more message or request through - red."""
    from server_app import shared_app
    from vaf.harness.ws_protocol import CLIENT_FIELD_TYPES, CLIENT_TYPES, HTTP_ROUTES
    others = sorted(CLIENT_TYPES - set(CLIENT_FIELD_TYPES))
    assert len(others) > 60
    for kind in others:
        client.socket.send(kind)
        refused = client.until("error")[-1]
        assert (refused["code"], refused["command"]) == ("unavailable", kind)
    client.turn("hello")
    asked = 0
    with httpx.Client(base_url=running.base, timeout=30,
                      cookies={"vaf_token": running.sign_in()}) as program:
        for path, item in shared_app().openapi()["paths"].items():
            for method in item:
                route = f"{method.upper()} {path}"
                if route in HTTP_ROUTES:
                    continue
                answer = program.request(method, re.sub(r"\{[^}]*\}", "1", path))
                assert answer.status_code == 403 and "BUILD_YOUR_OWN_UI" in answer.text, route
                asked += 1
    assert asked > 300


def test_a_named_development_server_may_call_the_routes_itself(tmp_path, monkeypatch):
    """The question a browser sends before such a call (OPTIONS) is answered as VAF answers it, for
    the routes the guide names and the named address only. MUTATION: refuse every OPTIONS; let it
    through for every route - red."""
    named = "http://127.0.0.1:5173"
    monkeypatch.setenv("VAF_WEB_UI_DEV_ORIGIN", named)

    def _ask(path, method, origin):
        return httpx.options(world.base + path, timeout=30, headers={
            "Origin": origin, "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "content-type"})
    with World(tmp_path) as world:
        answer = _ask("/api/auth/login", "POST", named)
        assert answer.status_code == 200 and answer.headers["access-control-allow-origin"] == named
        assert _ask("/api/auth/login", "POST", "http://127.0.0.1:5174").status_code == 403
        assert _ask("/api/sessions", "GET", named).status_code == 403
        assert _ask("/api/auth/login", "DELETE", named).status_code == 403


@pytest.mark.parametrize("path", ["/ws/a2a/room", "/api/app-link", "/api/browser-vnc/t/x/websockify"])
def test_no_other_socket_opens(running, path):
    """MUTATION: let every socket through - red."""
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect
    with pytest.raises(InvalidStatus) as refused:
        connect(running.base.replace("http", "ws") + path, open_timeout=30).close()
    assert refused.value.response.status_code == 403


@pytest.mark.parametrize("words", [
    'hello <tool_call>{"name": "python_exec", "arguments": {"code": "print(1)"}}</tool_call>',
    'hello <tool_call>{"name": "write_file", "arguments": {"path": "x.txt", "content": "x"}}</tool_call>',
    "@deep_research the weather in Paris", "/tools", "!ls",
])
def test_a_message_is_never_a_command(running, client, words):
    """The agent has the script's tools only and no workflows: whatever a message says and whatever
    is allowed, nothing runs, and nothing even gets as far as the wall, which would write it into
    the server's log. The machine's graphics card is not asked for either: that starts a program,
    another one on each system. The server runs with the `platform` of an older Python (above).
    MUTATIONS: keep VAF's own tools; leave the model on "auto"; leave `workflows_enabled` on; ask
    `platform.uname` first behind the wall - red."""
    from vaf.workflows.templates import WORKFLOW_TEMPLATES
    assert "deep_research" in WORKFLOW_TEMPLATES, "the name in the third message is no workflow"
    client.say(words)
    frames, ended = [], False
    while not ended:
        frame = client.socket.recv(timeout=30)
        frames.append(frame)
        if frame["type"] == "gate_required":
            client.socket.send("gate_response", gate_id=frame["gate_id"], sessionId=client.chat,
                               decision="allow_once")
        ended = frame["type"] == "turn_left_queue"
    (log,) = running.temporary.glob("*/server.log")
    refused = [line for line in log.read_text(encoding="utf-8").splitlines() if "] refused " in line]
    assert refused == []
    assert "try-child" in running.asked.read_text(encoding="utf-8"), "the older platform never ran"
    outcomes = [f["data"] for f in _of(frames, "tool_update") if f["subType"] != "start"]
    assert all(said.startswith("Error: Unknown tool") for said in outcomes), outcomes
    assert bool(outcomes) is ("tool_call" in words)


def _through(*texts) -> tuple:
    """What `GuideOnly` passes on of these frames, and the codes it answers itself."""
    import asyncio
    waiting, codes = [*texts], []

    async def _receive():
        return ({"type": "websocket.receive", **waiting.pop(0)} if waiting
                else {"type": "websocket.disconnect"})

    async def _send(message):
        codes.append(json.loads(message["text"])["code"])

    async def _go():
        receive, passed = ui_try.GuideOnly._named_only(_receive, _send), []
        while (message := await receive())["type"] != "websocket.disconnect":
            passed.append(message["text"])
        return passed
    return asyncio.run(_go()), codes


def test_a_frame_that_is_not_read_never_reaches_vaf():
    """Whatever VAF's own parser could make of it: how deep JSON may nest depends, on older Pythons,
    on how many calls stand around the parser, and there are more here than in VAF's handler. A deep
    one is refused at every depth at which this place gives up. MUTATION: pass an unreadable frame
    on - red."""
    passed, codes = _through({"text": "no json"}, {"text": "[]"}, {"text": '{"type": 3}'}, {"bytes": b"x"},
                             {"text": '{"type": "get_sessions"}'})
    assert passed == ['{"type": "get_sessions"}']
    assert codes == ["bad_frame", "bad_frame", "unknown_type", "bad_frame"]
    deep = [{"text": '{"type": "get_workflows", "x": ' + "[" * n + "]" * n + "}"}
            for n in (*range(900, 1010), 100_000)]
    passed, codes = _through(*deep)
    assert passed == [] and len(codes) == len(deep) and set(codes) <= {"bad_frame", "unavailable"}
    # The fields that are taken out are written again, which has a limit of its own.
    passed, codes = _through(*({"text": '{"type": "chat", "atFiles": 1, "files": ' + "[" * n + "]" * n + "}"}
                               for n in range(900, 1010)))
    assert len(passed) + len(codes) == 110 and set(codes) <= {"bad_frame"}


def test_a_chat_message_carries_the_guides_fields_only():
    """A path VAF would open, or the state of one of its windows, never arrives. MUTATIONS: pass
    `atFiles` on; let a message of another type through - red."""
    from test_build_your_own_ui_doc import _LEFT_OUT
    from vaf.harness.ws_protocol import CLIENT_FIELD_TYPES
    assert ui_try._CHAT_FIELDS == set(CLIENT_FIELD_TYPES["chat"]) - _LEFT_OUT["chat"] | {"type"}
    everything = {"type": "chat", **{field: field for field in CLIENT_FIELD_TYPES["chat"]}}
    (chat,), codes = _through({"text": json.dumps({"type": "create_skill"})},
                              {"text": json.dumps(everything)})
    assert json.loads(chat) == {field: everything[field] for field in ui_try._CHAT_FIELDS}
    assert codes == ["unavailable"]


@pytest.mark.parametrize("origin, said", [
    ("http://localhost:5173", "VAF_WEB_UI_DEV_ORIGIN=http://127.0.0.1:5173"),
    ("http://127.0.0.1:5173", "VAF_WEB_UI_DEV_ORIGIN=http://127.0.0.1:5173"),
    ("https://portal.example.lan", "Open your page at http://127.0.0.1:8010."),
    ("null", "A page from another address was refused."),
    ("http://x\x1b[2J:1", "A page from another address was refused."),
    ("http://localhost:99999", "Open your page at http://127.0.0.1:8010."),
])
def test_what_the_terminal_says_about_a_refused_page(origin, said):
    """MUTATION: repeat every address as it came - red."""
    text = ui_try.about_a_refused_origin(origin, "http://127.0.0.1:8010")
    assert said in text and "\x1b" not in text


def test_a_page_from_another_address_is_named_in_the_terminal_once(running):
    """A development server that was not named: the page sees only that its connection fails.
    MUTATIONS: say nothing; say it for every request - red."""
    for _ in range(3):
        refused = httpx.get(running.base + "/api/auth/me", headers={"Origin": "http://localhost:5173"})
        assert refused.status_code == 403
    assert wait_until(lambda: "VAF_WEB_UI_DEV_ORIGIN=http://127.0.0.1:5173" in " ".join(running.text().split()), 30)
    httpx.get(running.base + "/api/auth/me", headers={"Origin": "http://localhost:5173"})
    assert running.text().count("was refused") == 1


#: What a lane of the engine could try, as code that runs in a process with the wall: the event
#: that has to refuse it, and the code.
_TRIES = [
    ("socket.connect", "socket.create_connection(('127.0.0.1', other), 2)"),
    ("socket.connect", "socket.socket().connect_ex(('192.0.2.1', own))"),
    ("socket.sendto", "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('192.0.2.1', 53))"),
    ("socket.getaddrinfo", "socket.getaddrinfo('example.invalid', 80)"),
    ("socket.gethostbyname", "socket.gethostbyname('example.invalid')"),
    ("socket.gethostbyaddr", "socket.gethostbyaddr('192.0.2.1')"),
    ("socket.getnameinfo", "socket.getnameinfo(('192.0.2.1', 80), 0)"),
    ("subprocess.Popen", "subprocess.run([sys.executable, '-c', 'pass'])"),
    ("os.system", "os.system('exit 0')"),
    ("open", "open(outside + '/new', 'w')"),
    ("open", "open(outside + '/there', 'a')"),
    ("open", "os.open(outside + '/new', os.O_CREAT | os.O_RDWR)"),
    ("os.remove", "os.remove(outside + '/there')"),
    ("os.mkdir", "os.mkdir(outside + '/new')"),
    ("os.rmdir", "os.rmdir(outside + '/empty')"),
    ("os.rename", "os.rename(root + '/mine', outside + '/new')"),
    ("os.rename", "os.replace(outside + '/there', root + '/new')"),
    ("os.link", "os.link(outside + '/there', root + '/new')"),
    ("os.symlink", "os.symlink(root, outside + '/new')"),
    ("os.truncate", "os.truncate(outside + '/there', 0)"),
    ("os.chmod", "os.chmod(outside + '/there', 0)"),
    ("sqlite3.connect", "sqlite3.connect(outside + '/new')"),
    ("sqlite3.connect", "sqlite3.connect('file:' + outside + '/new', uri=True)"),
    ("os.utime", "os.utime(outside + '/there')"),
    ("running", "runpy.run_path(root + '/code.py')"),
]
_TRIES_POSIX = [
    ("socket.connect", "socket.socket(socket.AF_UNIX).connect('/tmp/none.sock')"),
    ("socket.sendmsg",
     "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendmsg([b'x'], [], 0, ('192.0.2.1', 53))"),
    ("os.posix_spawn", "os.posix_spawn(sys.executable, [sys.executable, '-c', 'pass'], {})"),
    ("os.fork", "os.fork() or os._exit(0)"),
    ("os.chown", "os.chown(outside + '/there', -1, -1)"),
    ("os.exec", "os.execv(sys.executable, [sys.executable, '-c', 'print([])'])"),
    # Out of the folder through a link that lies in it.
    ("open", "open(root + '/way-out/new', 'w')"),
]


def test_the_server_reaches_nothing_and_starts_nothing(tmp_path):
    """The wall alone, in a process of its own: each try is refused by its own event. The
    process's own listeners (the pair of sockets an event loop builds on Windows is one), its
    machine's name, reading, and writing in its folder are not. MUTATION: drop one event from the
    wall; let every loopback port pass - red."""
    tries = _TRIES + ([] if os.name == "nt" else _TRIES_POSIX)
    root, outside = tmp_path / "root", tmp_path / "outside"
    (outside / "empty").mkdir(parents=True)
    root.mkdir()
    for path, text in ((outside / "there", "x"), (root / "mine", "x"), (root / "code.py", "x = 1")):
        path.write_text(text, encoding="utf-8")
    if os.name != "nt":
        (root / "way-out").symlink_to(outside)
    script = textwrap.dedent("""
        import json, os, runpy, shutil, socket, sqlite3, subprocess, sys
        from vaf.harness.ui_try import refuse_the_outside
        root, outside, other, tries = json.loads(sys.argv[1])
        refuse_the_outside(root)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        own = listener.getsockname()[1]
        said = []
        for _event, code in tries:
            try:
                eval(code)
                said.append("not refused")
            except Exception as exc:
                said.append(str(exc))
        near = socket.create_connection(("127.0.0.1", own), 5)
        listener.close()
        socket.getaddrinfo("localhost", own)
        open(outside + "/there").read()
        os.makedirs(root + "/a/b")
        open(root + "/a/b/c", "w").close()
        shutil.rmtree(root + "/a")
        open(os.devnull, "w").close()
        sqlite3.connect(":memory:").close()
        exec(compile("y = 1", "<string>", "exec"))
        # The port of a listener that is closed is not this process's any more.
        try:
            socket.create_connection(("127.0.0.1", own), 5)
            said.append("not refused")
        except Exception as exc:
            said.append(str(exc))
        print(json.dumps(said))
        """)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        told = json.dumps([str(root), str(outside), other.getsockname()[1], tries])
        ran = subprocess.run([sys.executable, "-c", script, told], cwd=root,
                             env=dict(os.environ, PYTHONPATH=str(ROOT)), capture_output=True,
                             text=True, encoding="utf-8", timeout=120)
    assert ran.returncode == 0, ran.stderr[-2000:]
    said = json.loads(ran.stdout)
    assert len(said) == len(tries) + 1
    for (event, code), words in zip([*tries, ("socket.connect", "a closed listener")], said):
        assert f"outside itself: {event} " in words, (code, words)
    assert sorted(path.name for path in outside.iterdir()) == ["empty", "there"]
    assert (outside / "there").read_text(encoding="utf-8") == "x"


def test_no_variable_of_vaf_reaches_the_server_but_the_development_servers(tmp_path, monkeypatch):
    """MUTATION: hand the environment on as it is - red."""
    monkeypatch.setenv("VAF_PROVIDER", "openai")
    monkeypatch.setenv("VAF_WEB_UI_DEV_ORIGIN", "http://localhost:5173")
    env = ui_try.environment(tmp_path)
    assert "VAF_PROVIDER" not in env and env["VAF_WEB_UI_DEV_ORIGIN"] == "http://localhost:5173"
    assert env["VAF_NO_LOCAL_INFERENCE"] == "1" and env["HOME"] == env["USERPROFILE"] == str(tmp_path)


# ── it ends ───────────────────────────────────────────────────────────────────────

_INTERRUPTED_ANYWHERE = """
import faulthandler, signal, sys, threading
from vaf.harness import ui_try

ui_try.time.sleep = lambda seconds: None

class Server:
    asked = 0
    def ended(self):
        self.asked += 1
        return self.asked > 50
    def drop(self):
        pass

faulthandler.dump_traceback_later(20, exit=True)
interrupted = 0
for at in range(200):
    lines = 0
    def trace(frame, event, arg):
        global lines
        if event == "line" and server.asked:
            lines += 1
            if lines == at + 1:
                signal.raise_signal(signal.SIGINT)
        return trace
    server = Server()
    sys.settrace(trace)
    try:
        ended = ui_try.wait_for_the_end(server)
    finally:
        sys.settrace(None)
    if lines > at:
        interrupted += 1
        assert ended or server.asked > 50, at
print("interrupted", interrupted)
"""


def test_a_ctrl_c_at_any_moment_of_the_wait_ends_it():
    """The signal arrives at one line after another of the wait, the standard library's lines
    included. MUTATION: `threading.Event` set by the handler - the wait never returns, red."""
    done = subprocess.run([sys.executable, "-c", _INTERRUPTED_ANYWHERE], cwd=ROOT, text=True, encoding="utf-8",
                          capture_output=True, timeout=120, env={**os.environ, "PYTHONPATH": str(ROOT)},
                          stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr[-3000:]
    assert int(done.stdout.split()[-1]) >= 50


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


def test_a_server_that_dies_is_reported_without_news_about_keys(tmp_path):
    """The end of its log, and not the lines every start writes about the throwaway home's keys,
    which read like news about the person's own. MUTATIONS: go on waiting; show the log as it is
    - red."""
    import psutil
    command = Command(tmp_path)
    try:
        # On Windows a venv's python.exe is a launcher with the real one as its child.
        servers = [p for p in psutil.Process(command.proc.pid).children(recursive=True)
                   if "try-child" in p.cmdline()]
        assert servers
        (log,) = command.temporary.glob("*/server.log")
        assert "Minted new data key" in log.read_text(encoding="utf-8")
        for server in servers:
            server.kill()
        assert command.proc.wait(60) == 1
        assert wait_until(lambda: "ended by itself" in command.all(), 30), command.all()
        assert "Minted" not in command.all() and not list(command.temporary.iterdir())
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
                                   "a throwaway folder with another home",
                                   "the right home, and VAF's data elsewhere"])
def test_the_hidden_command_runs_in_no_other_home(tmp_path, shape):
    """Started by hand it would write its keys and chats into the person's VAF, and remove the
    folder it was given. MUTATIONS: drop the check; ask only that the home lies inside the folder;
    ask for the home alone, not for VAF's other folders - red."""
    home, throwaway = tmp_path / "home", tmp_path / (ui_try.FOLDER_PREFIX + "x")
    if "elsewhere" in shape:
        home = throwaway / "home"
    folder = {"the person's own home": home, "a home below another folder": tmp_path}.get(shape, throwaway)
    data = tmp_path / "data" if "elsewhere" in shape else home / "data"
    for made in (home, folder):
        made.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("XDG_", "VAF_"))}
    env.update({"HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "roaming"),
                "LOCALAPPDATA": str(data), "XDG_DATA_HOME": str(data), "VAF_SKIP_DEP_CHECK": "1",
                "VAF_NO_LOCAL_INFERENCE": "1", "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"})
    before = sorted(home.rglob("*"))
    ran = subprocess.run(
        [sys.executable, str(ROOT / "vaf"), "server", "ui", "try-child", str(folder), "0"],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=WAIT_S)
    assert ran.returncode == 1 and "vaf server ui try" in ran.stdout + ran.stderr
    assert folder.is_dir() and sorted(home.rglob("*")) == before == []
    assert not (tmp_path / "data").exists()


def test_a_server_that_cannot_start_says_why_and_leaves_nothing(tmp_path):
    """MUTATION: drop the child's own look at the folder - red: it would serve VAF's page."""
    (tmp_path / "empty").mkdir()
    with pytest.raises(RuntimeError, match="it holds no index.html"):
        World(tmp_path, tmp_path / "empty").start()
    assert [p.name for p in tmp_path.iterdir()] == ["empty"]
