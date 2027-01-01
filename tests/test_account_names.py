# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a new account may be called, and whose a file is that lies under a reduced name.

`vaf/core/account_names.py` decides both. A name is a folder name on Linux, Windows and macOS, so
a new one has to open one folder and only its own; every door asks the same function. Two stores
look a file up under the letters of the name, and accounts from before the rule can share such a
form: nobody reads a file there that may be somebody else's, and no file is moved.

Real SQLite, the real routes and stores, scratch folders (`world` of tests/test_account_end.py).
`VAF_FUZZ_DRAWS` raises the draw count of the fuzz tests outside the suite.
"""
import asyncio
import json
import os
import random
import re
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

import vaf
from test_account_data import house  # noqa: F401 - a fixture
from test_account_end import PASSWORD, posix_only, world  # noqa: F401 - world is a fixture
from vaf.auth import user_admin
from vaf.auth.models import LocalUser
from vaf.auth.user_admin import UserAdminError
from vaf.core import (account_end, account_names, contacts_store, front_office_profile,
                      tool_dispatch)
from vaf.core.account_names import (AccountNameRefused, NoOwnFolder, check_account_name)
from vaf.core.config import Config, account_name_for_scope
from vaf.core.path_jail import portable_name_key
from vaf.core.session import check_session_id

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
FILLER, SELECTOR = "\u3164", "\ufe0f"           # nobody sees either of them



def _folds_case(folder):
    """Whether "Alice" and "alice" are one folder there, as on macOS and Windows: accounts from
    before that differ in capitals alone share it, a named boundary of `account_names`."""
    folder.mkdir(parents=True, exist_ok=True)
    probe = folder / "Folds-Case"
    probe.touch()
    try:
        return (folder / "folds-case").exists()
    finally:
        probe.unlink()


def _new(world, name):
    """The name a new account got."""
    async def go(db):
        return (await user_admin.create_local_user(db, username=name, password=PASSWORD)).username
    return world.h.run_db(go)


# (name, what the sentence says about it, the reason a page words itself)
UNUSABLE = [
    ("alice.", "begin or end with a dot", "ends"), (".alice", "begin or end with a dot", "ends"),
    ("..", "at least one letter or digit", "letters"), ("@@@", "at least one letter or digit", "letters"),
    ("CON", "Windows reserves", "windows"), ("con.txt", "Windows reserves", "windows"),
    ("Lpt1", "Windows reserves", "windows"), ("a/b", "must not contain /", "sign"),
    ("../x", "must not begin or end with a dot", "ends"), ("a\\b", "must not contain \\", "sign"),
    ("a:b", "must not contain :", "sign"), ("a\tb", "control character", "sign"),
    ("ALEXAN~1", "~ followed by a digit", "windows"),
    ("scope_1234", "begin with scope_", "ends"), ("Scope_1234", "begin with scope_", "ends"),
    (f"a{FILLER}b", "nobody can see", "sign"), (f"zz{SELECTOR}", "nobody can see", "sign"),
    ("a\u200bb", "nobody can see", "sign"), ("a\ud800b", "half a character", "sign"),
]
USABLE = ["Anna M\u00fcller", "o'neil", "a_b", "\uae40\ucca0\uc218", "\u0e41\u0e21\u0e48",
          "\u041c\u0430\u0440\u0438\u044f", "al.ice", "x (2)", "42"]


@pytest.mark.parametrize("name,says,reason", UNUSABLE, ids=lambda v: ascii(v))
def test_a_name_that_is_no_folder_of_its_own_is_refused(world, name, says, reason):
    """MUTATION, one check of `_why_unusable` at a time: no `portable_entry_name`, no `unseen`, no
    letter or digit, no `scope_`, no surrogate - red; no `reason` - the page cannot name it."""
    with pytest.raises(UserAdminError) as refused:
        world.create(name)
    assert (refused.value.code, refused.value.http_status) == ("username_characters", 400)
    assert says in refused.value.message and world.row(name) is None
    assert refused.value.params == {"reason": reason} and reason in account_names.REASONS


@pytest.mark.parametrize("name", USABLE)
def test_a_persons_name_is_accepted_and_stored_as_it_is(world, name):
    """MUTATION: accept ASCII letters only - red."""
    assert _new(world, f"  {name} ") == name and world.row(name) is not None


def test_a_decomposed_name_is_stored_composed(world):
    """A name pasted from macOS arrives in parts. MUTATION: no NFC - it is refused, red."""
    assert _new(world, "jose\u0301") == "jos\u00e9"


@pytest.mark.parametrize("name", ["a", " a ", "", "x" * 51, "x" * 100_000])
def test_a_length_out_of_the_rule_names_the_numbers(world, name):
    """MUTATION: no `params` - the page cannot word it, red."""
    with pytest.raises(UserAdminError) as refused:
        world.create(name)
    e = refused.value
    assert (e.code, e.http_status, e.params) == ("username_invalid", 400, {"min": 2, "max": 50})


# ── every door gives the same answer ──────────────────────────────────────────

ONE_OF_EACH = [("a/b", "username_characters", 400), ("x", "username_invalid", 400),
               ("Local Admin", "username_reserved", 409)]


@pytest.fixture
def first(world, monkeypatch):
    """No account yet: the doors of the first set-up."""
    from vaf.auth import account_seal
    for name in ("dana", "bob"):
        world.drop_row(name)
    monkeypatch.setattr(account_seal, "admin_established", lambda: False)
    monkeypatch.setattr(account_seal, "mark_admin_established", lambda: None)
    return world


@pytest.mark.parametrize("name,code,status", ONE_OF_EACH + [("Olga", "username_reserved", 409),
                                                            ("b.ob", "username_taken", 409)])
def test_the_route_and_the_facade_say_the_same(world, name, code, status):
    """The user manager's door and an application's. MUTATION: drop the call in
    `create_local_user` - red; `params` missing in the route's answer - red."""
    world.h.add_user("erin", PASSWORD, role="admin", no_second_factor=True)
    answer = world.h.client(None).post("/api/users", json={"username": name, "password": PASSWORD})
    body = answer.json()
    assert (answer.status_code, body["code"]) == (status, code), answer.text
    with pytest.raises(vaf.AccountNameRefused) as refused:
        vaf.check_account_name(name, [("bob", world.scope("bob"))])
    assert refused.value.code == code and body["detail"] == refused.value.message
    assert body.get("params", {}) == refused.value.params
    assert vaf.check_account_name(" Zoe ", [("bob", world.scope("bob"))]) == "Zoe"


