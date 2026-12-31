# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An automation's report and its attachment stay in the data of the account it runs for.

The runner writes and sends after every tool returned, so it asks the account's rule itself.
Every row drives the real `AutomationManager.run_task` and the real delivery, with a stand-in
agent or workflow engine and a recorded messenger, and compares the whole scratch Documents
folder outside the account before and after.

MUTATIONS, each turns the named tests red:
- `_is_owners_task` answering True -> test_a_report_*, test_an_alias_*, test_a_workflows_*, the
  tool tests;
- `_reachable_path` returning the path unjudged -> test_a_report_is_never_*, test_a_workflows_*;
- its second question (the resolved path) removed -> test_dots_behind_a_link_*; its first one
  -> test_a_share_is_never_looked_up;
- the check of the root in `_own_report_folder` removed -> test_a_scope_with_dots_*;
- `chat_folder_for_write` replaced by a plain mkdir -> test_an_own_folder_replaced_by_a_link;
- the delivery passing `saved_output_path` on unasked -> test_the_file_is_asked_for_again_*;
- the summary built from the raw result -> test_a_workflows_*;
- `alias in text` instead of `_folder_alias` -> test_a_word_inside_a_name_*;
- the refusal taken out of either tool -> its test_the_tools_*;
- `workflow_output_folder` taken out of either tool -> test_the_generated_steps_*;
- `_account_step_args` taken out of the runner -> test_a_stored_steps_folder_name_*;
- the re-raise in `_save_account_report` removed -> test_a_full_disk_*.
"""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from sent_files import sent_file
from test_automation_run_outcome import (ANSWERED_TWICE, STEPS, TID, _prompt_agent,  # noqa: F401
                                         _workflow, env)

from vaf.core import automation
from vaf.core.automation import AutomationManager, AutomationTask

_REAL_PUSH = automation._push_result_to_web_ui

# Synthetic scopes (public-repo hygiene: never a real scope UUID).
TENANT = "deadbeef-0000-0000-0000-000000000000"
REPORT = "The report."


class _World:
    def __init__(self, env, home):
        self.env, self.home = env, home
        self.documents = home / "Documents"
        self.projects = self.documents / "VAF_Projects"
        self.mine = self.projects / "deadbeef"
        self.theirs = self.projects / "cafe1234"
        self.owners = self.documents / "letters"
        for folder in (self.mine / "chat1", self.theirs, self.owners, home / "Desktop",
                       home / "Downloads", self.mine / "sub" / "a",
                       self.documents / "VAF"):       # VAF's own output folder, made on demand
            folder.mkdir(parents=True)
        self.their_file = self.theirs / "private.txt"
        self.owners_file = self.owners / "letter.txt"
        self.my_file = self.mine / "chat1" / "result.txt"
        for f in (self.their_file, self.owners_file, self.my_file):
            f.write_text("text of " + f.name, encoding="utf-8")
        self.sent, self.shown = [], []

    def outside(self) -> dict:
        """Every entry of the home folder outside the account's own, with what it holds."""
        out = {}
        for here, dirs, files in os.walk(self.home):
            if Path(here) == self.projects:
                dirs[:] = [d for d in dirs if d != "deadbeef"]
            for name in dirs + files:
                p = Path(here) / name
                key = p.relative_to(self.home).as_posix()
                if key.startswith("."):
                    continue
                out[key] = "folder" if p.is_dir() else p.read_bytes()
        return out

    def reports(self) -> list:
        return sorted(p.relative_to(self.home).as_posix() for p in self.home.rglob("report_*.md"))

    def run(self, output_path="", scope=TENANT, *, result=None, steps=(), on_outcome=None,
            real_engine=False):
        """One run of a stored task; ``result`` is what a workflow's last step returned."""
        if result is None:
            _prompt_agent(self.env, returns=REPORT, turn=ANSWERED_TWICE)
        else:
            import vaf.workflows.engine as engine_mod
            real = engine_mod.WorkflowEngine
            _workflow(self.env, success=True, final_output=result)
            if real_engine:
                from vaf.core.agent import Agent
                from vaf.tools.send_to_user import SendToUserTool
                Agent.tools = {"send_to_user": SendToUserTool()}    # the stand-in's
                self.env.monkeypatch.setattr(engine_mod, "WorkflowEngine", real)
        AutomationManager(storage_dir=str(self.env.store)).create(AutomationTask(
            id=TID, name="report", prompt="Write the report.", frequency="daily", time="06:00",
            output_path=output_path or None, output_format="markdown",
            workflow_steps=list(steps)))
        manager = AutomationManager(storage_dir=str(self.env.store))
        task = manager.get(TID)
        task.user_scope_id = scope
        ends = []

        def ended(outcome):
            ends.append(outcome.status)
            if on_outcome is not None:
                on_outcome(outcome)
        self.returned = manager.run_task(task, new_terminal=False, on_outcome=ended)
        [self.status] = ends
        return self


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    home = Path(os.path.realpath(env.tmp)) / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var, sub in (("XDG_DATA_HOME", ".local/share"), ("XDG_CONFIG_HOME", ".config"),
                     ("XDG_CACHE_HOME", ".cache"), ("XDG_STATE_HOME", ".local/state")):
        monkeypatch.setenv(var, str(home.joinpath(*sub.split("/"))))
    w = _World(env, home)
    # A folder of its own to work in: a relative path must not land in the checkout.
    monkeypatch.chdir(home / "Downloads")
    monkeypatch.setattr("vaf.core.revocation.account_stands", lambda scope: True)
    monkeypatch.setattr("vaf.core.revocation.is_revoked", lambda scope: False)
    monkeypatch.setattr("vaf.tools.filesystem._shared_room_roots", lambda scope: [])

    class _Chats:
        def newest_web_chat(self, scope):
            return "s1"

        def append_background_message(self, sid, text, kind=""):
            w.shown.append(text)

    monkeypatch.setattr("vaf.core.session.SessionManager", _Chats)
    monkeypatch.setattr("vaf.core.agent_events.chat_in_view", lambda scope: None)
    monkeypatch.setattr("vaf.core.agent_events.publish", lambda *a, **k: None)
    monkeypatch.setattr("vaf.core.user_notifications.append_notification", lambda *a, **k: None)
    from vaf.core.messaging_connections import Delivery
    monkeypatch.setattr("vaf.core.messaging_connections.deliver_to_main_messenger",
                        lambda scope, name, text, file_path=None: w.sent.append(
                            (text, sent_file(file_path))) or Delivery(True, "telegram"))
    monkeypatch.setattr(automation, "_push_result_to_web_ui", _REAL_PUSH)
    return w


