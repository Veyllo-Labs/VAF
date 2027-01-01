# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A deleted chat can be brought back for a while, and after that it is really gone.

On the real store in a scratch folder: what is moved, who may bring it back, what goes for good
and in which order, and that nothing goes for good because something could not be read. Every test
names the mutation that turns it red. The routes and the message are in test_deleted_chats_web.py."""
import ast
import contextlib
import gzip
import json
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import timing

from vaf.core import deleted_chats, forget_secrets, garbage_collector, main_persistence
from vaf.core import session as session_module
from vaf.core.account_names import account_key
from vaf.core.config import Config, get_local_admin_scope_id
from vaf.core.platform import Platform
from vaf.core.session import SessionManager, get_session_attachments_dir, get_session_workspace_dir

ROOT = Path(__file__).resolve().parents[1]
ALICE = "ab12cd34-0000-4000-8000-0000000000aa"
BOB = "cafe1234-0000-4000-8000-0000000000bb"
CHAT = "green123456"
DAY = 86400.0


class Place:
    """The scratch store, and what a test does with it."""

    def __init__(self, root):
        self.root = root
        self.manager = SessionManager()
        self.cleared = []               # (chat, owner) whose index was asked to go

    def chat(self, sid=CHAT, scope=ALICE, text="the quick brown fox", attach=True, **meta):
        manager = self.manager
        chat = manager.new(name=f"About {sid}", user_scope_id=scope)
        chat.id = sid
        chat.metadata.update(meta)
        chat.add_message("user", text)
        chat.add_message("assistant", "jumped over the lazy dog")
        chat.runtime_state["sidebar_documents"] = [{"name": "a.pdf"}]
        manager.save(chat)
        if attach:
            folder = get_session_attachments_dir(sid, scope or get_local_admin_scope_id())
            (folder / "a.pdf").write_bytes(b"%PDF a")
        return chat

    def file(self, sid=CHAT):
        return self.manager.storage_dir / f"{sid}.json"

    def days(self, value):
        Config.CONFIG_FILE.write_text(json.dumps({deleted_chats.SETTING: value}), encoding="utf-8")

    def rows(self, scope=ALICE):
        return self.manager.list_deleted(scope)

    def folders(self):
        """Every entry, also one that is being removed."""
        return sorted(p for p in (self.manager.storage_dir / "trash").glob("*/*") if p.is_dir())

    def age(self, days, entry=None):
        """Make the entry (the only one without a name) that old."""
        found = [p for p in self.folders() if entry in (None, p.name)]
        assert len(found) == 1
        at = datetime.fromtimestamp(time.time() - days * DAY, timezone.utc)
        target = found[0].with_name(at.strftime("%Y%m%dT%H%M%S%f") + found[0].name[21:])
        return found[0].rename(target)

    def clean_up(self, now=None):
        return deleted_chats.purge(self.manager, now)

    def ran_lately(self):
        """The clean-up has run within the last hours, as it does wherever VAF runs."""
        deleted_chats._write_clock(self.manager, time.time() - 3600, None)

    def attachments(self, sid=CHAT, scope=ALICE):
        folder = self.root / "docs" / "VAF_Projects" / account_key(scope, claim=False) / sid / "attachments"
        return sorted(p.name for p in folder.glob("*")) if folder.is_dir() else None


@pytest.fixture
def place(tmp_path, monkeypatch):
    app, docs = tmp_path / "app", tmp_path / "docs"
    for folder in (app, docs, app / "sessions"):
        folder.mkdir()
    monkeypatch.setattr(Config, "APP_DIR", app)
    monkeypatch.setattr(Config, "CONFIG_FILE", app / "config.json")
    monkeypatch.setattr(Config, "_filelock", None)
    (app / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: docs))
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: app / "sessions")
    monkeypatch.setattr(session_module, "_manager", None)
    monkeypatch.setattr(main_persistence, "store_dir", lambda: app / "main")
    monkeypatch.setattr(deleted_chats, "_deleted_here", {})
    here = Place(tmp_path)
    monkeypatch.setattr("vaf.memory.attachment_rag.clear_session_attachments_or_raise",
                        lambda sid, scope: here.cleared.append((sid, scope)) or 1)
    assert here.manager.storage_dir == app / "sessions"
    return here


# ── deleting and bringing back ────────────────────────────────────────────────

def test_delete_and_bring_back(place):
    """Messages, side panel, attachments and the place in the list. MUTATIONS: unlink the file in
    place of the move; write it anew on the way back (the order changes); remove the attachments
    with every deletion."""
    place.chat("red654321")
    place.chat()
    place.chat("yellow012345")
    for i, sid in enumerate(("yellow012345", CHAT, "red654321")):     # newest first
        os.utime(place.file(sid), (1_700_000_000 - i * 60,) * 2)
    order = [r["id"] for r in place.manager.list(user_scope_id=ALICE)]
    before = place.file().read_bytes()

    assert place.manager.delete(CHAT) is True
    assert CHAT not in [r["id"] for r in place.manager.list(user_scope_id=ALICE)]
    assert not list(place.manager.iter_owned_sessions(ALICE, exclude_session_id="red654321",
                                                      max_files=1, max_candidates=1))[0][0].name.startswith(CHAT)
    assert not [r for r in place.manager.search("quick", user_scope_id=ALICE) if r["session_id"] == CHAT]
    [row] = place.rows()
    assert (row["id"], row["name"], row["message_count"], row["readable"]) == (CHAT, f"About {CHAT}", 2, True)
    kept = datetime.fromisoformat(row["until"]) - datetime.fromisoformat(row["deleted_at"])
    assert kept.days == 30
    assert deleted_chats.recoverable_until(CHAT) == row["until"]
    assert place.attachments() == ["a.pdf"]

    assert place.manager.restore_deleted(row["entry"], ALICE) == CHAT
    assert place.file().read_bytes() == before
    assert [r["id"] for r in place.manager.list(user_scope_id=ALICE)] == order
    assert place.attachments() == ["a.pdf"] and place.rows() == [] and place.folders() == []
    back = place.manager.load(CHAT)
    assert back.runtime_state["sidebar_documents"] == [{"name": "a.pdf"}]
    assert deleted_chats.recoverable_until(CHAT) is None


def test_every_reader_of_the_store_ignores_the_deleted_ones(place):
    """A deleted chat must not reach a list, a search or the agent's hints. Whoever reads the
    store reads its top level or the archive. MUTATION: glob recursively in `iter_owned_sessions`
    or anywhere else in vaf/ that names the sessions folder."""
    place.chat()
    place.manager.delete(CHAT)
    manager = place.manager
    assert manager.list() == [] and manager.list_owned(user_scope_id=ALICE) == []
    assert manager.list_archived(ALICE) == [] and manager.search_archived("quick", ALICE) == []
    assert manager.list_ui(user_scope_id=ALICE) == [] and manager.newest_web_chat(ALICE) is None
    deep = []
    for path in (ROOT / "vaf").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "storage_dir" not in source and "default_sessions_dir" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                arg = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else ""
                where = ast.unparse(node.func.value)
                if ("storage_dir" in where or "sessions_dir" in where) and (
                        node.func.attr == "rglob" or "**" in str(arg)):
                    deep.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert deep == []


def test_it_goes_to_its_owner_and_not_to_who_deleted_it(place):
    """MUTATION: file the chat under the machine owner, or under the caller."""
    place.chat(scope=BOB)
    place.manager.delete(CHAT)                  # an administrator's delete names no account
    assert place.rows(get_local_admin_scope_id()) == [] and place.rows(ALICE) == []
    assert [r["id"] for r in place.rows(BOB)] == [CHAT]


def test_deleted_chats_are_private(place):
    """Nobody sees, brings back or removes another account's entry, and the answer is that of a
    missing one. MUTATIONS: look in every account's folder for the entry in `_own`; drop
    `_is_of`."""
    place.chat(scope=BOB)
    place.chat("red654321", scope=None)         # the machine owner's
    place.manager.delete(CHAT)
    place.manager.delete("red654321")
    [theirs] = place.rows(BOB)
    owner = get_local_admin_scope_id()
    for other in (ALICE, owner, None):
        assert theirs["entry"] not in [r["entry"] for r in place.rows(other)]
        assert place.manager.restore_deleted(theirs["entry"], other) is None
        assert place.manager.restore_deleted("20270101T000000000000Z-abcdef", other) is None
        assert place.manager.delete_deleted(theirs["entry"], other) == 0
    assert [r["id"] for r in place.rows(None)] == ["red654321"] == [r["id"] for r in place.rows(owner)]
    # A copy in the wrong folder is nobody's: the owner is read from inside.
    stray = place.manager.storage_dir / "trash" / ALICE / theirs["entry"]
    stray.mkdir(parents=True)
    source = place.manager.storage_dir / "trash" / BOB / theirs["entry"] / f"{CHAT}.json"
    (stray / f"{CHAT}.json").write_bytes(source.read_bytes())
    assert place.rows(ALICE) == [] and place.manager.restore_deleted(theirs["entry"], ALICE) is None
    assert place.manager.delete_deleted(None, ALICE) == 0 and source.exists()
    stray = place.manager.archive_dir(ALICE)
    stray.mkdir(parents=True)
    (stray / f"{CHAT}.json").write_bytes(source.read_bytes())
    assert place.manager.restore_archived(CHAT, ALICE) is None and not place.file().exists()


def test_a_taken_id_gets_a_new_one(place):
    """MUTATIONS: `os.replace` in `_place`; restore without asking for the legacy name."""
    first = place.chat(text="the first")
    place.manager.delete(CHAT)
    [row] = place.rows()
    place.chat(text="written since", attach=False)
    since = place.file().read_bytes()

    back = place.manager.restore_deleted(row["entry"], ALICE)
    assert back != CHAT and place.file().read_bytes() == since
    chat = place.manager.load(back)
    assert (chat.name, chat.messages[0].content) == (first.name, "the first")
    assert chat.metadata["user_scope_id"] == ALICE
    assert sorted(r["id"] for r in place.manager.list(user_scope_id=ALICE)) == sorted([back, CHAT])

    place.manager.delete(CHAT)
    [row] = place.rows()
    import gzip
    record = json.loads(json.dumps(first.to_dict()))
    with gzip.open(place.file().with_name(f"{CHAT}.json.gz"), "wt", encoding="utf-8") as f:
        json.dump(record, f)
    assert place.manager.restore_deleted(row["entry"], ALICE) not in (CHAT, back)


def test_a_messengers_chat_under_a_new_id_is_an_ordinary_one(place):
    """The messenger writes into the chat that has the id now; with its mark left, the older one
    would be on no list. MUTATION: keep `source` in `_under_a_new_id`."""
    sid = "telegram_4917"
    place.chat(sid, source="telegram", telegram_chat_id="4917", attach=False)
    place.manager.delete(sid)
    place.chat(sid, source="telegram", attach=False)
    [row] = place.rows()
    back = place.manager.restore_deleted(row["entry"], ALICE)
    assert back in [r["id"] for r in place.manager.list_conversations(ALICE)]


@pytest.mark.parametrize("links", [True, False])
def test_two_at_once_never_overwrite(place, monkeypatch, links):
    """A chat written in the same moment wins its name. MUTATIONS: `os.replace` in `_place`; take
    the name without O_EXCL where there are no links."""
    if not links:
        monkeypatch.setattr(deleted_chats.os, "link", _no_links)
    source = place.root / "a.json"
    target = place.root / "b.json"
    source.write_text("deleted", encoding="utf-8")
    target.write_text("written since", encoding="utf-8")
    assert deleted_chats._place(source, target) is False
    assert target.read_text(encoding="utf-8") == "written since" and source.exists()


def _no_links(*_a, **_k):
    raise OSError(95, "not supported")


def test_without_hard_links(place, monkeypatch):
    """MUTATION: drop the branch without links in `_place`; replace without taking the name."""
    monkeypatch.setattr(deleted_chats.os, "link", _no_links)
    place.chat()
    before = place.file().read_bytes()
    place.manager.delete(CHAT)
    assert place.manager.restore_deleted(place.rows()[0]["entry"], ALICE) == CHAT
    assert place.file().read_bytes() == before
    place.manager.delete(CHAT)
    place.chat(text="since", attach=False)
    since = place.file().read_bytes()
    assert place.manager.restore_deleted(place.rows()[0]["entry"], ALICE) != CHAT
    assert place.file().read_bytes() == since


def test_an_archived_chat_comes_back_and_a_deleted_one_of_the_archive_too(place):
    """MUTATIONS: unlink in `delete_archived`; take the archive's owner from the caller alone in
    `restore_archived`."""
    place.chat()
    before = place.file().read_bytes()
    place.manager.archive(CHAT)
    assert place.manager.restore_archived(CHAT, BOB) is None
    assert place.manager.restore_archived("../x", ALICE) is None
    assert place.manager.restore_archived(CHAT, ALICE) == CHAT
    assert place.file().read_bytes() == before and place.manager.list_archived(ALICE) == []

    place.manager.archive(CHAT)
    assert place.manager.delete_archived(CHAT, BOB) is False
    assert place.manager.delete_archived(CHAT, ALICE) is True
    assert place.manager.list_archived(ALICE) == []
    [row] = place.rows()
    assert place.manager.restore_deleted(row["entry"], ALICE) == CHAT
    place.manager.archive(CHAT)
    assert place.manager.delete_archived(CHAT, ALICE, for_good=True) is True
    assert place.rows() == [] and place.folders() == [] and place.attachments() is None

    place.chat()
    place.manager.archive(CHAT)
    place.chat(text="since", attach=False)
    back = place.manager.restore_archived(CHAT, ALICE)
    assert back not in (None, CHAT) and place.manager.list_archived(ALICE) == []


def test_the_folders_title_goes_with_the_way_back(place):
    """Deleted, the folder is called like the chat; back in the list the chat's own title says it,
    also after a rename. MUTATION: drop `_unlabel`; remove a name the person gave."""
    place.chat()
    folder = get_session_workspace_dir(CHAT, user_scope_id=ALICE)
    place.manager.delete(CHAT)
    assert session_module.read_workspace_label(folder) == f"About {CHAT}"
    place.manager.restore_deleted(place.rows()[0]["entry"], ALICE)
    assert session_module.read_workspace_label(folder) is None
    session_module.write_workspace_label(folder, "Taxes")
    place.manager.delete(CHAT)
    place.manager.restore_deleted(place.rows()[0]["entry"], ALICE)
    assert session_module.read_workspace_label(folder) == "Taxes"


def test_the_longest_id_and_the_old_compressed_file(place):
    """The time stands in a folder's name, so an id of any length fits and the file keeps the name
    every reader checks. MUTATION: put the time in front of the file's own name."""
    import gzip
    long_id = "whatsapp_" + "a" * 241
    place.chat(long_id, attach=False)
    assert place.manager.delete(long_id) is True
    assert place.manager.restore_deleted(place.rows()[0]["entry"], ALICE) == long_id
    place.file(long_id).unlink()
    chat = place.chat(attach=False)
    old = place.file().with_name(f"{CHAT}.json.gz")
    with gzip.open(old, "wt", encoding="utf-8") as f:
        json.dump(chat.to_dict(), f)
    place.file().unlink()
    place.manager.delete(CHAT)
    assert place.manager.restore_deleted(place.rows()[0]["entry"], ALICE) == CHAT
    assert old.exists() and not place.file().exists()