@pytest.mark.parametrize("name,code,status", ONE_OF_EACH)
def test_the_first_run_page_and_the_terminal_say_the_same(first, monkeypatch, capsys, name, code, status):
    """MUTATION: `first_admin` skips the shape for every name; the page's answer drops `params` -
    red."""
    answer = first.h.client(None).post("/api/auth/bootstrap", json={"username": name, "password": PASSWORD})
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text
    with pytest.raises(AccountNameRefused) as refused:
        check_account_name(name, [], first_admin=True)
    assert answer.json().get("params", {}) == refused.value.params
    from vaf.cli.cmd import setup as setup_cmd

    async def _ready(*_a, **_k):
        return True
    monkeypatch.setattr(setup_cmd, "_start_service_stack", lambda: None)
    monkeypatch.setattr(setup_cmd, "_wait_for_auth_db", _ready)
    outcome = setup_cmd.run_first_account_setup(username=name, password=PASSWORD, interactive=False)
    assert outcome != setup_cmd.SetupOutcome.CREATED
    said = " ".join(capsys.readouterr().out.split())
    assert answer.json()["detail"] in said, said
    assert first.row(name) is None


def test_the_recorded_owner_is_set_up_again_whatever_the_name_looks_like(first):
    """The data under the name in the settings is this person's. MUTATION: drop the exception in
    `check_name_shape` - red."""
    config = Config.load()
    Config.save({**config, "local_admin_username": "a/b"})
    first.h.run_db(lambda db: user_admin.create_first_admin(db, username="a/b", password=PASSWORD))
    assert first.row("a/b").role == "admin"
    with pytest.raises(UserAdminError) as refused:      # for anybody else it stays refused
        first.create("c/d")
    assert refused.value.code == "username_characters"


def test_the_first_admin_is_no_twin_of_an_account_either(world):
    """An administrator is set up beside accounts that stand. MUTATION: drop the twin check of
    `first_admin` - red."""
    with pytest.raises(AccountNameRefused) as refused:
        check_account_name("BOB", [("bob", world.scope("bob"))], first_admin=True)
    assert refused.value.code == "username_taken"
    assert check_account_name("b.ob", [("bob", world.scope("bob"))], first_admin=True) == "b.ob"


COMPOSED, DECOMPOSED = "Jos\u00e9", "Jose\u0301"


@pytest.mark.parametrize("stored,typed", [
    ("new", COMPOSED), ("new", DECOMPOSED), ("from before", DECOMPOSED)],
    ids=["new, composed", "new, decomposed", "from before"])
def test_a_name_signs_in_as_it_is_typed(world, stored, typed):
    """A new name is stored composed, one from before as it was typed. MUTATION: look up only what
    was typed - "new" typed decomposed is refused, red; only the composed form - "from before" is
    refused when typed as it is stored, red."""
    if stored == "new":
        world.h.add_user(check_account_name(typed, []), PASSWORD, no_second_factor=True)
    else:
        world.h.add_user(DECOMPOSED, PASSWORD, no_second_factor=True)
    c = world.h.client("192.168.1.70")
    assert world.h.sign_in(c, typed, PASSWORD, None)
    found = world.h.run_db(lambda db: user_admin.find_user(db, f" {typed.upper().replace(chr(0xc9), chr(0xe9))} "))
    assert found is not None, "the terminal finds another account than the sign-in"
    from vaf.auth.sessions import signed_in_from
    assert world.h.run_db(lambda db: signed_in_from(db, typed, "192.168.1.70"))
    assert not world.h.run_db(lambda db: signed_in_from(db, "nobody", "192.168.1.70"))


def test_of_two_old_spellings_each_signs_in_to_its_own(world):
    """MUTATION: take the first row the database gives - red for one of them."""
    for name in (COMPOSED, DECOMPOSED):
        world.h.add_user(name, PASSWORD, no_second_factor=True)
    for name in (COMPOSED, DECOMPOSED):
        assert world.h.run_db(lambda db: user_admin.find_user(db, name)).username == name


@pytest.fixture(params=[("Alice", "alice"), ("alice", "Alice")], ids=["capital first", "capital last"])
def twins(world, request):
    """Two accounts from before that differ in capitals alone, in both orders of creation."""
    for name in request.param:
        world.h.add_user(name, f"password-of-{name}", no_second_factor=True)
    return world


def test_of_two_names_that_differ_in_capitals_the_typed_one_is_meant(twins):
    """MUTATION: no exact name before the small letters - red; take the first of two equal
    matches - red."""
    from vaf.auth.sessions import signed_in_from
    app = twins.h.app()
    for name, ip in (("Alice", "192.168.1.71"), ("alice", "192.168.1.72")):
        assert twins.h.run_db(lambda db: user_admin.find_user(db, name)).username == name
        twins.h.sign_in(twins.h.client(ip, app=app), name, f"password-of-{name}", None)
    assert twins.h.run_db(lambda db: signed_in_from(db, "Alice", "192.168.1.71"))
    assert not twins.h.run_db(lambda db: signed_in_from(db, "alice", "192.168.1.71"))
    with pytest.raises(user_admin.UserAdminError) as refused:
        twins.h.run_db(lambda db: user_admin.find_user(db, "ALICE"))
    assert refused.value.code == "name_ambiguous"
    assert "'Alice', 'alice'" in refused.value.message and "exactly" in refused.value.message