def _link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this system makes no links for this account")


def _as_sent(path):
    """The file at ``path`` as `sent_file` gives it."""
    return os.path.basename(path), Path(path).read_bytes()


def _own(world, folder="Documents") -> str:
    """The one report, which must lie in ``folder`` of the account."""
    [found] = world.reports()
    assert os.path.dirname(found) == f"Documents/VAF_Projects/deadbeef/{folder}".rstrip("/")
    assert REPORT in (world.home / found).read_text(encoding="utf-8")
    return str(world.home / found)


# -- the report of an account -------------------------------------------------------------

OUTSIDE = {
    "another-account": lambda w: w.theirs,
    "another-account-new-folder": lambda w: w.theirs / "new" / "deep",
    "all-accounts": lambda w: w.projects,
    "the-owners-folder": lambda w: w.owners,
    "the-owners-documents-below-an-alias": lambda w: w.home / "Documents" / "letters",
    "home": lambda w: "~",
    "a-new-folder-in-home": lambda w: "~/reports/new",
    "dots": lambda w: f"{w.mine}/../cafe1234",
    "relative": lambda w: "reports",
    "relative-dots": lambda w: "../Documents/letters",
    "a-file": lambda w: w.their_file,
    "a-share": lambda w: "//host/share/folder",
    "a-windows-path": lambda w: "C:\\Users\\Public\\reports",
    "an-unknown-home": lambda w: "~nobody-here/reports",
    "a-word-inside": lambda w: w.home / "my-documents-old",
}