# ── a turn that is still running ──────────────────────────────────────────────

@pytest.mark.parametrize("how", ["delete", "archive", "for good"])
def test_the_store_says_that_a_chat_was_deleted_meanwhile(place, how):
    """MUTATIONS: drop `note` in one of the ways; compare without the time."""
    place.chat()
    asked = time.time() - 5
    assert place.manager.deleted_after(CHAT, asked) is False
    {"delete": lambda: place.manager.delete(CHAT), "archive": lambda: place.manager.archive(CHAT),
     "for good": lambda: place.manager.delete(CHAT, for_good=True)}[how]()
    assert place.manager.deleted_after(CHAT, asked) is True
    assert place.manager.deleted_after(CHAT, time.time() + 1) is False, "a message written since"
    assert place.manager.deleted_after("red654321", asked) is False
    for nothing in (None, 0, "x"):
        assert place.manager.deleted_after(CHAT, nothing) is False
    if how == "delete":
        deleted_chats._deleted_here.clear()     # another process: the entry's time says it
        assert place.manager.deleted_after(CHAT, asked) is True
        place.manager.restore_deleted(place.rows()[0]["entry"], ALICE)
        assert place.manager.deleted_after(CHAT, asked) is False, "it is back"


def test_a_clean_up_later_says_nothing_about_a_turn_now(place):
    """A messenger chat is deleted, goes on under its id, and a month later its old copy is removed
    while the new one is answered: that answer is stored. MUTATION: `note` in `purge` or in
    `delete_deleted`."""
    place.chat()
    place.manager.delete(CHAT)
    place.age(31)
    deleted_chats._deleted_here.clear()
    place.chat(attach=False)
    asked = time.time() - 5
    place.ran_lately()
    assert place.clean_up() == 1
    assert place.manager.deleted_after(CHAT, asked) is False


def test_a_copy_deleted_from_the_archive_says_nothing_about_the_list(place):
    """Neither in this process nor in another one. MUTATIONS: note the time of that deletion;
    do not look for the entry's mark."""
    place.chat()
    place.manager.archive(CHAT)
    asked = time.time()
    place.manager.delete_archived(CHAT, ALICE)
    assert place.manager.deleted_after(CHAT, asked) is False
    assert deleted_chats.recoverable_until(CHAT), "and it can come back"
    deleted_chats._deleted_here.clear()
    assert place.manager.deleted_after(CHAT, asked) is False


@pytest.mark.parametrize("process", ["this one", "another"])
def test_a_newer_chat_of_the_id_does_not_get_the_old_answer(place, process):
    """A tool that fills the side panel writes a chat without one word. MUTATION: say no while a
    file has the id."""
    place.chat()
    asked = time.time() - 5
    place.manager.delete(CHAT)
    place.manager.save(place.manager.load_or_new(CHAT, user_scope_id=ALICE, repoint=False))
    if process == "another":
        deleted_chats._deleted_here.clear()
    assert place.manager.deleted_after(CHAT, asked) is True
    assert place.manager.deleted_after(CHAT, time.time() + 1) is False, "what is asked in the new one"


def test_an_entry_with_a_time_ahead_still_says_that_the_chat_was_deleted(place):
    """After a clock that was ahead every new entry gets that time (`_now_name`). In another process
    the folder's own time says when it was. MUTATION: compare with the entry's time alone."""
    place.chat()
    deleted_chats._write_clock(place.manager, time.time() + 3600, None)
    asked = time.time() - 5
    place.manager.delete(CHAT)
    deleted_chats._deleted_here.clear()
    assert place.manager.deleted_after(CHAT, asked) is True


