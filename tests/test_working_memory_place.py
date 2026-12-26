# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Where the agent's working memory lies: in `~/.vaf/main`, beside the chats, and never in the
folder VAF is started in.

That folder is whatever the person was standing in, often a repository somebody else wrote.
So nothing below its `.vaf/main` is read, written, encrypted, deleted or created, a link
there leads nowhere, and a chat has the same goal, plan, tasks and notes from every folder.
"""
import itertools
import os
import stat
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf import ScriptedBackend
from vaf.core import main_persistence
from vaf.core.main_persistence import MainPersistenceManager

# Taken before the suite's own fixture gives every test a folder of its own.
_REAL_STORE_DIR = main_persistence.store_dir

CHAT = "green123456"
OTHER_CHAT = "red654321"
SCOPE = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
PLANTED = "PLANTED7Q"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """A home of its own, a folder to start in, and a folder neither of them holds."""
    import vaf.core.session as session_module
    import vaf.core.subagent_ipc as ipc
    from vaf.core import at_rest_migration
    from vaf.core.config import Config
    from vaf.core.context import ContextManager
    from vaf.core.platform import Platform
    from vaf.core.session import Session, SessionManager

    home, project, outside = (tmp_path / n for n in ("home", "project", "outside"))
    for folder in (home, project, outside):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(main_persistence, "store_dir", _REAL_STORE_DIR)
    monkeypatch.setattr(Config, "APP_DIR", home / ".vaf")
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: home / ".vaf"))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: home / "data"))
    monkeypatch.setattr(Platform, "config_dir", staticmethod(lambda: home / "config"))
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: home / "Documents"))
    monkeypatch.setattr(ContextManager, "ARCHIVE_DIR", home / ".vaf" / "context_archive")

    # The two settings the sweep and the reader share, kept out of the suite's config.
    settings = {"allow_plaintext_at_rest": True, "context_copy_sweep_done": True}
    real_get = Config.get.__func__
    real_set = Config.set.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, key, default=None: settings[key] if key in settings
        else real_get(cls, key, default)))
    monkeypatch.setattr(Config, "set", classmethod(
        lambda cls, key, value: settings.__setitem__(key, value) if key in settings
        else real_set(cls, key, value)))
    monkeypatch.setattr(at_rest_migration, "_done", False)

    sessions = home / ".vaf" / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)
    for sid in (CHAT, OTHER_CHAT):
        chat = Session(id=sid, name=sid)
        chat.metadata["user_scope_id"] = SCOPE
        SessionManager().save(chat, sync_state=False)

    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.delenv("VAF_CONVERSATION_ID", raising=False)
    tokens = [(var, var.set(ipc._UNSET)) for var in (ipc._session_ctx, ipc._conversation_ctx)]
    monkeypatch.chdir(project)
    yield SimpleNamespace(home=home, project=project, outside=outside, settings=settings,
                          store=home / ".vaf" / "main", tmp=tmp_path, monkeypatch=monkeypatch)
    for var, token in tokens:
        var.reset(token)


# ── what VAF does where it is started ─────────────────────────────────────────────────────

def _agent(monkeypatch):
    from vaf.core.agent import Agent
    agent = Agent(register_signals=False, run_kind="chat",
                  backend=ScriptedBackend(lambda request: "Gern.", aside="no"))
    agent._current_chat_source = "web"
    monkeypatch.setattr(agent, "_try_workflow", lambda *args, **kw: None)
    agent.init_chat()
    return agent


def _start(lab):
    _agent(lab.monkeypatch)


def _open_a_chat(lab):
    agent = _agent(lab.monkeypatch)
    agent.load_session_context(CHAT)
    agent.chat_step(user_input="Hallo", raw_user_input="Hallo", stream_callback=lambda t: None)


def _store_tools(lab):
    from vaf.core.subagent_ipc import session_context
    from vaf.tools.context_tools import UpdateIntentTool, UpdateWorkingMemoryTool
    for sid in (None, CHAT):
        with session_context(sid):
            UpdateIntentTool().run(intent="tidy the shed")
            UpdateWorkingMemoryTool().run(add_notes=["the key is under the pot"])


def _brain(lab, chat=CHAT):
    from vaf.api import brain_routes
    answer = brain_routes.get_brain(
        session_id=chat, user={"username": "u", "role": "user", "user_scope_id": SCOPE})
    assert "error" not in answer, answer
    return answer


def _sweep(lab):
    from vaf.core import at_rest_migration
    return at_rest_migration.run_once(force=True)


def _collect(lab=None):
    from vaf.core.garbage_collector import GarbageCollector
    stats = {"deleted": 0, "freed_bytes": 0, "errors": 0}
    GarbageCollector.__new__(GarbageCollector)._clean_old_session_persistence(
        datetime.now() - timedelta(hours=48), stats)
    assert stats["errors"] == 0
    return stats["deleted"]


ACTIONS = {"start": _start, "open a chat": _open_a_chat, "store tools": _store_tools,
           "brain route": _brain, "sweep": _sweep, "collector": _collect}


def _tree(top):
    """Every entry below `top`: its kind, its mode, its bytes or where a link points."""
    seen = {}
    for path in sorted(Path(top).rglob("*")):
        info = path.lstat()
        content = (os.readlink(path) if path.is_symlink()
                   else path.read_bytes() if path.is_file() else None)
        seen[path.relative_to(top).as_posix()] = (stat.S_IFMT(info.st_mode),
                                                  stat.S_IMODE(info.st_mode), content)
    return seen


def _link(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=Path(target).is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")


def _old(folder, days=10):
    stamp = time.time() - days * 86400
    for path in [folder, *Path(folder).rglob("*")]:
        os.utime(path, (stamp, stamp))


def _fill(main):
    """A working memory as an earlier start would have left it, in plain text."""
    for sub in ("", f"sessions/{CHAT}", "sessions/web-old-chat", "conversations/room-x.p-0123"):
        folder = main / sub
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "user_intent.md").write_text(f"{PLANTED} goal", encoding="utf-8")
        (folder / "working_memory.json").write_text(
            '{"notes": ["%s note"], "plan": ["%s plan"], "tasks": []}' % (PLANTED, PLANTED),
            encoding="utf-8")
    _old(main)


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("linked", [".vaf", ".vaf/main", ".vaf/main/sessions"])
def test_a_link_in_the_start_folder_leads_nowhere(lab, linked, action):
    """MUTATION: take `store_dir()` from the current folder - red; so is the sweep or the
    collector looking below the current folder again."""
    rest = Path(".vaf/main/sessions").relative_to(linked)
    _fill((lab.outside / rest).parent if linked.endswith("sessions") else
          lab.outside / Path(".vaf/main").relative_to(linked))
    target = lab.outside / "sessions" if linked.endswith("sessions") else lab.outside
    if linked.endswith("sessions"):
        _fill(lab.outside)
    _link(lab.project / linked, target)
    before = _tree(lab.outside), _tree(lab.project)
    ACTIONS[action](lab)
    assert (_tree(lab.outside), _tree(lab.project)) == before


def test_files_found_in_the_start_folder_never_reach_the_prompt(lab):
    """Nothing found there is read or changed. MUTATION: put the start folder back into
    `sealed_trees()` - red."""
    lab.settings["allow_plaintext_at_rest"] = False
    _fill(lab.project / ".vaf" / "main")
    before = _tree(lab.project)

    def _requests():
        agent = _agent(lab.monkeypatch)
        for chat in (None, CHAT):
            if chat:
                agent.load_session_context(chat)
            agent.chat_step(user_input="Hallo", raw_user_input="Hallo",
                            stream_callback=lambda t: None)
        texts = [str(r.messages) for r in agent.api_backend.requests]
        assert any("<working_memory>" in t for t in texts), "no request carried a working memory"
        return "\n".join(texts)

    assert PLANTED not in _requests()
    _sweep(lab)
    assert PLANTED not in _requests()
    assert _tree(lab.project) == before


@pytest.mark.parametrize("action", ACTIONS)
def test_an_empty_start_folder_stays_empty(lab, action):
    """MUTATION: `os.getcwd()` back in any one caller - its row is red."""
    ACTIONS[action](lab)
    assert _tree(lab.project) == {}


# ── one chat, one working memory ──────────────────────────────────────────────────────────

def _remember(**which):
    store = MainPersistenceManager(**which)
    store.update_user_intent("paint the fence")
    store.update_working_memory(add_notes=["white, matt"], add_plan=["buy, then paint"],
                                add_task="buy paint")
    return store


def _assert_remembered(store):
    memory = store.get_working_memory()
    assert store.get_user_intent() == "paint the fence"
    assert [e["text"] for e in memory["notes"]] == ["white, matt"]
    assert [e["text"] for e in memory["plan"]] == ["buy, then paint"]
    assert [e["text"] for e in memory["tasks"]] == ["buy paint"]


def test_a_chat_has_the_same_working_memory_from_every_folder(lab):
    """MUTATION: key the chat's folder by the current folder as well - red."""
    _remember(session_id=CHAT)
    elsewhere = lab.tmp / "elsewhere"
    elsewhere.mkdir()
    lab.monkeypatch.chdir(elsewhere)
    _assert_remembered(MainPersistenceManager(session_id=CHAT))
    assert _brain(lab)["intent"] == "paint the fence"
    assert MainPersistenceManager(session_id=OTHER_CHAT).get_working_memory()["notes"] == []


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a folder this account cannot write to")
def test_a_chat_has_its_working_memory_in_a_folder_vaf_cannot_write_to(lab):
    _remember(session_id=CHAT)
    locked = lab.tmp / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        lab.monkeypatch.chdir(locked)
        _assert_remembered(MainPersistenceManager(session_id=CHAT))
        agent = _agent(lab.monkeypatch)
        assert agent.main_persistence is not None
    finally:
        lab.monkeypatch.chdir(lab.project)
        locked.chmod(0o755)