@pytest.mark.parametrize("case", sorted(OUTSIDE))
def test_a_report_is_never_saved_outside_the_account(world, case):
    """Nothing outside changes, no folder appears, and the report is not lost: it lies in the
    account's own folder, the text says where, and the run is done."""
    before = world.outside()
    world.run(str(OUTSIDE[case](world)))
    assert world.outside() == before
    saved = _own(world)
    [(text, attached)] = world.sent
    assert attached == _as_sent(saved)
    assert saved in text and REPORT in text and saved in world.returned
    assert world.status == "ok"


def test_a_link_in_the_accounts_folder_is_not_followed(world):
    _link(world.mine / "way", world.theirs)
    before = world.outside()
    world.run(str(world.mine / "way"))
    assert world.outside() == before
    _own(world)


def test_dots_behind_a_link_are_judged_where_they_lead(world):
    """Read as text the path stays in the account's folder; on the disk it does not."""
    _link(world.mine / "way", world.owners)
    before = world.outside()
    world.run(f"{world.mine}/way/../sub")
    assert world.outside() == before
    assert not (world.documents / "sub").exists()


def test_a_report_file_that_is_a_link_is_not_written_through(world):
    from datetime import datetime
    (world.mine / "Documents").mkdir()
    name = f"report_{datetime.now().strftime('%Y-%m-%d')}.md"
    _link(world.mine / "Documents" / name, world.their_file)
    before = world.outside()
    world.run("Documents")
    assert world.outside() == before
    assert (world.mine / name).is_file() and str(world.mine / name) in world.sent[0][0]


@pytest.mark.parametrize("which", ["Documents", ""])
def test_an_own_folder_replaced_by_a_link(world, which):
    """A linked Documents is passed over for the account's folder above it. A linked account
    folder leaves none: the report goes out as text and the run is done."""
    if which:
        _link(world.mine / which, world.theirs)
    else:
        import shutil
        shutil.rmtree(world.mine)
        _link(world.mine, world.theirs)
    before = world.outside()
    world.run("Documents")
    assert world.outside() == before
    [(text, attached)] = world.sent
    assert REPORT in text and world.status == "ok"
    if which:
        assert attached in [_as_sent(p) for p in world.mine.iterdir() if p.is_file()]
    else:
        assert attached is None and "nicht als Datei gespeichert" in text


@pytest.mark.parametrize("scope", ["   ", "../letters", ".."])
def test_a_scope_that_names_no_account_saves_nothing(world, scope):
    before = world.outside()
    world.run("Documents", scope)
    assert world.outside() == before and world.reports() == []
    assert world.sent[0][1] is None and REPORT in world.sent[0][0]


def test_a_scope_with_dots_names_no_folder_of_its_own(world):
    (world.documents / "let").mkdir()
    before = world.outside()
    world.run(str(world.documents / "let"), "../let")
    assert world.outside() == before and world.reports() == []


def test_a_share_is_never_looked_up(world, monkeypatch):
    """Resolving a share's path already contacts its host on Windows."""
    asked, real = [], os.path.realpath
    monkeypatch.setattr(os.path, "realpath",
                        lambda path, **k: asked.append(str(path)) or real(path, **k))
    assert automation._reachable_path("//host/share/x", TENANT, "read") is None
    assert automation._reachable_path(str(world.my_file), TENANT, "read") == str(world.my_file)
    assert asked and not [path for path in asked if "//host" in path or path.startswith("host")]