def test_a_removal_waits_for_a_save_that_runs(place):
    """MUTATION: drop `_not_while_saving` in `delete`."""
    place.chat()
    lock = session_module._append_lock(CHAT)
    lock.acquire()
    done = threading.Event()
    worker = threading.Thread(target=lambda: (place.manager.delete(CHAT), done.set()), daemon=True)
    worker.start()
    assert not done.wait(0.3)
    session = place.manager.load(CHAT, repoint=False)
    place.manager.save(session)                 # the turn's own
    lock.release()
    assert done.wait(10)
    assert not place.file().exists()


# ── for good ──────────────────────────────────────────────────────────────────

def _memory(place, sid=CHAT):
    folder = place.root / "app" / "main" / "sessions" / sid
    folder.mkdir(parents=True)
    (folder / "intent.md").write_text("goal", encoding="utf-8")
    return folder


@pytest.mark.parametrize("way", ["entry", "all", "at once", "off"])
def test_for_good(place, way):
    """Neither the chat nor its attachments nor their index nor its working memory; what the agent
    made stays. MUTATIONS: skip `_clear_attachments`; skip `_clear_index`; skip `_clear_memory`;
    remove the whole folder."""
    place.chat()
    made = get_session_workspace_dir(CHAT, user_scope_id=ALICE) / "report.docx"
    made.write_bytes(b"made")
    memory = _memory(place)
    if way == "off":
        place.days(0)
    place.manager.delete(CHAT, for_good=way == "at once")
    if way in ("entry", "all"):
        assert place.attachments() == ["a.pdf"] and memory.exists() and not place.cleared
        assert place.manager.delete_deleted(place.rows()[0]["entry"] if way == "entry" else None, ALICE) == 1
    assert place.rows() == [] and place.folders() == [] and not place.file().exists()
    assert place.attachments() is None and made.read_bytes() == b"made" and not memory.exists()
    assert place.cleared == [(CHAT, ALICE)]
    if way in ("at once", "off"):
        assert deleted_chats.recoverable_until(CHAT) is None


def test_a_folder_with_nothing_else_goes_too(place):
    """MUTATION: leave the empty folder."""
    place.chat()
    place.manager.delete(CHAT, for_good=True)
    assert get_session_workspace_dir(CHAT, user_scope_id=ALICE) is None


LONG = "email_alice_someone.with.a.long.name@example.com_"


@pytest.mark.parametrize("where", ["list", "archive", "deleted", "unreadable"])
def test_attachments_stay_while_another_chat_has_the_folder(place, where):
    """Old chats whose ids begin alike share one folder. MUTATIONS: leave out the archive, the
    deleted ones, or the unreadable ones in `_Others`."""
    one, other = LONG + "one", LONG + "two"
    for sid in (one, other):
        chat = place.chat(sid, attach=False)
        record = json.loads(json.dumps(chat.to_dict()))
        record["metadata"].pop("folder_rule", None)         # stored before the folders' new names
        place.file(sid).write_text(json.dumps(record), encoding="utf-8")
    folder = get_session_attachments_dir(one, ALICE)
    assert folder == get_session_attachments_dir(other, ALICE), "PRECONDITION"
    (folder / "a.pdf").write_bytes(b"%PDF")
    if where == "archive":
        place.manager.archive(other)
    elif where == "deleted":
        place.manager.delete(other)
    elif where == "unreadable":
        place.file(other).write_text("{broken", encoding="utf-8")
    place.manager.delete(one, for_good=True)
    assert (folder / "a.pdf").exists() and not place.file(one).exists()
    if where == "list":
        place.manager.delete(other, for_good=True)
        assert not folder.exists(), "the last of them takes it along"


def test_another_accounts_chat_of_the_same_folder_name_is_no_reason(place):
    """MUTATION: compare the folder's name alone in `_Others.use`."""
    place.chat("web-default-ab", scope=ALICE)
    other = place.chat("web-default-ab.", scope=BOB, attach=False)
    record = other.to_dict()
    record["metadata"].pop("folder_rule", None)
    place.file("web-default-ab.").write_text(json.dumps(record), encoding="utf-8")
    place.manager.delete("web-default-ab", for_good=True)
    assert place.attachments("web-default-ab") is None


def test_a_chat_under_a_new_id_keeps_its_attachments(place):
    """They lie in the folder of its earlier id, which the chat of that id leaves behind. MUTATION:
    drop `EARLIER_FOLDERS` in `_Others.use`, or in `_clear_outside`."""
    place.chat()
    place.manager.delete(CHAT)
    place.chat(attach=False)
    back = place.manager.restore_deleted(place.rows()[0]["entry"], ALICE)
    place.manager.delete(CHAT, for_good=True)
    assert place.attachments() == ["a.pdf"]
    place.manager.delete(back, for_good=True)
    assert place.attachments() is None


@pytest.mark.parametrize("why", ["undecided", "unreadable", "link"])
def test_what_cannot_be_told_stays_and_is_said(place, monkeypatch, caplog, why):
    """Then only the chat goes. MUTATIONS: take the short name while the folder is undecided; let
    `_clear_outside` go on without a record; follow a link."""
    place.chat()
    folder = get_session_workspace_dir(CHAT, user_scope_id=ALICE)
    place.manager.delete(CHAT)
    if why == "undecided":
        from vaf.core import account_names

        def nobody_knows(*_a, **_k):
            raise account_names.AccountFolderUndecided("later")
        monkeypatch.setattr(account_names, "account_key", nobody_knows)
    elif why == "unreadable":
        next(place.folders()[0].glob("*.json")).write_text("{broken", encoding="utf-8")
    else:
        elsewhere = place.root / "elsewhere"
        folder.rename(elsewhere)
        folder.symlink_to(elsewhere, target_is_directory=True)
    with caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        assert place.manager.delete_deleted(place.rows()[0]["entry"], ALICE) == 1
    assert place.folders() == [] and (folder / "attachments" / "a.pdf").exists()
    assert "this stays" in caplog.text and str(place.root) not in caplog.text
    assert {"undecided": "cannot say now which folder", "unreadable": "cannot be read",
            "link": "is a link"}[why] in caplog.text


def test_without_the_database_the_rest_goes(place, monkeypatch, caplog):
    """And it is asked once, not once per chat. MUTATIONS: let the error through; ask for each."""
    asked = []

    def away(sid, scope):
        asked.append(sid)
        raise ConnectionRefusedError("no database")
    monkeypatch.setattr("vaf.memory.attachment_rag.clear_session_attachments_or_raise", away)
    for sid in (CHAT, "red654321"):
        place.chat(sid)
        place.manager.delete(sid)
    with caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        assert place.manager.delete_deleted(None, ALICE) == 2
    assert place.folders() == [] and place.attachments() is None and len(asked) == 1
    assert "expires by itself" in caplog.text


def test_a_cleanup_does_not_fill_the_trash(place):
    """Old thinking runs, and empty chats whoever removes them. MUTATION: drop `for_good` at the
    thinking runs, or the untouched chat's own way in `delete`."""
    place.chat("thinking_ab12cd34_1", source="thinking", attach=False)
    record = json.loads(json.dumps(place.manager.load("thinking_ab12cd34_1").to_dict()))
    record["updated_at"] = "2020-01-01T00:00:00"
    place.file("thinking_ab12cd34_1").write_text(json.dumps(record), encoding="utf-8")
    garbage_collector.GarbageCollector()._clean_old_thinking_sessions({})
    empty = place.manager.new(name="x", user_scope_id=ALICE)
    place.manager.save(empty)
    assert place.manager.cleanup_empty() == 1
    empty = place.manager.new(name="x", user_scope_id=ALICE)
    place.manager.save(empty)
    assert place.manager.delete(empty.id) is True
    assert list(place.manager.storage_dir.glob("*.json")) == [] and place.folders() == []


# ── the time ──────────────────────────────────────────────────────────────────

def test_the_time_is_kept(place, monkeypatch):
    """Over, the chat is not offered even before the clean-up, and the next clean-up removes it, with
    the log collector switched off too. MUTATIONS: start the collector only when enabled; list
    what is expired."""
    Config.CONFIG_FILE.write_text(json.dumps({"gc_enabled": False}), encoding="utf-8")
    place.chat("red654321")
    place.chat()
    place.manager.delete("red654321")
    young = place.folders()[0].name
    place.manager.delete(CHAT)
    place.age(29.9, next(p.name for p in place.folders() if p.name != young))
    assert len(place.rows()) == 2
    old = place.age(30.1, next(p.name for p in place.folders() if p.name != young))
    assert [r["entry"] for r in place.rows()] == [young]
    assert place.manager.restore_deleted(old.name, ALICE) is None
    place.ran_lately()
    collector, ran = garbage_collector.GarbageCollector(), threading.Event()
    monkeypatch.setattr(collector, "_schedule_next", ran.set)
    collector.start()
    assert ran.wait(20)
    assert [p.name for p in place.folders()] == [young]
    assert place.attachments() is None and place.attachments("red654321") == ["a.pdf"]


@pytest.mark.parametrize("value", ["soon", None, -1, 0.5, True, [], {"days": 0}, float("nan"), False, "-3"])
def test_an_unreadable_setting_removes_nothing(place, value):
    """MUTATIONS: read such a value as 0, or as 30 in the clean-up."""
    place.days(value)
    place.chat()
    place.manager.delete(CHAT)
    place.age(400)
    place.ran_lately()
    assert place.clean_up() == 0 and len(place.folders()) == 1
    assert len(place.rows()) == 1 and deleted_chats.shown_days() == 30