def test_without_a_chat_each_start_folder_has_its_own(lab):
    """MUTATION: one shared store for all of them, or `abspath` instead of `realpath` - red."""
    here = _remember()
    assert here.context_dir.parent == lab.store / "folders"
    alias = lab.tmp / "alias"
    _link(alias, lab.project)
    lab.monkeypatch.chdir(alias)
    lab.monkeypatch.setattr(os, "getcwd", lambda: str(alias))   # the shell's spelling
    assert MainPersistenceManager().context_dir == here.context_dir
    lab.monkeypatch.setattr(os, "getcwd", lambda: str(lab.outside))
    assert MainPersistenceManager().context_dir != here.context_dir
    assert MainPersistenceManager().get_working_memory()["notes"] == []
    chat = MainPersistenceManager(session_id=here.context_dir.name)
    assert chat.context_dir != here.context_dir


def test_a_folder_in_the_call_is_refused_not_taken_for_a_chat(lab):
    """MUTATION: let `session_id` be given by position again - red."""
    with pytest.raises(TypeError):
        MainPersistenceManager(str(lab.project))
    with pytest.raises(TypeError):
        MainPersistenceManager.for_current_context(str(lab.project))


# ── an agent without a chat works for one account ─────────────────────────────────────────

OTHER_SCOPE = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"