@pytest.mark.parametrize("spelled, folder", [
    ("Documents", "Documents"), ("desktop", "Documents"), ("Desktop/Weekly", "Documents"),
    ("Documents\\Weekly", "Documents"), ("Downloads", "Downloads"), ("~/Desktop", "Documents"),
    ("/home/user/Documents", "Documents"), ("{home}/Desktop", "Documents"),
    ("{home}/Downloads/", "Downloads"), ("./Documents", "Documents"),
    ("$HOME/Desktop", "Documents"),
])
def test_an_alias_means_the_accounts_own_folder(world, spelled, folder):
    """Also as the full path of the owner's folder, which is how a prompt that names one is
    stored (`AutomationClarifier.extract_params`)."""
    before = world.outside()
    world.run(spelled.format(home=world.home))
    assert world.outside() == before
    _own(world, folder)
    assert "gehört nicht zu deinen Dateien" not in world.sent[0][0]


@pytest.mark.parametrize("sub", ["chat1", "new/deep", "sub/../chat1"])
def test_a_folder_of_the_account_is_used_as_named(world, sub):
    world.run(f"{world.mine}/{sub}")
    _own(world, os.path.normpath(sub).replace("\\", "/"))
    assert "gehört nicht zu deinen Dateien" not in world.sent[0][0]


def test_a_rooms_shared_folder_is_used_as_named(world, monkeypatch):
    shared = world.theirs / "room1"
    shared.mkdir()
    monkeypatch.setattr("vaf.tools.filesystem._shared_room_roots", lambda scope: [shared])
    world.run(str(shared))
    [found] = world.reports()
    assert os.path.dirname(world.home / found) == str(shared)


# -- the machine owner: where it always was -----------------------------------------------

@pytest.mark.parametrize("spelled, folder", [
    ("Documents", "Documents"), ("DESKTOP", "Desktop"), ("Downloads", "Downloads"),
    ("Documents/Weekly", "Documents"), ("Documents\\Weekly", "Documents"),
    ("~/Desktop", "Desktop"), ("~/Documents/Weekly", "Documents"),
    ("{home}/Documents/Weekly", "Documents"), ("/home/user/Desktop", "Desktop"),
    ("./Documents", "Documents"), ("$HOME/Documents", "Documents"),
    ("%USERPROFILE%\\Documents", "Documents"), ("${{HOME}}/Desktop/x", "Desktop"),
    ("/Desktop", "Desktop"), ("/home/alice/Desktop/x", "Desktop"),
    ("C:\\Users\\alice\\Desktop", "Desktop"), ("/Users/alice/Desktop", "Desktop"),
    ("{home}/Documents/letters", "Documents/letters"), ("~/new/deep", "new/deep"),
    ("{home}/Documents/VAF_Projects/cafe1234", "Documents/VAF_Projects/cafe1234"),
])
@pytest.mark.parametrize("scope", [None, "", "owner"])
def test_the_machine_owners_folders_stay(world, spelled, folder, scope):
    if scope == "owner":
        from vaf.core.config import get_local_admin_scope_id
        scope = get_local_admin_scope_id()
    world.run(spelled.format(home=world.home), scope)
    [found] = world.reports()
    assert os.path.dirname(found) == folder
    assert world.sent[0][0].endswith(REPORT) and world.sent[0][1]


def test_a_word_inside_a_name_is_no_alias(world):
    world.run(str(world.home / "my-documents-old"), None)
    [found] = world.reports()
    assert os.path.dirname(found) == "my-documents-old"


# -- the file a run names and attaches ----------------------------------------------------

UNREADABLE = {
    "another-account": lambda w: w.their_file,
    "the-owner": lambda w: w.owners_file,
    "dots": lambda w: f"{w.mine}/../cafe1234/private.txt",
    "relative-dots": lambda w: "../Documents/letters/letter.txt",
}