def test_settings_that_cannot_be_read_remove_nothing(place):
    """MUTATION: read the setting with `Config.get`, which answers the default then."""
    place.chat()
    Config.CONFIG_FILE.write_text("{broken", encoding="utf-8")
    place.manager.delete(CHAT)
    place.age(400)
    place.ran_lately()
    assert place.clean_up() == 0 and len(place.folders()) == 1


@pytest.mark.parametrize("value,days", [(0, 0), (1, 1), ("7", 7), (30.0, 30), (365, 365), (99999, 365),
                                        ("00000000030", 30), ("0000000000000", 0), ("9" * 40, 365)])
def test_a_readable_setting(place, value, days):
    """MUTATION: cut a long text before its leading zeros are gone."""
    place.days(value)
    assert deleted_chats.keep_days() == days


def test_a_chat_that_cannot_be_read_is_kept(place, caplog):
    """Deleted while it cannot be read, it waits for its owner; too old and unreadable, it stays
    until it can be read or its person removes it. MUTATIONS: unlink it in `delete`; remove it
    in `purge`; do not look for its owner again."""
    chat = place.chat()
    whole = place.file().read_bytes()
    place.file().write_text("{broken", encoding="utf-8")
    assert place.manager.delete(CHAT) is True and not place.file().exists()
    [entry] = place.folders()
    assert entry.parent.name == "_unreadable" and place.rows() == []
    (entry / f"{CHAT}.json").write_bytes(whole)
    place.ran_lately()
    place.clean_up()
    [row] = place.rows()
    assert (row["entry"][:21], row["name"]) == (entry.name[:21], chat.name)

    old = place.age(40)
    (old / f"{CHAT}.json").write_text("{broken", encoding="utf-8")
    with caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        assert place.clean_up() == 0
    assert "cannot be read" in caplog.text and place.attachments() == ["a.pdf"]
    [row] = place.rows()
    assert row["readable"] is False and row["name"] == CHAT
    assert row["until"] is None, "nobody can say when it goes"
    assert [deleted_chats.count_over(place.manager, d) for d in (10, 0)] == [0, 1]
    with pytest.raises(deleted_chats.DeletedChatError):
        place.manager.restore_deleted(row["entry"], ALICE)
    assert place.manager.delete_deleted(row["entry"], ALICE) == 1 and place.folders() == []


@pytest.mark.parametrize("turn", [1, 2, 3])
def test_a_longer_time_saved_while_the_clean_up_runs_counts(place, monkeypatch, turn):
    """An administrator saves 365 days just before the clean-up gets the lock for the `turn`-th
    time (first for itself, then for each chat). MUTATION: read the days once for all chats."""
    for sid in (CHAT, "red654321"):
        place.chat(sid)
        place.manager.delete(sid)
    for folder in place.folders():
        place.age(10, folder.name)
    place.days(7)
    place.ran_lately()
    real, taken = deleted_chats._lock, []

    def lock(manager):
        taken.append(1)
        if len(taken) == turn:
            place.days(365)
        return real(manager)

    monkeypatch.setattr(deleted_chats, "_lock", lock)
    assert place.clean_up() == max(0, turn - 2)
    assert len(place.rows()) == 4 - max(2, turn)


def test_a_shorter_time_saved_before_the_clean_up_gets_the_lock_stays(place, monkeypatch):
    """The clean-up writes down which time counts, and not the one from before the save. MUTATION:
    read the days before the lock."""
    deleted_chats._write_clock(place.manager, time.time() - 3600, None, 365)
    place.days(365)
    real, taken = deleted_chats._lock, []

    def lock(manager, **kwargs):
        taken.append(1)
        if len(taken) == 1:
            place.days(30)
            assert deleted_chats._saved_days_count(manager, 2)
        return real(manager, **kwargs)

    monkeypatch.setattr(deleted_chats, "_lock", lock)
    place.clean_up()
    assert deleted_chats.keep_days(place.manager) == 30


def test_a_clock_far_ahead_removes_nothing(place):
    """A year ahead every chat is too old. The clean-up waits for a day on the same clock: a machine
    that was off for weeks looks alike and only waits. MUTATIONS: drop `_clock_holds`; accept the
    new time at once; never accept it."""
    now = time.time()
    place.ran_lately()
    place.chat()
    place.manager.delete(CHAT)
    ahead = now + 365 * DAY
    assert place.clean_up(ahead) == 0 and place.clean_up(ahead + DAY / 2) == 0
    assert place.clean_up(now + 60) == 0 and len(place.rows()) == 1, "the clock is right again"
    assert place.clean_up(ahead) == 0, "and its next jump counts anew"
    assert place.clean_up(ahead + DAY) == 1


def test_a_clock_set_back(place, monkeypatch):
    """A chat deleted while the clock is in the past does not become too old when the clock is
    right again, and one deleted while it was ahead gets the right time. MUTATIONS: take
    `time.time()` alone in `_now_name`; leave a time in the future."""
    now = time.time()
    place.ran_lately()
    place.chat()
    with monkeypatch.context() as m:
        m.setattr(deleted_chats.time, "time", lambda: now - 20 * 365 * DAY)
        place.manager.delete(CHAT)
        assert place.clean_up() == 0
    assert len(place.rows()) == 1 and place.clean_up(now + 60) == 0 and len(place.rows()) == 1
    place.age(-900)
    assert place.clean_up(now + 120) == 0
    [row] = place.rows()
    assert row["deleted_at"] == deleted_chats._iso(now + 120)


@pytest.mark.parametrize("text", [None, "", "{broken", '{"format": "x"}', "[]"])
def test_a_lost_note_of_the_clock_only_waits(place, text):
    """MUTATION: believe the clock when nothing says what it was."""
    place.chat()
    place.manager.delete(CHAT)
    place.age(40)
    if text is not None:
        deleted_chats._clock_path(place.manager).write_text(text, encoding="utf-8")
    now = time.time()
    assert place.clean_up(now) == 0
    assert place.clean_up(now + DAY) == 1


def test_shortening_empties(place):
    """At once, and the number is known before. MUTATIONS: take the key out of `Config.save`'s
    list; count by another rule than the clean-up's."""
    place.ran_lately()
    for sid, days in (("red654321", 20), (CHAT, 3)):
        place.chat(sid)
        place.manager.delete(sid)
        place.age(days, next(p.name for p in place.folders() if (p / f"{sid}.json").exists()))
    count = deleted_chats.count_over
    assert [count(place.manager, d) for d in (30, 10, 1, 0)] == [0, 1, 2, 2]

    def saved(days):
        before = set(threading.enumerate())
        Config.set(deleted_chats.SETTING, days)
        for thread in set(threading.enumerate()) - before:
            if thread.name == "deleted-chats-purge":
                thread.join(30)
    saved(60)
    assert len(place.folders()) == 2
    saved(10)
    assert [r["id"] for r in place.rows()] == [CHAT]
    saved(0)
    assert place.folders() == [] and place.rows() == []


def test_off_empties_what_cannot_be_read_as_well(place):
    """It is the administrator's word, whatever the clock says. MUTATION: ask the clock first."""
    place.chat()
    place.manager.delete(CHAT)
    next(place.folders()[0].glob("*.json")).write_text("{broken", encoding="utf-8")
    deleted_chats._write_clock(place.manager, time.time() - 400 * DAY, None)
    place.days(0)
    assert place.rows() == [] and place.manager.restore_deleted(place.folders()[0].name, ALICE) is None
    assert place.clean_up() == 1 and place.folders() == []


@pytest.mark.parametrize("by", ["the page", "a command"])
def test_a_shorter_time_nobody_saved_waits(place, caplog, by):
    """Settings that broke are written anew with 30 days, and the clean-up goes on with the 365 an
    administrator saved, and so do the list, the way back, every date and what the settings page
    shows. Saving 30 there is their word, although the file says 30 already. MUTATIONS: go by the
    settings alone in `keep_days`; do not keep the saved days; drop `_days_said_again` in one of the
    two ways to save."""
    place.chat()
    place.manager.delete(CHAT)
    place.age(100)
    place.ran_lately()
    place.days(365)
    assert place.clean_up() == 0
    place.days(30)
    with caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        assert place.clean_up() == 0
    assert "no administrator saved" in caplog.text and len(place.folders()) == 1
    [row] = place.rows()
    gone, until = (datetime.fromisoformat(row[k]) for k in ("deleted_at", "until"))
    assert (until - gone).days == 365 and deleted_chats.shown_days() == 365
    shown = Config.config_for_user(Config.load(), None, "admin")
    assert shown[deleted_chats.SETTING] == 365
    # Another setting saved from that page keeps the chat; the number itself is their word.
    with saves() as done:
        Config.apply_settings_save({**shown, "n_ctx": 4096}, user_scope_id=None, is_admin=True)
    done()
    assert deleted_chats.shown_days() == 365 and len(place.folders()) == 1
    place.days(30)
    if by == "the page":
        with saves() as done:
            Config.apply_settings_save({deleted_chats.SETTING: 30}, user_scope_id=BOB, is_admin=False)
        done()
        assert deleted_chats.shown_days() == 365, "no administrator"
    assert place.manager.restore_deleted(row["entry"], ALICE) == CHAT
    place.manager.delete(CHAT)
    place.age(100)
    with saves() as done:
        if by == "the page":
            Config.apply_settings_save({deleted_chats.SETTING: 30}, user_scope_id=None, is_admin=True)
        else:
            Config.set(deleted_chats.SETTING, 30)
    done()
    assert deleted_chats.shown_days() == 30 and place.folders() == []


