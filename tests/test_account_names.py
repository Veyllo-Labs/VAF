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



def _new(world, name):
    """The name a new account got."""
    async def go(db):
        return (await user_admin.create_local_user(db, username=name, password=PASSWORD)).username
    return world.h.run_db(go)


# (name, what the sentence says about it)
UNUSABLE = [
    ("alice.", "begin or end with a dot"), (".alice", "begin or end with a dot"),
    ("..", "at least one letter or digit"), ("@@@", "at least one letter or digit"),
    ("CON", "Windows reserves"), ("con.txt", "Windows reserves"), ("Lpt1", "Windows reserves"),
    ("a/b", "must not contain /"), ("../x", "must not begin or end with a dot"),
    ("a\\b", "must not contain \\"), ("a:b", "must not contain :"), ("a\tb", "control character"),
    ("ALEXAN~1", "~ followed by a digit"),
    ("scope_1234", "begin with scope_"), ("Scope_1234", "begin with scope_"),
    (f"a{FILLER}b", "nobody can see"), (f"zz{SELECTOR}", "nobody can see"),
    ("a\u200bb", "nobody can see"), ("a\ud800b", "half a character"),
]
USABLE = ["Anna M\u00fcller", "o'neil", "a_b", "\uae40\ucca0\uc218", "\u0e41\u0e21\u0e48",
          "\u041c\u0430\u0440\u0438\u044f", "al.ice", "x (2)", "42"]


@pytest.mark.parametrize("name,says", UNUSABLE, ids=lambda v: ascii(v))
def test_a_name_that_is_no_folder_of_its_own_is_refused(world, name, says):
    """MUTATION, one check of `_why_unusable` at a time: no `portable_entry_name`, no `unseen`, no
    letter or digit, no `scope_`, no surrogate - red."""
    with pytest.raises(UserAdminError) as refused:
        world.create(name)
    assert (refused.value.code, refused.value.http_status) == ("username_characters", 400)
    assert says in refused.value.message and world.row(name) is None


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
    """MUTATION: `first_admin` skips the shape for every name - red."""
    answer = first.h.client(None).post("/api/auth/bootstrap", json={"username": name, "password": PASSWORD})
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text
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
    return {str(p.relative_to(world.home)): p.read_bytes() for p in world.home.rglob("*")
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


def test_a_name_of_signs_never_opens_the_owners_files(world):
    """MUTATION: fall back to the owner's name for an empty reduced form - red."""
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
    new = {unicodedata.normalize("NFC", p).replace(os.sep, "/") for p in set(after) - set(before)}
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
    said = c.post("/api/front-office/knowledge", json={"filename": "a.txt", "content_base64": "YQ=="})
    assert said.status_code == 409 and "cannot be used as a folder name" in said.json()["detail"], said.text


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
    keys = CODES | {"login_leftover", "record_changed_meanwhile", "createFailed", "nameMissing"}
    assert len(texts) == 7
    for locale, said in texts.items():
        assert set(said) == keys and all(said.values()), locale
        assert {k: set(re.findall(r"\{(\w+)\}", v)) for k, v in said.items()} == {
            k: ({"min", "max"} if k == "username_invalid" else set()) for k in keys}, locale
    for key in keys:
        assert len({said[key] for said in texts.values()}) == 7, f"{key} repeats a language"
    server = (ROOT / "vaf/auth/user_admin.py").read_text(encoding="utf-8") + (ROOT / "vaf/api/user_routes.py").read_text(encoding="utf-8")
    assert '"login_leftover"' in server and '"record_changed_meanwhile"' in server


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
    included. MUTATION: `_only_ours` answers yes - red."""
    from vaf.core.verified_download import remove_tree_or_link
    rng, wrong, own = random.Random(463), [], 0
    draws = DRAWS // 3                     # each writes and reads a dozen files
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
                if seen:
                    wrong.append((draw, names, reader, seen))
        own += sum(_briefing(w) == f"mark of {w}" for w in wrote)
    assert wrong == [] and own > draws, wrong[:5]