def test_a_name_that_means_two_accounts_signs_in_like_an_unknown_one(twins, monkeypatch):
    """Outside nobody learns that there are two: the same answer, one password check against the
    hash of nobody, counted the same. MUTATION: try the password of one of them - red."""
    from vaf.api import auth_routes
    from vaf.auth import sign_in_alerts
    checked, answers = [], []
    real = auth_routes.verify_password_async

    async def _check(stored, password):
        checked.append(stored)
        return await real(stored, password)
    monkeypatch.setattr(auth_routes, "verify_password_async", _check)
    app = twins.h.app()
    for name in ("ALICE", "nobody"):
        for n in range(12):
            said = twins.h.login(twins.h.client(f"10.9.0.{n}", app=app), name, "password-of-alice")
            answers.append((name, said.status_code, said.text))
    assert [a[1:] for a in answers[:12]] == [a[1:] for a in answers[12:]]
    assert {a[1] for a in answers} == {401, 429} and set(checked) == {None}
    # They share the window of the sign-in limit, so both are warned, whatever was typed.
    # MUTATION: warn the one account a typed name means - red.
    for typed in ("ALICE", "alice"):
        assert [name for _scope, name in sign_in_alerts._accounts_of(typed)] == ["Alice", "alice"]
    told = []
    monkeypatch.setattr(sign_in_alerts, "_deliver", lambda _s, name, *a, **k: told.append(name))
    monkeypatch.setattr(sign_in_alerts, "_spawn", lambda job: job())
    sign_in_alerts.password_guessing("ALICE", 15)
    assert {"Alice", "alice"} <= set(told)


def test_the_machines_own_person_is_the_account_the_settings_name(twins, monkeypatch):
    """MUTATION: compare in small letters alone in `_caller_account` - red."""
    from types import SimpleNamespace

    from vaf.api import auth_routes
    monkeypatch.setattr(auth_routes, "signed_in_identity", lambda _request: None)
    for name in ("Alice", "alice"):
        monkeypatch.setattr(auth_routes, "get_local_admin_username", lambda: name)
        assert twins.h.run_db(
            lambda db: auth_routes._caller_account(db, SimpleNamespace())).username == name


def test_both_spellings_count_against_one_account():
    """Else a guesser has the attempts twice. MUTATION: key the window by what was typed - red."""
    from vaf.auth.rate_limit import account_key
    assert account_key(COMPOSED) == account_key(f" {DECOMPOSED}") == "jos\u00e9"


@pytest.mark.parametrize("name", ["alice.", f"a{FILLER}b", "a/b"])
def test_an_account_from_before_keeps_its_name_and_signs_in(world, name):
    """MUTATION: ask the new rule at the sign-in - red."""
    world.add(name)
    c = world.h.client(ip=None)
    assert world.h.sign_in(c, name, PASSWORD, None)
    # Its scheduled work runs under the name it had: only what is no folder name loses it.
    assert account_name_for_scope(world.scope(name)) == (name if FILLER in name else None)


def test_the_rule_on_invisible_characters_is_for_new_names_only(world):
    """MUTATION: put `unseen` into `portable_entry_name` - the account from before loses the
    folder of its scheduled work, red."""
    from vaf.core.path_jail import portable_entry_name
    assert portable_entry_name(f"a{FILLER}b") == f"a{FILLER}b"


def test_two_administrators_creating_twins_at_once_get_one_account(world):
    """"al.ice" and "alice" share two files; the database knows exact names only. MUTATION: free
    the name without the lock held to the commit - red."""
    real = account_end.free_the_name
    met = []

    def _slowly(name, accounts, *a, **k):
        met.append(name)
        real(name, accounts, *a, **k)
        for _ in range(60):                # the other one is given every chance to come in
            if len(met) > 1:
                break
            import time
            time.sleep(0.005)

    world_create = user_admin.create_local_user

    async def both():
        from vaf.auth.database import get_auth_db

        async def one(name):
            async with get_auth_db() as db:
                try:
                    return (await world_create(db, username=name, password=PASSWORD)).username
                except UserAdminError as e:
                    return e.code
        return await asyncio.gather(one("al.ice"), one("alice"))

    account_end.free_the_name = _slowly
    try:
        said = asyncio.run(both())
    finally:
        account_end.free_the_name = real
    assert said.count("username_taken") == 1, said
    assert len([n for n in ("al.ice", "alice") if world.row(n)]) == 1


# ── whose file ────────────────────────────────────────────────────────────────

def _brief(name, text):
    front_office_profile.save_front_office_profile(name, briefing=text)


def _briefing(name):
    return front_office_profile.front_office_briefing(name)


def _contacts(name, scope=None):
    return [c["name"] for c in contacts_store.list_contacts(name, user_scope_id=scope)]


def _shared_profile(world, form, text):
    path = world.app_users / form / "front_office.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"briefing": text}), encoding="utf-8")


def _shared_contacts(world, form, who):
    path = world.data_users / form / "contacts.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"id": "1", "name": who}]), encoding="utf-8")


def _tree(world):
    return {p.relative_to(world.home).as_posix(): p.read_bytes() for p in world.home.rglob("*")
            if p.is_file() and "users" in p.parts}


def test_two_accounts_with_one_reduced_name_read_only_their_own(world):
    """MUTATION: always allow the folder of the reduced form in `readable_folder` - red."""
    dotted, plain = world.add("al.ice"), world.add("alice")
    _shared_profile(world, "alice", "alice's own")
    _shared_contacts(world, "alice", "her friend")
    assert _briefing("alice") == "alice's own" and _contacts("alice", plain) == ["her friend"]
    assert _briefing("al.ice") == "" and _contacts("al.ice", dotted) == _contacts("al.ice") == []
    _brief("al.ice", "the other's")
    contacts_store.create_contact("Zed", "al.ice")
    assert _briefing("al.ice") == "the other's" and _contacts("al.ice") == ["Zed"]
    assert _briefing("alice") == "alice's own" and _contacts("alice", plain) == ["her friend"]


def test_nobody_reads_a_file_two_accounts_could_have_written(world, caplog):
    """Neither name is the folder's, and the file does not say whose it is. Said once per process
    and folder, without its content. MUTATION: take the first account that asks - red."""
    account_names._told.clear()
    world.add("al.ice"), world.add("al ice")
    _shared_profile(world, "alice", "somebody's secret")
    with caplog.at_level("WARNING", logger="vaf.core.account_names"):
        assert [_briefing(n) for n in ("al.ice", "al ice", "al.ice")] == ["", "", ""]
    assert len(caplog.records) == 1 and "secret" not in caplog.text and "alice" in caplog.text