@contextlib.contextmanager
def saves():
    """What a save in here starts; the function given waits for its end."""
    before = set(threading.enumerate())
    yield lambda: [t.join(30) for t in set(threading.enumerate()) - before
                   if t.name == "deleted-chats-purge"]


def test_of_two_saves_the_later_one_counts(place, monkeypatch):
    """Whichever gets the lock last, and without it nothing is noted until it is there. MUTATIONS:
    note the number of the save that asks; note it without the lock."""
    real, free = deleted_chats._lock, [False]

    @contextlib.contextmanager
    def lock(manager, timeout=30):
        if not free[0] and timeout == 2:
            yield False
            return
        while not free[0]:
            time.sleep(0.01)
        with real(manager, timeout) as held:
            yield held
    monkeypatch.setattr(deleted_chats, "_lock", lock)
    try:
        with saves() as done:
            Config.set(deleted_chats.SETTING, 365)
            Config.set(deleted_chats.SETTING, 7)
            assert deleted_chats._read_clock(place.manager) == (None, None, None)
    finally:
        free[0] = True
    done()
    assert deleted_chats._read_clock(place.manager)[2] == 7 == deleted_chats.keep_days()


def test_chats_that_name_nobody_go_by_their_number(place):
    """For an administrator: a number, and one step that removes those alone. MUTATIONS: leave out
    the question whether it can be read; take every unreadable entry, also one in its person's list."""
    place.chat()
    place.manager.delete(CHAT)
    for sid in ("red654321", "yellow012345"):
        place.chat(sid)
        whole = place.file(sid).read_bytes()
        place.file(sid).write_text("{broken", encoding="utf-8")
        place.manager.delete(sid)
        assert deleted_chats.recoverable_until(sid) is None and deleted_chats.kept_unreadable(sid)
    [own] = [p for p in place.folders() if (p / f"{CHAT}.json").exists()]
    (own / f"{CHAT}.json").write_text("{broken", encoding="utf-8")      # on its person's list
    [back] = [p for p in place.folders() if (p / "yellow012345.json").exists()]
    (back / "yellow012345.json").write_bytes(whole)     # can be read again: it has an owner
    assert len(deleted_chats.unreadable(place.manager)) == 1
    assert deleted_chats.delete_unreadable(place.manager) == 1
    assert deleted_chats.unreadable(place.manager) == [] and len(place.folders()) == 2 and own.exists()
    assert place.attachments("red654321") == ["a.pdf"], "nobody knows whose it was"


def test_without_the_key_nothing_unreadable_is_removed(place, monkeypatch):
    """They can be read again with it. MUTATION: remove them without asking for the key."""
    from vaf.core import data_files
    place.chat()
    if not data_files.is_encrypted(place.file().read_bytes()):
        place.file().write_bytes(data_files.FILE_MAGIC + b"sealed")
    with monkeypatch.context() as m:
        def missing(*_a, **_k):
            raise RuntimeError("the key ring is locked")
        m.setattr(data_files, "_key", missing)
        place.manager.delete(CHAT)
        assert len(deleted_chats.unreadable(place.manager)) == 1
        with pytest.raises(deleted_chats.DeletedChatError, match="key"):
            deleted_chats.delete_unreadable(place.manager)
    assert len(place.folders()) == 1


# ── one at a time, and what the disk refuses ──────────────────────────────────

@pytest.mark.parametrize("where", ["deleted", "archive"])
def test_a_turn_that_found_no_chat_does_not_write_over_the_one_that_comes_back(place, where):
    """A writer holds the chat's lock from its load to its save. Bringing back waits for it, and the
    chat then gets another id. MUTATION: take the lock of the deleted chats alone in `_coming_back`."""
    place.chat(text="the old words", attach=False)
    if where == "archive":
        place.manager.archive(CHAT)
        def back(): return place.manager.restore_archived(CHAT, ALICE)
    else:
        place.manager.delete(CHAT)
        [row] = place.rows()
        def back(): return place.manager.restore_deleted(row["entry"], ALICE)
    came = []
    with session_module._append_lock(CHAT):
        assert not place.file().exists()                    # the writer's load
        worker = threading.Thread(target=lambda: came.append(back()), daemon=True)
        worker.start()
        timing.settle(0.3)
        assert not came and not place.file().exists()       # nothing came back in between
        place.chat(text="the new words", attach=False)      # its save
    worker.join(20)
    [new] = came
    said = {sid: place.manager.load(sid, restore_state=False, repoint=False).messages[0].content
            for sid in (CHAT, new)}
    assert new != CHAT and said == {CHAT: "the new words", new: "the old words"}


def test_who_brings_back_does_not_wait_for_ever(place):
    """Nothing changed, and the same step works a moment later. MUTATION: go on without the lock."""
    place.chat()
    place.manager.delete(CHAT)
    place.chat("red654321")
    place.manager.archive("red654321")
    [row] = place.rows()
    for sid, back in ((CHAT, lambda: place.manager.restore_deleted(row["entry"], ALICE)),
                      ("red654321", lambda: place.manager.restore_archived("red654321", ALICE))):
        with session_module._append_lock(sid):
            with pytest.raises(deleted_chats.DeletedChatError, match="Try again"):
                back()
            assert not place.file(sid).exists()
        assert back() == sid


@pytest.mark.parametrize("packed", [False, True], ids=["plain", "from before, compressed"])
def test_an_older_chat_of_the_archive_stays_beside_the_newer(place, packed):
    """A messenger chat is archived, goes on under its id and is archived again: both are in the
    archive and searched, with their attachments, and both come back. MUTATIONS: drop `give_way`; do
    not unlink the old file; strip nothing off the older one."""
    place.chat(text="the first part", source="telegram", telegram_chat_id="77")
    assert place.manager.archive(CHAT)
    if packed:
        [old] = place.manager.archive_dir(ALICE).glob("*.json")
        data = place.manager._read_session_file(old)
        old.with_name(f"{CHAT}.json.gz").write_bytes(gzip.compress(json.dumps(data).encode("utf-8")))
        old.unlink()
    place.chat(text="the second part", attach=False)
    assert place.manager.archive(CHAT)
    rows = place.manager.list_archived(ALICE)
    assert len(rows) == 2 and place.folders() == [] and not place.file().exists()
    [older] = [r["id"] for r in rows if r["id"] != CHAT]
    hits = {h["chat_id"] for h in place.manager.search_archived("part", user_scope_id=ALICE)}
    assert hits == {CHAT, older}
    for sid, text in ((CHAT, "the second part"), (older, "the first part")):
        assert place.manager.restore_archived(sid, ALICE) == sid
        chat = place.manager.load(sid, restore_state=False, repoint=False)
        assert chat.messages[0].content == text
    assert chat.metadata[deleted_chats.EARLIER_FOLDERS] == [CHAT] and "telegram_chat_id" not in chat.metadata
    assert place.manager.list_archived(ALICE) == []
    place.manager.delete(CHAT, for_good=True)
    assert place.attachments() == ["a.pdf"], "the older one still has them"


def test_an_older_chat_of_the_archive_nobody_can_read_is_not_written_over(place):
    """MUTATION: go on when its record is None."""
    from vaf.core.session import ChatNotRemoved
    place.chat()
    place.manager.archive(CHAT)
    [old] = place.manager.archive_dir(ALICE).glob("*.json")
    old.write_text("{broken", encoding="utf-8")
    place.chat(text="the second part")
    with pytest.raises(ChatNotRemoved):
        place.manager.archive(CHAT)
    assert old.read_text(encoding="utf-8") == "{broken" and place.file().exists()


def test_what_cannot_go_back_either_is_said(place, monkeypatch, caplog):
    """The newer file is refused and the older one cannot return: the chat is where it was, and the
    caller hears the one reason it knows. MUTATION: let the second error through."""
    from vaf.core.session import ChatNotRemoved
    place.chat()
    legacy = place.file().with_name(f"{CHAT}.json.gz")
    legacy.write_bytes(b"older")
    real = Path.replace

    def refuse(self, target):
        if self == place.file() or "trash" in self.parts:
            raise PermissionError(13, "refused", str(self))
        return real(self, target)
    with monkeypatch.context() as m, caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        m.setattr(Path, "replace", refuse)
        with pytest.raises(ChatNotRemoved):
            place.manager.delete(CHAT)
    assert place.file().exists() and "stays in" in caplog.text
    assert [p.read_bytes() for p in place.folders()[0].iterdir()] == [b"older"]