def test_each_account_has_its_own_without_a_chat(lab):
    """MUTATION: leave the account out of the folder's name - red."""
    stores = [MainPersistenceManager(account=a) for a in (None, SCOPE, OTHER_SCOPE)]
    assert len({s.context_dir for s in stores}) == 3
    assert {s.context_dir.parent for s in stores} == {lab.store / "folders"}
    assert MainPersistenceManager().context_dir == stores[0].context_dir
    # A chat and a room belong to an account by themselves: named with one, they stay put.
    for which in ({"session_id": CHAT}, {"conversation": "room-x.p-0123"}):
        assert MainPersistenceManager(**which, account=SCOPE).context_dir == \
            MainPersistenceManager(**which).context_dir


@pytest.fixture
def run_automation(lab, tmp_path):
    """Runs one automation of an account through the real `run_task`, in the folder every
    account's automations share, and returns what its model was sent."""
    import vaf.core.agent as agent_mod
    from vaf.core import automation
    from vaf.core.automation import AutomationManager, AutomationTask
    from vaf.core.lock_manager import LockManager
    patch = lab.monkeypatch
    patch.setattr("vaf.memory.rag.turn_memory_context", lambda *a, **k: "")
    patch.setattr("vaf.core.revocation.account_stands", lambda scope: True)
    patch.setattr(LockManager, "acquire", lambda lock_id: True)
    patch.setattr(LockManager, "release", lambda lock_id: None)
    patch.setattr(automation, "_push_result_to_web_ui", lambda *a, **k: None)
    patch.setattr(AutomationManager, "_sync_workspace_automation_state", lambda *a, **k: None)
    patch.setenv("VAF_IN_AUTOMATION", "1")
    real, tasks, numbers = agent_mod.Agent, tmp_path / "tasks", itertools.count()

    def _run(scope, replies=("Done, the report is written.",), steps=None):
        task_id, made, ended, prompts = f"0c0e{next(numbers):04d}", [], [], []

        def _make(*args, **kwargs):
            agent = real(*args, **{**kwargs, "register_signals": False,
                                   "backend": ScriptedBackend(
                                       [*replies, *replies[-1:] * 5], aside="no")})
            patch.setattr(agent, "_try_workflow", lambda *a, **k: None)
            patch.setattr(agent, "load_model", lambda *a, **k: None)
            build = agent.init_chat

            def _first_prompt(**kw):
                build(**kw)
                prompts.append(agent.history[0]["content"])

            patch.setattr(agent, "init_chat", _first_prompt)
            made.append(agent)
            return agent

        with pytest.MonkeyPatch.context() as inner:
            inner.setattr(agent_mod, "Agent", _make)
            AutomationManager(storage_dir=str(tasks)).create(AutomationTask(
                id=task_id, name=f"report {task_id}", prompt="Write the report.",
                frequency="daily", time="06:00", user_scope_id=scope, workflow_steps=steps or []))
            manager = AutomationManager(storage_dir=str(tasks))
            manager.run_task(manager.get(task_id), new_terminal=False, on_outcome=ended.append)
        assert [outcome.status for outcome in ended] == ["ok"], ended
        assert made[0].main_persistence.account == (scope or "")
        # Bound before the prompt is built, not only before the model reads one.
        assert f"scope_{scope[:8]}" in prompts[0] if scope else "scope_" not in prompts[0]
        return "\n".join(str(r.messages) for r in made[0].api_backend.requests)
    return _run