def test_a_name_of_signs_alone_has_a_folder_of_its_own(world):
    """Every account has its own files, the owner's included. MUTATION: one folder for all names
    without a letter - red."""
    world.add("@@@")
    _brief("olga", "the owner's")
    contacts_store.create_contact("Owner's friend", "olga")
    assert _briefing("@@@") == "" and _contacts("@@@") == []
    _brief("@@@", "their own")
    contacts_store.create_contact("Theirs", "@@@")
    assert _briefing("olga") == "the owner's" and _contacts("olga") == ["Owner's friend"]
    assert _briefing("@@@") == "their own" and _contacts("@@@") == ["Theirs"]


def test_a_deleted_accounts_file_is_read_by_nobody(world, monkeypatch):
    """Its data is kept and "al.ice" stood beside it. MUTATION: leave the recorded ends out of
    `_only_ours` - red."""
    world.add("al.ice"), world.add("al ice")
    _shared_profile(world, "alice", "whose?")
    world.delete("al ice")
    assert _briefing("al.ice") == ""
    monkeypatch.setattr(account_end, "_load", lambda: (_ for _ in ()).throw(
        account_end.AccountEndError("cannot be read")))
    assert _briefing("al.ice") == "", "a list that cannot be read counts as somebody else"


def _end(world, name, data):
    """`data` "kept": the account is deleted and its data is kept. "deleted afterwards": then that
    data is deleted for good. "deleted at once": both in one step."""
    scope = world.scope(name)
    if data == "deleted at once":
        end = account_end.begin_account_end(scope, name, delete_data=True)
        world.drop_row(name)
        assert end.finish()["data"] == "deleted"
        return
    world.delete(name)
    if data == "deleted afterwards":
        (entry,) = [e for e in account_end.ended_accounts() if e["name"] == name]
        assert account_end.delete_kept_data(entry["id"])["data"] == "deleted"
        assert entry["id"] not in [e["id"] for e in account_end.ended_accounts()]


ENDS = ["kept", "deleted afterwards", "deleted at once"]
# (who ends, who stays, the folder both could have written into)
PAIRS = [("alice", "al.ice", "alice"), ("Alice", "al.ice", "Alice"), ("al ice", "al.ice", "alice"),
         ("Anna M\u00fcller", "AnnaM\u00fcller.", "AnnaM\u00fcller")]


@pytest.mark.parametrize("data", ENDS)
@pytest.mark.parametrize("ends,stays,folder", PAIRS, ids=["folder's name", "with a capital", "both marked",
                                                         "both marked, letters"])
def test_what_a_deleted_account_wrote_is_read_by_nobody_afterwards(house, ends, stays, folder, data):
    """Through both steps. Where the ended account's name is the folder's, the file goes with it;
    where it is nobody's, it stays and nobody reads it. MUTATION: leave the one file behind in
    `_set_folders_aside` - red; no `SHARED_MARK` - red once the data is gone."""
    house.add(ends), house.add(stays)
    _shared_profile(house, folder, "a deleted person's")
    _shared_contacts(house, folder.lower(), "a deleted person's friend")
    _end(house, ends, data)
    assert _briefing(stays) == "" and _contacts(stays) == _contacts(stays, house.scope(stays)) == []
    its_own = portable_name_key(ends) == portable_name_key(folder)
    for root, form in ((house.app_users, folder), (house.data_users, folder.lower())):
        assert (root / form).exists() is not its_own
    assert front_office_profile.profile_folders(stays) == [house.app_users / stays] \
        or not _usable(stays)


def _usable(name):
    return account_names._portable(name)


@posix_only
@pytest.mark.parametrize("data", ENDS)
def test_of_two_case_twins_the_second_does_not_get_the_shared_contacts(house, data):  # noqa: F811
    """Both wrote into "alice", and neither reads it while both stand. MUTATION: no mark where a
    standing account is the folder's name but for capitals (`reads_it_itself`) - red at once and
    afterwards."""
    if _folds_case(house.data_users):
        pytest.skip("both names open one folder here, see the named boundary")
    house.add("Alice"), house.add("ALICE")
    _shared_contacts(house, "alice", "whose friend?")
    _end(house, "ALICE", data)
    assert _contacts("Alice") == []
    contacts_store.create_contact("Her own", "Alice")
    assert _contacts("Alice") == ["Her own"]


def test_the_last_account_takes_the_shared_file_along(house):
    """Nobody is left who could have written it, and a new account of the folder's name finds
    nothing. MUTATION: leave a marked folder in place for ever - red."""
    house.add("al.ice"), house.add("al ice")
    _shared_profile(house, "alice", "whose?")
    _end(house, "al ice", "deleted afterwards")
    _end(house, "al.ice", "deleted afterwards")
    assert not [p for p in house.app_users.iterdir() if "alice" in p.name]
    house.create("alice")
    assert _briefing("alice") == ""


@pytest.mark.parametrize("beside", [None, "al.ice"])
def test_a_capital_alone_does_not_cost_an_account_its_older_contacts(world, beside):
    """They were always written in small letters. MUTATION: no `is_the_form` in `_only_ours` or
    `_somebody_elses` - red beside "al.ice"; `only_the_case` never true in `own_folder` - the next contact goes into
    another file, red."""
    world.add("Alice")
    if beside:
        world.add(beside)
        (world.data_users / beside).mkdir(parents=True)
    _shared_contacts(world, "alice", "her friend")
    assert _contacts("Alice") == ["her friend"]
    contacts_store.create_contact("New", "Alice")
    assert _contacts("Alice") == ["her friend", "New"]
    assert json.loads((world.data_users / "alice" / "contacts.json").read_bytes())[1]["name"] == "New"
    if beside:
        assert _contacts(beside) == []


@posix_only
def test_what_was_written_beside_a_twin_stays_where_it_is(world):
    """"Alice" wrote into her own folder while "ALICE" stood, and is alone now. MUTATION: no look at
    the file in `own_folder` - the next contact goes where she does not read, red."""
    world.add("Alice"), world.add("ALICE")
    contacts_store.create_contact("First", "Alice")
    world.drop_row("ALICE")
    contacts_store.create_contact("Second", "Alice")
    assert _contacts("Alice") == ["First", "Second"]


