# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One name per account and one per chat (`account_names.account_key`, `session.chat_folder_name`).

The names every installation already has are written out here as they were before the two functions
existed: a person's folder that gets another name is a folder they no longer find. The last part
reads the product's sources, so nobody cuts such a name by hand again."""
import ast
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from vaf.core import account_end, account_names, session as session_mod, tool_dispatch
from vaf.core.account_names import (ACCOUNT_MARK, FOLDERS_FORMAT, AccountFolderUndecided, account_key,
                                    scope_folder)
from vaf.core.platform import Platform
from vaf.core.session import Session, SessionManager, chat_folder_name, get_user_projects_root
from vaf.tools.filesystem import jail_allows

ROOT = Path(__file__).resolve().parents[1]
OWNER = "99999999-9999-4999-8999-999999999999"
# Pairs of ids that begin alike: made in the same minute, made from small numbers, random.
TIMED = ("0197f3a2-7c41-7e0b-9a55-1f2e3d4c5b6a", "0197f3a2-8d52-7f1c-8b66-2a3b4c5d6e7f")
SMALL = (str(uuid.UUID(int=7)), str(uuid.UUID(int=8)))
RANDOM = ("3f2b8c1a-9d4e-4f6a-8b7c-5e1d2a3f4b6c", "3f2b8c1a-1111-4222-8333-444455556666")
PAIRS = {"timed": TIMED, "small": SMALL, "random": RANDOM}


def _long(scope):
    return uuid.UUID(scope).hex


class World:
    """An installation: its chats, its accounts, its folders and the file of the names."""

    def __init__(self, file):
        self.file = file
        self.accounts, self.down = [], False

    def place(self, monkeypatch, base):
        """The stores of one installation below ``base``."""
        from vaf.core.config import Config
        self.projects, self.sessions = base / "docs" / "VAF_Projects", base / "sessions"
        self.data, self.vaf = base / "data", base / "vaf"
        monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: base / "docs"))
        monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: self.data))
        monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: self.vaf))
        monkeypatch.setattr(Config, "APP_DIR", self.vaf)
        monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: self.sessions)
        monkeypatch.setattr(session_mod, "_manager", None)

    def resolve(self):
        if self.down == "says nothing":         # how VAF's own resolver answers then
            return tool_dispatch.UnreadAccounts()
        if self.down:
            raise ConnectionRefusedError("the store does not answer")
        return [{"username": f"u{i}", "user_scope_id": s, "active": True}
                for i, s in enumerate(self.accounts)]

    def start_chat(self, scope, sid=None):
        """As the product starts one now."""
        sid = sid or f"green{uuid.uuid4().int % 10 ** 6:06d}"
        meta = {"user_scope_id": scope} if scope else {}
        SessionManager(str(self.sessions)).save(Session(id=sid, name=sid, metadata=meta))
        return self.sessions / f"{sid}.json"

    def chat(self, scope, sid=None):
        """A chat that is there already, from before anybody asked for a name."""
        with pytest.MonkeyPatch.context() as m:
            m.setattr(session_mod, "mark_for_a_new_chat", lambda _scope: "")
            return self.start_chat(scope, sid)

    def folder(self, name, text="work"):
        path = self.projects / name / "green123456" / "work.txt"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        return path

    def archive(self, scope, path):
        folder = self.sessions / "archive" / scope
        folder.mkdir(parents=True, exist_ok=True)
        return Path(shutil.move(path, folder))

    @staticmethod
    def later():
        """The answers that count only for a while are over; this process still has given them."""
        for key, (_until, beside, name) in list(account_names._for_now.items()):
            account_names._for_now[key] = (0.0, beside, name)

    @staticmethod
    def restart():
        for state in (account_names._read, account_names._unsaved, account_names._for_now,
                      account_names._chat_owners):
            state.clear()

    def holders(self):
        return json.loads(self.file.read_text(encoding="utf-8"))["holders"]


@pytest.fixture
def world(tmp_path, monkeypatch, real_account_folders):
    from vaf.core import config
    w = World(real_account_folders)
    w.place(monkeypatch, tmp_path)
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: OWNER)
    monkeypatch.setattr(account_end, "ended_scopes", lambda: set())
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", w.resolve)
    w.restart()
    yield w
    w.restart()


# ── the names a person already has ────────────────────────────────────────────

# As the product named them before `account_key` and `chat_folder_name` existed.
BEFORE = {
    "3f2b8c1a-9d4e-4f6a-8b7c-5e1d2a3f4b6c": "3f2b8c1a",
    "0197f3a2-7c41-7e0b-9a55-1f2e3d4c5b6a": "0197f3a2",
    "00000007-0000-0000-0000-000000000000": "00000007",
}
CHATS_BEFORE = {
    "green123456": "green123456",
    "web-default-3f2b8c1a": "web-default-3f2b8c1a",
    "telegram_4915112345": "telegram_4915112345",
    "telegram_-100123": "telegram_-100123",
    "whatsapp_alice_491701234567": "whatsapp_alice_491701234567",
    "whatsapp_al.ice_49170": "whatsapp_alice_49170",
    "whatsapp_christopher.mueller_491701234567": "whatsapp_christophermueller_4917",
    "email_alice_bob-example-com_0a1b2c3d4e5f": "email_alice_bob-example-com_0a1b",
    "thinking_3f2b8c1a-9d4e-4f6a-8b7c-5e1d2a3f4b6c_1a2b3c4d": "thinking_3f2b8c1a-9d4e-4f6a-8b7c",
}


@pytest.mark.parametrize("scope", BEFORE)
@pytest.mark.parametrize("used", [False, True])
def test_an_account_alone_keeps_every_name(world, scope, used):
    """MUTATION: `account_key` always answers the whole id - red."""
    from vaf.core.config import resolve_caller_username
    from vaf.core.learn_ledger import LearnLedger
    from vaf.core.session import default_session_id
    from vaf.core.thinking_mode import _resolve_username_for_scope
    short = BEFORE[scope]
    if used:
        world.folder(short)
        world.chat(scope)
    assert get_user_projects_root(scope) == world.projects / short
    assert default_session_id(scope) == f"web-default-{short}"
    assert resolve_caller_username(None, scope) == f"scope_{short}"
    assert _resolve_username_for_scope(scope) == f"scope_{short}"
    assert LearnLedger._key("handbook", scope) == f"handbook__{short}.json"
    world.restart()
    assert account_key(scope) == account_key(scope.upper()) == short


def _as_before(path):
    """The chat's record as it was stored before it said how its folder is named."""
    from vaf.core import data_files
    record = json.loads(data_files.read_bytes(path))
    record["metadata"].pop("folder_rule", None)
    data_files.write_json_atomic(path, record)


def test_a_save_that_cannot_read_the_stored_record_marks_nothing(world, monkeypatch):
    """One failed look must not give a chat from before another folder for good, nor another
    account's word. MUTATION: take the chat for a new one, in either note - red."""
    sid, scope = "whatsapp_christopher.mueller_491701234567", TIMED[1]
    _as_before(world.chat(scope, sid))
    manager = SessionManager(str(world.sessions))
    session = manager.load(sid)
    with monkeypatch.context() as m:
        m.setattr(session_mod, "mark_for_a_new_chat", lambda _scope: account_names.WHOLE_ID)
        m.setattr(SessionManager, "_read_session_file",
                  lambda *_a: (_ for _ in ()).throw(PermissionError("in use")))
        manager.save(session)
    assert set(json.loads(_text(world.sessions / f"{sid}.json"))["metadata"]) == {"user_scope_id"}
    assert chat_folder_name(sid) == CHATS_BEFORE[sid]