@pytest.mark.parametrize("sends", [True, False])
@pytest.mark.parametrize("case", sorted(UNREADABLE) + ["a-link"])
def test_a_workflows_result_is_no_attachment_the_account_may_not_read(world, case, sends):
    """With a step that already sent the text (the file-only push) and without one."""
    if case == "a-link":
        _link(world.mine / "way.txt", world.their_file)
        path = world.mine / "way.txt"
    else:
        path = UNREADABLE[case](world)
    assert os.path.isfile(path), "precondition: there is a file at that path"
    steps = STEPS if sends else [{"tool": "read_file", "args": {}}]
    if not sends:
        world.env.monkeypatch.setattr(automation, "_delivered_via_send_step", lambda r: False)
    world.run(result=str(path), steps=steps)
    assert [a for _t, a in world.sent] == ([] if sends else [None])
    for text in world.shown + [t for t, _a in world.sent]:
        assert str(path) not in text and "private.txt" not in text and "ist fertig" in text
    assert world.status == "ok"


def test_a_file_of_the_account_goes_out(world):
    world.run(result=f"  {world.my_file}\n", steps=STEPS)
    assert world.sent == [("", _as_sent(world.my_file))]
    assert str(world.my_file) in world.shown[0]


def test_a_link_within_the_account_is_sent_as_what_it_leads_to(world):
    _link(world.mine / "way.txt", world.my_file)
    world.run(result=str(world.mine / "way.txt"), steps=STEPS)
    assert world.sent == [("", _as_sent(world.my_file))]


def test_the_machine_owners_workflow_attaches_any_file_as_before(world):
    world.run(result=str(world.their_file), steps=STEPS, scope=None)
    assert world.sent == [("", _as_sent(world.their_file))]


def test_the_file_is_asked_for_again_when_it_is_sent(world):
    """The entry was exchanged after the run named it and before the sender opens it."""
    def exchange(_outcome):
        world.my_file.unlink()
        _link(world.my_file, world.their_file)
    world.run(result=str(world.my_file), steps=STEPS, on_outcome=exchange)
    assert world.sent == []


# -- the two tools: refused before anything is stored -------------------------------------

@pytest.fixture
def tools(world, monkeypatch):
    from vaf.tools.automation import AutomationTool, UpdateAutomationTool
    monkeypatch.setattr(automation, "ensure_scheduler_started", lambda **k: (None, False))
    monkeypatch.setattr(automation, "refresh_scheduler_from_disk", lambda **k: True)

    def stored():
        root = world.env.tmp / "vaf"
        return {str(p): p.read_bytes() for p in root.rglob("*.json")} if root.exists() else {}

    def create(path, scope=TENANT, role="user"):
        # Weekly: a daily task whose time has passed starts a run at once.
        return AutomationTool().run(name="weekly report", prompt="Collect the numbers",
                                    frequency="weekly", weekday="monday", time="06:00",
                                    output_path=path, user_scope_id=scope, user_role=role)

    def update(task_id, path, scope=TENANT, role="user"):
        return UpdateAutomationTool().run(task_id=task_id, output_path=path,
                                          user_scope_id=scope, user_role=role)
    return SimpleNamespace(create=create, update=update, stored=stored)


@pytest.mark.parametrize("case", ["another-account", "the-owners-folder", "a-new-folder-in-home",
                                  "dots", "relative", "a-share"])
def test_the_tools_refuse_a_path_outside_the_account(world, tools, case):
    path = str(OUTSIDE[case](world))
    out = tools.create(path)
    assert out.startswith("Error:") and "outside this account's own data" in out, out
    assert tools.stored() == {}

    assert "Created Successfully" in tools.create("Documents")
    [(record, _)] = tools.stored().items()
    before = tools.stored()
    out = tools.update(Path(record).stem, path)
    assert out.startswith("Error:") and "outside this account's own data" in out, out
    assert tools.stored() == before


def test_the_tools_take_what_the_runner_uses(world, tools):
    assert "Created Successfully" in tools.create(str(world.mine / "chat1"))
    [record] = tools.stored()
    assert "Updated Successfully" in tools.update(Path(record).stem, str(world.mine / "new"))


def test_the_machine_owner_names_any_folder(world, tools):
    assert "Created Successfully" in tools.create(str(world.owners), None, None)