def test_another_spelling_of_one_account_finds_its_contacts(world):
    """A messenger entry can carry the name as somebody typed it. MUTATION: drop `meant` in
    `_only_ours` - red."""
    world.add("Alice")
    _shared_contacts(world, "alice", "her friend")
    assert _contacts("ALICE") == ["her friend"]


@pytest.mark.parametrize("left", [".DS_Store", "Thumbs.db", "desktop.ini"])
def test_what_a_file_manager_leaves_says_nothing(world, left):
    """MUTATION: count every entry in `_somebody_elses` - her older instructions are gone, red."""
    world.add("Anna M\u00fcller")
    _shared_profile(world, "AnnaM\u00fcller", "be polite")
    (world.app_users / "AnnaM\u00fcller" / left).write_bytes(b"x")
    assert _briefing("Anna M\u00fcller") == "be polite"


# ── somebody who was blocked stays blocked ────────────────────────────────────

OPEN = {"front_office": {"open_channels": ["telegram"]}}
BLOCKED, FRIEND = "4711", "4712"


def _shared_block(world, form="alice"):
    path = world.data_users / form / "contacts.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([
        {"id": "1", "name": "Mallory", "telegram_user_id": BLOCKED, "email": "Mallory@Example.org",
         "assistant_access": "denied"},
        {"id": "2", "name": "Frieda", "telegram_user_id": FRIEND, "assistant_access": "allowed"}]),
        encoding="utf-8")


def _open_policy():
    from vaf.core.channel_ingress_policy import set_front_office
    return set_front_office({}, True, "telegram")


def _admitted(name, scope, who):
    return contacts_store.admit_front_office_sender(
        "telegram", who, username=name, user_scope_id=scope, raw_policy=_open_policy())[:2]


@pytest.mark.parametrize("beside", ["alice", "al ice"])
def test_a_block_in_a_file_that_could_be_ones_own_still_holds(world, beside):
    """Nothing else is taken from it and nothing of it is shown. MUTATION: `blocked_before` answers
    nothing - red; take the permissions along as well - red."""
    scope = world.add("al.ice")
    world.add(beside)
    _shared_block(world)
    for who in (scope, None):
        assert _admitted("al.ice", who, BLOCKED) == (False, "contact_denied")
        assert contacts_store.sender_access("email", "mallory@example.org", "al.ice", who) == "denied"
        assert contacts_store.sender_access("telegram", FRIEND, "al.ice", who) is None
    assert contacts_store.list_contacts("al.ice", scope) == []
    assert contacts_store.front_office_endpoints("al.ice", scope, "telegram") == set()
    assert contacts_store.denied_endpoints("al.ice", scope, "telegram") == {BLOCKED}
    # Blocking is hers alone, and so is the list for everybody else.
    assert contacts_store.sender_access("telegram", BLOCKED, "bob", world.scope("bob")) is None


def test_only_an_own_decision_lifts_an_older_block(world):
    """A messenger writes a record for everybody who wrote, without a decision. MUTATION: any own
    record wins - whoever wrote before is answered, red; the older block wins - nobody can be
    allowed again, red."""
    scope = world.add("al.ice")
    world.add("al ice")
    _shared_block(world)
    row = contacts_store.create_contact("Mallory", "al.ice", user_scope_id=scope,
                                        telegram_user_id=BLOCKED, source="telegram")
    assert _admitted("al.ice", scope, BLOCKED) == (False, "contact_denied")
    from vaf.api.contact_routes import _with_reach
    (shown,) = _with_reach([dict(row)], "al.ice", scope)
    assert (shown["assistant_answers"], shown["assistant_reason"]) == (False, "contact_denied")
    contacts_store.update_contact(row["id"], "al.ice", user_scope_id=scope, assistant_access="allowed")
    assert _admitted("al.ice", scope, BLOCKED) == (True, "contact_allowed")
    assert contacts_store.denied_endpoints("al.ice", scope, "telegram") == set()


@pytest.mark.parametrize("name,other,form,blocks", [
    ("us.ers", "us ers", "users", {BLOCKED}), ("...", "@@@", "", set())], ids=["users", "no form"])
def test_every_form_but_an_empty_one_has_its_blocks(world, name, other, form, blocks):
    """Where nothing is left of a name there is no folder of that form, and no block. MUTATION: leave
    out the folder called "users" - red."""
    scope = world.add(name)
    world.add(other)
    _shared_block(world, form or ".")
    assert contacts_store.blocked_before(name, scope).get("telegram", set()) == blocks


@pytest.mark.parametrize("order", [["telegram", "email"], ["email", "telegram"]])
def test_an_older_block_holds_for_its_own_address_alone(order):
    """Asked about the person, not about one channel: whoever can write by mail is answered there.
    MUTATION: carry the block on to the next channel, or end at it, or take the reason of the
    last channel - each red in one order."""
    from vaf.core.channel_ingress_policy import set_front_office
    person = {"id": "1", "name": "M", "telegram_user_id": BLOCKED, "email": "m@example.org"}
    policy = set_front_office(set_front_office({}, True, "telegram"), True, "email")

    def reach(contact, mail_open):
        said = contacts_store.assistant_reach(
            contact, channels=order, raw_policy=policy, blocked={"telegram": {BLOCKED}},
            doors={"telegram": True, "email": mail_open})
        return said["answers"], said["reason"]

    assert reach(person, True) == (True, "front_office_open")
    assert reach(person, False) == (False, "contact_denied")
    assert reach({**person, "assistant_access": "denied"}, True) == (False, "contact_denied")
    assert reach({**person, "assistant_access": "allowed"}, False) == (True, "contact_allowed")


def test_a_file_that_is_certainly_ones_own_blocks_nobody_by_itself(world):
    """There the record is the decision: gone with the contact. MUTATION: no `doubtful_folder` in
    `blocked_before` - whoever is deleted there stays blocked for ever, red."""
    scope = world.add("al.ice")
    _shared_block(world)
    assert _admitted("al.ice", scope, BLOCKED) == (False, "contact_denied")
    for contact in contacts_store.list_contacts("al.ice"):
        contacts_store.delete_contact(contact["id"], "al.ice")
    _shared_block(world)                # the file from before is still there
    assert contacts_store.list_contacts("al.ice") == []
    assert _admitted("al.ice", scope, BLOCKED) == (True, "front_office_open")


