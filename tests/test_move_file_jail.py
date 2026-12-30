# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""``move_file`` keeps to the caller's own files, on every lane that runs it.

A move is a read, a write and a delete in one call, so three places are judged: the source, the
target, and where the entry lands when the target is an existing folder. Each refusal here is
checked on the disk as well: the whole tree of the scratch home is the same before and after.

The lanes: the framework's ``ToolCaller`` (which the coder, the librarian and the workflow engine
all build), a real workflow run over the real primitives, the librarian's rename path, and a room
turn narrowed to the room's folder.

MUTATIONS, each turns the named tests red:
- the ``identity_kwargs`` and ``file_access`` lines of ``MoveFileTool`` removed
  -> every test_a_user_is_refused_*, test_a_workflow_step_*, test_an_unknown_identity_*,
  test_an_identity_the_model_wrote_*, test_a_request_of_another_agent_*, and the guard over all
  tools in test_file_access_declaration.py;
- the check of the landing place in ``MoveFileTool.run`` removed
  -> test_a_user_is_refused_with_nothing_changed[landing-is-a-link].
"""
import os
from pathlib import Path

import pytest

from vaf.core.tool_dispatch import ToolCaller
from vaf.tools.filesystem import MoveFileTool, narrowed_jail

# Synthetic scopes (public-repo hygiene: never a real scope UUID).
TENANT = "deadbeef-0000-0000-0000-000000000000"
OTHER = "cafe1234-0000-0000-0000-000000000000"
SECOND_ADMIN = "abcdef12-0000-0000-0000-000000000000"
MINE, THEIRS = "MY TEXT", "THEIR TEXT"


class _Lab:
    def __init__(self, home: Path):
        self.home = home
        self.projects = home / "Documents" / "VAF_Projects"
        self.mine = self.projects / "deadbeef"
        self.theirs = self.projects / "cafe1234"
        self.owner = home / "Documents" / "letters"
        for folder in (self.mine / "sub", self.theirs, self.owner):
            folder.mkdir(parents=True)
        (self.mine / "a.txt").write_text(MINE, encoding="utf-8")
        (self.theirs / "b.txt").write_text(THEIRS, encoding="utf-8")
        (self.owner / "c.txt").write_text(THEIRS, encoding="utf-8")

    def tree(self) -> dict:
        """Every entry below Documents with what it holds; a link by its target."""
        out = {}
        for here, dirs, files in os.walk(self.home / "Documents"):
            for name in dirs + files:
                p = Path(here) / name
                key = p.relative_to(self.home).as_posix()
                if p.is_symlink():
                    out[key] = ("link", os.readlink(p))
                elif p.is_dir():
                    out[key] = ("folder", "")
                else:
                    out[key] = ("file", p.read_text(encoding="utf-8"))
        return out


@pytest.fixture
def lab(tmp_path, monkeypatch):
    home = Path(os.path.realpath(tmp_path)) / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var, sub in (("XDG_DATA_HOME", ".local/share"), ("XDG_CONFIG_HOME", ".config"),
                     ("XDG_CACHE_HOME", ".cache"), ("XDG_STATE_HOME", ".local/state")):
        monkeypatch.setenv(var, str(home.joinpath(*sub.split("/"))))
    for var in ("VAF_USER_SCOPE_ID", "VAF_USER_ROLE", "VAF_IN_SUBAGENT_TERMINAL",
                "VAF_SESSION_ID", "VAF_PARENT_CWD", "VAF_IN_WORKFLOW"):
        monkeypatch.delenv(var, raising=False)
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: home / "Documents"))
    import vaf.tools.filesystem as fs
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [])
    monkeypatch.chdir(tmp_path)
    return _Lab(home)


def _link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this system makes no links for this account")


def _move(src, dst, *, scope=TENANT, role="user", **extra) -> str:
    caller = ToolCaller({"move_file": MoveFileTool()}, user_scope_id=scope, user_role=role,
                        gate_enabled=False)
    return str(caller.execute("move_file", {"src": str(src), "dst": str(dst), **extra}))


# -- a user: refused outside their own data, and nothing changed --------------------------

def _source_of_another_account(lab):
    return lab.theirs / "b.txt", lab.mine / "b.txt"


def _source_of_the_owner(lab):
    return lab.owner / "c.txt", lab.mine / "c.txt"


def _folder_of_another_account(lab):
    return lab.theirs, lab.mine / "taken"


def _target_file_of_another_account(lab):
    return lab.mine / "a.txt", lab.theirs / "b.txt"


def _new_target_in_another_account(lab):
    return lab.mine / "a.txt", lab.theirs / "new.txt"


def _target_folder_of_another_account(lab):
    return lab.mine / "a.txt", lab.theirs


def _target_folder_of_the_owner(lab):
    return lab.mine / "a.txt", lab.owner


def _the_folder_of_all_accounts(lab):
    return lab.mine / "sub", lab.projects


def _through_dots(lab):
    return lab.mine / ".." / "cafe1234" / "b.txt", lab.mine / "b.txt"


def _source_is_a_link(lab):
    _link(lab.mine / "way.txt", lab.theirs / "b.txt")
    return lab.mine / "way.txt", lab.mine / "b.txt"


def _source_below_a_linked_folder(lab):
    _link(lab.mine / "way", lab.theirs)
    return lab.mine / "way" / "b.txt", lab.mine / "b.txt"


def _target_is_a_linked_folder(lab):
    _link(lab.mine / "way", lab.theirs)
    return lab.mine / "a.txt", lab.mine / "way"


def _target_is_a_linked_file(lab):
    _link(lab.mine / "way.txt", lab.theirs / "b.txt")
    return lab.mine / "a.txt", lab.mine / "way.txt"


def _landing_is_a_link(lab):
    # The target is an own folder; the entry of the source's name in it leads outside.
    _link(lab.mine / "sub" / "a.txt", lab.theirs / "b.txt")
    return lab.mine / "a.txt", lab.mine / "sub"


REFUSED = {
    "source-of-another-account": _source_of_another_account,
    "source-of-the-owner": _source_of_the_owner,
    "folder-of-another-account": _folder_of_another_account,
    "target-file-of-another-account": _target_file_of_another_account,
    "new-target-in-another-account": _new_target_in_another_account,
    "target-folder-of-another-account": _target_folder_of_another_account,
    "target-folder-of-the-owner": _target_folder_of_the_owner,
    "folder-of-all-accounts": _the_folder_of_all_accounts,
    "through-dots": _through_dots,
    "source-is-a-link": _source_is_a_link,
    "source-below-a-linked-folder": _source_below_a_linked_folder,
    "target-is-a-linked-folder": _target_is_a_linked_folder,
    "target-is-a-linked-file": _target_is_a_linked_file,
    "landing-is-a-link": _landing_is_a_link,
}


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_a_user_is_refused_with_nothing_changed(lab, case):
    src, dst = REFUSED[case](lab)
    before = lab.tree()
    out = _move(src, dst)
    assert out.startswith(("Source Error:", "Dest Error:")), out
    assert "outside your own data" in out, out
    assert lab.tree() == before


def test_a_refusal_does_not_say_whether_the_file_exists(lab):
    there = _move(lab.theirs / "b.txt", lab.mine / "x.txt")
    missing = _move(lab.theirs / "nothing.txt", lab.mine / "x.txt")
    assert there == missing


# -- a user: everything inside their own data still works ---------------------------------

def test_a_user_renames_and_moves_their_own_files(lab):
    assert _move(lab.mine / "a.txt", lab.mine / "renamed.txt").startswith("Moved ")
    assert (lab.mine / "renamed.txt").read_text(encoding="utf-8") == MINE
    assert _move(lab.mine / "renamed.txt", lab.mine / "sub").startswith("Moved ")
    assert (lab.mine / "sub" / "renamed.txt").read_text(encoding="utf-8") == MINE
    assert _move(lab.mine / "sub", lab.mine / "folder").startswith("Moved ")
    assert (lab.mine / "folder" / "renamed.txt").read_text(encoding="utf-8") == MINE
    assert not (lab.mine / "a.txt").exists() and not (lab.mine / "sub").exists()


def test_a_member_moves_a_file_into_the_shared_folder_of_a_room(lab, monkeypatch):
    """A room another account opened lies in that account's tree, and its members reach it."""
    room = lab.theirs / "a2a" / "room-1"
    room.mkdir(parents=True)
    import vaf.tools.filesystem as fs
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [room])
    assert _move(lab.mine / "a.txt", room).startswith("Moved ")
    assert (room / "a.txt").read_text(encoding="utf-8") == MINE
    assert "outside your own data" in _move(room / "a.txt", lab.theirs / "a.txt")


