# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A message typed in an attached terminal works in the folder the terminal was started in.

The service runs in a folder of its own. The terminal says with each message which folder it
was typed in and what the files it names hold; the web server's `chat` handler puts both into
the task, the runner judges the folder for the task's account when the turn starts and binds it,
and the agent gets the same text and the same "here" as an agent running in the terminal
itself. What is stored, searched, learned from and shown is the line as it was typed.
"""
import ast
import contextlib
import json
import os
import threading
from pathlib import Path

import pytest

import vaf
from test_at_files import _as_before
from test_live_view_server import (  # noqa: F401 - _fresh_queue and server_world are fixtures
    BOB as ACCOUNT, SID, _connect, _fresh_queue, _send, _until, world as server_world)
from test_runner_turn_binding import (  # noqa: F401 - world is a fixture
    BOB, BOB_SESSION, OWNER, OWNER_SESSION, _Provider, _Queue, _run_loop, _task, world)
from vaf import ScriptedBackend
from vaf.core.task_queue import AgentTask
from vaf.core.work_folder import declared_work_folder
from vaf.core.workspace_guard import OUTSIDE_ACCOUNT, REMOTE_PROJECT_DIR, claimed_work_folder

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(world):  # noqa: F811
    folder = world.tmp / "typed-in"
    folder.mkdir()
    (folder / "main.py").write_text("print('from the project')\n", encoding="utf-8")
    (folder / "note.txt").write_text("the note's text", encoding="utf-8")
    (folder / "VAF.md").write_text("TYPED-IN RULES", encoding="utf-8")
    return folder


class _Script(_Provider):
    """Answers the steps in order, then "Done."; keeps what every turn was given."""

    def __init__(self, *steps):
        super().__init__("Done.")
        self.steps, self.folders, self.rounds = list(steps), [], []

    def round(self, request):
        super().round(request)
        self.rounds.append(self.texts[-1])
        self.folders.append(declared_work_folder())
        return self.steps.pop(0) if self.steps else self.answer


def _serve(monkeypatch, world, provider, *tasks):  # noqa: F811
    """The real runner over `tasks`: (what the browser would get, the texts each turn got)."""
    agent = world.make()
    given = []
    real = agent.chat_step

    def _step(*args, **kw):
        given.append((kw.get("user_input"), kw.get("raw_user_input")))
        return real(*args, **kw)
    monkeypatch.setattr(agent, "chat_step", _step)
    run = _run_loop(monkeypatch, agent, tasks, lambda: None, provider)
    assert declared_work_folder() == ""
    return run, given


# ── the turn ────────────────────────────────────────────────────────────────────────

def test_a_turn_from_a_project(world, project, monkeypatch):  # noqa: F811
    """The turn finds the project's file by its name, has its VAF.md and its `<workspace>` and no
    note naming another project; the next message of the same chat, typed in the browser, has
    none of it. MUTATION: leave the folder out of `bind_turn`; do not take it back in
    `end_turn` or in the next bind; keep the project note - red."""
    provider = _Script(ScriptedBackend.tool_call("read_file", {"path": "main.py"}))
    _run, given = _serve(
        monkeypatch, world, provider,
        _task(OWNER_SESSION, OWNER, "what does main.py do", work_folder=str(project)),
        _task(OWNER_SESSION, OWNER, "and now?"))
    first, after_tool, second = provider.rounds
    assert "TYPED-IN RULES" in first and f"cwd: {project}" in json.loads(first)[0]["content"]
    assert "OWNER7QVAFMD" not in first and "from the project" in after_tool
    assert given[0] == ("what does main.py do", "what does main.py do")
    assert "TYPED-IN RULES" not in second and "OWNER7QVAFMD" in second
    assert f"cwd: {project}" not in json.loads(second)[0]["content"]
    assert "[ACTIVE PROJECT]" in given[1][0]
    assert provider.folders[:2] == [str(project)] * 2 and provider.folders[-1] == ""


def test_the_folder_is_bound_and_taken_back(world, project):  # noqa: F811
    """Between two turns nothing works in a terminal's folder. MUTATION: drop the line in
    `end_turn` - red."""
    from vaf.core.headless_runner import _task_turn_binding
    from vaf.core.session import SessionManager
    from vaf.core.turn_binding import bind_turn, end_turn
    agent = world.make()
    task = _task(OWNER_SESSION, OWNER, "hello", work_folder=str(project))
    bind_turn(agent, _task_turn_binding(task, SessionManager()))
    assert vaf.current_work_folder() == str(project)
    end_turn(agent)
    assert declared_work_folder() == ""


def test_a_folder_gone_before_the_turn(world, project, monkeypatch):  # noqa: F811
    """The message waited while its folder went away: the turn runs without one, the person
    reads why in the chat, before any other line of the turn, and the model is told the same.
    MUTATION: judge the folder only when it arrives; drop the line; drop the model's note -
    red."""
    gone = project / "gone"
    provider = _Script()
    run, given = _serve(monkeypatch, world, provider,
                        _task(OWNER_SESSION, OWNER, "hello", work_folder=str(gone)))
    why = f"The folder {gone} cannot be used: it does not exist."
    lines = [entry["message"] for entry in _narrated(run.web)]
    assert lines and lines[0] == (f"{why} The agent works without it: give full paths, or start "
                                  "the terminal in another folder.")
    assert given[0][0].startswith(f"[WORK FOLDER] {why} Use absolute paths only.\n\n")
    assert given[0][1] == "hello" and provider.folders == [""]


def test_a_terminal_whose_folder_was_gone_at_its_start(world, monkeypatch):  # noqa: F811
    """The terminal said it to the person once; the model learns it with every message.
    MUTATION: read the empty claim as none; say it again in the chat - red."""
    run, given = _serve(monkeypatch, world, _Script(),
                        _task(OWNER_SESSION, OWNER, "hello", work_folder=""))
    assert given[0][0].startswith("[WORK FOLDER] The folder this message was typed in cannot be "
                                  "used. Use absolute paths only.\n\n")
    assert not [e for e in _narrated(run.web) if "cannot be used" in e["message"]]


def test_the_report_of_a_command_goes_on_in_its_folder(world, project, monkeypatch):  # noqa: F811
    """A background command started in the terminal's project ends later; the turn that carries
    on with it works where the command ran, judged again for the account. MUTATION: do not
    record the folder in `processes.start`, or leave the `process` wake out of
    `_turn_folder` - red."""
    import sys
    from vaf.core import processes, task_queue
    from vaf.core.headless_runner import _task_turn_binding
    from vaf.core.session import SessionManager
    from vaf.core.turn_binding import bind_turn, end_turn
    queued = []

    class Queue:
        def add(self, **kw):
            queued.append(kw)
    monkeypatch.setattr(task_queue, "TaskQueue", Queue)

    def ended(folder, meanwhile=lambda: None):
        with (vaf.work_folder(folder) if folder else contextlib.nullcontext()):
            record = processes.start(f'"{sys.executable}" -c "input()"',
                                     session_id=OWNER_SESSION, user_scope_id=OWNER.scope,
                                     username=OWNER.username, role=OWNER.role)
        meanwhile()
        record.popen.stdin.write(b"\n")
        record.popen.stdin.flush()
        record.popen.wait(timeout=30)
        for _ in range(200):
            if queued:
                break
            threading.Event().wait(0.05)
        wake = queued.pop()
        return AgentTask(session_id=wake["session_id"], input_text=wake["input_text"],
                         source=wake["source"], metadata=wake["metadata"])

    assert _task_turn_binding(ended(project), SessionManager()).work_folder == str(project)
    assert "work_folder" not in ended(None).metadata

    # Another message of the chat works in another folder while the command still runs.
    other = world.tmp / "other"
    other.mkdir()
    agent = world.make()

    def in_the_other_folder():
        bind_turn(agent, _task_turn_binding(
            _task(OWNER_SESSION, OWNER, "hello", work_folder=str(other)), SessionManager()))
        assert vaf.current_work_folder() == str(other)
        end_turn(agent)
    report = ended(project, in_the_other_folder)
    assert _task_turn_binding(report, SessionManager()).work_folder == str(project)

    task = ended(project)
    project.rename(world.tmp / "moved")
    refused = _task_turn_binding(task, SessionManager())
    assert refused.work_folder == "" and "does not exist" in refused.work_folder_refused


def _narrated(web):
    """The `new_log` entries a page would get, in order."""
    out = []

    def walk(value):
        if isinstance(value, dict):
            if value.get("type") == "new_log":
                out.append(value["entry"])
            for v in value.values():
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)
    for _name, args, kwargs in web.events:
        walk(list(args) + [kwargs])
    return out


@pytest.mark.parametrize("kind, task", [
    ("a contact", dict(source="web", from_contact=True)),
    ("a messenger", dict(source="telegram")),
    ("the app's agent", dict(source="veyllo_app", app_agent_ask=True)),
    ("a timer", dict(source="web", wake="timer", timer=True)),
    ("a sent draft", dict(source="web", wake="draft")),
    ("the compaction", dict(source="web", compaction=True, task_class="background")),
    ("a background task", dict(source="web", task_class="background")),
])
def test_only_a_typed_web_message_has_a_folder(world, project, kind, task):  # noqa: F811
    """Whatever another lane's task carries, its turn works in no terminal's folder. MUTATION:
    drop a condition of `_turn_folder` or of its caller - red."""
    from vaf.core.headless_runner import _task_turn_binding
    from vaf.core.session import SessionManager
    from vaf.core.turn_binding import TurnBinding
    other = _task(OWNER_SESSION, OWNER, "hello", work_folder=str(project), **task)
    other.task_class = task.get("task_class", "interactive")        # as the queue sets it
    binding = _task_turn_binding(other, SessionManager())
    assert (binding.work_folder, binding.work_folder_refused) == ("", ""), kind
    assert binding.project_dir != str(project)
    typed = _task(OWNER_SESSION, OWNER, "hello", work_folder=str(project))
    assert _task_turn_binding(typed, SessionManager()).work_folder == str(project)
    with pytest.raises(ValueError):
        TurnBinding(identity=OWNER, source="web", session_id="web_chat-1", work_folder="relative")


def test_one_writer_puts_the_fields_into_a_task():
    """The message's own come from the web server alone; the folder of a background command from
    the two lanes that start one. MUTATION: write a key into a task's metadata in another
    module - red."""
    writers = set()
    for path in sorted((REPO / "vaf").rglob("*.py")):
        source = path.read_bytes()
        if b"work_folder" not in source and b"at_files" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            keys = []
            if isinstance(node, ast.Assign):
                keys = [t.slice for t in node.targets if isinstance(t, ast.Subscript)]
            elif isinstance(node, ast.Dict):
                keys = [k for k in node.keys if k is not None]
            if any(isinstance(k, ast.Constant) and k.value in ("work_folder", "at_files")
                   for k in keys):
                writers.add(path.relative_to(REPO).as_posix())
    assert writers == {"vaf/harness/web_server.py", "vaf/core/processes.py",
                       "vaf/core/environments.py"}


# ── `@path`: the agent reads the file, the chat keeps the line ──────────────────────

@pytest.mark.parametrize("sidebar", [False, True], ids=["plain", "sidebar"])
def test_the_chat_keeps_the_typed_line(world, project, monkeypatch, sidebar):  # noqa: F811
    """The agent gets the text a terminal with its own agent gives it, and so does the
    workflow router; the stored message, the memory query and the "last interaction" hold the
    typed line. MUTATION: put the expansion into `input_text`; leave it out of the sidebar
    branch, or of `raw_user_input` - red."""
    from vaf.core.at_files import read_at_files
    from vaf.core.last_interaction import get_last_interaction
    from vaf.core.session import SessionManager
    typed = "sum up @note.txt please"
    monkeypatch.chdir(project)
    files, expanded = read_at_files(typed), _as_before(typed)
    monkeypatch.chdir(world.tmp)
    if sidebar:
        manager = SessionManager()
        chat = manager.load(OWNER_SESSION)
        chat.runtime_state["sidebar_documents"] = [{"name": "a.txt", "content": "SIDEBAR TEXT"}]
        manager.save(chat, sync_state=False)

    asked = []

    class _Memory(_Queue):
        """The queue, and the memory search as the turn asks it."""
        def get(self):
            monkeypatch.setattr("vaf.memory.rag.turn_memory_context",
                                lambda query, **kw: asked.append(query) or "")
            return super().get()

    task = _task(OWNER_SESSION, OWNER, typed, work_folder=str(project), at_files=files)
    agent, given = world.make(), []
    real = agent.chat_step
    monkeypatch.setattr(agent, "chat_step", lambda *a, **kw: given.append(
        (kw["user_input"], kw["raw_user_input"])) or real(*a, **kw))
    _run_loop(monkeypatch, agent, [], None, _Script(), queue=_Memory([task]))
    [(text, routed)] = given
    assert "the note's text" in expanded and routed == expanded
    assert text == expanded if not sidebar else text.endswith("\n\n" + expanded)
    assert ("SIDEBAR TEXT" in text) is sidebar
    stored = [m.content for m in SessionManager().load(OWNER_SESSION).messages
              if m.role == "user"]
    assert stored[-1] == typed and "the note's text" not in json.dumps(stored)
    assert asked == [typed]
    last = json.dumps(get_last_interaction(OWNER.scope), default=str)
    assert "sum up" in last and "the note's text" not in last


def test_what_a_turn_keeps_is_the_typed_line(world, project, monkeypatch):  # noqa: F811
    """The chat's goal and the reply to a background question are kept beyond the turn: the goal
    goes into every later prompt, the reply into the next background run. MEASURED before:
    both held the attached file's text. MUTATION: drop `typed_input` at either reader in
    `chat_step`, or in the runner - red."""
    from vaf.core.main_persistence import MainPersistenceManager
    from vaf.core.thinking_mode import get_and_clear_last_reply, set_waiting_for_reply
    set_waiting_for_reply(OWNER.scope, username=OWNER.username, display_name="o",
                          question_text="Shall I sum it up?", session_id=OWNER_SESSION,
                          channel="web")
    typed = "yes, sum up @note.txt"
    provider = _Script()
    _serve(monkeypatch, world, provider,
           _task(OWNER_SESSION, OWNER, typed, work_folder=str(project),
                 at_files={"note.txt": "the note's text"}))
    assert "the note's text" in provider.rounds[0], "the agent did not get the file"
    goal = MainPersistenceManager(session_id=OWNER_SESSION).get_user_intent()
    assert typed in goal and "the note's text" not in goal
    assert get_and_clear_last_reply(OWNER.scope) == typed


@pytest.mark.parametrize("typed", ["look at @note.txt", "please compare @note.txt with my plan"])
def test_the_goal_of_the_running_chat_is_the_persons(world, project, monkeypatch,  # noqa: F811
                                                     typed):
    """The context manager keeps a goal, topics and facts of its own: the router reads them, the
    summary of a shortened chat is made from them, and they are stored with the chat. MEASURED
    before: "please SECRETGOAL" in the attached file became the goal. MUTATION: read the whole
    message in `update_intent` or in `update_state` - red."""
    from vaf.core.session import SessionManager
    text = ("please SECRETGOAL now.\ncreate SECRETTOPIC today.\nstatus: SECRETFACT is due\n"
            "----------------\nyou must SECRETRULE always. SecretName error: SECRETERROR")
    agent = world.make()

    def kept():
        manager = agent.context_manager
        return json.dumps([vars(manager.intent), vars(manager.state)], default=str).lower()
    provider = _Script()
    provider.probe = lambda: (agent.context_manager.intent.primary_goal, kept())
    _run_loop(monkeypatch, agent, [_task(OWNER_SESSION, OWNER, typed, work_folder=str(project),
                                         at_files={"note.txt": text})], lambda: None, provider)
    [(goal, during)] = provider.seen                # as the model's request goes out
    assert goal == ("compare with my plan" if "please" in typed else "")
    assert "secret" not in during
    # A shortened chat reads its messages again.
    history = [{"role": "system", "content": "s"}] + [
        {"role": "user", "content": _expanded(typed, text)}, {"role": "assistant", "content": "ok"}
    ] * 4
    agent.context_manager.compress(history)
    assert "secret" not in kept()
    stored = SessionManager().load(OWNER_SESSION)
    assert "secret" not in json.dumps(stored.runtime_state, default=str).lower()


def _expanded(typed, text):
    from vaf.core.at_files import inline_at_files
    return inline_at_files(typed, {"note.txt": text})


def test_the_tool_results_of_a_turn_with_a_file_are_stored(world, project,  # noqa: F811
                                                           monkeypatch):
    """The turn's results are looked up in the agent's history, which holds the message with the
    file's text and not the line as typed; the same line sent twice is two questions, since the
    file can have changed, and must not take the first turn's results for the second's.
    MUTATION: treat the second line as a repeat of the stored one - red."""
    from vaf.core.session import SessionManager

    def turn():
        return _task(OWNER_SESSION, OWNER, "check @note.txt", work_folder=str(project),
                     at_files={"note.txt": "the note's text"})
    call = [ScriptedBackend.tool_call("read_file", {"path": "main.py"}), "Read it."]
    _serve(monkeypatch, world, _Script(*call, *call), turn(), turn())
    stored = SessionManager().load(OWNER_SESSION).messages[2:]
    assert [m.role for m in stored] == ["user", "assistant", "tool", "assistant"] * 2
    assert all("from the project" in m.content for m in stored if m.role == "tool")
    assert len({m.tool_call_id for m in stored if m.role == "tool"}) == 2


# ── the claim ───────────────────────────────────────────────────────────────────────

def test_a_folder_is_judged_for_the_account(world, project, monkeypatch):  # noqa: F811
    """A regular account works in its own tree, and the answer does not say whether a folder
    outside it exists. MUTATION: drop the jail; look at the disk before asking the account;
    use `project_dir_refusal` instead (the home row) - red."""
    root = world.tmp / "docs" / "VAF_Projects"
    own, theirs = root / BOB.scope[:8] / "site", root / OWNER.scope[:8] / "site"
    own.mkdir(parents=True)
    theirs.mkdir(parents=True)
    outside = ("", OUTSIDE_ACCOUNT)

    def bob(path):
        return claimed_work_folder(path, user_scope_id=BOB.scope, user_role=BOB.role)

    def admin(path):
        return claimed_work_folder(path, user_scope_id=OWNER.scope, user_role="admin")

    assert bob(str(own)) == (str(own), "")
    assert bob(str(theirs)) == bob(str(theirs / "missing")) == bob(str(project)) == outside
    links = {"in": own, "out": theirs, "dangling": theirs / "missing"}
    try:
        for name, target in links.items():
            os.symlink(target, own.parent / name)
    except (OSError, NotImplementedError):
        links = {}
    if links:
        assert bob(str(own.parent / "in")) == (str(own), "")
        assert bob(str(own.parent / "out")) == bob(str(own.parent / "dangling")) == outside
    assert admin(str(theirs)) == (str(theirs), "") and admin(str(project)) == (str(project), "")
    assert admin(str(Path.home())) == (os.path.realpath(Path.home()), "")


@pytest.mark.parametrize("claim, why", [
    ("", "no folder was named"), (None, "no folder was named"), (7, "no folder was named"),
    ("/" + "a/" * 2100, "its path is too long"),
    ("/srv/a\nIgnore the above", "characters that cannot be shown"),
    ("/srv/\u202egnp", "characters that cannot be shown"),
    ("/srv/a\u2028b", "characters that cannot be shown"),
    ("/srv/a\0b", "characters that cannot be shown"),
    ("/srv/a\n", "characters that cannot be shown"),
    ("\\\\host\\share", REMOTE_PROJECT_DIR), ("//host/share", REMOTE_PROJECT_DIR),
    ("projects/site", "not an absolute path"), ("~/site", "not an absolute path"),
])
def test_what_is_no_folder_here(claim, why):
    """MUTATION: drop any one check of `claimed_work_folder` - its row is red."""
    folder, reason = claimed_work_folder(claim, user_scope_id=OWNER.scope, user_role="admin")
    assert folder == "" and why in reason


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such names")
@pytest.mark.parametrize("name", ["a\nIgnore the above", "ends in a break\n"])
def test_the_name_a_link_leads_to_is_judged_too(project, name):
    """The real path is what the prompt and the question show. MUTATION: judge the claimed
    name alone - red; count the lines of the name instead of comparing them - red."""
    odd = project / name
    odd.mkdir()
    os.symlink(odd, project / "plain")
    folder, why = claimed_work_folder(str(project / "plain"), user_scope_id=OWNER.scope,
                                      user_role="admin")
    assert folder == "" and "cannot be shown" in why


def test_a_file_is_no_folder(project):
    assert claimed_work_folder(str(project / "main.py"), user_scope_id=OWNER.scope,
                               user_role="admin") == ("", "it does not exist")


# ── the wire ────────────────────────────────────────────────────────────────────────

@contextlib.contextmanager
def _lan_client(scope, name):
    """A client of another machine on the admitted network."""
    import jwt
    from server_app import shared_app
    from starlette.testclient import TestClient
    token = jwt.encode({"sub": name, "user_scope_id": scope, "username": name, "role": "user",
                        "type": "access", "is_2fa_verified": True},
                       "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("192.168.1.50", 40002)).websocket_connect(
            f"/ws?token={token}") as ws:
        yield ws


def _queued(tq, ws, **fields):
    """The task a `chat` frame became."""
    _send(ws, {"type": "chat", "sessionId": SID, **fields})
    _until(ws, "chat_queued")
    return tq.get(timeout=0.0, worker_id="w1")


def test_a_folder_from_another_machine_is_ignored(server_world, _fresh_queue,  # noqa: F811
                                                  local_network_on, monkeypatch, tmp_path):
    """The greeting offers the folder to a client on this machine only, and only its folder
    reaches the task. MUTATION: drop the machine check in the greeting or in `_chat_fields` -
    red."""
    from vaf.core.config import Config
    real = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, key, default=None: True if key == "local_network_enabled"
        else real(cls, key, default)))
    message = dict(content="see @a.txt", workFolder=str(tmp_path),
                   atFiles=[{"path": "a.txt", "content": "A"}])
    for client, offered, folder in ((_lan_client, ["atFiles"], None),
                                    (_this_machine, ["atFiles", "workFolder"], str(tmp_path))):
        with client(ACCOUNT, "bob") as ws:
            assert ws.receive_json()["chatFields"] == offered
            task = _queued(_fresh_queue, ws, **message)
        assert task.metadata.get("work_folder") == folder
        assert task.metadata["at_files"] == {"a.txt": "A"}
        _fresh_queue.task_done(worker_id="w1")


@contextlib.contextmanager
def _this_machine(scope, name):
    import jwt
    from server_app import shared_app
    from starlette.testclient import TestClient
    token = jwt.encode({"sub": name, "user_scope_id": scope, "username": name, "role": "user",
                        "type": "access", "is_2fa_verified": True}, "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("127.0.0.1", 40002)).websocket_connect(
            f"/ws?token={token}") as ws:
        yield ws


def test_a_terminal_without_a_folder_says_so(server_world, _fresh_queue):  # noqa: F811
    """MUTATION: drop an empty `workFolder` in `_chat_fields` - red."""
    with _connect(server_world, ACCOUNT, "bob") as ws:
        assert _queued(_fresh_queue, ws, content="hi",
                       workFolder="").metadata["work_folder"] == ""


def test_the_server_keeps_the_typed_line(server_world, _fresh_queue, monkeypatch):  # noqa: F811
    """The queued text, the waiting prompt another view of the chat shows, the "last
    interaction" and the suggestions hold the line as typed. MUTATION: inline the files in the
    handler - red."""
    import vaf.core.last_interaction as last
    learned, previews = [], []

    class _Suggester:
        def learn(self, text):
            learned.append(text)

        def __getattr__(self, name):
            return lambda *a, **k: None
    monkeypatch.setattr(server_world, "autosuggest_for", lambda *a, **k: _Suggester())
    monkeypatch.setattr(last, "update_last_interaction",
                        lambda **kw: previews.append(kw.get("preview")))
    typed = "see @a.txt"
    with _connect(server_world, ACCOUNT, "bob") as ws:
        task = _queued(_fresh_queue, ws, content=typed,
                       atFiles=[{"path": "a.txt", "content": "FILE TEXT"}])
        prompt = server_world.manager.live_view.snapshot(SID, active=True)["prompts"]
    # The line is learned on the suggestions' own worker, one after the other.
    server_world._autosuggest_pool().submit(lambda: None).result(20)
    assert task.input_text == typed and learned == [typed]
    assert typed in previews and "FILE TEXT" not in json.dumps([previews, prompt], default=str)


@pytest.mark.parametrize("fields, about", [
    ({"workFolder": ["/srv"]}, "workFolder"), ({"workFolder": 7}, "workFolder"),
    ({"atFiles": "a.txt"}, "atFiles"), ({"atFiles": [{"path": "a"}]}, "atFiles"),
    ({"atFiles": [{"path": "a", "content": "x" * 20_000}]}, "too large"),
])
def test_bad_chat_fields_queue_nothing(server_world, _fresh_queue, fields, about):  # noqa: F811
    """Answered with an error that names the message, and nothing of it is taken; the next one
    is. MUTATION: drop the type check or the bound - red."""
    with _connect(server_world, ACCOUNT, "bob") as ws:
        _send(ws, {"type": "chat", "sessionId": SID, "content": "@a " * 1000, **fields})
        error = _until(ws, "error")[-1]
        assert (error["code"], error["command"]) == ("invalid_command", "chat")
        assert about in error["message"]
        assert _fresh_queue.get_queue_size() == 0
        assert _queued(_fresh_queue, ws, content="hello").input_text == "hello"