NOTE = "ALICE7QNOTE the contract ends in March"


@pytest.mark.parametrize("lane", ["prompt", "workflow"])
def test_an_automation_reads_its_own_accounts_notes_only(run_automation, lane):
    """MUTATION: leave the account out of the folder's name, or out of what the prompt, the
    agent or the store tools open - red."""
    change = {"add_notes": [NOTE]}
    if lane == "prompt":
        run_automation(SCOPE, [ScriptedBackend.tool_call("update_working_memory", change),
                               "Done, the report is written."])
    else:
        run_automation(SCOPE, steps=[{"tool": "update_working_memory", "args": change}])
    other = run_automation(OTHER_SCOPE)
    assert "<working_memory>" in other and "MAIN AGENT CONTEXT" in other
    assert NOTE not in other, "another account's automation was sent the note"
    assert NOTE not in run_automation(None)
    assert NOTE in run_automation(SCOPE), "the account's own next run has lost it"


def test_the_store_follows_an_account_named_after_the_prompt_was_built(lab):
    """An application may bind the identity late, or another one for the next turn.
    MUTATION: drop `_keep_store_with_account` from the start of a turn - red."""
    from vaf.core.identity_binding import Identity, bind_identity
    MainPersistenceManager(account=SCOPE).update_working_memory(add_notes=[NOTE])
    agent = _agent(lab.monkeypatch)
    for scope, sees in ((SCOPE, True), (OTHER_SCOPE, False), (None, False)):
        bind_identity(agent, Identity(scope=scope, username="u"))
        before = len(agent.api_backend.requests)
        agent.chat_step(user_input="Hallo", raw_user_input="Hallo",
                        stream_callback=lambda t: None)
        sent = "\n".join(str(r.messages) for r in agent.api_backend.requests[before:])
        assert (NOTE in sent) is sees, scope
        assert agent.prompt_manager.mpm is agent.main_persistence
        assert agent.main_persistence.account == (scope or "")