# -- administrators and the machine owner: unchanged --------------------------------------

def _local_owner():
    from vaf.core.config import get_local_admin_scope_id
    return get_local_admin_scope_id()


@pytest.mark.parametrize("scope,role", [
    (SECOND_ADMIN, "admin"), (lambda: _local_owner(), None), (None, None),
], ids=["administrator", "machine-owner", "no-account"])
def test_an_administrator_and_the_machine_owner_move_as_before(lab, scope, role):
    scope = scope() if callable(scope) else scope
    assert _move(lab.theirs / "b.txt", lab.owner, scope=scope, role=role).startswith("Moved ")
    assert (lab.owner / "b.txt").read_text(encoding="utf-8") == THEIRS
    assert _move(lab.owner / "c.txt", lab.theirs / "c.txt", scope=scope,
                 role=role).startswith("Moved ")
    assert not (lab.owner / "c.txt").exists()


# -- who is asking ------------------------------------------------------------------------

@pytest.mark.parametrize("scope,role", [
    (TENANT, None), (TENANT, "nobody-knows-this-role"), ("not-an-account", "user"),
    ("not-an-account", None),
])
def test_an_unknown_identity_reaches_no_other_account(lab, scope, role):
    before = lab.tree()
    for src, dst in ((lab.theirs / "b.txt", lab.mine / "b.txt"),
                     (lab.mine / "a.txt", lab.theirs / "b.txt")):
        out = _move(src, dst, scope=scope, role=role)
        assert "outside your own data" in out, out
    assert lab.tree() == before


