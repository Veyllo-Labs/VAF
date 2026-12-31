# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The machine owner's notes and to-dos lie in one folder, whatever name a caller gives the owner,
and entries stored under another of the owner's names are merged into it without losing one and
without reaching another account. On a scratch store.
"""
import json
import threading
import time

import pytest

from vaf.core import automation_planner as ap
from vaf.core import config as cfg

OWNER = "ab12cd34-0000-4000-8000-0000000000aa"
OTHER = "ab12cd34-0000-4000-8000-0000000000bb"
FILES = ("notes.json", "todos.json")


def _accounts(monkeypatch, *scopes):
    from vaf.core import tool_dispatch
    monkeypatch.setattr(tool_dispatch, "resolve_account_directory",
                        lambda: [{"user_scope_id": scope} for scope in scopes])


@pytest.fixture
def base(tmp_path, monkeypatch):
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: OWNER)
    monkeypatch.setattr(ap, "_reported", set())
    _accounts(monkeypatch, OWNER, OTHER)
    return tmp_path / "automation_planner"


def _put(base, folder, entries, name="notes.json"):
    path = base / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(entries if isinstance(entries, bytes) else json.dumps(entries).encode("utf-8"))
    return path


def _get(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _note(note_id, content):
    return {"id": note_id, "content": content, "handled": False}


def _contents(scope):
    return sorted(n["content"] for n in ap.list_notes(scope))


def test_no_scope_and_the_owners_scope_are_one_list(base):
    """MUTATION: `_locate` files no scope under `_default` again - red."""
    ap.add_note(None, "without")
    ap.add_note("default", "alias")
    ap.add_note(OWNER, "with")
    ap.add_todo(None, "todo")
    for scope in (None, "default", OWNER):
        assert _contents(scope) == ["alias", "with", "without"], scope
        assert [t["text"] for t in ap.list_todos(scope)] == ["todo"], scope
    for scope in (OTHER, ""):
        assert ap.list_notes(scope) == [] and ap.list_todos(scope) == [], scope
    ap.add_note(OTHER, "theirs")
    assert _contents(OTHER) == ["theirs"] and "theirs" not in _contents(None)


@pytest.mark.parametrize("folder", ["_default", "default", cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID])
@pytest.mark.parametrize("name", FILES)
def test_stored_entries_move_to_the_owner_once(base, folder, name):
    """From each of the owner's other names, notes and to-dos alike. An entry without an id moves
    along. MUTATION: drop a folder from `_locate` - red."""
    stray = _put(base, folder, [{"id": "a1", "content": "A"}, {"content": "no id"}], name)
    own = _put(base, OWNER, [{"id": "b1", "content": "B"}], name)
    lister = ap.list_notes if name == "notes.json" else ap.list_todos
    for _ in range(2):
        assert [e["id"] for e in lister(OWNER)] == ["b1", "a1"]
    assert not stray.exists()
    assert _get(own) == [{"id": "b1", "content": "B"}, {"id": "a1", "content": "A"}, {"content": "no id"}]


def test_another_accounts_request_merges_nothing(base):
    """MUTATION: merge for every scope - red."""
    stray = _put(base, "_default", [_note("a1", "A")])
    before = stray.read_bytes()
    assert ap.list_notes(OTHER) == []
    ap.add_note(OTHER, "theirs")
    assert ap.delete_note(OTHER, "a1") is False
    assert stray.read_bytes() == before
    assert _contents(OTHER) == ["theirs"]
    assert not (base / OWNER).exists()


def test_a_crash_before_the_removal_repeats_without_a_duplicate(base, monkeypatch):
    """The owner's file is complete before the other one goes, both notes of an id clash stay, and
    the repeated merge adds nothing. MUTATIONS: remove before writing; compare by id only; give
    the moved one a random id - each red."""
    stray = _put(base, "_default", [_note("a1", "A"), _note("x", "clash moved"), _note("b1", "B")])
    own = _put(base, OWNER, [_note("x", "clash own"), _note("b1", "B")])
    real = type(stray).unlink

    class Crash(BaseException):
        pass

    def crash(self, *a, **kw):
        if self == stray:
            raise Crash()
        return real(self, *a, **kw)

    want = ["A", "B", "clash moved", "clash own"]
    with monkeypatch.context() as m:
        m.setattr(type(stray), "unlink", crash)
        with pytest.raises(Crash):
            ap.list_notes(OWNER)
    assert sorted(n["content"] for n in _get(own)) == want
    assert stray.exists()
    assert _contents(OWNER) == want
    assert not stray.exists()
    ids = [n["id"] for n in ap.list_notes(OWNER)]
    assert len(set(ids)) == 4
    assert next(n for n in ap.list_notes(OWNER) if n["id"] == "x")["content"] == "clash own"


BROKEN = [b'[{"id": "a1", "conte', b"\xff\xfe[]", b'{"id": "a1"}', b"[" * 200_000]


@pytest.mark.parametrize("raw", BROKEN, ids=["half", "not-utf8", "no-list", "too-deep"])
def test_an_unreadable_file_is_never_written(base, raw):
    """On either side: the merge leaves both files, and a list or a change of an unreadable file
    raises instead of taking it for an empty one. MUTATION: `_read_entries`
    answers [] for what it cannot read - red."""
    good = json.dumps([_note("a1", "A")]).encode("utf-8")
    stray, own = _put(base, "_default", raw), _put(base, OWNER, good)
    assert _contents(OWNER) == ["A"]
    assert (stray.read_bytes(), own.read_bytes()) == (raw, good)
    ap.add_note(OWNER, "B")
    assert _contents(OWNER) == ["A", "B"] and stray.read_bytes() == raw

    stray.write_bytes(good)
    own.write_bytes(raw)
    for change in (lambda: ap.list_notes(OWNER), lambda: ap.add_note(OWNER, "C"), lambda: ap.set_note_handled(OWNER, "a1"),
                   lambda: ap.delete_note(OWNER, "a1")):
        with pytest.raises(ap.PlannerUnreadable):
            change()
    assert (stray.read_bytes(), own.read_bytes()) == (good, raw)


def test_without_an_owner_scope_nothing_moves(base, monkeypatch):
    """MUTATION: merge when no owner scope can be read - red."""
    stray = _put(base, "_default", [_note("a1", "A")])
    before = stray.read_bytes()
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: (_ for _ in ()).throw(OSError("no")))
    assert _contents(None) == ["A"]
    assert stray.read_bytes() == before and [p.name for p in base.iterdir()] == ["_default"]


def test_notes_from_before_the_first_admin_account_follow_the_owner(base, monkeypatch):
    """Until then the owner's scope is a placeholder; the notes filed under it come along when the
    account exists. MUTATION: drop the placeholder from `_locate` - red."""
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID)
    monkeypatch.setattr(cfg.Config, "CONFIG_FILE", base.parent / "config.json")
    _put(base, "_default", [_note("a0", "stored before")])
    ap.add_note(None, "early")
    assert _contents(None) == ["early", "stored before"]
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: OWNER)
    assert _contents(OWNER) == _contents(None) == ["early", "stored before"]


def test_a_folder_linked_to_the_owners_own_keeps_its_file(base):
    """MUTATION: drop the same-file check - red (the merge removes the only copy)."""
    own = _put(base, OWNER, [_note("a1", "A")])
    try:
        (base / "_default").symlink_to(own.parent, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not create links")
    assert _contents(OWNER) == ["A"] and own.exists()


def test_a_change_and_the_merge_exclude_each_other(base, monkeypatch):
    """A change that read the owner's list before the merge must not write it afterwards.
    MUTATION: make `_store_lock` a no-op - red."""
    _put(base, OWNER, [_note("b1", "B")])
    read, go = threading.Event(), threading.Event()
    real = ap._save_json

    def slow_save(path, data):
        if threading.current_thread().name == "slow-add":
            read.set()
            go.wait(5)
        real(path, data)

    monkeypatch.setattr(ap, "_save_json", slow_save)
    adder = threading.Thread(target=ap.add_note, args=(OWNER, "added"), name="slow-add")
    adder.start()
    assert read.wait(5)
    _put(base, "_default", [_note("a1", "A")])
    reader = threading.Thread(target=ap.list_notes, args=(OWNER,))
    reader.start()
    reader.join(0.3)
    go.set()
    adder.join(5)
    reader.join(5)
    assert _contents(OWNER) == ["A", "B", "added"]


@pytest.mark.parametrize("known", [(), (OWNER, cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID)])
def test_an_earlier_scope_that_may_be_an_accounts_keeps_its_notes(base, monkeypatch, known):
    """The accounts cannot be asked, or one of them has the scope: its notes stay where they are,
    and the owner's other names are merged all the same. MUTATION: ask `former_owner_scopes`
    instead of `claimable_owner_scopes` for what is merged - red."""
    _accounts(monkeypatch, *known)
    theirs = _put(base, cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID, [_note("a1", "theirs")])
    _put(base, "_default", [_note("b1", "B")])
    assert _contents(OWNER) == ["B"]
    assert _get(theirs) == [_note("a1", "theirs")]


def test_the_notes_of_a_deleted_account_stay(base, monkeypatch):
    """An earlier scope of the owner was an account's that is deleted: its notes are given to
    nobody. MUTATION: drop the look at the ended scopes in `claimable_owner_scopes` - red."""
    from vaf.core import account_end
    monkeypatch.setattr(account_end, "ended_scopes", lambda: {cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID})
    theirs = _put(base, cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID, [_note("a1", "theirs")])
    _put(base, "_default", [_note("b1", "B")])
    assert _contents(OWNER) == ["B"]
    assert _get(theirs) == [_note("a1", "theirs")]


def test_a_note_that_cannot_be_saved_keeps_the_old_file(base, monkeypatch):
    """Files are replaced whole. MUTATION: open the file for writing in place - red."""
    own = _put(base, OWNER, [_note("a1", "A")])
    before = own.read_bytes()
    with pytest.raises((UnicodeError, OSError)):
        ap.add_note(OWNER, "half a pair \ud800")
    assert own.read_bytes() == before


@pytest.mark.parametrize("known", range(1, 6))
@pytest.mark.parametrize("lane", ["change", "list"])
def test_the_file_in_use_is_never_merged_away(base, monkeypatch, lane, known):
    """The first admin account is created while a call runs: the first `known` questions about the
    owner answer the placeholder, the rest the new account. Wherever that falls, every note stays.
    MUTATION: ask for the owner again after the path is built, and drop `_is_another_file` -
    red in both lanes."""
    monkeypatch.setattr(cfg.Config, "CONFIG_FILE", base.parent / "config.json")
    _put(base, cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID, [_note("a1", "old")])
    asked = []

    def owner():
        asked.append(1)
        return cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID if len(asked) <= known else OWNER

    monkeypatch.setattr(cfg, "get_local_admin_scope_id", owner)
    if lane == "change":
        ap.add_note(None, "new")
    else:
        ap.list_notes(None)
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: OWNER)
    assert _contents(OWNER) == (["new", "old"] if lane == "change" else ["old"])


def test_the_merge_never_removes_the_file_in_use(base):
    """Whatever list of strays it is given. MUTATION: drop the check from `_merge` - red."""
    own = _put(base, OWNER, [_note("a1", "A")])
    ap._merge(own, [own, base / "_default" / ".." / OWNER / "notes.json"])
    assert _contents(OWNER) == ["A"]


@pytest.mark.parametrize("raw", [b"{half", b"[]", "folder"])
def test_settings_that_cannot_be_read_name_no_owner(base, monkeypatch, raw):
    """`Config.load` then answers the defaults, and the owner in them is the placeholder: nothing
    is merged or removed. MUTATION: `_placeholder_is_the_owner` answers True - red."""
    config = base.parent / "config.json"
    config.mkdir() if raw == "folder" else config.write_bytes(raw)
    monkeypatch.setattr(cfg.Config, "CONFIG_FILE", config)
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: cfg.LEGACY_LOCAL_ADMIN_SCOPE_ID)
    stray = _put(base, "_default", [_note("a1", "A")])
    assert ap.list_notes(None) == []
    ap.add_note(None, "meanwhile")
    assert _get(stray) == [_note("a1", "A")]
    monkeypatch.setattr(cfg, "get_local_admin_scope_id", lambda: OWNER)
    assert _contents(None) == ["A", "meanwhile"]


def test_a_stray_file_that_vanishes_is_nothing_to_merge(base, monkeypatch):
    """Another process merged it between the two looks. MUTATION: let the error through - red."""
    _put(base, OWNER, [_note("a1", "A")])
    stray = _put(base, "_default", [_note("b1", "B")])
    real = type(stray).samefile

    def gone(self, other):
        if self == stray and stray.exists():
            stray.unlink()
        return real(self, other)

    monkeypatch.setattr(type(stray), "samefile", gone)
    assert _contents(OWNER) == ["A"]


def test_a_change_merges_first(base):
    """An entry that still lies under another name can be changed and deleted by its id.
    MUTATION: drop the merge from `_path_to_change` - red."""
    _put(base, "_default", [_note("a1", "A"), _note("a2", "B")])
    assert ap.set_note_handled(OWNER, "a1") is True
    _put(base, "_default", [_note("a3", "C")])
    assert ap.delete_note(OWNER, "a3") is True
    assert _contents(OWNER) == ["B"]


@pytest.fixture
def held_elsewhere(base):
    """The store's lock file held as another process holds it."""
    filelock = pytest.importorskip("filelock")
    base.mkdir(parents=True, exist_ok=True)
    with filelock.FileLock(str(base / ".planner.lock")):
        yield


