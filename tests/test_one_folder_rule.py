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
from vaf.core.account_names import (FOLDERS_FORMAT, AccountFolderUndecided, account_key,
                                    account_key_or_whole)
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

    def __init__(self, tmp_path, file):
        self.file, self.projects = file, tmp_path / "docs" / "VAF_Projects"
        self.sessions = tmp_path / "sessions"
        self.accounts, self.down = [], False

    def resolve(self):
        if self.down:
            raise ConnectionRefusedError("the store does not answer")
        return [{"username": f"u{i}", "user_scope_id": s, "active": True}
                for i, s in enumerate(self.accounts)]

    def chat(self, scope, sid=None):
        sid = sid or f"green{uuid.uuid4().int % 10 ** 6:06d}"
        meta = {"user_scope_id": scope} if scope else {}
        SessionManager(str(self.sessions)).save(Session(id=sid, name=sid, metadata=meta))
        return self.sessions / f"{sid}.json"

    def folder(self, name, text="work"):
        path = self.projects / name / "green123456" / "work.txt"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        return path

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
    from vaf.core.config import Config
    w = World(tmp_path, real_account_folders)
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "docs"))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "vaf")
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: w.sessions)
    monkeypatch.setattr(session_mod, "_manager", None)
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
    world.chat(first), world.chat(second)
    assert account_key(first) == _long(first)           # two with chats and nothing recorded
    world.restart()
    world.file.unlink()
    world.folder(_long(second))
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


@pytest.mark.parametrize("what", ["the directory", "a chat"])
def test_undecided_while_it_cannot_be_read(world, what, caplog):
    """MUTATION: read "cannot be read" as "there is none" - red."""
    timed, rand = TIMED[0], RANDOM[0]
    shared, own = world.folder(timed[:8]), world.folder(rand[:8])
    world.down = what == "the directory"
    torn = None if world.down else _unreadable_chat(world)
    with pytest.raises(AccountFolderUndecided):
        account_key(timed)
    with pytest.raises(AccountFolderUndecided):
        get_user_projects_root(timed)
    assert account_key_or_whole(timed) == _long(timed)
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
    world.down = True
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
        "an._folders_path = lambda: pathlib.Path(sys.argv[1]); an._in_use = lambda name: False;"
        "print('ready', flush=True); sys.stdin.readline();"
        "print(an.account_key(sys.argv[2]), flush=True)")


def test_two_processes_asking_at_once(tmp_path):
    """MUTATION: no lock around looking and writing - red (one name for two accounts, or an
    entry lost)."""
    file = tmp_path / "account_folders.json"
    ids = [*TIMED, *SMALL, str(uuid.UUID(int=9)), "0197f3a2-0000-7000-8000-000000000001"]
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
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
                world.chat(scope, "chat-" + scope)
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
_MAY_HOLD_ONE = re.compile(r"\[:\s*(?:8|32)\s*\]|['\"](?:web-default-|scope_)")
_ID_NAMES = re.compile(r"scope|uid|user_id|(?<![a-z])full(?![a-z])", re.IGNORECASE)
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
                and node.slice.lower is None and isinstance(node.slice.upper, ast.Constant)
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
        if what:
            found.append((inside.get(node, ""), node.lineno, what))
    return found


def test_no_name_is_made_by_hand():
    offences, used = [], set()
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in _MAKERS:
            continue
        source = path.read_text(encoding="utf-8")
        for fn, line, what in _by_hand(source) if _MAY_HOLD_ONE.search(source) else ():
            if (rel, fn) in _SHORTENED:
                used.add((rel, fn))
            else:
                offences.append(f"{rel}:{line} in {fn}: {what}")
    assert offences == [], "ask account_names.account_key or session.chat_folder_name"
    assert used == _SHORTENED, "no longer there, take it off the list"


@pytest.mark.parametrize("line", [
    "x = user_scope_id[:8]", "x = str(uid).replace('-', '').lower()[:8]",
    "x = self.user_scope_id[:8]", "x = re.sub(r'[^a-zA-Z0-9_-]', '', sid)[:32]",
    "x = f'web-default-{short}'", "x = 'scope_' + short", "x = f'scope_{short}'"])
def test_the_guard_sees_each_of_them(line):
    assert len(_by_hand(line)) == 1


@pytest.mark.parametrize("line", [
    "x = str(uuid.uuid4())[:8]", "x = text[:8]", "x = name[:32]", "x = 'scope_unknown'",
    "x = 'scope_' + account_key_or_whole(scope)", "x = scope[:80]"])
def test_the_guard_leaves_the_rest_alone(line):
    assert _by_hand(line) == []