@pytest.mark.parametrize("sid", CHATS_BEFORE)
def test_a_chat_from_before_keeps_its_folder(world, sid):
    """Also after it was saved again, by the same and by another copy of the chat.
    MUTATION: set the flag on every save; take the new name for every chat - red."""
    from vaf.core.session import get_session_attachments_dir, get_session_workspace_dir
    scope = RANDOM[0]
    _as_before(world.chat(scope, sid))
    expected = world.projects / "3f2b8c1a" / CHATS_BEFORE[sid]
    for _ in range(2):
        assert get_session_workspace_dir(sid, planned=True) == expected
        assert get_session_workspace_dir(sid, planned=True, user_scope_id=scope) == expected
        assert get_session_attachments_dir(sid, scope, create=False) == expected / "attachments"
        manager = SessionManager(str(world.sessions))
        manager.save(manager.load(sid))
    world.chat(scope, sid)                                  # a copy made without reading it
    assert get_session_workspace_dir(sid, planned=True) == expected


# ── ids that begin alike ──────────────────────────────────────────────────────

@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("turned", [False, True])
def test_two_accounts_that_begin_alike(world, pair, turned):
    """MUTATION: `account_key` always answers the first 8 characters - red."""
    from vaf.core.config import resolve_caller_username
    from vaf.core.learn_ledger import LearnLedger
    from vaf.core.session import default_session_id
    first, second = reversed(PAIRS[pair]) if turned else PAIRS[pair]
    for again in range(2):
        assert account_key(first) == first[:8]
        assert account_key(second) == _long(second)
        for name in (get_user_projects_root, default_session_id,
                     lambda s: resolve_caller_username(None, s),
                     lambda s: LearnLedger._key("handbook", s)):
            assert name(first) != name(second)
        mine = {s: get_user_projects_root(s) / "green123456" / "work.txt" for s in (first, second)}
        for scope, path in mine.items():
            if not again:
                path.parent.mkdir(parents=True)
                path.write_text("x", encoding="utf-8")
            for other in (first, second):
                for mode in ("read", "write"):
                    assert jail_allows(path, user_scope_id=other, mode=mode) is (other == scope)
        world.restart()
    assert world.holders()[first[:8]] == first


def test_text_that_is_no_uuid_has_a_key_too(world):
    assert account_key("Alice") == "alice"
    assert account_key("alice-in-wonderland") == "aliceinw"
    assert re.fullmatch(r"[0-9a-f]{32}", account_key("aliceinwater"))
    assert re.fullmatch(r"[0-9a-f]{32}", account_key("../../x"))
    for nothing in (None, "", "  "):
        with pytest.raises(ValueError):
            account_key(nothing)
        assert get_user_projects_root(nothing) is None


def test_asking_does_not_take_the_name(world):
    assert account_key(TIMED[0], claim=False) == TIMED[0][:8]
    assert account_key(TIMED[1]) == TIMED[1][:8]
    assert account_key(TIMED[0], claim=False) == account_key(TIMED[0]) == _long(TIMED[0])


# ── a folder two accounts have already used ───────────────────────────────────

@pytest.mark.parametrize("pair", PAIRS)
def test_the_only_one_with_chats_keeps_the_folder(world, pair):
    """In either order. MUTATION: let the first that asks have it - red."""
    other, holder = PAIRS[pair]
    world.accounts = [other, holder]
    world.chat(holder)
    shared = world.folder(holder[:8])
    assert account_key(other) == _long(other)
    assert account_key(holder) == holder[:8]
    assert jail_allows(shared, user_scope_id=holder)
    assert not jail_allows(shared, user_scope_id=other)


@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("chats", [True, False])
def test_a_folder_of_several_is_nobodys(world, pair, chats, caplog):
    """MUTATION: give it to one of them - red."""
    world.accounts = list(PAIRS[pair])
    shared = world.folder(PAIRS[pair][0][:8], "both")
    if chats:
        for scope in PAIRS[pair]:
            world.chat(scope)
    with caplog.at_level(logging.WARNING, logger="vaf.core.account_names"):
        for _ in range(2):
            for scope in PAIRS[pair]:
                assert account_key(scope) == _long(scope)
                for mode in ("read", "write"):
                    assert not jail_allows(shared, user_scope_id=scope, mode=mode)
            world.restart()
    assert jail_allows(shared, user_scope_id=OWNER, mode="write")
    assert jail_allows(shared, user_scope_id=PAIRS[pair][0], user_role="admin")
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 1 and f"VAF_Projects/{PAIRS[pair][0][:8]}" in said[0]
    assert shared.read_text(encoding="utf-8") == "both"
    assert [p.name for p in world.projects.iterdir()] == [PAIRS[pair][0][:8]]


def test_a_chat_without_an_owner_says_nothing_about_a_folder(world):
    world.chat(None)
    world.folder(SMALL[0][:8])
    world.chat(SMALL[0])
    assert account_key(SMALL[1]) == _long(SMALL[1])


def test_the_owners_unused_scope_takes_no_folder_from_an_application(world, monkeypatch):
    """A new installation's owner has a scope made from a small number, and nobody uses it there."""
    from vaf.core import config
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: str(uuid.UUID(int=1)))
    assert account_key(SMALL[0]) == SMALL[0][:8]
    world.restart()
    world.file.unlink()
    world.chat(SMALL[0])
    world.folder(SMALL[0][:8])
    assert account_key(str(uuid.UUID(int=1))) == _long(str(uuid.UUID(int=1)))
    assert account_key(SMALL[0]) == SMALL[0][:8]


# ── an account that ended ─────────────────────────────────────────────────────

@pytest.mark.parametrize("lost", [False, True])
def test_an_ended_accounts_name_is_not_given_on(world, monkeypatch, lost):
    """MUTATION: leave the ended accounts out of what is known - red (the file is lost)."""
    ended, new = TIMED
    world.chat(ended).unlink()
    assert account_key(ended) == ended[:8]
    monkeypatch.setattr(account_end, "ended_scopes", lambda: {ended})
    world.restart()
    if lost:
        world.file.unlink()
        world.folder(ended[:8])
    assert account_key(new) == _long(new)
    assert account_key(ended, claim=False) == ended[:8]


# ── the file is lost, damaged, or cannot be written ───────────────────────────

@pytest.mark.parametrize("damage", [
    b"", b"{", b"[]", b"\xff\xfe", b'{"holders": {}}', b'{"format": "other", "holders": {}}',
    b'{"format": "%s", "holders": []}' % FOLDERS_FORMAT.encode(),
    b'{"format": "%s", "holders": {"0197f3a2": 5}}' % FOLDERS_FORMAT.encode(),
    b'{"format": "%s", "holders": {"0197f3a2": "3f2b8c1a-9d4e-4f6a-8b7c-5e1d2a3f4b6c"}}'
    % FOLDERS_FORMAT.encode()])
@pytest.mark.parametrize("used", [True, False])
def test_a_damaged_file_is_kept_aside_and_built_again(world, damage, used):
    """MUTATION: read a damaged file as an empty one - red."""
    first, second = TIMED
    world.chat(first)
    if used:
        world.folder(first[:8])
    world.file.write_bytes(damage)
    assert account_key(second) == _long(second)
    assert account_key(first) == first[:8]
    aside = [p for p in world.file.parent.iterdir() if ".damaged-" in p.name]
    assert [p.read_bytes() for p in aside] == [damage]
    assert world.holders()[first[:8]] == first


def test_a_lost_file_leaves_everybody_their_name(world):
    first, second = TIMED
    for scope in (first, second):
        world.folder(account_key(scope))
        world.start_chat(scope)
    world.restart()
    world.file.unlink()
    assert account_key(second) == _long(second)
    assert account_key(first) == first[:8]


def test_a_file_lost_while_running_changes_nothing(world):
    first, second = TIMED
    assert (account_key(first), account_key(second)) == (first[:8], _long(second))
    world.file.unlink()
    assert (account_key(second), account_key(first)) == (_long(second), first[:8])
    assert world.holders()[first[:8]] == first