def test_a_change_waits_for_another_process(base, held_elsewhere, monkeypatch):
    """MUTATION: `lock_cls = None` in `_store_lock` - red."""
    monkeypatch.setattr(ap, "_LOCK_TIMEOUT_S", 0.1)
    with pytest.raises(ap.PlannerStoreBusy):
        ap.add_note(OWNER, "x")
    assert not (base / OWNER).exists()


def test_a_list_does_not_wait_for_the_merge(base, held_elsewhere):
    """It answers what the owner's file holds and leaves the merge to the next one.
    MUTATION: wait as long as a change does - red."""
    _put(base, OWNER, [_note("a1", "A")])
    stray = _put(base, "_default", [_note("b1", "B")])
    began = time.monotonic()
    assert _contents(OWNER) == ["A"]
    assert time.monotonic() - began < ap._LOCK_TIMEOUT_S / 2
    assert stray.exists()


def test_a_lock_file_that_cannot_be_opened_is_not_called_busy(base):
    """MUTATION: catch OSError as the wait's end - red. The text names no path."""
    pytest.importorskip("filelock")
    (base / ".planner.lock").mkdir(parents=True)
    with pytest.raises(OSError) as refused:
        ap.add_note(OWNER, "x")
    assert not isinstance(refused.value, ap.PlannerStoreBusy)
    assert "could not be opened" in str(refused.value) and str(base) not in str(refused.value)