def test_a_block_outlives_the_other_accounts_data(house):
    """Nobody can tell whose it was. MUTATION: remove the shared file when one of the two ends - red."""
    scope = house.add("al.ice")
    house.add("al ice")
    _shared_block(house)
    _end(house, "al ice", "deleted afterwards")
    assert _admitted("al.ice", scope, BLOCKED) == (False, "contact_denied")


def test_every_bridge_asks_the_one_question_about_a_sender():
    """The record alone does not know the older blocks. MUTATION: `contact_access` of a looked-up
    record in one of the bridges again - red."""
    for name, asks in (("vaf/api/whatsapp_bridge.py", 2), ("vaf/api/telegram_bridge.py", 1),
                       ("vaf/mail/inbound.py", 1)):
        source = (ROOT / name).read_text(encoding="utf-8")
        assert source.count("sender_access(") == asks and "contact_access(" not in source.replace(
            "_contact_access_for_telegram", ""), name


def test_a_folder_with_more_in_it_is_another_accounts(world, monkeypatch):
    """While the account store is down only the folders can tell. MUTATION: do not look at the
    folders - red."""
    world.add("al.ice")
    _shared_profile(world, "alice", "hers")
    (world.app_users / "alice" / "soul.md").write_text("hers", encoding="utf-8")
    monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    assert _briefing("al.ice") == ""


@pytest.mark.parametrize("store", ["answers", "is down"])
def test_a_name_with_a_space_keeps_what_was_stored_before(world, monkeypatch, store):
    """Older versions wrote her briefing without the space. Reading moves nothing, and the next
    save goes into her own folder. MUTATION: drop the older folder in `readable_folder` - red;
    write into the reduced folder in `own_folder` - red."""
    name = "Anna M\u00fcller"
    world.add(name)
    (world.app_users / name).mkdir(parents=True)
    _shared_profile(world, "AnnaM\u00fcller", "be polite")
    _shared_contacts(world, "annam\u00fcller", "her friend")
    if store == "is down":
        monkeypatch.setattr(tool_dispatch, "_account_directory_resolver", lambda: [])
    before = _tree(world)
    assert _briefing(name) == "be polite" and _contacts(name) == ["her friend"]
    assert _tree(world) == before
    front_office_profile.save_front_office_profile(name, use_general_memory=True)
    contacts_store.create_contact("New", name)
    after = _tree(world)
    assert {k: v for k, v in after.items() if k in before} == before, "an older file was changed"
    new = {unicodedata.normalize("NFC", p) for p in set(after) - set(before)}
    assert new == {f".vaf/users/{name}/front_office.json", f"data/users/{name}/contacts.json"}
    assert _briefing(name) == "be polite", "the save starts from what was there"
    assert _contacts(name) == ["her friend", "New"]


def _front_office_client(world, monkeypatch, name):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from vaf.api import front_office_routes as routes
    monkeypatch.setattr(routes, "_caller", lambda request: {
        "username": name, "user_scope_id": world.scope(name), "role": "user", "is_admin": False})
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


@pytest.mark.parametrize("shared", [False, True], ids=["alone", "another account's folder"])
def test_a_document_learned_before_is_deleted_from_the_older_folder(world, monkeypatch, shared):
    """MUTATION: compare with the present folder only - the file stays, red."""
    import contextlib
    from types import SimpleNamespace

    from vaf.core import learn_ledger
    from vaf.memory import database, rag
    name = "Anna M\u00fcller"
    world.add(name)
    if shared:
        world.add("AnnaM\u00fcller")
    older = world.app_users / "AnnaM\u00fcller" / "front_office" / "knowledge" / "prices.txt"
    older.parent.mkdir(parents=True)
    older.write_text("10 EUR", encoding="utf-8")

    @contextlib.asynccontextmanager
    async def _db(**_k):
        yield None

    async def _nothing(self, *_a, **_k):
        return 1
    monkeypatch.setattr(database, "get_db", _db)
    monkeypatch.setattr(rag.RagPipeline, "__init__", lambda self, db: None)
    monkeypatch.setattr(rag.RagPipeline, "delete_by_tag", _nothing)
    monkeypatch.setattr(learn_ledger.LearnLedger, "load", classmethod(
        lambda cls, tag, scope: SimpleNamespace(source_path=str(older), delete=lambda: None)))
    from vaf.api.front_office_routes import KNOWLEDGE_TAG_PREFIX
    said = _front_office_client(world, monkeypatch, name).delete(
        f"/api/front-office/knowledge/{KNOWLEDGE_TAG_PREFIX}prices")
    assert said.status_code == 200, said.text
    assert older.exists() is shared


def test_a_name_that_leaves_no_place_is_told_so(world, monkeypatch):
    """"a/b" stood before the rule, "ab" too: the letters are the other one's folder. MUTATION:
    let `own_folder` answer the reduced folder anyway - red; no 409 in a route - red."""
    world.add("a/b")
    _brief("a/b", "alone, so it is certain")
    assert _briefing("a/b") == "alone, so it is certain"
    world.add("ab")
    assert _briefing("a/b") == ""
    with pytest.raises(NoOwnFolder):
        _brief("a/b", "x")
    c = _front_office_client(world, monkeypatch, "a/b")
    said = c.put("/api/front-office/profile", json={"briefing": "x"})
    assert said.status_code == 409 and "cannot be used as a folder name" in said.json()["detail"], said.text
    assert said.json()["code"] == "no_own_folder"
    said = c.post("/api/front-office/knowledge", json={"filename": "a.txt", "content_base64": "YQ=="})
    assert (said.status_code, said.json()["code"]) == (409, "no_own_folder"), said.text
    window = (WEB / "components/connections/FrontOfficeDashboard.tsx").read_text(encoding="utf-8")
    assert "codedText(tNames, refused, t('saveFailed'))" in window


# ── the pages ─────────────────────────────────────────────────────────────────

LOCALES = sorted(p.stem for p in (WEB / "messages").glob("*.json"))
CODES = {"username_invalid", "username_characters", "username_reserved", "username_taken"}


def _catalogue(locale):
    return json.loads((WEB / "messages" / f"{locale}.json").read_bytes())