@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("used", [False, True])
def test_a_file_that_cannot_be_written(world, monkeypatch, pair, used):
    """Nobody can see who asked first then. MUTATION: give the short name by the order of
    asking all the same - red."""
    from vaf.core import secure_store

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(secure_store, "atomic_write_bytes", full)
    first, second = PAIRS[pair]
    if used:
        world.folder(first[:8])
    answers = {}
    for scope in (first, second):                       # as two processes
        world.restart()
        try:
            answers[scope] = account_key(scope)
        except AccountFolderUndecided:
            answers[scope] = None
    if pair == "random":                                # nobody else begins like a random id
        assert answers == {first: first[:8], second: second[:8]}
    elif pair == "small" and used:                      # that one is an owner's from before
        assert answers == {first: _long(first), second: _long(second)}
    else:
        assert answers == ({first: None, second: None} if used
                           else {first: _long(first), second: _long(second)})


# ── what is known cannot be read ──────────────────────────────────────────────

def _unreadable_chat(world):
    path = world.sessions / "red654321.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{torn")
    return path


@pytest.mark.parametrize("what", ["the directory", "says nothing", "a chat"])
def test_undecided_while_it_cannot_be_read(world, what, caplog):
    """MUTATIONS: read "cannot be read" as "there is none"; look at the resolver's answer after it
    was made an empty list - red each."""
    timed, rand = TIMED[0], RANDOM[0]
    shared, own = world.folder(timed[:8]), world.folder(rand[:8])
    world.down = {"a chat": False, "the directory": True}.get(what, what)
    torn = None if world.down else _unreadable_chat(world)
    with pytest.raises(AccountFolderUndecided):
        account_key(timed)
    with pytest.raises(AccountFolderUndecided):
        get_user_projects_root(timed)
    for mode in ("read", "write"):
        assert not jail_allows(shared, user_scope_id=timed, mode=mode)
    assert account_key(rand) == rand[:8] and jail_allows(own, user_scope_id=rand)
    assert timed[:8] not in (world.holders() if world.file.exists() else {})
    assert any(timed[:8] in r.getMessage() for r in caplog.records)
    world.down = False                                  # it is there again
    if torn:
        torn.unlink()
    account_names._for_now.clear()
    assert account_key(timed) == timed[:8] and jail_allows(shared, user_scope_id=timed)


def test_a_chat_that_cannot_be_read_is_named_once(world, caplog, monkeypatch):
    """Nobody is refused with a random id, so the log is where it shows. MUTATIONS: say it at every
    look; say nothing - red each."""
    monkeypatch.setattr(account_names, "_said_unread", set())
    world.folder(RANDOM[0][:8])
    torn = _unreadable_chat(world)
    for _ in range(2):
        assert account_key(RANDOM[0]) == RANDOM[0][:8]
        account_names._for_now.clear()
    said = [r.getMessage() for r in caplog.records if "reads all chats" in r.getMessage()]
    assert len(said) == 1 and torn.stem in said[0]


def test_a_default_chat_that_goes_between_two_looks(world, monkeypatch):
    """MUTATION: take the first file of the second look - red, an IndexError."""
    looks = iter([["there"], []])
    monkeypatch.setattr(session_mod, "existing_session_files", lambda *a, **kw: next(looks, []))
    monkeypatch.setattr(session_mod, "own_part",
                        lambda scope, there, mine: "a" if there("a") and mine("a") else "b")
    assert session_mod.default_session_id(RANDOM[0]) == session_mod.DEFAULT_CHAT + "b"


def test_a_name_without_a_folder_needs_no_look(world):
    """Nothing lies under it, so it can show nobody anything."""
    assert account_key(SMALL[0]) == SMALL[0][:8]        # the file exists from here on
    world.down = True
    assert account_key(TIMED[0]) == TIMED[0][:8]


def test_a_random_id_that_another_one_shares_is_undecided_too(world):
    world.accounts = list(RANDOM)
    world.folder(RANDOM[0][:8])
    world.chat(RANDOM[0])
    _unreadable_chat(world)
    for scope in RANDOM:
        try:
            assert account_key(scope) != RANDOM[1][:8] or scope == RANDOM[0]
        except AccountFolderUndecided:
            pass


@pytest.mark.parametrize("ask", ["workspace", "save", "attachments", "attachment?", "room",
                                 "report", "page", "coder", "ledger"])
def test_nobody_falls_back_to_another_folder_meanwhile(world, ask, monkeypatch):
    """While it is undecided, each place that names the account's folder names none."""
    scope = TIMED[0]
    world.folder(scope[:8])
    world.chat(scope, "green123456")
    _unreadable_chat(world)
    if ask == "workspace":
        assert session_mod.get_session_workspace_dir("green123456") is None
        assert session_mod.get_session_workspace_dir("green123456", create=True) is None
    elif ask == "save":
        with pytest.raises(AccountFolderUndecided, match="Try again later"):
            session_mod.chat_output_dir("green123456")
    elif ask == "attachments":
        assert session_mod.get_session_attachments_dir("green123456", scope) is None
    elif ask == "attachment?":
        file = world.projects / scope[:8] / "green123456" / "attachments" / "a.png"
        assert session_mod.is_chat_attachment(file, user_scope_id=scope)
    elif ask == "room":
        from vaf.core.a2a.room import Room
        room = Room.__new__(Room)
        room.manifest = {"owner_scope": scope}
        assert room._workspace_place() is None
    elif ask == "report":
        from vaf.core.automation import _own_report_folder
        assert _own_report_folder(scope) is None
    elif ask == "page":
        from vaf.core.browser_render import _file_target_relpath
        assert _file_target_relpath(str(world.projects / scope[:8] / "x.html"), scope) is None
    elif ask == "coder":
        from vaf.tools.coder import CodingAgentTool
        with pytest.raises(AccountFolderUndecided):
            CodingAgentTool.__new__(CodingAgentTool)._generate_project_directory(
                "build a website", owner_scope=scope, owner_role="user")
    else:
        from vaf.core.learn_ledger import LearnLedger
        assert LearnLedger._key("handbook", scope) == f"handbook__{_long(scope)}.json"
    assert [p.name for p in world.projects.iterdir()] == [scope[:8]]


# ── several processes ─────────────────────────────────────────────────────────

_ASK = ("import sys, pathlib; from vaf.core import account_names as an;"
        "an._folders_path = lambda: pathlib.Path(sys.argv[1]);"
        "an._in_use = an._is_project_folder = lambda name: False;"
        "print('ready', flush=True); sys.stdin.readline();"
        "print(an.account_key(sys.argv[2]), flush=True)")


def test_two_processes_asking_at_once(tmp_path):
    """MUTATION: no lock around looking and writing - red (one name for two accounts, or an
    entry lost)."""
    file = tmp_path / "account_folders.json"
    ids = [*TIMED, *SMALL, str(uuid.UUID(int=9)), "0197f3a2-0000-7000-8000-000000000001"]
    # A home of their own: what other tests stored is evidence too.
    home = dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME",
                          "XDG_CONFIG_HOME"), str(tmp_path / "home"))
    env = {**os.environ, **home, "PYTHONPATH": str(ROOT)}
    asked = [subprocess.Popen([sys.executable, "-c", _ASK, str(file), scope], env=env, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) for scope in ids]
    try:
        for child in asked:
            assert child.stdout.readline().strip() == "ready"
        for child in asked:
            child.stdin.write("\n")
            child.stdin.flush()
        names = [child.stdout.readline().strip() for child in asked]
    finally:
        for child in asked:
            child.communicate(timeout=60)
    assert len(set(names)) == len(ids)
    holders = json.loads(file.read_text(encoding="utf-8"))["holders"]
    for short in (TIMED[0][:8], SMALL[0][:8]):
        assert names[ids.index(holders[short])] == short


def test_a_thread_finds_the_file_of_another_process(world):
    """What another process recorded counts here without a restart."""
    assert account_key(TIMED[0]) == TIMED[0][:8]
    data = json.loads(world.file.read_text(encoding="utf-8"))
    data["holders"][SMALL[0][:8]] = SMALL[1]
    world.file.write_text(json.dumps(data), encoding="utf-8")
    assert account_key(SMALL[0]) == _long(SMALL[0])