def test_every_door_opens_the_accounts_store(lab):
    """MUTATION: leave the account out in `SystemPromptManager` or in
    `_bind_session_persistence` - red."""
    from vaf.core.identity_binding import Identity, bind_identity
    from vaf.core.system_prompt import SystemPromptManager
    agent = _agent(lab.monkeypatch)
    bind_identity(agent, Identity(scope=SCOPE, username="u"))
    assert SystemPromptManager([], agent_instance=agent).mpm.account == SCOPE
    agent._bind_session_persistence(None)
    assert agent.main_persistence.account == SCOPE
    assert agent.prompt_manager.mpm is agent.main_persistence


def test_an_account_whose_store_cannot_open_gets_nobodys(lab):
    """...and its own as soon as it opens again. MUTATION: keep the store that was open, or
    do not try again - red."""
    from vaf.core.identity_binding import Identity, bind_identity
    agent = _agent(lab.monkeypatch)
    bind_identity(agent, Identity(scope=SCOPE, username="u"))

    def _full(self, **kw):
        raise OSError("no space left on device")

    with pytest.MonkeyPatch.context() as full:
        full.setattr(MainPersistenceManager, "__init__", _full)
        for _ in range(2):
            agent._keep_store_with_account()
            assert agent.main_persistence is None and agent.prompt_manager.mpm is None
    # Another account's turn comes first: it gets its own as well.
    for scope in (OTHER_SCOPE, SCOPE):
        bind_identity(agent, Identity(scope=scope, username="u"))
        agent._keep_store_with_account()
        assert agent.main_persistence.account == scope
        assert agent.prompt_manager.mpm is agent.main_persistence


def test_a_store_that_could_not_open_when_the_agent_was_built_opens_later(lab):
    """MUTATION: do not mark the failure in `Agent.__init__` - red."""
    def _full(self, **kw):
        raise OSError("no space left on device")

    with pytest.MonkeyPatch.context() as full:
        full.setattr(MainPersistenceManager, "__init__", _full)
        agent = _agent(lab.monkeypatch)
        assert agent.main_persistence is None
    agent._keep_store_with_account()
    assert agent.main_persistence.is_of_a_folder


def test_a_chat_whose_store_did_not_open_gets_no_other(lab):
    """The binder leaves none, and the next turn does not fill it with the folder's.
    MUTATION: do not take the mark back in `_bind_session_persistence` - red."""
    agent = _agent(lab.monkeypatch)
    agent._folder_store_failed = True

    def _full(self, **kw):
        raise OSError("no space left on device")

    with pytest.MonkeyPatch.context() as full:
        full.setattr(MainPersistenceManager, "__init__", _full)
        agent._bind_session_persistence(CHAT)
    agent._keep_store_with_account()
    assert agent.main_persistence is None and agent.prompt_manager.mpm is None