def test_who_cannot_have_a_lock_changes_nothing(place, monkeypatch):
    """A save or a clean-up that takes too long is not overtaken: the chat is where it was, and the
    next try works. MUTATIONS: go on without the chat's lock; go on without the trash's."""
    from vaf.core.session import ChatNotRemoved
    place.chat()
    ways = (lambda: place.manager.delete(CHAT), lambda: place.manager.delete(CHAT, for_good=True),
            lambda: place.manager.archive(CHAT))
    lock = session_module._append_lock(CHAT)
    with lock:
        for way in ways[:1]:
            with pytest.raises(ChatNotRemoved):
                way()
    real = deleted_chats._lock

    @contextlib.contextmanager
    def busy(*_a, **_k):
        yield False
    monkeypatch.setattr(deleted_chats, "_lock", busy)
    for way in ways:
        with pytest.raises(ChatNotRemoved):
            way()
    assert place.file().exists() and place.folders() == [] and place.attachments() == ["a.pdf"]
    assert place.manager.list_archived(ALICE) == []
    monkeypatch.setattr(deleted_chats, "_lock", real)
    place.manager.archive(CHAT)
    place.chat("red654321")
    place.manager.delete("red654321")
    monkeypatch.setattr(deleted_chats, "_lock", busy)
    with pytest.raises(ChatNotRemoved):
        place.manager.delete_archived(CHAT, ALICE)
    with pytest.raises(deleted_chats.DeletedChatError):
        place.manager.delete_deleted(None, ALICE)
    with pytest.raises(deleted_chats.DeletedChatError):
        place.manager.restore_archived(CHAT, ALICE)
    assert place.clean_up() == 0
    assert len(place.rows()) == 1 and len(place.manager.list_archived(ALICE)) == 1
    lock.acquire(timeout=5) and lock.release()      # free again after every refusal


def test_a_chat_the_disk_refuses_to_move_is_where_it_was(place, monkeypatch):
    """Both files of it, when the second one fails. MUTATION: leave the first one in the trash."""
    from vaf.core.session import ChatNotRemoved
    place.chat()
    legacy = place.file().with_name(f"{CHAT}.json.gz")
    legacy.write_bytes(b"older")
    real = Path.replace

    def refuse(self, target):
        if self == place.file():
            raise PermissionError(13, "refused", str(self))
        return real(self, target)
    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(ChatNotRemoved) as e:
        place.manager.delete(CHAT)
    assert str(place.root) not in str(e.value)
    assert place.file().exists() and legacy.read_bytes() == b"older" and place.folders() == []
    assert place.manager.deleted_after(CHAT, time.time() - 5) is False


@pytest.mark.parametrize("step", ["list", "count", "clean-up", "all", "files"])
def test_one_the_disk_refuses_stops_no_other(place, monkeypatch, caplog, step):
    """It stays, is named in the log, and goes when the disk lets it. MUTATION: drop the `except`
    in `_with_chats`, `files`, `purge` or `_delete`."""
    for sid in ("red654321", CHAT, "yellow012345"):
        place.chat(sid)
        place.manager.delete(sid)
    bad = next(p for p in place.folders() if (p / f"{CHAT}.json").exists())
    for folder in place.folders():
        place.age(31, folder.name)
    bad = next(p for p in place.folders() if (p / f"{CHAT}.json").exists())
    place.ran_lately()
    real, refused = os.listdir, [True]
    names = os.replace

    def listdir(path="."):
        if refused[0] and Path(path) == bad:
            raise PermissionError(13, "refused", str(path))
        return real(path)

    def replace(src, target, **kw):
        if refused[0] and Path(src) == bad:
            raise PermissionError(13, "refused", str(src))
        return names(src, target, **kw)
    # Reading the folder is refused, or only its new name.
    monkeypatch.setattr(os, "replace" if step in ("all",) else "listdir",
                        replace if step in ("all",) else listdir)
    with caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        if step == "list":
            place.days(365)
            assert {r["id"] for r in place.rows()} == {"red654321", "yellow012345"}
        elif step == "count":
            assert deleted_chats.count_over(place.manager, 30) == 2
        elif step == "files":
            assert len(list(deleted_chats.files(place.manager))) == 2
        elif step == "all":
            assert place.manager.delete_deleted(None, ALICE) == 2
        else:
            assert place.clean_up() == 2
    assert "disk refuses" in caplog.text and bad.exists()
    if step in ("all", "clean-up"):
        assert place.folders() == [bad]
        refused[0] = False
        assert place.clean_up() == 1 and place.folders() == []


@pytest.mark.parametrize("step", ["_clear_memory", "_clear_attachments", "copies"])
def test_a_step_that_failed_is_tried_again(place, monkeypatch, caplog, step):
    """The chat is what says what is still to go, so it waits. MUTATION: remove the entry although
    a step failed."""
    place.chat()
    memory = _memory(place)
    place.manager.delete(CHAT)
    place.ran_lately()

    def refuse(*_a, **_k):
        raise PermissionError(13, "refused")
    with monkeypatch.context() as m, caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        if step == "copies":
            m.setattr("vaf.core.context.archived_histories", refuse)
        else:
            m.setattr(deleted_chats, step, refuse)
        assert place.manager.delete_deleted(None, ALICE) == 1
    assert "tried again" in caplog.text and place.rows() == []
    assert len(place.folders()) == 1 and place.folders()[0].name.endswith(".gone")
    place.clean_up()
    assert place.folders() == [] and place.attachments() is None and not memory.exists()


_MOVERS = """
import random, sys, time
from pathlib import Path
from vaf.core import deleted_chats
from vaf.core.session import ChatNotRemoved, SessionManager
import vaf.core.session as s
store, owner, seed, until = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
s.default_sessions_dir = lambda: store
manager, rng, did = SessionManager(), random.Random(seed), 0
assert manager.storage_dir == store
while time.time() < until:
    try:
        step = rng.randrange(4)
        live = [p.stem for p in store.glob("*.json")]
        if step == 0 and live:
            did += manager.archive(rng.choice(live), user_scope_id=owner)
        elif step == 1:
            rows = manager.list_archived(owner)
            did += bool(rows and manager.restore_archived(rng.choice(rows)["id"], owner))
        elif step == 2 and live:
            did += manager.delete(rng.choice(live))
        else:
            rows = manager.list_deleted(owner)
            did += bool(rows and manager.restore_deleted(rng.choice(rows)["entry"], owner))
    except (ChatNotRemoved, deleted_chats.DeletedChatError, FileNotFoundError):
        pass
print(did)
"""


def stress_moves(root, chats, processes, seconds, seed):
    """Several processes archive, delete and bring back the same chats, half of them archived at the
    start; (texts there before, texts there after, moves)."""
    import subprocess
    import sys
    store = root / "stress" / "sessions"
    for i in range(chats):
        folder = (store, store / "archive" / ALICE)[i % 2]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"green{100000 + i}.json").write_text(json.dumps({
            "id": f"green{100000 + i}", "name": "n", "metadata": {"user_scope_id": ALICE},
            "messages": [{"role": "user", "content": f"<{i}>", "metadata": {}}]}), encoding="utf-8")

    def texts():
        return {m["content"] for p in store.rglob("*.json") if not p.name.startswith(".")
                for m in json.loads(p.read_text(encoding="utf-8"))["messages"]}
    before = texts()
    script = root / "stress" / "move.py"
    script.write_text(_MOVERS, encoding="utf-8")
    # None of them comes near the real store: a home of their own, on every system.
    home = str(root / "stress")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "HOME": home, "USERPROFILE": home, "APPDATA": home,
           "LOCALAPPDATA": home, "XDG_CONFIG_HOME": home, "XDG_DATA_HOME": home, "XDG_CACHE_HOME": home,
           "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring"}
    until = time.time() + seconds
    running = [subprocess.Popen([sys.executable, str(script), str(store), ALICE, str(seed + n), str(until)],
                                env=env, cwd=root / "stress", stdout=subprocess.PIPE, text=True)
               for n in range(processes)]
    moves = [int(p.communicate(timeout=seconds + 120)[0] or 0) for p in running]
    return before, texts(), moves


def test_moves_in_several_processes_lose_no_chat(tmp_path):
    """Four seconds here, a longer run outside the suite. What one process brings back is not the
    file another one archived in the meantime. MUTATION: unlink the archived file whatever it is now,
    and take no lock in `archive`: red in every few runs, and the next test in every one."""
    before, after, moves = stress_moves(tmp_path, 4, 3, 4, 809)
    assert len(before) == 4
    assert before <= after and all(moves), (before - after, moves)


def test_an_archived_chat_is_not_taken_for_another(place, monkeypatch):
    """A chat of the same id is archived while the first comes back under a new id: the second one
    stays. MUTATIONS: unlink by name alone; unlink when it came back under its own id."""
    first = place.chat(text="the first", attach=False)
    place.manager.archive(CHAT)
    archived = place.manager.archive_dir(ALICE) / f"{CHAT}.json"
    place.chat(text="has the id", attach=False)
    real = deleted_chats._under_a_new_id

    def and_then(*args):
        new = real(*args)
        other = {**first.to_dict(), "messages": [{"role": "user", "content": "the second"}]}
        part = archived.with_suffix(".part")
        part.write_text(json.dumps(other), encoding="utf-8")
        part.replace(archived)
        return new
    monkeypatch.setattr(deleted_chats, "_under_a_new_id", and_then)
    new = place.manager.restore_archived(CHAT, ALICE)
    assert new != CHAT and place.manager.load(
        new, restore_state=False, repoint=False).messages[0].content == "the first"
    assert "the second" in archived.read_text(encoding="utf-8")


def test_a_path_in_a_record_leads_nowhere(place):
    """Only one plain folder name counts. MUTATION: take `earlier_folders` as it is written."""
    place.chat("red654321")
    other = place.attachments("red654321")
    outside = place.root / "docs" / "VAF_Projects" / account_key(ALICE, claim=False) / "red654321"
    bad = ["../" + outside.parent.name + "/red654321", str(outside), "red654321/../red654321", "..", "", 7,
           None, ["red654321"]]
    place.chat(earlier_folders=bad)
    place.manager.delete("red654321")       # not in the list any more: nothing else holds the folder
    place.manager.delete(CHAT, for_good=True)
    assert place.attachments("red654321") == other == ["a.pdf"]
    assert deleted_chats._earlier_folders({"earlier_folders": [*bad, "an-earlier-chat"]}) == ["an-earlier-chat"]