def test_every_step_of_a_start_that_is_cut_off(world, monkeypatch):
    """The file is there whole or not at all, and the next start answers the same."""
    from vaf.core import secure_store
    world.chat(TIMED[1])
    world.folder(TIMED[1][:8])
    real = os.replace
    monkeypatch.setattr(secure_store.os, "replace",
                        lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        account_key(TIMED[0])
    assert not world.file.exists()
    monkeypatch.setattr(secure_store.os, "replace", real)
    world.restart()
    assert account_key(TIMED[0]) == _long(TIMED[0]) and account_key(TIMED[1]) == TIMED[1][:8]


def test_the_look_before_serving(world):
    """`look_up_the_folders` leaves nothing to read for the first request."""
    for scope in (RANDOM[0], TIMED[0]):
        world.chat(scope)
        world.folder(scope[:8])
    assert account_names.look_up_the_folders() is True
    assert {TIMED[0][:8]: TIMED[0], RANDOM[0][:8]: RANDOM[0]}.items() <= world.holders().items()
    world.restart()
    world.file.unlink()
    world.down = True
    assert account_names.look_up_the_folders() is False


@pytest.mark.parametrize("services", [True, False])
def test_the_server_looks_before_it_serves_and_again_later(monkeypatch, services):
    """MUTATIONS: no second try; a second try in the process beside the services - red."""
    import asyncio

    import vaf.harness.web_server as ws
    asked, real_sleep = [], asyncio.sleep
    monkeypatch.setattr(account_names, "look_up_the_folders", lambda: asked.append(1) or len(asked) > 3)

    async def start():
        monkeypatch.setattr(ws.asyncio, "sleep", lambda _s: real_sleep(0))
        monkeypatch.setattr(ws, "_account_folders_task", None)
        await ws._look_up_the_account_folders(spawn_retry=services)
        assert len(asked) == 1
        if ws._account_folders_task:
            await ws._account_folders_task
    asyncio.run(start())
    assert len(asked) == (4 if services else 1)
    source = (ROOT / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    serving = source[source.index("async def _lifespan("):]
    assert "await _look_up_the_account_folders(" in serving[:serving.index("\n    yield")]


# ── what is stored while it is undecided ─────────────────────────────────────

def _everything_of(world, scope):
    """Where this account's default chat, its ``scope_`` name and one learning record are."""
    from vaf.core.config import resolve_caller_username
    from vaf.core.learn_ledger import LearnLedger
    from vaf.core.session import default_session_id
    return (default_session_id(scope), resolve_caller_username(None, scope),
            LearnLedger.path_for("handbook", scope).name)


def _store_everything(world, scope):
    """What an account without a user name stores in an ordinary hour. Its names, in the order of
    `_everything_of`; a name that is refused is None, and nothing is stored under it."""
    from vaf.core.config import resolve_caller_username
    from vaf.core.learn_ledger import LearnLedger
    from vaf.core.session import default_session_id
    sid = default_session_id(scope)
    world.start_chat(scope, sid)
    world.start_chat(scope)
    try:
        name = resolve_caller_username(None, scope)
        place = world.data / "users" / name
        place.mkdir(parents=True, exist_ok=True)
        (place / "contacts.json").write_text(scope, encoding="utf-8")
    except AccountFolderUndecided:
        name = None
    LearnLedger(doc_tag="handbook", source_path="", content_sha256="", user_scope_id=scope, session_id=sid,
                total_pages=1, batch_pages=1, total_batches=1).save()
    return sid, name, LearnLedger.path_for("handbook", scope).name


def _remove_account(world, scope, others):
    """`account_data`'s removal of the project folder; what it says stays."""
    from vaf.core import account_data
    work = account_data._Work({"id": "x", "scope": scope, "name": "x"},
                              [account_end.Standing("", s) for s in others], [])
    account_data._projects(work, set())
    return work.left


@pytest.mark.parametrize("why", ["a chat", "both"])
@pytest.mark.parametrize("alone", [True, False])
@pytest.mark.parametrize("restart", [True, False])
@pytest.mark.parametrize("old_scope_folder", [True, False])
def test_what_is_stored_meanwhile_takes_no_folder_away(world, why, alone, restart, old_scope_folder):
    """Afterwards the account has its old folder, nobody else gets it, and what it stored meanwhile
    is found. MUTATIONS: count every chat alike; count a default chat or a ``scope_`` folder under
    the whole id as told apart; forget those names once it is decided - red each."""
    a, b = TIMED
    world.accounts = [a] if alone else [b, a]
    file = world.folder(a[:8])
    world.chat(a)
    if old_scope_folder:
        (world.data / "users" / f"scope_{a[:8]}").mkdir(parents=True)
    torn = _unreadable_chat(world)
    world.down = why == "both"
    with pytest.raises(AccountFolderUndecided):
        account_key(a)
    stored = {scope: _store_everything(world, scope) for scope in world.accounts}
    assert stored[a][1] == (None if old_scope_folder else f"scope_{_long(a)}")
    torn.unlink()
    world.down = False
    world.restart() if restart else account_names._for_now.clear()
    for _ in range(2):
        for scope in world.accounts:
            assert account_key(scope) == (a[:8] if scope == a else _long(scope))
            for mode in ("read", "write"):
                assert jail_allows(file, user_scope_id=scope, mode=mode) is (scope == a)
            now = _everything_of(world, scope)
            assert all(was is None or was == is_ for was, is_ in zip(stored[scope], now)), (stored, now)
        world.restart()
    assert old_scope_folder is (_everything_of(world, a)[1] == f"scope_{a[:8]}")
    if not alone:
        assert _remove_account(world, b, [a]) == [] and file.exists()
        assert _remove_account(world, a, []) == [] and not file.exists()


@pytest.mark.parametrize("restart", [True, False])
def test_a_directory_that_is_down_takes_no_folder_away(world, restart):
    """The chats alone say whose it is then. MUTATION: do not read the chats while the directory
    is down - red."""
    a, b = TIMED
    world.accounts = [b, a]
    file = world.folder(a[:8])
    world.chat(a)
    world.down = True
    stored = {scope: _store_everything(world, scope) for scope in (b, a)}
    assert jail_allows(file, user_scope_id=a) and not jail_allows(file, user_scope_id=b)
    world.down = False
    world.restart() if restart else account_names._for_now.clear()
    assert account_key(b) == _long(b) and account_key(a) == a[:8]
    assert {scope: _everything_of(world, scope) for scope in (b, a)} == stored
    assert _remove_account(world, b, [a]) == [] and file.exists()


def test_random_ids_that_begin_alike_are_told_apart_by_a_chat_alone(world):
    """An application's own ids in the form of random ones. MUTATION: as above - red."""
    a, b = RANDOM
    file = world.folder(a[:8])
    world.chat(a)
    world.down = True
    assert account_key(b) == _long(b) and account_key(a) == a[:8]
    assert not jail_allows(file, user_scope_id=b)


def test_nobody_with_a_chat_and_no_directory_is_undecided(world):
    """The first that stores a chat then does not get the folder by it. MUTATION: no mark in the
    chat - red."""
    a, b = TIMED
    world.accounts, world.down = [a, b], True
    file = world.folder(a[:8])
    _store_everything(world, b)
    account_names._for_now.clear()
    with pytest.raises(AccountFolderUndecided):
        account_key(b)
    world.down = False
    world.restart()
    for scope in (b, a):                    # two are known and neither had a chat: nobody's
        assert account_key(scope) == _long(scope) and not jail_allows(file, user_scope_id=scope)


def test_an_account_by_its_whole_id_stays_so_when_the_file_is_lost(world):
    """Its chats say it, without a project folder. MUTATION: no mark for it - red."""
    a, b = TIMED
    world.folder(account_key(a))
    world.chat(a)
    assert account_key(b) == _long(b)
    marked = json.loads(_text(world.start_chat(b)))
    assert marked["metadata"][ACCOUNT_MARK] == account_names.WHOLE_ID
    assert ACCOUNT_MARK not in json.loads(_text(world.start_chat(a)))["metadata"]
    world.restart()
    world.file.unlink()
    assert account_key(b) == _long(b) and account_key(a) == a[:8]


def test_an_empty_archive_is_no_chat(world):
    """The folder stays when its last chat was deleted. MUTATION: count the folder - red."""
    a, b = TIMED
    file = world.folder(a[:8])
    world.chat(a)
    archive = world.sessions / "archive" / b
    archive.mkdir(parents=True)
    assert account_key(a) == a[:8] and jail_allows(file, user_scope_id=a)
    world.restart()
    world.file.unlink()
    shutil.move(world.chat(b), archive)
    assert account_key(a) == _long(a)       # now both have one


def test_the_archive_says_what_its_chats_say(world):
    """A chat from an undecided hour is none in the archive either. MUTATION: count it - red."""
    a, b = TIMED
    world.accounts = [a, b]
    world.folder(a[:8])
    world.chat(a)
    torn = _unreadable_chat(world)
    (world.sessions / "archive" / b).mkdir(parents=True)
    shutil.move(world.start_chat(b), world.sessions / "archive" / b)
    torn.unlink()
    world.restart()
    assert account_key(b) == _long(b) and account_key(a) == a[:8]


def test_vafs_own_directory_says_when_it_cannot_be_read(monkeypatch):
    """Empty for who reads it loosely, no answer for who asks strictly. MUTATIONS: `fn() or []`
    before the question; a plain [] from `list_accounts` - red each."""
    from vaf.auth import permissions
    monkeypatch.setattr(permissions, "_ask_store", lambda _q: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", permissions.list_accounts)
    assert tool_dispatch._read_account_directory() == []
    with pytest.raises(tool_dispatch.AccountDirectoryUnread):
        tool_dispatch._read_account_directory(strict=True)
    monkeypatch.setattr(permissions, "_ask_store", lambda _q: [])
    assert tool_dispatch._read_account_directory(strict=True) == []


def test_a_folder_of_several_goes_to_no_third(world):
    """Also when nothing but their chats is left to say so. MUTATION: look only at the accounts
    that could have it - red."""
    a, b = TIMED
    third = "0197f3a2-9999-7999-8999-999999999999"
    world.accounts = [a, b, third]
    file = world.folder(a[:8])
    world.chat(a), world.chat(b)
    for scope in (a, b):
        world.folder(account_key(scope))
        world.start_chat(scope)
    world.restart()
    world.file.unlink()
    assert account_key(third) == _long(third) and not jail_allows(file, user_scope_id=third)


def test_a_scope_folder_that_cannot_be_made_is_refused(world, monkeypatch):
    """Else what is stored there later would be found by nobody. MUTATION: answer the name - red."""
    from vaf.core.config import resolve_caller_username
    world.folder(TIMED[0][:8])
    _unreadable_chat(world)
    (world.data / "users").parent.mkdir(parents=True, exist_ok=True)
    (world.data / "users").write_text("no folder", encoding="utf-8")
    (world.vaf / "users").parent.mkdir(parents=True, exist_ok=True)
    (world.vaf / "users").write_text("no folder", encoding="utf-8")
    with pytest.raises(AccountFolderUndecided):
        resolve_caller_username(None, TIMED[0])


def test_only_a_tool_that_wants_the_name_is_refused(world):
    """And the person is told. MUTATION: ask for the name of every caller - red."""
    from vaf.core.tool_dispatch import ToolCaller
    from vaf.tools.base import BaseTool

    class Plain(BaseTool):
        name, description, parameters = "plain", "x", {"type": "object", "properties": {}}

        def run(self, **_kw):
            return "done"

    class Named(Plain):
        name, identity_kwargs = "named", ("username",)
    scope = TIMED[0]
    world.folder(scope[:8])
    (world.data / "users" / f"scope_{scope[:8]}").mkdir(parents=True)
    _unreadable_chat(world)
    ctx = ToolCaller(tools={"plain": Plain(), "named": Named()}, user_scope_id=scope)
    assert "done" in ctx.execute("plain", {})
    said = ctx.execute("named", {})
    assert "was not run" in said and "Try again later" in said and "done" not in said


@pytest.mark.parametrize("file", ["newer", "unreadable"])
def test_the_file_wins_over_what_could_not_be_written(world, monkeypatch, file):
    """Two processes, and the first one's disk was full. MUTATION: ask `_unsaved` first - red."""
    from vaf.core import secure_store
    x, y = RANDOM
    with monkeypatch.context() as m:
        m.setattr(secure_store, "atomic_write_bytes",
                  lambda *_a, **_k: (_ for _ in ()).throw(OSError(28, "full")))
        assert account_key(x) == x[:8]
    if file == "unreadable":                # then what this process knows still holds
        world.file.write_text("{}", encoding="utf-8")
        m = monkeypatch
        m.setattr(secure_store, "read_past_a_writer",
                  lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("in use")))
        assert account_key(x) == x[:8]
        return
    world.file.write_text(json.dumps({"format": FOLDERS_FORMAT, "holders": {y[:8]: y}}), encoding="utf-8")
    assert account_key(y) == y[:8] and account_key(x) == _long(x)


@pytest.mark.parametrize("why", ["a chat", "a chat, and the other is listed", "the directory"])
def test_a_random_ids_claim_beside_something_unread_is_not_recorded(world, why):
    """Two ids built in that form, and nothing readable names the one whose folder it is: the other
    one loses the folder again and its chats prove nothing. MUTATIONS: record it; no mark for a
    short name that holds for now; forget in this process who was given it - red each."""
    a, b = RANDOM
    file = world.folder(a[:8])
    path = world.chat(a)
    good = path.read_bytes()
    path.write_bytes(b"{torn")
    world.accounts, world.down = [b] if "listed" in why else [], why == "the directory"
    assert account_key(b) == b[:8]
    assert not world.file.exists() or a[:8] not in world.holders()
    world.later()
    with pytest.raises(AccountFolderUndecided):
        account_key(a)
    world.start_chat(b)
    path.write_bytes(good)
    world.down = False
    world.restart()
    assert account_key(b) == _long(b) and account_key(a) == a[:8]
    assert jail_allows(file, user_scope_id=a) and not jail_allows(file, user_scope_id=b)


def test_an_unread_mark_in_the_archive_proves_nothing(world):
    """MUTATION: take it for a chat without a mark - red."""
    a, b = TIMED
    world.accounts = [a, b]
    world.folder(a[:8])
    torn = world.archive(b, world.chat(b))
    torn.write_bytes(b"{torn")
    with pytest.raises(AccountFolderUndecided):
        account_key(b)
    assert not world.file.exists() or a[:8] not in world.holders()


@pytest.mark.parametrize("first", ["old", "new"])
def test_every_mark_in_the_archive_counts(world, monkeypatch, first):
    """An old chat and one that says "by the whole id", in either order: the folder had several
    users. MUTATION: stop at the first chat without a mark - red."""
    a, b = TIMED
    world.accounts = [a, b]
    world.folder(a[:8])
    world.archive(b, world.chat(b, "old"))
    with monkeypatch.context() as m:
        m.setattr(session_mod, "mark_for_a_new_chat", lambda _s: account_names.WHOLE_ID)
        world.archive(b, world.start_chat(b, "new"))
    real = os.scandir

    class Sorted(list):
        __enter__, __exit__ = list.__iter__, lambda *_a: None
    monkeypatch.setattr(account_names.os, "scandir", lambda p: Sorted(
        sorted(real(p), key=lambda e: e.name, reverse=first == "old")))
    assert account_key(b) == _long(b) and account_key(a) == _long(a)


def test_the_mark_comes_from_the_stored_record_alone(world):
    """Not from what a caller puts into the metadata. MUTATION: keep what is there - red."""
    manager, scope = SessionManager(str(world.sessions)), TIMED[0]
    for before in (None, account_names.WHOLE_ID):
        meta = {"user_scope_id": scope, ACCOUNT_MARK: account_names.WHOLE_ID}
        sid = f"chat-{before}"[:10]
        if before:
            with pytest.MonkeyPatch.context() as m:
                m.setattr(session_mod, "mark_for_a_new_chat", lambda _s: before)
                manager.save(Session(id=sid, name=sid, metadata={"user_scope_id": scope}))
            meta[ACCOUNT_MARK] = "something else"
        manager.save(Session(id=sid, name=sid, metadata=meta))
        stored = json.loads(_text(world.sessions / f"{sid}.json"))["metadata"]
        assert stored.get(ACCOUNT_MARK) == before


def test_a_default_chat_in_the_older_file_form_is_found(world):
    """MUTATION: look for `.json` alone - red."""
    import gzip
    a, b = TIMED
    path = world.chat(a, f"web-default-{a[:8]}")
    gzip.open(f"{path}.gz", "wb").write(_text(path).encode("utf-8"))
    path.unlink()
    world.chat(b)
    world.folder(a[:8])
    assert account_key(a) == _long(a)
    assert session_mod.default_session_id(a) == f"web-default-{a[:8]}"
    assert session_mod.default_session_id(b) == f"web-default-{_long(b)}"


def test_a_learning_record_in_use_is_not_taken_for_none(world, monkeypatch):
    """Else the job starts over and writes its finished parts away. MUTATION: answer "not mine" for
    it - red."""
    from vaf.core import secure_store
    from vaf.core.learn_ledger import LearnLedger
    a, b = TIMED
    LearnLedger(doc_tag="guide", source_path="", content_sha256="", user_scope_id=a, session_id="s",
                total_pages=1, batch_pages=1, total_batches=1).save()
    world.chat(a), world.chat(b)
    world.folder(a[:8])
    world.restart()
    world.file.unlink()
    assert account_key(a) == _long(a) and LearnLedger.load("guide", a, to_write=True)

    def in_use(path, *_a, **_k):
        raise (PermissionError if path.exists() else FileNotFoundError)("x")
    monkeypatch.setattr(secure_store, "read_past_a_writer", in_use)
    with pytest.raises(PermissionError):
        LearnLedger.load("guide", a, to_write=True)
    assert LearnLedger.load("guide", a) is None and LearnLedger.tags_of(a) == []


def test_a_workflow_runs_while_the_name_cannot_be_said(world):
    """Only the step whose tool takes the name is refused. MUTATION: resolve it for the whole run
    - red."""
    from vaf.tools.base import BaseTool
    from vaf.workflows.engine import WorkflowEngine, WorkflowStep

    class Plain(BaseTool):
        name, description, parameters = "plain", "x", {"type": "object", "properties": {}}

        def run(self, **_kw):
            return "done"

    class Named(Plain):
        name, identity_kwargs = "named", ("username",)
    scope = TIMED[0]
    world.folder(scope[:8])
    (world.data / "users" / f"scope_{scope[:8]}").mkdir(parents=True)
    _unreadable_chat(world)
    engine = WorkflowEngine(tools={"plain": Plain(), "named": Named()}, callback=lambda *a, **k: None,
                            user_scope_id=scope, user_role="user")
    steps = [WorkflowStep(tool=name, input_template="", args_template={}, output_name=name, optional=True)
             for name in ("plain", "named")]
    result = engine.execute(steps)
    assert result.outputs["plain"] == "done" and "done" not in str(result.outputs.get("named"))
    assert "Try again later" in str([s.error or s.result for s in result.steps])


def test_an_answer_for_now_is_asked_again(world, monkeypatch):
    """Without a restart. MUTATION: keep it - red."""
    clock = [1000.0]
    monkeypatch.setattr(account_names.time, "monotonic", lambda: clock[0])
    world.folder(TIMED[0][:8])
    torn = _unreadable_chat(world)
    for _ in range(2):
        with pytest.raises(AccountFolderUndecided):
            account_key(TIMED[0])
        torn.unlink(missing_ok=True)
    clock[0] += account_names._ASK_AGAIN_SECONDS + 1
    assert account_key(TIMED[0]) == TIMED[0][:8]


def test_nothing_is_written_without_the_lock(world, monkeypatch):
    """MUTATION: write all the same - red."""
    import contextlib

    from vaf.core import secure_store

    @contextlib.contextmanager
    def busy(*_a, **_k):
        yield False
    monkeypatch.setattr(secure_store, "machine_lock", busy)
    assert account_key(RANDOM[0]) == RANDOM[0][:8] and not world.file.exists()


def test_a_used_folder_nobody_is_known_for_is_named_in_the_log(world, caplog):
    """MUTATION: no line - red."""
    world.folder(TIMED[0][:8])
    assert account_key(TIMED[0]) == TIMED[0][:8]
    assert len([r for r in caplog.records if "says whose" in r.getMessage()]) == 1
    assert account_key(SMALL[0]) == SMALL[0][:8]
    assert len([r for r in caplog.records if "says whose" in r.getMessage()]) == 1


@pytest.mark.parametrize("stored, folder", [("ABCDEF12-9D4E-4F6A-8B7C-5E1D2A3F4B6C", "ABCDEF12"),
                                            ("alice-00001", "alice-00"), ("BobTheUser42", "BobTheUs")])
@pytest.mark.parametrize("former", [True, False])
def test_the_machine_owners_folder_is_found_as_it_was_stored(world, monkeypatch, stored, folder, former):
    """The folder and the default chat of an older version. MUTATION: no `_owners_spelling` - red."""
    from vaf.core import config
    from vaf.core.session import default_session_id, former_account_folder
    monkeypatch.setattr(config, "former_owner_scopes" if former else "get_local_admin_scope_id",
                        lambda: (stored,) if former else stored)
    other = "abcdef12-1111-7222-8333-444455556666"
    world.chat(stored, f"web-default-{folder}")
    assert get_user_projects_root(stored).name != folder        # nothing lies there
    world.folder(folder)
    world.restart()
    assert get_user_projects_root(stored) == world.projects / folder
    assert default_session_id(stored) == f"web-default-{folder}"
    if former:
        assert former_account_folder(OWNER, "green123456") == folder
    if os.path.normcase("A") == "A" and sys.platform != "darwin":
        assert account_key(other) != folder


@pytest.mark.parametrize("what", ["undecided", "nobody's"])
def test_a_chat_with_only_files_is_not_swept(world, what):
    """A folder that cannot be opened now is no missing one. MUTATIONS: take it for one; leave the
    folder of several accounts out - red each."""
    a, b = TIMED
    world.accounts = [a, b]
    world.folder(a[:8])                         # green123456 holds work.txt
    world.chat(a, "green123456")
    empty = world.chat(a, "another-chat")
    torn = _unreadable_chat(world)
    if what == "nobody's":
        torn.unlink()
        world.chat(b)
        assert account_key(a) == _long(a)
        torn = None
    manager = SessionManager(str(world.sessions))
    manager.cleanup_empty()
    assert (world.sessions / "green123456.json").exists()
    if what == "nobody's":
        assert not empty.exists()


def test_a_learning_record_from_before_is_found_under_the_whole_id_too(world):
    """And one of the other account is not taken. MUTATIONS: look under `account_key` alone; take
    the record without asking whose it is - red each."""
    from vaf.core.learn_ledger import LearnLedger
    a, b = TIMED
    world.chat(a), world.chat(b)
    world.folder(a[:8])
    for scope, tag in ((a, "guide"), (b, "other")):
        LearnLedger(doc_tag=tag, source_path="", content_sha256="", user_scope_id=scope, session_id="s",
                    total_pages=1, batch_pages=1, total_batches=1).save()
    folder = LearnLedger._dir()
    for path in list(folder.iterdir()):
        path.rename(folder / f"{path.name.split('__')[0]}__{a[:8]}.json")
    assert account_key(a) == _long(a) and account_key(b) == _long(b)
    assert LearnLedger.load("guide", a).user_scope_id == a and LearnLedger.load("guide", b) is None
    assert LearnLedger.tags_of(a) == ["guide"] and LearnLedger.tags_of(b) == ["other"]


def test_a_look_alikes_learning_record_is_not_taken_over(world):
    """Under the short name that is mine now. MUTATION: accept it - red."""
    from vaf.core.learn_ledger import LearnLedger
    a, b = TIMED
    assert account_key(a) == a[:8]
    LearnLedger(doc_tag="guide", source_path="", content_sha256="", user_scope_id=a, session_id="s",
                total_pages=1, batch_pages=1, total_batches=1).save()
    path = LearnLedger.path_for("guide", a)
    path.write_text(path.read_text(encoding="utf-8").replace(a, b), encoding="utf-8")
    assert LearnLedger.load("guide", a) is None


def test_an_undecided_other_account_keeps_the_folder(world):
    """MUTATION: read "cannot be said" as "another name" - red."""
    a, b = TIMED
    assert account_key(a) == a[:8]
    world.folder(a[:8])
    with pytest.MonkeyPatch.context() as m:
        real = account_names.account_key
        m.setattr(account_names, "account_key", lambda scope, **k: real(scope, **k) if scope != b
                  else (_ for _ in ()).throw(AccountFolderUndecided("x")))
        assert "another account uses" in _remove_account(world, a, [b])[0]["why"]
    assert (world.projects / a[:8]).exists()


def _with_outages(world, rng):
    """Accounts with and without chats, an outage in which they store things, then the end of it,
    with restarts anywhere. Who has what afterwards is what it would be without the outage."""
    half = rng.choice(["00000000", "0197f3a2", "3f2b8c1a"])
    ids = list({f"{half}-{rng.getrandbits(16):04x}-{rng.choice('47')}{rng.getrandbits(12):03x}"
                f"-8{rng.getrandbits(12):03x}-{rng.getrandbits(48):012x}" for _ in range(rng.randint(1, 3))})
    world.accounts = list(ids)
    file = world.folder(half) if rng.random() < .8 else None
    with_chats = [s for s in ids if rng.random() < .5]
    chats = {s: world.chat(s) for s in with_chats}
    for s in with_chats:
        if rng.random() < .3:
            chats[s] = world.archive(s, chats[s])
    expected = with_chats[0] if len(with_chats) == 1 else ids[0] if len(ids) == 1 else None
    torn = _unreadable_chat(world) if rng.random() < .6 else None
    hidden, good = None, b""
    if with_chats and rng.random() < .4:        # an account's only chat is the one that is torn
        torn = torn and torn.unlink()
        hidden = rng.choice(with_chats)
        good = chats[hidden].read_bytes()
        chats[hidden].write_bytes(b"{torn")
        if rng.random() < .5:
            world.accounts.remove(hidden)       # and nothing else knows of it
    world.down = (not (torn or hidden) or rng.random() < .3) and rng.choice([True, "says nothing"])
    # Ids built in the form of random ones are told apart once everything can be read again.
    built = len(ids) > 1 and any(s[14] == "4" for s in ids)
    stored = {}
    for _ in range(rng.randint(1, 6)):
        s = rng.choice(ids)
        if rng.random() < .3:
            world.restart() if rng.random() < .5 else world.later()
        names = _store_everything(world, s)
        if rng.random() < .4:
            world.archive(s, world.start_chat(s))
        before = stored.get(s, names)
        # A name can be refused once more is known, and never be another one.
        assert built or all(None in pair or pair[0] == pair[1] for pair in zip(before, names)), (before, names)
        stored[s] = tuple(was or now for was, now in zip(before, names))
        others = [jail_allows(file, user_scope_id=s, mode="read")] if file else [False]
        assert not (others[0] and expected and s != expected) or built and hidden, "somebody else reads it"
    if torn:
        torn.unlink()
    if hidden:
        chats[hidden].write_bytes(good)
    world.down = False
    world.restart() if rng.random() < .5 else world.later()
    order = rng.sample(ids, len(ids))
    names = {s: account_key(s) for s in order}
    assert len(set(names.values())) == len(ids)
    for s in order:
        if file:
            assert jail_allows(file, user_scope_id=s) is (s == expected), (s, expected, with_chats)
        if expected and file:
            assert (names[s] == half) is (s == expected)
        if s in stored and not built:
            now = _everything_of(world, s)
            assert all(was in (None, is_) for was, is_ in zip(stored[s], now)), (s, stored[s], now, with_chats)
    if file and expected and len(ids) > 1:
        gone = next(s for s in ids if s != expected)
        _remove_account(world, gone, [s for s in ids if s != gone])
        assert file.exists()


def test_random_outages(world, monkeypatch, tmp_path):
    """VAF_FUZZ_DRAWS draws more."""
    rng = random.Random(1202)
    for i in range(int(os.environ.get("VAF_FUZZ_DRAWS", "200"))):
        world.restart()
        world.file.unlink(missing_ok=True)
        world.place(monkeypatch, tmp_path / f"o{i}")
        _with_outages(world, rng)
        shutil.rmtree(tmp_path / f"o{i}", ignore_errors=True)


# ── the account's name over many random lives ─────────────────────────────────

def _life(world, rng):
    """One installation: accounts come, ask, write, end, VAF restarts, the file gets lost."""
    halves = ["00000000", "0197f3a2", "3f2b8c1a"]
    ids = list({f"{rng.choice(halves)}-{rng.getrandbits(16):04x}-{rng.choice('47')}"
                f"{rng.getrandbits(12):03x}-8{rng.getrandbits(12):03x}-{rng.getrandbits(48):012x}"
                for _ in range(rng.randint(1, 6))})
    given, ended, recorded = {}, set(), set()
    account_end.ended_scopes = lambda: set(ended)
    for _ in range(rng.randint(4, 16)):
        step, scope = rng.random(), rng.choice(ids)
        if step < .6 and scope not in ended:
            name = account_key(scope)
            assert given.get(scope, name) == name, "a name changed"
            assert all(n != name for s, n in given.items() if s != scope), "one name for two"
            given[scope] = name
            if rng.random() < .6:
                (world.projects / name).mkdir(parents=True, exist_ok=True)
                recorded.add(scope)
                world.start_chat(scope, "chat-" + scope)
        elif step < .7 and scope in given:
            ended.add(scope)
        elif step < .85:
            world.restart()
        elif step < .95 and world.file.exists():
            world.restart()
            world.file.unlink()
            # What is left to tell by: whoever wrote nothing may be named anew.
            given = {}
            for s in ids:
                if s in recorded and (world.projects / _long(s)).exists():
                    given[s] = _long(s)
    names = [account_key(s, claim=False) for s in given]
    assert len(set(names)) == len(names)


def test_random_lives_of_an_installation(world, monkeypatch, tmp_path):
    """Two accounts never have one name, and a name once given stays while the file does.
    VAF_FUZZ_DRAWS draws more, here and for the chats' names."""
    monkeypatch.setattr(account_end, "ended_scopes", lambda: set())
    rng = random.Random(121)
    for i in range(int(os.environ.get("VAF_FUZZ_DRAWS", "300"))):
        world.restart()
        world.file.unlink(missing_ok=True)
        world.projects, world.sessions = tmp_path / f"d{i}" / "VAF_Projects", tmp_path / f"s{i}"
        monkeypatch.setattr(Platform, "documents_dir",
                            staticmethod(lambda i=i: tmp_path / f"d{i}"))
        monkeypatch.setattr(session_mod, "_manager", None)
        _life(world, rng)
        for folder in (f"d{i}", f"s{i}"):
            shutil.rmtree(tmp_path / folder, ignore_errors=True)


# ── the chat's name ───────────────────────────────────────────────────────────

def test_every_long_chat_has_a_folder_of_its_own(world):
    """Before the chat has a record and after it. MUTATION: cut the id - red."""
    sids = [f"whatsapp_christopher.mueller_49170123456{i}" for i in (7, 8, 9)]
    sids += ["email_alice_bob-example-com_0a1b2c3d4e5f", "email_alice_bob-example-com_0a1b2c3d4e5e",
             "whatsapp_al.ice_49170", "whatsapp_al ice_49170", "..", "é"]
    before = {sid: chat_folder_name(sid) for sid in sids}
    assert before[sids[0]] == "whatsapp_christopherm-dae0855e0c"
    assert before["é"].startswith("chat-")
    assert len(set(before.values())) == len(sids)
    for sid in sids:
        if sid != "..":
            world.chat(RANDOM[0], sid)
        assert chat_folder_name(sid) == before[sid]
        assert session_mod.is_chat_folder_name(before[sid])


def test_the_messengers_first_turn_and_the_next(world):
    sid = "whatsapp_christopher.mueller_491701234567"
    first = session_mod.get_session_workspace_dir(sid, planned=True, unsaved_scope_id=RANDOM[0])
    attached = session_mod.get_session_attachments_dir(sid, RANDOM[0], create=False)
    world.chat(RANDOM[0], sid)
    assert session_mod.get_session_workspace_dir(sid, planned=True) == first == attached.parent


def test_the_flag_survives_every_copy_and_the_archive(world):
    """MUTATION: do not look at the stored record - red."""
    sid = "whatsapp_christopher.mueller_491701234567"
    other = Session(id=sid, name="a copy from before the first save",
                    metadata={"user_scope_id": RANDOM[0]})
    world.chat(RANDOM[0], sid)
    name = chat_folder_name(sid)
    manager = SessionManager(str(world.sessions))
    manager.save(other)
    assert chat_folder_name(sid) == name
    assert manager.archive(sid, RANDOM[0])
    row = manager.list_archived(RANDOM[0])[0]
    archived = next((world.sessions / "archive").rglob(f"{sid}.json"))
    assert row["id"] == sid
    assert manager._read_session_file(archived)["metadata"]["folder_rule"] == 2


def test_a_record_that_cannot_be_read_keeps_the_old_name(world):
    sid = "whatsapp_christopher.mueller_491701234567"
    world.chat(RANDOM[0], sid).write_bytes(b"{torn")
    assert chat_folder_name(sid) == "whatsapp_christophermueller_4917"


def test_thinking_runs_keep_one_folder(world):
    runs = [f"thinking_{RANDOM[0]}_{i:08x}" for i in range(3)]
    for sid in runs:
        assert "folder_rule" not in json.loads(_text(world.chat(RANDOM[0], sid)))["metadata"]
    assert {chat_folder_name(sid) for sid in runs} == {"thinking_3f2b8c1a-9d4e-4f6a-8b7c"}


def _text(path):
    from vaf.core import data_files
    return data_files.read_bytes(path).decode("utf-8")


def _check_chat_names(rng, draws):
    plain = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
    seen = {}
    for _ in range(draws):
        alphabet = plain + ". @+~äเ字" if rng.random() < .6 else plain
        sid = "".join(rng.choice(alphabet) for _ in range(rng.choice((3, 20, 32, 33, 60, 200)))).strip()
        if not sid or sid.startswith("thinking_"):
            continue
        name = chat_folder_name(sid, metadata={"folder_rule": 2})
        assert name == chat_folder_name(sid, metadata={"folder_rule": 2})
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name), (sid, name)
        # Two plain ids that differ in capitals alone are one chat's file where folders ignore them.
        assert seen.setdefault(name if name == sid else name.lower(), sid) == sid, (sid, name)
        if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", sid):
            assert name == sid


def test_random_chat_ids():
    _check_chat_names(random.Random(716), int(os.environ.get("VAF_FUZZ_DRAWS", "500")))


# ── no name of this kind is put together by hand ──────────────────────────────

_MAKERS = {"vaf/core/account_names.py", "vaf/core/session.py"}
_MAY_HOLD_ONE = re.compile(r"\[\s*0?\s*:\s*(?:8|32)\s*\]|['\"](?:web-default-|scope_)|DEFAULT_CHAT")
_ID_NAMES = re.compile(r"scope|uid|user_id|account_id|(?<![a-z])owner(?![a-z])|(?<![a-z])full(?![a-z])", re.IGNORECASE)
# (file, the function it stands in): shown to a person or written to a log, never a file's name.
_SHORTENED = {
    ("vaf/api/calendar_routes.py", "calendar_status"),
    ("vaf/api/calendar_routes.py", "ensure_daily_check_automation"),
    ("vaf/api/security_routes.py", "security_overview"),
    ("vaf/core/speaker_confirm.py", "maybe_request_confirmation"),
    ("vaf/core/speaker_confirm.py", "resolve"),
    ("vaf/core/thinking_mode.py", "_thinking_pass"),
}


def _by_hand(source):
    """(function, line, what) for every name of an account or a chat that ``source`` makes."""
    tree = ast.parse(source)
    inside = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                inside[node] = fn.name                  # the innermost: walked last
    found = []

    def is_cut(node, upper):
        return (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice)
                and (node.slice.lower is None or ast.unparse(node.slice.lower) == "0")
                and isinstance(node.slice.upper, ast.Constant)
                and node.slice.upper.value == upper)

    for node in ast.walk(tree):
        what = ""
        if is_cut(node, 8) and "uuid4" not in ast.unparse(node.value) \
                and _ID_NAMES.search(ast.unparse(node.value)):
            what = "an account id cut to 8"
        elif is_cut(node, 32) and re.search(r"\[\^a-z", ast.unparse(node.value), re.IGNORECASE):
            what = "a chat id cut to 32"
        elif isinstance(node, ast.JoinedStr) and isinstance(node.values[0], ast.Constant) \
                and str(node.values[0].value).startswith(("web-default-", "scope_")) \
                and len(node.values) > 1:
            what = "a name put together"
        elif isinstance(node, ast.BinOp) and isinstance(node.left, ast.Constant) \
                and str(node.left.value).startswith(("web-default-", "scope_")) \
                and "account_key" not in ast.unparse(node.right):
            what = "a name put together"
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) \
                and ast.unparse(node.left).endswith("DEFAULT_CHAT") \
                and not isinstance(node.right, ast.Constant) and "own_part(" not in ast.unparse(node.right):
            what = "a name put together"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" \
                and isinstance(node.func.value, ast.Constant) \
                and str(node.func.value.value).startswith(("web-default-{", "scope_{")):
            what = "a name put together"
        if what:
            found.append((inside.get(node, ""), node.lineno, what))
    return found


def _scan(source):
    """`_by_hand` for a whole source, which most sources need not be parsed for."""
    return _by_hand(source) if _MAY_HOLD_ONE.search(source) else []


def test_no_name_is_made_by_hand():
    offences, used = [], set()
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in _MAKERS:
            continue
        source = path.read_text(encoding="utf-8")
        for fn, line, what in _scan(source):
            if (rel, fn) in _SHORTENED:
                used.add((rel, fn))
            else:
                offences.append(f"{rel}:{line} in {fn}: {what}")
    assert offences == [], "ask account_names.account_key or session.chat_folder_name"
    assert used == _SHORTENED, "no longer there, take it off the list"


@pytest.mark.parametrize("line", [
    "x = user_scope_id[:8]", "x = str(uid).replace('-', '').lower()[:8]",
    "x = self.user_scope_id[:8]", "x = re.sub(r'[^a-zA-Z0-9_-]', '', sid)[:32]",
    "x = f'web-default-{short}'", "x = 'scope_' + short",
    "x = user_scope_id[0:8]", "x = owner[:8]", "x = account_id.replace('-', '')[:8]",
    "x = 'web-default-{}'.format(short)", "x = DEFAULT_CHAT + short", "x = session.DEFAULT_CHAT + f(short)", "x = f'scope_{short}'"])
def test_the_guard_sees_each_of_them(line):
    """MUTATION: a first look that knows `[:8]` and the quoted names alone - red."""
    assert len(_scan(line)) == 1


@pytest.mark.parametrize("line", [
    "x = str(uuid.uuid4())[:8]", "x = text[:8]", "x = name[:32]", "x = 'scope_unknown'",
    "x = 'scope_' + account_key(scope)", "x = scope[:80]", "x = scope[1:8]",
    "x = DEFAULT_CHAT + own_part(scope, a, b)", "x = DEFAULT_CHAT + 'default'", "x = owners[:8]"])
def test_the_guard_leaves_the_rest_alone(line):
    assert _by_hand(line) == []