def test_an_identity_that_cannot_be_resolved_reaches_nothing(lab, monkeypatch):
    import vaf.core.config as config

    def broken(*_a, **_k):
        raise RuntimeError("no store")
    monkeypatch.setattr(config, "is_admin_identity", broken)
    before = lab.tree()
    out = _move(lab.mine / "a.txt", lab.mine / "x.txt")
    assert "outside your own data" in out, out
    assert lab.tree() == before


def test_an_identity_the_model_wrote_is_overwritten(lab):
    before = lab.tree()
    out = _move(lab.theirs / "b.txt", lab.mine / "b.txt", user_role="admin", user_scope_id="")
    assert "outside your own data" in out, out
    assert lab.tree() == before


# -- the lanes ----------------------------------------------------------------------------

def _workflow(steps, *, scope, role):
    """A real run: the engine over the real primitives, with the identity a lane hands it."""
    from vaf.workflows.engine import WorkflowEngine, WorkflowStep, identity_for_engine
    from vaf.workflows.tool_overlay import workflow_primitives
    engine = WorkflowEngine(tools=workflow_primitives(), callback=lambda *a, **k: None,
                            **identity_for_engine(scope, "someone", user_role=role))
    return engine.execute([WorkflowStep(tool=t, input_template="go", output_name=f"o{i}",
                                        args_template=a)
                           for i, (t, a) in enumerate(steps)], variables={})


def test_a_workflow_step_moves_nothing_out_of_another_account(lab):
    before = lab.tree()[(lab.theirs / "b.txt").relative_to(lab.home).as_posix()]
    result = _workflow([
        ("write_file", {"path": str(lab.mine / "w.txt"), "content": "from the workflow"}),
        ("move_file", {"src": str(lab.theirs / "b.txt"), "dst": str(lab.mine / "b.txt")}),
        ("read_file", {"path": str(lab.mine / "b.txt")}),
    ], scope=TENANT, role="user")
    assert result.success is False
    assert "outside your own data" in str(result.steps[1].result or result.steps[1].error)
    assert THEIRS not in str([s.result for s in result.steps])
    assert before == lab.tree()[(lab.theirs / "b.txt").relative_to(lab.home).as_posix()]
    assert not (lab.mine / "b.txt").exists()
    assert (lab.mine / "w.txt").exists()


def test_a_workflow_step_writes_nothing_into_another_account(lab):
    result = _workflow([
        ("write_file", {"path": str(lab.mine / "w.txt"), "content": "from the workflow"}),
        ("move_file", {"src": str(lab.mine / "w.txt"), "dst": str(lab.theirs / "b.txt")}),
    ], scope=TENANT, role="user")
    assert result.success is False
    assert (lab.theirs / "b.txt").read_text(encoding="utf-8") == THEIRS
    assert (lab.mine / "w.txt").exists()