def test_the_account_is_not_taken_for_the_task(lab):
    """MUTATION: leave `user_scope_id` in the arguments of `add_task` - red."""
    from vaf.tools.context_tools import AddTaskAliasTool
    assert "No task text was provided" in AddTaskAliasTool().run(user_scope_id=SCOPE)


# ── the sweep and the collector work where the store is ───────────────────────────────────

SWEPT = ("user_intent.md", "team_state.json", f"sessions/{CHAT}/user_intent.md",
         "conversations/room-x.p-0123/working_memory.json", "folders/_0123/user_intent.md")


def _assert_swept_and_collected(lab, where):
    """`where`: the folder the store really lies in."""
    from vaf.core import data_files
    for rel in SWEPT:
        path = where / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"{}")
    _sweep(lab)
    plain = [rel for rel in SWEPT if not data_files.is_encrypted((where / rel).read_bytes())]
    assert plain == [], "the sweep left these in plain text"

    _remember(session_id="web-old-chat")
    _remember(session_id=CHAT)
    here = _remember()
    _old(where)
    from vaf.core.subagent_ipc import session_context
    with session_context(CHAT):
        _collect()
    assert not (where / "sessions" / "web-old-chat").exists(), "an old chat's store stayed"
    assert (where / "sessions" / CHAT).is_dir(), "the chat being served lost its store"
    assert (where / "folders" / here.context_dir.name).is_dir(), \
        "the store of a start folder was collected"
    _assert_remembered(MainPersistenceManager(session_id=CHAT))


def test_the_sweep_and_the_collector_follow_the_store(lab):
    """MUTATION: drop one glob of the `main` row, add `folders` to the collector, or drop its
    check of the live chat - red."""
    lab.store.mkdir(parents=True)
    _assert_swept_and_collected(lab, lab.store)


def test_an_open_rooms_store_is_kept(lab):
    """MUTATION: drop the room check in the collector - red."""
    import vaf.core.garbage_collector as gc
    lab.monkeypatch.setattr(gc, "_room_still_open", lambda name: name.startswith("room-open."))
    for key in ("room-open.p-0123456789", "room-gone.p-0123456789"):
        _remember(conversation=key)
    _old(lab.store)
    _collect()
    assert [p.name for p in (lab.store / "conversations").iterdir()] == ["room-open.p-0123456789"]


@pytest.mark.parametrize("linked", [".vaf", ".vaf/main"])
def test_a_link_the_person_made_in_the_home_is_followed(lab, linked):
    """The home is the person's own: `~/.vaf` on another disk works like any folder.
    MUTATION: refuse a link in `store_dir()` - red."""
    import shutil
    disk = lab.tmp / "disk"
    if linked == ".vaf":
        shutil.move(lab.home / ".vaf", disk)
        where = disk / "main"
    else:
        disk.mkdir()
        where = disk
    _link(lab.home / linked, disk)
    where.mkdir(exist_ok=True)
    _assert_swept_and_collected(lab, where)
    lab.monkeypatch.chdir(lab.outside)
    _assert_remembered(MainPersistenceManager(session_id=CHAT))


# ── what else read the `.vaf` folder the store used to leave behind ───────────────────────

def _coder_folder(task):
    from vaf.tools.coder import CodingAgentTool
    dummy = SimpleNamespace(_generate_project_directory=lambda task, **_: "GENERATED")
    return CodingAgentTool._determine_base_dir(dummy, task)


def test_the_coder_works_in_the_folder_the_person_stands_in(lab):
    """With or without a project marker. MUTATION: ask for `.git` and its kind again - red."""
    assert _coder_folder("add a page") == str(lab.project)
    lab.monkeypatch.chdir(lab.home)
    assert _coder_folder("add a page") == "GENERATED", "the home folder is no project"