def test_every_refusal_has_a_sentence_in_every_language():
    """MUTATION: drop a key in one catalogue; add a code in `account_names.py` alone - red."""
    source = (ROOT / "vaf/core/account_names.py").read_text(encoding="utf-8")
    given = set(re.findall(r"AccountNameRefused\(\s*\"(\w+)\"", source))
    assert given == CODES
    texts = {locale: _catalogue(locale)["accountNames"] for locale in LOCALES}
    keys = CODES | {f"username_characters_{reason}" for reason in account_names.REASONS} | {
        "no_own_folder", "login_leftover", "record_changed_meanwhile", "createFailed", "nameMissing"}
    assert len(texts) == 7
    for locale, said in texts.items():
        assert set(said) == keys and all(said.values()), locale
        assert {k: set(re.findall(r"\{(\w+)\}", v)) for k, v in said.items()} == {
            k: ({"min", "max"} if k == "username_invalid" else set()) for k in keys}, locale
    for key in keys:
        assert len({said[key] for said in texts.values()}) == 7, f"{key} repeats a language"
    server = (ROOT / "vaf/auth/user_admin.py").read_text(encoding="utf-8") + (ROOT / "vaf/api/user_routes.py").read_text(encoding="utf-8")
    assert '"login_leftover"' in server and '"record_changed_meanwhile"' in server


@pytest.mark.parametrize("locale", LOCALES)
def test_the_window_says_what_is_wrong_with_the_name(monkeypatch, locale):
    """MUTATION: show the sentence of the code alone in `codedText` - red. A reason of a newer
    server shows that one."""
    import test_whatsapp_setup_web as web
    words = _catalogue(locale)["accountNames"]
    monkeypatch.setattr(web, "_words", lambda _locale: words)
    for reason in (*account_names.REASONS, "of a newer server", None, ["x"]):
        body = {"detail": "x", "code": "username_characters", "params": {"reason": reason}}
        key = f"username_characters_{reason}" if reason in account_names.REASONS else "username_characters"
        assert web._shown(locale, body) == words[key]


def test_both_pages_word_a_refused_name_themselves():
    """MUTATION: the server's sentence in one of the pages again - red."""
    settings = (WEB / "components/SettingsModal.tsx").read_text(encoding="utf-8")
    create = settings[settings.index("const handleCreateUser"):settings.index("const handleUpdateUser")]
    assert "codedText(tNames, err, tNames('createFailed'))" in create
    assert "alert(tNames('nameMissing'))" in create and "username: created.username" in create
    assert not re.search(r"alert\(['\"`][A-Z]", create), "a fixed English sentence is back"
    login = (WEB / "app/login/page.tsx").read_text(encoding="utf-8")
    refusal = login[login.index("if (knowsCode(tNames, bootstrapData?.code))"):]
    refusal = refusal[:refusal.index("return;")]
    assert "codedText(tNames, bootstrapData," in refusal and "setCreateAdminSubStep('username')" in refusal
    step = login[login.index("{createAdminSubStep === 'username' && ("):login.index("{createAdminSubStep === 'password' && (")]
    assert "{bootstrapError && (" in step, "the step it goes back to does not show the sentence"


def test_a_password_changed_meanwhile_has_its_own_sentence():
    """"changed outside VAF" would send the person to an administrator. MUTATION: drop the code
    from the Account tab's list - red."""
    source = (WEB / "components/settings/AccountSection.tsx").read_text(encoding="utf-8")
    assert "record_changed_meanwhile: t('errChangedMeanwhile')" in source
    said = {_catalogue(locale)["account"]["errChangedMeanwhile"] for locale in LOCALES}
    assert len(said) == 7 and "" not in said


# ── stored times ──────────────────────────────────────────────────────────────