def test_copies_from_before_it_was_shortened_go_too(place, monkeypatch):
    """This chat's and this person's. MUTATIONS: leave them; go by the chat's id alone."""
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: place.root / "vaf"))
    folder = place.root / "vaf" / "context_archive"
    folder.mkdir(parents=True)
    for name, chat, owner in (("mine", CHAT, ALICE), ("unnamed", CHAT, None), ("other", "red654321", ALICE),
                              ("theirs", CHAT, BOB)):
        (folder / f"{name}.json").write_text(json.dumps({"chat": chat, "user_scope_id": owner}), encoding="utf-8")
    (folder / "torn.json").write_text("{torn", encoding="utf-8")
    place.chat()
    place.manager.delete(CHAT)
    assert len(list(folder.iterdir())) == 5, "as long as it can come back"
    place.manager.delete_deleted(None, ALICE)
    assert sorted(p.stem for p in folder.iterdir()) == ["other", "theirs", "torn"]


def test_what_a_new_chat_of_the_id_has_stays(place, caplog):
    """The old copy of a chat whose id is in use again goes alone. MUTATION: drop `others.has` in
    front of the working memory and the index; do not say what stays."""
    place.chat()
    place.manager.delete(CHAT)
    place.chat()
    memory = _memory(place)
    place.age(31)
    place.ran_lately()
    with caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        assert place.clean_up() == 1 and place.folders() == []
    assert memory.exists() and place.cleared == [] and place.attachments() == ["a.pdf"]
    assert "copies from before it was shortened, because another chat has its id" in caplog.text


def test_what_is_being_removed_cannot_come_back(place, monkeypatch):
    """Its name with the ending is no entry to anybody. MUTATION: drop the ending's question in
    `_own`."""
    place.chat()
    place.manager.delete(CHAT)
    with monkeypatch.context() as m:
        m.setattr(deleted_chats, "finish", lambda *_a: None)
        place.manager.delete_deleted(None, ALICE)
    [gone] = place.folders()
    assert gone.name.endswith(".gone")
    assert place.manager.restore_deleted(gone.name, ALICE) is None
    assert place.manager.delete_deleted(gone.name, ALICE) == 0 and gone.exists()


def test_the_sweep_of_empty_chats_leaves_one_that_was_just_asked(place, monkeypatch):
    """MUTATION: judge the record alone in `cleanup_empty`."""
    from types import SimpleNamespace
    chat = place.manager.new(name="Empty", user_scope_id=ALICE)
    chat.id = CHAT
    place.manager.save(chat)
    asked = [SimpleNamespace(input_text="Hello", metadata={}, turn_id="t1", created_at=time.time())]
    monkeypatch.setattr(session_module, "turns_under_way", lambda sid: asked if sid == CHAT else [])
    place.manager.cleanup_empty()
    assert place.file().exists()
    asked.clear()
    place.manager.cleanup_empty()
    assert not place.file().exists()


def test_a_link_in_place_of_an_accounts_folder_is_not_followed(place):
    """MUTATION: drop the first question in `_entries`."""
    place.chat()
    place.manager.delete(CHAT)
    folder = place.folders()[0].parent
    elsewhere = place.root / "elsewhere"
    folder.rename(elsewhere)
    try:
        folder.symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    place.ran_lately()
    place.days(0)
    assert place.clean_up() == 0 and place.manager.delete_deleted(None, ALICE) == 0
    assert len(list(elsewhere.glob("*/*.json"))) == 1


# ── a stop in the middle ──────────────────────────────────────────────────────

class Stopped(BaseException):
    """The process ends here; nothing catches it."""


STEPS = {
    "before the attachments": ("vaf.core.deleted_chats", "_clear_attachments"),
    "before the memory": ("vaf.core.deleted_chats", "_clear_memory"),
    "before the index": ("vaf.core.deleted_chats", "_clear_index"),
    "before the chat": ("vaf.core.deleted_chats", "_remove_entry"),
}


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("by", ["person", "clean-up"])
def test_an_interrupted_purge_is_repeated(place, monkeypatch, step, by):
    """Begun, the chat is offered to nobody, and the next clean-up completes it however young it is.
    MUTATIONS: remove the chat first; do not finish what was begun."""
    place.chat()
    memory = _memory(place)
    place.manager.delete(CHAT)
    place.ran_lately()
    if by == "clean-up":
        place.age(31)

    def stop(*_a, **_k):
        raise Stopped
    with monkeypatch.context() as m:
        m.setattr(".".join(STEPS[step]), stop)
        with pytest.raises(Stopped):
            if by == "person":
                place.manager.delete_deleted(None, ALICE)
            else:
                place.clean_up()
    assert place.rows() == [] and len(place.folders()) == 1 and not place.file().exists()
    place.clean_up()
    assert place.folders() == [] and place.attachments() is None and not memory.exists()
    assert (CHAT, ALICE) in place.cleared


def test_a_stop_while_it_is_deleted(place, monkeypatch):
    """Before the move the chat is in the list, and the empty entry goes with a later clean-up;
    after it the chat is among the deleted ones. MUTATION: leave empty entries; copy and unlink."""
    place.chat()

    def stop(*_a, **_k):
        raise Stopped
    with monkeypatch.context() as m:
        m.setattr(Path, "replace", stop)
        with pytest.raises(Stopped):
            place.manager.delete(CHAT)
    assert place.file().exists() and len(place.folders()) == 1 and place.rows() == []
    place.ran_lately()
    place.clean_up()
    assert len(place.folders()) == 1, "a deletion may be running"
    place.age(1)
    place.clean_up()
    assert place.folders() == [] and place.file().exists()
    with monkeypatch.context() as m:
        m.setattr(deleted_chats, "_forget_values", stop)
        with pytest.raises(Stopped):
            place.manager.delete(CHAT)
    assert not place.file().exists() and [r["id"] for r in place.rows()] == [CHAT]


@pytest.mark.parametrize("taken", [False, True])
@pytest.mark.parametrize("where", ["deleted", "archive"])
def test_a_stop_while_it_comes_back(place, monkeypatch, taken, where):
    """The chat is in the list once and nowhere else, whatever the second try finds. MUTATIONS: drop
    `_same_file`; make a new id at every try; leave the old name behind in `_bring_back`."""
    place.chat()
    if where == "archive":
        place.manager.archive(CHAT)
        def again(): return place.manager.restore_archived(CHAT, ALICE)
    else:
        place.manager.delete(CHAT)
        [row] = place.rows()
        def again(): return place.manager.restore_deleted(row["entry"], ALICE)
    if taken:
        place.chat(text="since", attach=False)

    def stop(path):
        raise Stopped
    class StopsAtUnlink:
        """This module's `os` alone: a real stop leaves no lock behind either."""
        unlink = staticmethod(stop)

        def __getattr__(self, name):
            return getattr(os, name)
    with monkeypatch.context() as m:
        m.setattr(deleted_chats, "os", StopsAtUnlink())
        with pytest.raises(Stopped):
            again()
    back = again()
    assert (back == CHAT) is not taken and place.rows() == [] and place.folders() == []
    assert place.manager.list_archived(ALICE) == []
    ids = [r["id"] for r in place.manager.list(user_scope_id=ALICE)]
    assert sorted(ids) == sorted({back, CHAT})


# ── what else knows chats ─────────────────────────────────────────────────────

def test_forget_reaches_the_trash(place, monkeypatch):
    """A password stored from a chat stands in no deleted copy, whichever came first. MUTATIONS:
    skip the rewrite in `forget`; skip it in `put_away`; write a new time."""
    monkeypatch.setattr(forget_secrets, "_by_session", {})
    secret = "Zz8#qqLm2-long"

    def texts():
        return [json.dumps(place.manager._read_session_file(p)) for p in deleted_chats.files(place.manager)]
    place.chat(text=f"my password is {secret}")
    os.utime(place.file(), (1_700_000_000,) * 2)
    place.manager.delete(CHAT)
    assert secret in texts()[0], "PRECONDITION"
    forget_secrets.forget({"FTP_PASS": secret}, session_id=CHAT)
    assert secret not in texts()[0] and "[FTP_PASS]" in texts()[0]
    assert next(deleted_chats.files(place.manager)).stat().st_mtime == 1_700_000_000
    place.manager.delete_deleted(None, ALICE)
    forget_secrets._by_session.clear()
    place.chat(text=f"my password is {secret}")
    forget_secrets.remember(CHAT, {"FTP_PASS": secret})
    place.manager.delete(CHAT)
    assert secret not in texts()[0]


