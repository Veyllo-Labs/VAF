# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The machine owner's chats stay theirs when the owner's scope changes, and nobody else's do.

THE DEFECT, measured: before the first admin account every chat carries the placeholder scope.
The account got another one and only the config was told, so of three chats the owner's list kept
one, and of one archived chat none. The files were all there.

Also here: a chat file that was copied or renamed by hand is not opened as the chat inside it
(saving it wrote into that chat's file), and an archived chat lies in its owner's archive,
whoever archived it.

Real files and the real config file, all of it below tmp_path.
"""
import asyncio
import gzip
import json
import logging
import os
import threading
import uuid
from pathlib import Path

import pytest
from vaf.core import data_files, tool_dispatch
from vaf.core import session as session_module
from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID as PLACEHOLDER
from vaf.core.config import Config, claimable_owner_scopes, former_owner_scopes
from vaf.core.platform import Platform
from vaf.core.session import (Session, SessionIdMismatch, SessionManager,
                              get_session_attachments_dir, get_session_workspace_dir,
                              is_chat_attachment, save_chat_attachment)

BOB = "ab12cd34-0000-4000-8000-0000000000b2"
FORMER = "ab12cd34-0000-4000-8000-0000000000f0"
PAST = 1_600_000_000


@pytest.fixture
def home(monkeypatch, tmp_path):
    app, person = tmp_path / "app", tmp_path / "home"
    app.mkdir()
    (app / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Config, "APP_DIR", app)
    monkeypatch.setattr(Config, "CONFIG_FILE", app / "config.json")
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: person / "Documents"))
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_module, "_manager", None)
    monkeypatch.setattr(session_module, "_REPORTED_STORE_SKIPS", set())
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", None)


@pytest.fixture
def mgr(home):
    return SessionManager()


def _chat(mgr, sid, owner, *, age=0, gz=False, archived=None, text="hello", **metadata):
    """A stored chat as `save` writes it, `age` minutes older than PAST; `archived` names its
    archive folder."""
    chat = Session(id=sid, name=f"Chat {sid}")
    if owner is not None:
        chat.metadata["user_scope_id"] = owner
    chat.metadata.update(metadata)
    chat.add_message("user", text)
    chat.runtime_state = {"sidebar_documents": [{"name": "a.pdf"}], "unknown": 1}
    path = mgr.save(chat, compress=gz, sync_state=False)
    if archived:
        folder = mgr.storage_dir / "archive" / archived
        folder.mkdir(parents=True, exist_ok=True)
        path = path.replace(folder / path.name)
    os.utime(path, (PAST - 60 * age, PAST - 60 * age))
    return path


def _owner_scope(scope=None, **former):
    """The config after an account got its scope: `scope` is the machine owner's now, and the only
    account there is."""
    scope = scope or str(uuid.uuid4())
    _directory(scope)
    Config.set("local_admin_scope_id", scope)
    if former:
        Config.set("local_admin_former", former)
    return scope


def _directory(*scopes):
    tool_dispatch.set_account_directory_resolver(
        lambda: [{"username": f"u{i}", "user_scope_id": s} for i, s in enumerate(scopes)])


def _ids(rows):
    return [r["id"] for r in rows]


def _owner(mgr, path):
    return mgr._read_session_file(path)["metadata"].get("user_scope_id")


def _bytes(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


# ── back in the list ────────────────────────────────────────────────────────────────

def test_the_chats_from_before_the_account_come_back(mgr):
    """MUTATION: skip the archive in `_claim_unscoped`; drop `_keep_mtime` (the order); write
    `updated_at`."""
    _chat(mgr, "teal000003", PLACEHOLDER, age=3)
    _chat(mgr, "teal000001", PLACEHOLDER, age=1)
    _chat(mgr, "teal000002", PLACEHOLDER, age=2, gz=True)
    _chat(mgr, "teal000004", None, age=4)
    _chat(mgr, "teal000005", PLACEHOLDER, archived="default")
    order = _ids(mgr.list_conversations())
    assert order == ["teal000001", "teal000002", "teal000003", "teal000004"]
    before = {p.name: mgr._read_session_file(p) for p in mgr.storage_dir.rglob("*.json*")}
    scope = _owner_scope()
    assert _ids(mgr.list_conversations()) == ["teal000004"], "precondition: they were gone"

    assert mgr.claim_unscoped(scope) == 5

    assert _ids(mgr.list_conversations(scope)) == order
    assert _ids(mgr.list_archived(scope)) == ["teal000005"]
    assert set(_ids(mgr.list_owned(user_scope_id=scope))) == set(order) | {"teal000005"}
    for path in mgr.storage_dir.rglob("*.json*"):
        old = before[path.name]
        old["metadata"]["user_scope_id"] = scope
        assert mgr._read_session_file(path) == old, "more than the owner changed"
    assert mgr.list_conversations(BOB) == [] and mgr.list_archived(BOB) == []


def test_a_start_brings_them_back(mgr, monkeypatch):
    """An installation whose admin was created before: the chats come back with the next start.
    The web start here; that the terminal app's start calls the same claim with the owner's
    scope is pinned by tests/test_tui_boot_bridge.py.
    MUTATION: `claim_unscoped` with no old scopes."""
    import vaf.core.at_rest_migration as at_rest
    import vaf.harness.web_interface as web_interface
    import vaf.harness.web_server as ws
    import vaf.memory.reembed as reembed
    owner = _owner_scope()
    _chat(mgr, "teal000001", PLACEHOLDER)
    _chat(mgr, "teal000002", PLACEHOLDER, archived="default")
    _chat(mgr, "teal000003", None)
    assert _ids(mgr.list_conversations()) == ["teal000003"] and mgr.list_archived() == []

    monkeypatch.setattr(ws, "session_mgr", mgr)
    monkeypatch.setattr(ws, "_legacy_claim_done", False)
    monkeypatch.setattr(at_rest, "run_once", lambda: {"skipped": True})
    monkeypatch.setattr(reembed, "ensure_embedding_model_current", lambda: None)
    monkeypatch.setattr(web_interface, "start_maintenance_broadcast", lambda: None)
    asyncio.run(ws._run_one_time_repairs())

    assert set(_ids(mgr.list_conversations())) == {"teal000001", "teal000003"}
    assert _ids(mgr.list_archived()) == ["teal000002"]


# ── nobody else's ───────────────────────────────────────────────────────────────────

def test_no_other_chat_is_touched(mgr):
    """MUTATION: compare the owner after `strip`; take any owner without an account."""
    owner = _owner_scope(scopes=[FORMER])
    _directory(owner, BOB)
    foreign = [BOB, f" {PLACEHOLDER} ", PLACEHOLDER[:-1], PLACEHOLDER + "0", PLACEHOLDER[:8],
               str(uuid.uuid4()), "default", [PLACEHOLDER], 1]
    for i, scope in enumerate(foreign):
        _chat(mgr, f"blue{i:06d}", scope)
    _chat(mgr, "navy100000", BOB, archived=BOB)
    _chat(mgr, "navy100001", BOB, gz=True)
    before = _bytes(mgr.storage_dir)
    assert mgr.claim_unscoped(owner) == 0
    assert _bytes(mgr.storage_dir) == before

    mine = _chat(mgr, "teal000001", PLACEHOLDER)
    assert mgr.claim_unscoped(owner) == 1 and _owner(mgr, mine) == owner
    after = _bytes(mgr.storage_dir)
    assert {k: v for k, v in after.items() if k != mine.name} == before
    assert mgr.claim_unscoped(owner) == 0 and _bytes(mgr.storage_dir) == after


def test_only_the_machine_owner_takes_them_over(mgr):
    """A claim for another scope, and one while the owner still has the placeholder.
    MUTATION: drop the owner comparison in `claimable_owner_scopes`."""
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    assert mgr.claim_unscoped(PLACEHOLDER) == 0
    _owner_scope()
    assert mgr.claim_unscoped(BOB) == 0 and _owner(mgr, path) == PLACEHOLDER


def test_a_damaged_file_costs_only_itself(mgr, caplog):
    """MUTATION: let the error out of `_claim_file`."""
    owner = _owner_scope()
    _chat(mgr, "teal000009", PLACEHOLDER)
    broken = {"teal000001.json": b'{"id": "teal000001", "metadata": {"user_scope_id": "0000',
              "teal000002.json": b"", "teal000003.json": b'["a list"]',
              "teal000004.json": b'{"id": "teal000004", "metadata": 5}',
              "teal000005.json.gz": b"no gzip"}
    archive = mgr.storage_dir / "archive" / "default"
    archive.mkdir(parents=True)
    for name, data in broken.items():
        (mgr.storage_dir / name).write_bytes(data)
        (archive / name).write_bytes(data)
    with caplog.at_level(logging.WARNING):
        assert mgr.claim_unscoped(owner) == 1
    for name, data in broken.items():
        assert (mgr.storage_dir / name).read_bytes() == data == (archive / name).read_bytes()
        assert name in caplog.text
    assert _ids(mgr.list_conversations()) == ["teal000009"]


# ── whose the earlier scopes are ────────────────────────────────────────────────────

def test_the_placeholder_of_another_account_is_that_accounts(mgr):
    """An account can have the placeholder scope. Its chats and folders are not the next owner's.
    MUTATION: let `former_owner_scopes` ignore `placeholder_taken`."""
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    folder = get_session_workspace_dir("teal000001", create=True)
    owner = _owner_scope(placeholder_taken=True, names=[], scopes=[])
    assert mgr.claim_unscoped(owner) == 0 and _owner(mgr, path) == PLACEHOLDER
    assert former_owner_scopes() == ()
    assert get_session_workspace_dir("teal000001", planned=True, user_scope_id=owner) != folder


@pytest.mark.parametrize("content", [b"{cut", b"", b"[]"])
def test_unreadable_settings_leave_every_chat(mgr, content, caplog):
    """`load()` answers the defaults then, whose owner is the placeholder.
    MUTATION: claim without asking `stored_or_none`."""
    for n, scope in enumerate((None, PLACEHOLDER, BOB)):
        _chat(mgr, f"teal00000{n}", scope)
    before = _bytes(mgr.storage_dir)
    Config.CONFIG_FILE.write_bytes(content)
    with caplog.at_level(logging.WARNING):
        assert mgr.claim_unscoped(PLACEHOLDER) == 0
    assert _bytes(mgr.storage_dir) == before and "cannot be read" in caplog.text


def test_an_archived_chat_without_an_owner_has_one_place(mgr):
    """Archived, looked at by two starts and archived again it lies where its owner's list reads.
    MUTATION: file a chat without an owner under another name than the owner's."""
    owner = _owner_scope()
    path = _chat(mgr, "teal000001", None)
    assert mgr.archive("teal000001", owner)
    first = _bytes(mgr.storage_dir)
    for _ in range(2):
        mgr.claim_unscoped(owner)
        assert _bytes(mgr.storage_dir) == first and _ids(mgr.list_archived(owner)) == ["teal000001"]
    assert not path.exists()


def test_a_start_asks_the_accounts_about_a_recorded_scope(mgr, caplog):
    """A scope the owner had before the accounts were lost. No directory, one that does not
    know the owner (down), or one with an account of that scope: the chat keeps its owner.
    MUTATION: take the scopes without asking; do not look for the owner's own row."""
    owner = str(uuid.uuid4())
    _owner_scope(owner, scopes=[FORMER, owner, "", 7])
    path = _chat(mgr, "teal000001", FORMER)
    placeholder = _chat(mgr, "teal000002", PLACEHOLDER)
    before = _bytes(mgr.storage_dir)
    tool_dispatch.set_account_directory_resolver(None)
    with caplog.at_level(logging.WARNING):
        assert mgr.claim_unscoped(owner) == 0
    assert "keep their owner" in caplog.text
    _directory(BOB)
    assert mgr.claim_unscoped(owner) == 0 and _bytes(mgr.storage_dir) == before
    _directory(owner, FORMER.upper())
    assert mgr.claim_unscoped(owner) == 1
    assert _owner(mgr, path) == FORMER and _owner(mgr, placeholder) == owner
    _directory(owner, BOB)
    assert claimable_owner_scopes(owner) == (PLACEHOLDER, FORMER)
    assert mgr.claim_unscoped(owner) == 1 and _owner(mgr, path) == owner


@pytest.mark.parametrize("how", ["another administrator saves", "an old page saves", "by hand"])
def test_an_accounts_chats_stay_when_the_settings_forget_it(mgr, how):
    """An account has the placeholder scope and the settings no longer say so. Measured before:
    each of the three gave its chats to the other administrator for good.
    MUTATION: do not ask the accounts about the placeholder; for the two saves also: take
    `local_admin_former` or `local_admin_scope_id` out of `ROUTE_OWNED_KEYS`."""
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    dana, carl = PLACEHOLDER, FORMER
    if how == "another administrator saves":
        Config.set("local_admin_former", {"placeholder_taken": True})
        Config.apply_settings_save({"local_admin_scope_id": carl, "local_admin_username": "carl",
                                    "local_admin_former": {}}, is_admin=True, user_scope_id=carl)
        assert Config.get("local_admin_scope_id") == dana
        assert Config.get("local_admin_username") == "admin"
    else:
        _owner_scope(carl, placeholder_taken=True)
        if how == "an old page saves":
            Config.apply_settings_save({"local_admin_former": None, "theme": "dark"},
                                       is_admin=True, user_scope_id=carl)
            assert Config.get("local_admin_former") == {"placeholder_taken": True}
            assert claimable_owner_scopes(carl) == ()
    Config.set("local_admin_scope_id", carl)
    Config.set("local_admin_former", None)
    _directory(dana, carl)
    before = path.read_bytes()
    assert mgr.claim_unscoped(carl) == 0 and path.read_bytes() == before


# ── stopped in the middle, written to meanwhile, many ───────────────────────────────

def test_two_starts_take_turns(mgr, monkeypatch):
    """The web server and a terminal start together. Without the lock one of them moved an archived
    chat while the other wrote it back, and the copy came back after it had been deleted.
    MUTATION: claim without `machine_lock`; go on when it is not held."""
    import subprocess
    import sys

    from vaf.core import secure_store
    owner = _owner_scope()
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    other = subprocess.Popen(
        [sys.executable, "-c", "import sys, filelock\n"
         "with filelock.FileLock(sys.argv[1]): print('held', flush=True); sys.stdin.read()",
         str(Config.APP_DIR / "owner_claim.lock")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "held"
        claim = threading.Thread(target=mgr.claim_unscoped, args=(owner,))
        claim.start()
        claim.join(0.3)
        assert claim.is_alive() and _owner(mgr, path) == PLACEHOLDER
        real = secure_store.machine_lock
        with monkeypatch.context() as m:
            m.setattr(secure_store, "machine_lock", lambda p: real(p, timeout=0.1))
            assert mgr.claim_unscoped(owner) == 0
    finally:
        other.communicate("")
    claim.join(20)
    assert _owner(mgr, path) == owner


class _Killed(BaseException):
    pass


@pytest.mark.parametrize("stop_at", ["before the write", "before the replace", "after it"])
def test_a_stop_in_the_middle_is_finished_by_the_next_start(mgr, monkeypatch, stop_at):
    """The claim stopped at the third chat: every file is whole, no chat has a third owner, and
    the next start does the rest.
    MUTATION: remove the chat before it is written."""
    owner = _owner_scope(scopes=[FORMER])
    _directory(owner)
    paths = [_chat(mgr, f"teal00000{n}", FORMER if n % 2 else PLACEHOLDER) for n in range(6)]
    from vaf.core import secure_store
    writes = []
    real_write, real_replace = data_files.write_bytes_atomic, secure_store._replace_with_retry

    def write(path, *a, **k):
        if Path(path).parent != mgr.storage_dir:
            return real_write(path, *a, **k)
        writes.append(path)
        if len(writes) == 3 and stop_at == "before the write":
            raise _Killed
        real_write(path, *a, **k)
        if len(writes) == 3 and stop_at == "after it":
            raise _Killed

    def replace(tmp, path):
        if len(writes) == 3 and stop_at == "before the replace":
            raise _Killed
        return real_replace(tmp, path)
    with monkeypatch.context() as m:
        m.setattr(data_files, "write_bytes_atomic", write)
        m.setattr(secure_store, "_replace_with_retry", replace)
        with pytest.raises(_Killed):
            mgr.claim_unscoped(owner)
    owners = [_owner(mgr, p) for p in paths]
    assert set(owners) <= {FORMER, PLACEHOLDER, owner} and 2 <= owners.count(owner) <= 3
    assert mgr.claim_unscoped(owner) == 6 - owners.count(owner)
    assert [_owner(mgr, p) for p in paths] == [owner] * 6
    assert len(mgr.list_conversations(owner)) == 6


def test_a_turn_saved_meanwhile_is_not_lost(mgr, monkeypatch):
    """A lane without the lock saves the chat between the read and the write.
    MUTATION: drop the comparison with the file that was read."""
    owner = _owner_scope()
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    real, reads = SessionManager._read_session_file, []

    def read(self, p):
        data = real(self, p)
        reads.append(p)
        if len(reads) == 2:         # the read the write would be based on
            _chat(mgr, "teal000001", PLACEHOLDER, text="a turn that ended just now")
        return data
    monkeypatch.setattr(SessionManager, "_read_session_file", read)
    assert mgr.claim_unscoped(owner) == 1
    stored = real(mgr, path)
    assert stored["messages"][0]["content"] == "a turn that ended just now"
    assert stored["metadata"]["user_scope_id"] == owner


def test_a_chat_that_is_written_to_all_the_time_keeps_its_owner(mgr, monkeypatch, caplog):
    owner = _owner_scope()
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    real, n = SessionManager._read_session_file, iter(range(1, 99))

    def read(self, p):
        data = real(self, p)
        _chat(mgr, "teal000001", PLACEHOLDER, text="x" * next(n))
        return data
    with monkeypatch.context() as m, caplog.at_level(logging.WARNING):
        m.setattr(SessionManager, "_read_session_file", read)
        assert mgr.claim_unscoped(owner) == 0
    assert _owner(mgr, path) == PLACEHOLDER and "until the next start" in caplog.text


def test_the_rewrite_waits_for_a_background_append(mgr):
    """MUTATION: rewrite without `_append_lock`."""
    owner = _owner_scope()
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    claim = threading.Thread(target=mgr.claim_unscoped, args=(owner,))
    with session_module._append_lock("teal000001"):
        claim.start()
        claim.join(0.3)
        waited = claim.is_alive() and _owner(mgr, path) == PLACEHOLDER
    claim.join(10)
    assert waited and _owner(mgr, path) == owner


def test_a_large_list(mgr):
    """1,500 chats of three accounts: each file is read a bounded number of times, and exactly the
    owner's change hands. MUTATION: read the store once per chat."""
    owner = _owner_scope()
    template = json.loads(gzip.decompress(_chat(mgr, "teal999999", PLACEHOLDER, gz=True).read_bytes()))
    (mgr.storage_dir / "teal999999.json.gz").unlink()
    want = {}
    for n in range(1500):
        sid, scope = f"red{n:06d}", (PLACEHOLDER, BOB, owner)[n % 3]
        data = {**template, "id": sid, "metadata": {"user_scope_id": scope}}
        (mgr.storage_dir / f"{sid}.json").write_text(json.dumps(data), encoding="utf-8")
        want[sid] = owner if scope == PLACEHOLDER else scope
    reads, real = [], SessionManager._read_session_file

    class Counting(SessionManager):
        def _read_session_file(self, path):
            reads.append(path)
            return real(self, path)
    assert Counting().claim_unscoped(owner) == 500
    assert len(reads) == 1500 + 500
    assert {p.name[:-5]: _owner(mgr, p) for p in mgr.storage_dir.glob("*.json")} == want


# ── its folder ──────────────────────────────────────────────────────────────────────

def test_a_reowned_chat_finds_its_files(mgr):
    """MUTATION: drop the earlier folder from `former_account_folder`, from one of its two
    callers, from the coder, or from `is_chat_attachment`."""
    path = _chat(mgr, "teal000001", PLACEHOLDER)
    before = get_session_workspace_dir("teal000001", create=True)
    assert before.parent.name == "00000000"
    (before / "report.md").write_text("x", encoding="utf-8")
    upload = save_chat_attachment(b"1", "table", ".xlsx", "teal000001", PLACEHOLDER)

    owner = _owner_scope()
    assert mgr.claim_unscoped(owner) == 1

    assert _owner(mgr, path) == owner
    assert get_session_workspace_dir("teal000001") == before
    assert get_session_workspace_dir("teal000001", create=True, user_scope_id=owner) == before
    assert get_session_attachments_dir("teal000001", owner) == before / "attachments"
    later = save_chat_attachment(b"2", "table", ".xlsx", "teal000001", owner)
    assert Path(later).parent == Path(upload).parent
    assert is_chat_attachment(upload, user_scope_id=owner)
    assert not is_chat_attachment(upload, user_scope_id=BOB)
    # A folder of that name under the present scope does not take the earlier one away.
    (before.parent.parent / owner[:8] / "teal000001").mkdir(parents=True)
    assert get_session_workspace_dir("teal000001") == before

    # A new chat, and every other account, have their own folder.
    assert get_session_workspace_dir("teal000002", planned=True,
                                     user_scope_id=owner).parent.name == owner[:8]
    assert get_session_workspace_dir("teal000001", planned=True,
                                     user_scope_id=BOB).parent.name == BOB[:8]
    assert get_session_attachments_dir("teal000001", BOB, create=False).parent.parent.name == BOB[:8]


def test_a_former_scope_that_names_no_folder_is_none(mgr):
    """Written by hand. "-" has no folder, and every look at a chat's folder failed on it.
    MUTATION: take every text for a scope."""
    owner = _owner_scope(scopes=["-", "..", " ", FORMER])
    _chat(mgr, "teal000001", owner)
    folder = get_session_workspace_dir("teal000001", create=True)
    assert folder.parent.name == owner[:8]
    assert get_session_attachments_dir("teal000001", owner, create=False).parent == folder
    assert is_chat_attachment(folder / "attachments" / "a.pdf", user_scope_id=owner)
    assert not is_chat_attachment(folder.parent.parent / "x" / "y.pdf", user_scope_id=owner)
    assert claimable_owner_scopes(owner) == (PLACEHOLDER, FORMER)


def test_a_former_scope_that_is_no_uuid_counts(mgr):
    """Settings of an old installation can hold any text as the owner's scope.
    MUTATION: accept a UUID only."""
    path = _chat(mgr, "teal000001", "legacy-owner")
    owner = _owner_scope(scopes=["legacy-owner"], placeholder_taken=True)
    assert mgr.claim_unscoped(owner) == 1
    assert _owner(mgr, path) == owner


def _in_chat(session_id, run):
    """`run()` in a context of its own: the current chat is declared there and nowhere else."""
    import contextvars
    from vaf.core.subagent_ipc import set_current_session_id

    def _run():
        set_current_session_id(session_id)
        return run()
    return contextvars.copy_context().run(_run)


def test_the_coder_makes_its_projects_in_the_chats_folder(mgr):
    """MUTATION: the coder derives the account folder from the scope alone."""
    from vaf.tools.coder import CodingAgentTool
    _chat(mgr, "teal000001", PLACEHOLDER)
    before = get_session_workspace_dir("teal000001", create=True)
    mgr.claim_unscoped(_owner_scope())
    made = _in_chat("teal000001", lambda: CodingAgentTool._generate_project_directory(
        None, "a small website about birds"))
    assert Path(made).parent == before


def test_a_workflow_runs_in_the_chats_folder(mgr):
    """MUTATION: the engine derives the account folder from the scope alone."""
    _chat(mgr, "teal000001", PLACEHOLDER)
    before = get_session_workspace_dir("teal000001", create=True)
    owner = _owner_scope()
    mgr.claim_unscoped(owner)
    first = _in_chat("teal000001", lambda: _run_workflow(owner))
    again = _in_chat("teal000001", lambda: _run_workflow(owner, workflow_project_path=first))
    assert Path(first).parent == before.resolve()
    assert again == first, "a resumed run lost its folder"


def _run_workflow(owner, **variables):
    from types import SimpleNamespace

    from vaf.workflows.engine import WorkflowEngine, WorkflowStep
    shell = SimpleNamespace(parameters={"type": "object", "properties": {}},
                            run=lambda **kwargs: "ok")
    engine = WorkflowEngine(tools={"bash": shell}, callback=lambda *a, **k: None,
                            user_scope_id=owner, username="alice")
    engine._workflow_name = "Probe"
    return engine.execute([WorkflowStep(tool="bash", input_template="",
                                        args_template={"command": "ls"}, output_name="a")],
                          variables=variables).project_path


# ── a file whose name is not its chat ───────────────────────────────────────────────

def test_a_renamed_file_is_refused(mgr, caplog, monkeypatch):
    """A copy, one without an id, and the same file asked for in other capitals (a file system
    that ignores case). MUTATION: drop the comparison in `_read_session_file`, or in `load`."""
    source = _chat(mgr, "teal000001", None, text="the source")
    data = mgr._read_session_file(source)
    folder = mgr.storage_dir
    names = {"copyfile.json": data, "teal000001.json.bak": data,
             "teal000007.json": {k: v for k, v in data.items() if k != "id"},
             "teal000008.json": {**data, "id": None}, " teal000001.json": data}
    archive = folder / "archive" / "default"
    archive.mkdir(parents=True)
    for name, content in names.items():
        (folder / name).write_text(json.dumps(content), encoding="utf-8")
        (archive / name).write_text(json.dumps(content), encoding="utf-8")
    before = _bytes(folder)

    with caplog.at_level(logging.WARNING):
        assert _ids(mgr.list()) == ["teal000001"] == _ids(mgr.list_conversations())
    assert "copyfile.json" in caplog.text and "teal000001" in caplog.text
    assert mgr.list_archived() == [] and mgr.search_archived("source") == []
    for sid in ("copyfile", "teal000007", "teal000008"):
        for open_it in (lambda: mgr.load(sid),
                        lambda: mgr.load_or_new(sid, user_scope_id=None),
                        lambda: mgr.append_background_message(sid, "x", create=True)):
            with pytest.raises(SessionIdMismatch):
                open_it()
        assert not mgr.owns_web_chat(sid, None) and mgr._current is None
    assert _bytes(folder) == before, "a refused file, or the chat it was copied from, was written"
    assert mgr.claim_unscoped("ab12cd34-0000-4000-8000-0000000000aa") == 1
    after = _bytes(folder)
    assert {k for k in after if after[k] != before[k]} == {"teal000001.json"}

    monkeypatch.setattr(session_module, "existing_session_files", lambda *a, **k: [source])
    with pytest.raises(SessionIdMismatch):
        mgr.load("RED000001")
    assert mgr.load("teal000001").id == "teal000001"


def test_a_decomposed_file_name_is_the_same_chat(mgr):
    """A volume may hand a name back in another Unicode form; the list keeps such a chat.
    MUTATION: compare without normalizing."""
    path = _chat(mgr, "whatsapp_jos\u00e9_1", None)
    path.rename(path.with_name("whatsapp_jose\u0301_1.json"))
    assert _ids(mgr.list()) == ["whatsapp_jos\u00e9_1"]


# ── the archive ─────────────────────────────────────────────────────────────────────

def test_the_archive_belongs_to_the_owner(mgr):
    """An administrator deletes somebody's chat and keeps a copy.
    MUTATION: file under the caller."""
    admin = _owner_scope()
    _chat(mgr, "navy000001", BOB)
    _chat(mgr, "teal000001", None)
    assert mgr.archive("navy000001", user_scope_id=admin)
    assert mgr.archive("teal000001", user_scope_id=BOB), "a chat without an owner is the machine owner's"
    assert _ids(mgr.list_archived(BOB)) == ["navy000001"]
    assert _ids(mgr.list_archived(admin)) == ["teal000001"]


def test_a_link_in_the_archive_is_not_followed(mgr, tmp_path):
    """MUTATION: look for the archived chats with `glob`."""
    owner = _owner_scope()
    live = _chat(mgr, "teal000001", PLACEHOLDER)
    outside = tmp_path / "outside"
    outside.mkdir()
    foreign = _chat(mgr, "teal000002", PLACEHOLDER)
    foreign = foreign.replace(outside / foreign.name)
    archive = mgr.storage_dir / "archive"
    archive.mkdir()
    try:
        (archive / "loop").symlink_to(mgr.storage_dir, target_is_directory=True)
        (archive / "out").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    before = foreign.read_bytes()
    assert mgr.claim_unscoped(owner) == 1
    assert live.is_file() and _ids(mgr.list_conversations(owner)) == ["teal000001"]
    assert foreign.read_bytes() == before


def test_an_owner_that_is_no_folder_name_stays_inside(mgr):
    """MUTATION: use the recorded owner as a path without `safe_entry_name`."""
    admin = _owner_scope()
    for n, owner in enumerate(("../../out", "/abs", "..", "a/b", "a\\b", "\x00")):
        _chat(mgr, f"blue{n:06d}", owner)
        assert mgr.archive(f"blue{n:06d}", user_scope_id=BOB)
        assert (mgr.storage_dir / "archive" / BOB / f"blue{n:06d}.json").is_file()
    before = _bytes(mgr.storage_dir)
    mgr.claim_unscoped(admin)
    assert _bytes(mgr.storage_dir) == before


def test_a_start_moves_a_stranded_chat_to_its_owner(mgr, caplog):
    """MUTATION: drop `_archive_with_its_owner`; write over the name that is taken."""
    admin = _owner_scope()
    _chat(mgr, "navy000001", BOB, archived="default")
    _chat(mgr, "navy000002", BOB, archived="default", text="stranded")
    _chat(mgr, "navy000002", BOB, archived=BOB, text="already there")
    _chat(mgr, "teal000001", PLACEHOLDER, archived=BOB)
    assert _ids(mgr.list_archived(BOB)) == ["navy000002"] and mgr.list_archived(admin) == []
    with caplog.at_level(logging.WARNING):
        mgr.claim_unscoped(admin)
    assert set(_ids(mgr.list_archived(BOB))) == {"navy000001", "navy000002"}
    assert _ids(mgr.list_archived(admin)) == ["teal000001"]
    kept = mgr._read_session_file(mgr.archive_dir(BOB) / "navy000002.json")
    assert kept["messages"][0]["content"] == "already there"
    assert (mgr.storage_dir / "archive" / "default" / "navy000002.json").is_file()
    assert "stays where it is" in caplog.text