def test_stored_times_stay_naive_utc(world):
    """The columns hold UTC without a zone and every reader compares such a value. MUTATION: an
    aware value, or local time, in `utc_now_naive` - red."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    world.create("zoe")
    row = world.row("zoe")
    for value in (row.created_at, row.updated_at):
        assert value.tzinfo is None and abs(value - now) < timedelta(seconds=60)
    from vaf.auth.models import utc_now_naive
    assert utc_now_naive().tzinfo is None


def test_no_deprecated_clock_in_the_account_code():
    """`utcnow` says nothing about its zone and goes away in Python. MUTATION: use it once - red."""
    found = [p.relative_to(ROOT).as_posix() for folder in ("auth", "api")
             for p in sorted((ROOT / "vaf" / folder).rglob("*.py"))
             if "utcnow" in p.read_bytes().decode("utf-8")]
    assert found == []


# ── fuzz ──────────────────────────────────────────────────────────────────────

DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
LETTERS = ["a", "s", "A", "S", "e", "I", "\u00df", "\u00e9", "e\u0301", "\u017f", "\u212a", "\u0130",
           "\u0436", "\u0416", "\u03c3", "\u03c2", "\ud55c", "\u1112\u1161", "\u540d", "\u30c6",
           "\u0e01", "\u0e01\u0e34", "\u0628", "\u05d0", "7", "\ufb01"]
SIGNS = [".", " ", "\u00a0", "\u3000", "-", "_", "'", "@", "/", "\\", ":", "*", "?", "|", "<", '"',
         "\t", "\x00", "~", "~1", "\u0301", "..", "\ud83d\ude00", "\ud800"]
UNSEEN = ["\u200b", "\u200d", "\u202e", "\ufeff", "\u00ad", FILLER, SELECTOR, "\u034f", "\u115f",
          "\U000e0041"]
WORDS = ["CON", "nul", "com1", "LPT\u00b9", "con.txt", "scope_12", "Scope_x", "admin", "Local Admin",
         "olga", "alice", "bob"]


def _draw(rng, earlier):
    if earlier and rng.random() < 0.25:
        name = rng.choice(earlier)
        return rng.choice([name.upper(), name.lower(), name.swapcase(), name + ".", name + " ",
                           unicodedata.normalize("NFD", name), name.replace("a", "\u0430"),
                           name + rng.choice(UNSEEN), name + rng.choice(SIGNS)])
    parts = LETTERS * 3 + SIGNS + UNSEEN + (WORDS if rng.random() < 0.3 else [])
    return "".join(rng.choice(parts) for _ in range(rng.choice([1, 2, 2, 3, 4, 6, 60])))


_DEVICES = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {
    f"{d}{n}" for d in ("com", "lpt") for n in "0123456789\u00b9\u00b2\u00b3"}


def _windows_folder(name):
    """What Windows opens for `users\\<name>`, as far as names go; None: nothing of its own."""
    if any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name):
        return None
    left = name.rstrip(". ")
    if not left or left.split(".")[0].rstrip(" ").lower() in _DEVICES or re.search(r"~\d", left):
        return None
    return left.upper()


def _mac_folder(name):
    if "/" in name or "\x00" in name or name in (".", ".."):
        return None
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def test_fuzz_no_two_accepted_names_open_one_folder(world):
    """Sequences of 12 new names beside accounts from before. The oracles are small models of
    Windows and macOS, written without looking at the code; the list that must pass keeps
    "refuse everything" from passing. MUTATION: drop the twin check, or `portable_entry_name`
    - red."""
    from vaf.core.terminal_text import unseen
    rng, wrong = random.Random(462), []
    accepted_in_all = 0
    for draw in range(DRAWS):
        old = [("bob", "s-bob"), (_draw(rng, []).replace("\ud800", "") or "x", "s-old")]
        names = []
        for step in range(12):
            name = _draw(rng, names)
            try:
                got = check_account_name(name, old + [(n, f"s{i}") for i, n in enumerate(names)])
            except AccountNameRefused as e:
                assert e.code in CODES
                continue
            names.append(got)
            if any(unseen(c) for c in got) or not 2 <= len(got) <= 50:
                wrong.append((draw, got, "shape"))
            for chat in (f"whatsapp_{got}_12345678901234567890", f"whatsapp_{got}_self"):
                check_session_id(chat)
        accepted_in_all += len(names)
        for folder in (_windows_folder, _mac_folder):
            opened = [folder(n) for n in names + ["bob"]]
            if None in opened or len(set(opened)) != len(opened):
                wrong.append((draw, names, folder.__name__))
        good = rng.choice(USABLE)
        if check_account_name(good, [("bob", "s-bob")]) != good:
            wrong.append((draw, good, "refused"))
    assert wrong == [] and accepted_in_all > DRAWS, wrong[:5]


def test_fuzz_nobody_reads_another_accounts_file(world):
    """Accounts from before, with any names, write a profile and a contact by name in any order,
    some onto files that lay there. Nobody ever reads a mark that is not their own, the owner's
    included; where capitals make no second folder, two such names count as one. MUTATION:
    `_only_ours` answers yes - red."""
    from vaf.core.verified_download import remove_tree_or_link
    rng, wrong, own = random.Random(463), [], 0
    draws = DRAWS // 3                     # each writes and reads a dozen files
    one_folder = _folds_case(world.data_users)
    pool = ["alice", "al.ice", "al ice", "Alice", "a.lice", "@@@", "...", "al/ice", "alice.", "olga",
            "ol.ga", "OLGA", "admin", "ad.min", "Anna M\u00fcller", "AnnaM\u00fcller", "anna m\u00fcller",
            "\u0e01\u0e34", "\u0e01", "a_b", "a_b.", "scope_x"]
    for draw in range(draws):
        for root in (world.app_users, world.data_users):
            if root.exists():
                remove_tree_or_link(root)
        (world.data / "contacts.json").unlink(missing_ok=True)
        with Session(world.h.engine) as s:
            s.execute(delete(LocalUser))
            names = rng.sample(pool, rng.randint(2, 6))
            for n in names:
                s.add(LocalUser(id=uuid.uuid4(), username=n, password_hash="x", role="user"))
            s.commit()
        people = [n for n in names if n not in ("OLGA", "admin")] + (["olga"] if "olga" not in names else [])
        account_names._told.clear()
        wrote = set()
        for _ in range(rng.randint(2, 8)):
            who = rng.choice(people)
            try:
                _brief(who, f"mark of {who}")
                contacts_store.create_contact(f"mark of {who}", who)
                wrote.add(who)
            except NoOwnFolder:
                assert who not in wrote or len(names) > 1
            for reader in people:
                seen = {_briefing(reader), *_contacts(reader)} - {"", f"mark of {reader}"}
                if one_folder:
                    seen -= {f"mark of {n}" for n in people if n.lower() == reader.lower()}
                if seen:
                    wrong.append((draw, names, reader, seen))
        own += sum(_briefing(w) == f"mark of {w}" for w in wrote)
    assert wrong == [] and own > draws, wrong[:5]


def test_fuzz_an_end_opens_nobody_anything(house):
    """Accounts from before with one folder between them; they end one after the other, each with
    its data kept, deleted for good afterwards, or at once. After every step whoever stands reads
    what they read before or less. MUTATION: no `SHARED_MARK` in `_set_folders_aside` - red."""
    rng, wrong, closed = random.Random(464), [], 0
    groups = [("alice", ["alice", "Alice", "ALICE", "al.ice", "al ice", "a.lice", "alice."]),
              ("AnnaM\u00fcller", ["Anna M\u00fcller", "AnnaM\u00fcller", "Anna.M\u00fcller", "annam\u00fcller",
                                  "AnnaM\u00fcller."])]
    for draw in range(max(DRAWS // 15, 20)):
        folder, pool = rng.choice(groups)
        names = [f"{n}{draw}." if n.endswith(".") else f"{n}{draw}"
                 for n in rng.sample(pool, rng.randint(2, 4))]
        for name in names:
            house.add(name)
        _shared_profile(house, f"{folder}{draw}", "whose?")
        _shared_contacts(house, f"{folder}{draw}".lower(), "whose friend?")
        reads = {n: (_briefing(n), _contacts(n)) for n in names}
        while len(names) > 1:
            ends = names.pop(rng.randrange(len(names)))
            how = rng.choice(ENDS)
            _end(house, ends, how)
            for name in names:
                now = (_briefing(name), _contacts(name))
                if any(b and b != a for a, b in zip(reads[name], now)):
                    wrong.append((draw, ends, how, name, now))
                closed += now == ("", [])
                reads[name] = now
        for name in names:
            house.drop_row(name)
    assert wrong == [] and closed, wrong[:5]