def test_a_workflow_step_is_given_the_accounts_own_folder(world):
    """A step's write_file reads an alias as the machine owner's folder and would be refused."""
    from vaf.core.automation import workflow_output_folder
    assert workflow_output_folder("Documents", TENANT) == (world.mine / "Documents").as_posix()
    assert workflow_output_folder("Documents", None) == "Documents"
    assert workflow_output_folder(None, TENANT) is None
    from vaf.core.tool_dispatch import ToolCaller
    from vaf.tools.filesystem import WriteFileTool
    out = ToolCaller({"write_file": WriteFileTool()}, user_scope_id=TENANT, user_role="user",
                     gate_enabled=False).execute(
        "write_file", {"path": f"{workflow_output_folder('Documents', TENANT)}/a.html",
                       "content": "x"})
    assert (world.mine / "Documents" / "a.html").is_file(), out


@pytest.mark.parametrize("role", ["account", "owner"])
def test_the_generated_steps_get_the_accounts_own_folder(world, tools, monkeypatch, role):
    from vaf.tools.automation import AutomationTool
    given = []
    monkeypatch.setattr(AutomationTool, "_prompt_needs_workflow_gen", lambda self, prompt: True)
    monkeypatch.setattr(AutomationTool, "_generate_workflow_with_llm",
                        lambda self, task_description, format, output_path:
                        given.append(output_path) or [])
    scope, who = (TENANT, "user") if role == "account" else (None, None)
    expected = (world.mine / "Documents").as_posix() if role == "account" else "Documents"
    assert "Created Successfully" in tools.create("Documents", scope, who)
    assert given == [expected]
    from vaf.tools.automation import UpdateAutomationTool
    [record] = tools.stored()
    UpdateAutomationTool().run(task_id=Path(record).stem, prompt="Collect other numbers",
                               user_scope_id=scope, user_role=who)
    assert given == [expected, expected]


# -- the steps of a stored workflow, through the real engine ------------------------------

def _steps_run(world, monkeypatch, path, file_path, scope=TENANT):
    """A stored write_file step and the send step after it; returns what was sent in the run."""
    sent = []
    from vaf.core.messaging_connections import Delivery
    monkeypatch.setattr("vaf.core.messaging_connections.deliver_to_main_messenger",
                        lambda scope, name, text, file_path=None: sent.append(
                            sent_file(file_path))
                        or Delivery(True, "telegram"))
    world.run(result="", scope=scope, real_engine=True, steps=[
        {"tool": "write_file", "args": {"path": path, "content": "x"}},
        {"tool": "send_to_user", "args": {"message": "done", "file_path": file_path}}])
    return sent


@pytest.mark.parametrize("path, lands", [
    ("Documents/numbers_{date}.html", "Documents"),
    ("Documents/numbers_{{date}}.html", "Documents"),
    ("Desktop/Weekly/numbers_{date}.html", "Documents/Weekly"),
    ("{home}/Downloads/numbers_{date}.html", "Downloads"),
    ("~/Desktop/numbers_{date}.html", "Documents"),
])
def test_a_stored_steps_folder_name_means_the_accounts_folder(world, monkeypatch, path, lands):
    """The file that was written is the file that is sent."""
    from datetime import datetime
    path = path.replace("{home}", str(world.home))
    before = world.outside()
    sent = _steps_run(world, monkeypatch, path, path)
    written = world.mine.joinpath(*lands.split("/"),
                                  f"numbers_{datetime.now().strftime('%Y-%m-%d')}.html")
    assert world.status == "ok", world.returned
    assert written.is_file() and world.outside() == before
    assert [s for s in sent if s] == [_as_sent(written)]


@pytest.mark.parametrize("path", ["Documents/../../cafe1234/x.html", "~/Documents/letters/x.html",
                                  "Documents/way/x.html"])
def test_a_stored_step_outside_the_account_stays_refused(world, monkeypatch, path):
    (world.mine / "Documents").mkdir()
    _link(world.mine / "Documents" / "way", world.theirs)
    before = world.outside()
    _steps_run(world, monkeypatch, path, path)
    assert world.status == "failed" and world.outside() == before