@pytest.mark.parametrize("task,new", [
    ("Build a new website", True), ("Baue mir eine neue Webseite", True),
    ("Erstelle ein neues Projekt", True), ("I need a new modern website for my shop", True),
    ("Erstelle eine neue moderne Homepage", True), ("create new shop", True),
    ("scaffold a blog", True), ("New website for my bakery", True),
    ("Ich haette gern eine neue Webseite", True),
    ("Build a new app for tracking expenses", True), ("I need a new mobile app.", True),
    ("Baue mir eine neue App zum Kochen", True), ("Entwickle eine neue Anwendung", True),
    ("Ich möchte eine neue App für Rezepte", True),
    ("Ich moechte eine neue App fuer Rezepte", True), ("Baue eine andere neue Webseite", True),
    ("Ändere die neue Webseite", False), ("Aendere die neue Webseite", False),
    ("Ändere im neuen Projekt die Farbe", False), ("Ändere andere Seiten", False),
    ("update the new app", False), ("make the new app faster", False),
    ("add a new app to the settings", False), ("create a new app icon", False),
    ("Aendere im neuen Projekt die Farbe", False), ("Schreib den Text zur neuen Webseite", False),
    ("adjust new homepage colours", False),
    ("add a page", False), ("Erstelle eine neue Unterseite", False),
    ("add a new page to the website", False), ("fix the footer of the new website", False),
    ("Aktualisiere die neue Webseite", False), ("update our nice new homepage", False),
])
def test_a_new_project_gets_a_folder_of_its_own(lab, monkeypatch, task, new):
    """The start folder holds a site already, and the chat has a last project. Both are left
    alone for a new one, by the same question. MUTATION: ask a list of phrases of its own in
    either place, or drop the look at the words around "new" - red."""
    from vaf.core.session import SessionManager
    from vaf.core.subagent_ipc import session_context
    from vaf.tools.coder import CodingAgentTool
    (lab.project / "index.html").write_text("<h1>here</h1>", encoding="utf-8")
    last = lab.tmp / "last"
    last.mkdir()
    monkeypatch.setattr(SessionManager, "load", lambda self, sid: SimpleNamespace(
        runtime_state={"last_project_path": str(last)}))
    assert _coder_folder(task) == ("GENERATED" if new else str(lab.project))
    with session_context(CHAT):
        # "fix" is what makes the chat's last project a candidate at all.
        found = CodingAgentTool()._get_session_project_path(task + ". And fix the title")
    assert found == ("" if new else str(last))


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a folder this account cannot write to")
def test_the_coder_leaves_a_folder_it_cannot_write_to(lab):
    """MUTATION: drop the `os.access` question - red."""
    lab.project.chmod(0o555)
    try:
        assert _coder_folder("add a page") == "GENERATED"
    finally:
        lab.project.chmod(0o755)


def test_vafs_own_folder_does_not_make_the_home_a_project(lab):
    """MUTATION: drop the `is_vaf_state` question in `_has_marker` - red."""
    from vaf.core.workspace import WorkspaceManager
    # Asked up to the lab's own folder: above it lies this machine, on Windows also the account's
    # real home (its temporary folder is in there), with whatever markers that holds.
    real, top = WorkspaceManager._has_marker, lab.tmp.resolve()
    lab.monkeypatch.setattr(WorkspaceManager, "_has_marker", staticmethod(
        lambda folder: folder.is_relative_to(top) and real(folder)))
    plain = lab.home / "notes" / "2026"
    plain.mkdir(parents=True)
    workspace = WorkspaceManager(str(plain))
    assert workspace.project_root is None
    assert not workspace.is_project_root(str(lab.home))
    (plain.parent / ".vaf").mkdir()         # a project's own tasks and notes
    assert WorkspaceManager(str(plain)).project_root == plain.parent.resolve()