def test_an_unreadable_todo_file_does_not_hide_the_notes(base):
    """MUTATION: read both lists in one `try` in `collect_existing_task_sources` - red."""
    from vaf.core.thinking_workspace import collect_existing_task_sources
    _put(base, OWNER, b"{half", "todos.json")
    ap.add_note(OWNER, "the note")
    assert "the note" in [s["content"] for s in collect_existing_task_sources(OWNER)]


@pytest.mark.parametrize("change", [
    lambda: ap.set_note_handled(OWNER, "a1"), lambda: ap.delete_note(OWNER, "a1")])
def test_a_change_that_an_old_copy_would_undo_is_refused(base, monkeypatch, change):
    """The other folder keeps its file (read-only, or open on Windows): the next merge would bring
    the note back as it was. Adding goes on, and nothing appears twice.
    MUTATIONS: let `_merge` answer True always; refuse a new entry too - red."""
    stray = _put(base, "_default", [_note("a1", "A")])
    real = type(stray).unlink

    def unlink(self, *args, **kwargs):
        if self == stray:
            raise PermissionError("no")
        return real(self, *args, **kwargs)

    with monkeypatch.context() as kept:
        kept.setattr(type(stray), "unlink", unlink)
        with pytest.raises(ap.PlannerOldCopyLeft, match="nothing was changed") as refused:
            change()
        assert str(base) not in str(refused.value)
        ap.add_note(OWNER, "B")
        assert _contents(OWNER) == ["A", "B"]
    change()
    assert _contents(OWNER) == ["B"] and not stray.exists()