def test_the_owners_earlier_chats_come_along(place, monkeypatch):
    """What the machine owner deleted before the first account is theirs after it. MUTATION: drop
    `deleted_chats.claim` in `_claim_unscoped`."""
    earlier = get_local_admin_scope_id()
    place.chat(scope=earlier)
    place.chat("red654321", scope=BOB)
    place.manager.delete(CHAT)
    place.manager.delete("red654321")
    Config.CONFIG_FILE.write_text(json.dumps({"local_admin_scope_id": ALICE}), encoding="utf-8")
    monkeypatch.setattr("vaf.core.config.claimable_owner_scopes", lambda scope: (earlier,))
    assert place.rows(ALICE) == []
    theirs = [p.read_bytes() for p in deleted_chats.files(place.manager) if "red" in p.name]
    place.manager.claim_unscoped(ALICE)
    assert [r["id"] for r in place.rows(ALICE)] == [CHAT]
    assert [p.read_bytes() for p in deleted_chats.files(place.manager) if "red" in p.name] == theirs
    assert place.manager.claim_unscoped(ALICE) == 0
    assert place.manager.restore_deleted(place.rows(ALICE)[0]["entry"], ALICE) == CHAT


def test_a_deleted_chat_says_whose_folder_it_is(place):
    """It can come back, and its files lie there. MUTATION: drop the deleted chats from
    `_look_at_the_chats`."""
    from vaf.core import account_names
    place.chat()
    place.manager.delete(CHAT)
    evidence = account_names._Evidence()
    account_names._look_at_the_chats(evidence)
    assert ALICE.replace("-", "") in str(evidence.people).replace("-", "")


def test_a_new_store_is_encrypted_like_the_others(place):
    """MUTATION: leave the globs out of the table."""
    from vaf.core import data_files, data_stores
    place.chat()
    place.manager.delete(CHAT)
    [path] = deleted_chats.files(place.manager)
    rel = path.relative_to(place.root / "app").as_posix()
    import fnmatch
    globs = [g for s in data_stores.STORES for g in s.sealed]
    assert any(fnmatch.fnmatch(rel, g) and g.count("/") == rel.count("/") for g in globs)
    assert data_files.is_encrypted(path.read_bytes())


# ── names and numbers ─────────────────────────────────────────────────────────

def _names(rng, real):
    """Names of entries as somebody would try them."""
    parts = ["..", ".", "/", "\\", "\0", "trash", ALICE, BOB, "default", "C:", "~", "*", "\n", ".gone",
             real, real[:21], real.upper(), "green123456.json", "a" * 300, "20271399T999999999999Z-abcdef",
             "\u0662\u0660270101T000000000000Z-abcdef", "20270101T000000000000Z-abcdef", "%2e%2e%2f", ""]
    return "".join(rng.choice(parts) for _ in range(rng.randint(1, 4)))


def fuzz_entry_names(place, draws, seed):
    """No name reaches anything but an entry of the caller's own folder."""
    rng = random.Random(seed)
    place.chat()
    place.chat("red654321", scope=BOB)
    place.manager.delete(CHAT)
    place.manager.delete("red654321")
    [mine], [theirs] = place.rows(ALICE), place.rows(BOB)

    def whole():
        return {p.relative_to(place.root).as_posix(): p.stat().st_mtime_ns
                for p in place.root.rglob("*") if p.is_file() and p.suffix != ".lock" and p.name != ".lock"}
    before, wrong = whole(), []
    for _ in range(draws):
        name = _names(rng, rng.choice([mine["entry"], theirs["entry"]]))
        if name == mine["entry"]:
            continue
        for act in (place.manager.restore_deleted, place.manager.delete_deleted):
            try:
                if act(name, ALICE):
                    wrong.append(name)
            except Exception as e:                                        # noqa: BLE001
                wrong.append(f"{name!r}: {e!r}")
    return wrong, before == whole()


def test_no_name_leaves_the_persons_own_folder(place):
    """500 seeded draws here, 20,000 outside the suite. MUTATION: join the name without `_time_of`."""
    wrong, same = fuzz_entry_names(place, 500, 809)
    assert wrong == [] and same


def test_two_thousand_entries(place, monkeypatch):
    """The list reads each file once. MUTATION: read the record a second time per row."""
    chat = place.chat(attach=False)
    record = json.dumps(chat.to_dict())
    folder = place.manager.storage_dir / "trash" / ALICE
    now = time.time()
    for i in range(2000):
        stamp = datetime.fromtimestamp(now - i, timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        entry = folder / f"{stamp}Z-{i:06x}"
        entry.mkdir(parents=True)
        (entry / f"{CHAT}.json").write_text(record, encoding="utf-8")
    reads = []
    real = SessionManager._read_session_file
    monkeypatch.setattr(SessionManager, "_read_session_file",
                        lambda self, path: reads.append(path) or real(self, path))
    rows = place.rows()
    assert len(rows) == 2000 == len(reads) and [r["entry"][-6:] for r in rows[:2]] == ["000000", "000001"]


# ── the terminal ──────────────────────────────────────────────────────────────

def test_session_commands(place):
    """`vaf session`: the machine owner's own chats only. MUTATION: list every account's; take the
    scope of the entry."""
    from typer.testing import CliRunner
    run = CliRunner()

    def vaf(*args):
        result = run.invoke(session_module.session_app, list(args), env={"COLUMNS": "200"})
        return result.exit_code, result.output
    place.chat(scope=None)
    place.chat("red654321", scope=BOB)
    code, said = vaf("delete", CHAT, "--force")
    assert code == 0 and "can be brought back until" in said
    place.manager.delete("red654321")
    code, said = vaf("deleted")
    [mine], [theirs] = place.rows(None), place.rows(BOB)
    assert code == 0 and mine["entry"] in said and theirs["entry"] not in said and "red654321" not in said
    for command in ("restore", "purge"):
        code, said = vaf(command, theirs["entry"], *(["--force"] if command == "purge" else []))
        assert code == 1 and "No deleted session of that name" in said
    code, said = vaf("restore", mine["entry"])
    assert code == 0 and CHAT in said and place.file().exists()
    code, said = vaf("delete", CHAT, "--force", "--for-good")
    assert code == 0 and "gone for good" in said and place.attachments(CHAT, get_local_admin_scope_id()) is None
    place.chat(scope=None)
    vaf("delete", CHAT, "--force")
    assert vaf("purge")[0] == 2 and vaf("purge", "x", "--all")[0] == 2
    assert vaf("purge", "--all", "--unreadable")[0] == 2
    assert vaf("purge", "--all", "--force")[0] == 0
    assert place.rows(None) == [] and len(place.rows(BOB)) == 1
    assert "No deleted sessions" in vaf("deleted")[1]
    place.days(0)
    assert "not kept" in vaf("deleted")[1]


def test_every_terminal_cleans_up_and_survives_it(place, monkeypatch, caplog):
    """Without the service nothing else removes what is over, and a store that fails keeps no
    terminal from starting. MUTATIONS: drop the call in one of them; drop the `except`."""
    def calls(path, inside):
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        return [n for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == inside
                for n in ast.walk(f) if isinstance(n, ast.Attribute) and n.attr == "purge_at_start"]
    assert calls("vaf/cli/cmd/run.py", "_run_modern") and calls("vaf/cli/tui_app/agent_bridge.py", "boot_bridge")
    raised = []
    monkeypatch.setattr(threading, "excepthook", raised.append)

    def fails(*_a):
        raise ConnectionError("no database")
    monkeypatch.setattr(deleted_chats, "purge", fails)
    with caplog.at_level("WARNING", logger="vaf.core.deleted_chats"):
        before = set(threading.enumerate())
        deleted_chats.purge_at_start()
        for thread in set(threading.enumerate()) - before:
            thread.join(20)
    assert raised == [] and "not cleaned up" in caplog.text


def test_the_terminal_asks_and_answers_what_is_true(place, monkeypatch):
    """The question goes by the setting, the list shows the days on a narrow terminal, and what
    could not be done is an error. MUTATIONS: one question for every setting; a table; drop the
    `except` in `delete`."""
    from typer.testing import CliRunner
    from vaf.core.session import ChatNotRemoved
    run = CliRunner()

    def vaf(*args, answer="n\n"):
        result = run.invoke(session_module.session_app, list(args), input=answer, env={"COLUMNS": "80"})
        return result.exit_code, result.output
    place.chat(scope=None)
    place.days(7)
    assert "brings it back for 7 days" in vaf("delete", CHAT)[1]
    assert "cannot be brought back" in vaf("delete", CHAT, "--for-good")[1]
    place.days(0)
    assert "cannot be brought back" in vaf("delete", CHAT)[1] and place.file().exists()
    place.days(7)
    said = vaf("delete", CHAT, "--force")[1]
    assert f"vaf session restore {CHAT}" in said
    [row] = place.rows(None)
    assert vaf("restore", CHAT)[0] == 0 and place.file().exists(), "the id it names is enough"
    vaf("delete", CHAT, "--force")
    [row] = place.rows(None)
    said = vaf("deleted")[1]
    assert f"id {CHAT}" in said
    for day in (row["deleted_at"], row["until"]):
        assert session_module._local_day(day) in said
    assert row["entry"] in said and f"About {CHAT}" in said

    place.chat("red654321", scope=None)
    place.file("red654321").write_text("{broken", encoding="utf-8")
    assert "cannot be read" in vaf("delete", "red654321", "--force")[1]
    assert "1 unreadable deleted session(s)" in vaf("purge", "--unreadable")[1]
    assert vaf("purge", "--unreadable", "--force")[0] == 0
    assert "none that cannot be read" in vaf("purge", "--unreadable")[1] and len(place.rows(None)) == 1

    def busy(*_a, **_k):
        raise ChatNotRemoved("Try again in a moment.")
    monkeypatch.setattr(SessionManager, "delete", busy)
    code, said = vaf("delete", CHAT, "--force")
    assert code == 1 and "Try again" in said and "not found" not in said