@pytest.mark.parametrize("scope,role,folder", [
    (TENANT, "user", "mine"), (SECOND_ADMIN, "admin", "owner"),
])
def test_a_workflow_writes_moves_and_reads_where_its_caller_may(lab, scope, role, folder):
    place = getattr(lab, folder)
    result = _workflow([
        ("write_file", {"path": str(place / "w.txt"), "content": "from the workflow"}),
        ("move_file", {"src": str(place / "w.txt"), "dst": str(place / "moved.txt")}),
        ("read_file", {"path": str(place / "moved.txt")}),
    ], scope=scope, role=role)
    assert result.success is True, result.error
    assert "from the workflow" in str(result.steps[2].result)
    assert not (place / "w.txt").exists()


@pytest.mark.parametrize("scope,role,folder", [
    (TENANT, "user", "mine"), (SECOND_ADMIN, "admin", "owner"),
])
def test_the_librarian_still_renames_what_its_caller_may_reach(lab, monkeypatch, scope, role,
                                                               folder):
    """A whole run of the librarian, answered by its rename path without a model."""
    from vaf.tools.librarian import LibrarianTool

    def no_model(*_a, **_k):
        raise AssertionError("the rename path did not answer")
    monkeypatch.setattr(LibrarianTool, "_execute_with_llm", no_model)
    place = getattr(lab, folder)
    (place / "old.txt").write_text(MINE, encoding="utf-8")
    monkeypatch.setattr(LibrarianTool, "_extract_rename_full_paths",
                        lambda self, task: (place / "old.txt", place / "new.txt"))
    out = str(LibrarianTool().run(task="rename old.txt to new.txt", user_scope_id=scope,
                                  user_role=role))
    assert out.startswith("Moved "), out
    assert (place / "new.txt").read_text(encoding="utf-8") == MINE


def test_the_librarian_hands_move_file_its_callers_identity(lab):
    """Without the jail the librarian installs around its own run: the tool's own declaration
    has to hold with the identity that arrives, not lean on the outer one."""
    from vaf.tools.librarian import LibrarianTool
    before = lab.tree()
    caller = LibrarianTool()._make_caller(user_scope_id=TENANT, user_role="user")
    out = str(caller.execute("move_file", {"src": str(lab.theirs / "b.txt"),
                                           "dst": str(lab.mine / "b.txt")}))
    assert "outside your own data" in out, out
    assert lab.tree() == before


def test_a_room_turn_stays_in_the_rooms_folder_for_an_administrator_too(lab):
    """A turn somebody else in a room woke is narrowed to the room's folder; an administrator's
    own jail resolves to none and must not lift that."""
    room = lab.projects / "a2a-room"
    room.mkdir()
    (room / "r.txt").write_text(MINE, encoding="utf-8")
    with narrowed_jail([str(room)]):
        assert "outside your own data" in _move(lab.owner / "c.txt", room, scope=SECOND_ADMIN,
                                                role="admin")
        assert "outside your own data" in _move(room / "r.txt", lab.owner, scope=SECOND_ADMIN,
                                                role="admin")
        assert _move(room / "r.txt", room / "s.txt", scope=SECOND_ADMIN,
                     role="admin").startswith("Moved ")
    assert (lab.owner / "c.txt").exists()


def test_a_request_of_another_agent_may_not_move_files():
    """``file_access = "write"`` is also what keeps a tool off such a request, like write_file."""
    from vaf.core.agent_origin import agent_request_kind
    from vaf.tools.filesystem import WriteFileTool
    assert agent_request_kind("move_file", MoveFileTool(), "veyllo_app") == "refuse_write"
    assert (agent_request_kind("move_file", MoveFileTool(), "veyllo_app")
            == agent_request_kind("write_file", WriteFileTool(), "veyllo_app"))


def test_the_declaration_changes_no_confirmation():
    """The confirmation gate asks the permission level and the tool's name, not the mode."""
    from vaf.core.tool_contract import resolve_tool_contract
    from vaf.core.trust import should_gate_tool
    contract = resolve_tool_contract("move_file", MoveFileTool())
    assert (contract.permission_level, contract.side_effect_class) == ("write", "reversible")
    assert should_gate_tool("move_file") is True