@pytest.mark.parametrize("scope", [None, "owner"])
def test_the_machine_owners_steps_stay(world, monkeypatch, scope):
    if scope == "owner":
        from vaf.core.config import get_local_admin_scope_id
        scope = get_local_admin_scope_id()
    path = "Documents/numbers.html"
    sent = _steps_run(world, monkeypatch, path, path, scope)
    assert world.status == "ok", world.returned
    assert (world.documents / "numbers.html").is_file()
    assert [s for s in sent if s] == [_as_sent(world.documents / "numbers.html")]


def test_the_projects_folder_in_a_path_is_not_mapped_again(world, tmp_path):
    """MUTATION: drop the `VAF_Projects/` question in `_account_step_args`."""
    whole = "Documents/VAF_Projects/deadbeef/Weekly/x.html"
    for path in (whole, "~/" + whole):
        assert automation._account_step_args(
            "write_file", {"path": path}, TENANT, "d")["path"] == path


def test_the_date_stands_in_the_file_path_too(world, monkeypatch):
    """For the machine owner's steps, whose paths are not mapped. MUTATION: replace it in `path`
    alone."""
    from datetime import datetime
    path = "Documents/numbers_{{date}}.html"
    sent = _steps_run(world, monkeypatch, path, path, None)
    today = world.documents / f"numbers_{datetime.now().strftime('%Y-%m-%d')}.html"
    assert world.status == "ok", world.returned
    assert [s for s in sent if s] == [_as_sent(today)]


def test_only_file_steps_are_read_that_way(world):
    """``path`` of another tool names a place in a repository or a container."""
    args = {"path": "Documents/a.txt"}
    assert automation._account_step_args("github_get_file", args, TENANT, "d") == args
    assert automation._account_step_args("write_file", args, None, "d") == args
    assert automation._account_step_args("write_file", args, TENANT, "d") != args


def test_a_full_disk_is_a_failed_run(world, monkeypatch):
    import errno

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr("vaf.core.path_jail.open_for_write", full)
    world.run("Documents")
    assert world.status == "failed" and "No space left" in world.sent[0][0]


def test_a_full_disk_on_the_first_folder_is_what_is_reported(world, monkeypatch):
    """The second folder's own refusal does not hide it. MUTATION: remember the last error."""
    import errno
    from vaf.core.path_jail import PathEscape
    answers = [OSError(errno.ENOSPC, "No space left on device"), PathEscape("a link")]
    asked = []

    def refused(*a, **k):
        asked.append(a)
        raise answers[min(len(asked), len(answers)) - 1]
    monkeypatch.setattr("vaf.core.path_jail.open_for_write", refused)
    world.run(world.mine.as_posix() + "/Documents/Weekly")
    assert len(asked) > 1, "only one folder was tried"
    assert world.status == "failed" and "No space left" in world.sent[0][0]


# -- document_editor: no word about what lies outside -------------------------------------

def test_the_document_editor_answers_alike_for_a_file_that_is_there_and_one_that_is_not(
        world, monkeypatch):
    """MUTATION: ask the disk first in DocumentEditorTool.run - red."""
    from vaf.tools.document_viewer import DocumentEditorTool
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "s1")
    opened = []
    monkeypatch.setattr("vaf.core.agent_events.announce_document",
                        lambda sid, path, title=None: opened.append(path))

    def ask(path, scope=TENANT, role="user"):
        return DocumentEditorTool().run(path=str(path), user_scope_id=scope, user_role=role)
    assert (ask(world.their_file) == ask(world.theirs / "missing.txt") == ask(world.theirs)
            == ask(world.owners_file))
    assert "outside your own data" in ask(world.their_file) and opened == []
    assert "File not found" in ask(world.mine / "missing.txt")
    ask(world.my_file)
    ask(world.their_file, "abcdef12-0000-0000-0000-000000000000", "admin")
    ask(world.owners_file, None, None)
    assert opened == [str(world.my_file), str(world.their_file), str(world.owners_file)]
