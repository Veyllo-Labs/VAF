# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The learning of a document reads what the account may read, at every read.

The real tools, the real job, the real /ws handler and real files; only the database, the
ingest, the model and the spawn are stand-ins, and the ingest writes down what reached the
store. A child is not started: the payload and the environment the spawn was given are handed
to `run_learn_job`, which is what the child runs.

Two made-up accounts below ``tmp_path``. A document is exchanged at fixed moments, so nothing
depends on timing. Every test names the mutation that turns it red."""
import asyncio
import contextlib
import hashlib
import io
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.tools.learn_job as lj
from account_store import install
from test_checked_file_is_opened import (  # noqa: F401 - accounts and handles are fixtures
    ALICE, MINE, OTHER, _link, _swapped_after_judging, accounts, handles)
from test_learn_job import _FakeGetDb
from vaf.core import pdf_extract
from vaf.core.config import Config, get_local_admin_scope_id
from vaf.core.learn_ledger import LearnLedger
from vaf.core.path_jail import JudgedEntry, PathEscape
from vaf.core.platform import Platform
from vaf.tools.filesystem import open_stored
from vaf.tools.learn_attached_knowledge import LearnAttachedKnowledgeTool
from vaf.tools.learn_document import LearnDocumentTool

CHAT = "green123456"
SECOND_ADMIN = "beef5678-0000-0000-0000-000000000000"
CHANGED = "changed while it was being opened; try again"
NO_ACCOUNT = ("Error: Nothing was learned: the account this document would be stored for is "
              "not valid.")
OUTSIDE = "Access denied: outside your own data"


def _book(pages) -> bytes:
    """A PDF with one text per page, written by hand so no PDF writer is needed."""
    pytest.importorskip("pdfplumber")
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    parts = [b"<< /Type /Catalog /Pages 2 0 R >>",
             f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
             b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        stream = f"BT /F1 12 Tf 40 700 Td ({text}) Tj ET".encode()
        parts += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} "
                  "0 R /Resources << /Font << /F1 3 0 R >> >> >>".encode(),
                  b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(parts, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table, size = len(out), len(parts) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, table))


def _pages(text: str, count: int):
    """More than the 50 characters below which a page counts as scanned."""
    return [f"{text} page {n} of the book, with enough words to count as text." for n in
            range(1, count + 1)]


@pytest.fixture
def store(accounts, monkeypatch):
    """What reached the database (``texts``, ``scopes``, ``offsets``), what was deleted, and
    what was spawned. ``after(n)`` is called once the n-th batch is stored."""
    seen = SimpleNamespace(texts=[], scopes=[], origins=[], offsets=[], deleted=[], spawned=[],
                           after=lambda _n: None, inline=False, owner=None)

    async def ingest(_db, *, content_markdown, user_scope_id, section_offset=0,
                     request_origin=None, **_kwargs):
        seen.origins.append(request_origin)
        seen.texts.append(content_markdown)
        seen.scopes.append(user_scope_id)
        seen.offsets.append(section_offset)
        seen.after(len(seen.texts))
        return {"created": 1}

    class Pipeline:
        def __init__(self, _db):
            pass

        async def ingest(self, **_kwargs):
            pass

        async def delete_by_tag(self, tag, **_kwargs):
            seen.deleted.append(tag)

        async def delete_document_sections(self, tag, **_kwargs):
            pass

    def spawn(agent_type, _text, *, payload, extra_env, **_kwargs):
        assert agent_type == "learn_agent"
        seen.spawned.append((payload, extra_env))
        return SimpleNamespace(marker="started", task_id="t1")

    real = Config.get

    def config(_cls, key, default=None):
        if key == "sub_agents_in_separate_terminals":
            return not seen.inline
        if key == "learn_batch_pages":
            return 2
        if key == "local_admin_scope_id" and seen.owner:
            return seen.owner
        return real(key, default)

    monkeypatch.setattr(Config, "get", classmethod(config))
    monkeypatch.setattr("vaf.memory.database.get_db", _FakeGetDb)
    monkeypatch.setattr("vaf.memory.rag.RagPipeline", Pipeline)
    monkeypatch.setattr("vaf.tools.learn_document.ingest_document_knowledge", ingest)
    monkeypatch.setattr("vaf.tools.learn_document._summarize_doc_from_contexts",
                        lambda *_a: ("", []))
    monkeypatch.setattr("vaf.core.subagent_spawn.spawn_subagent", spawn)
    monkeypatch.setattr("vaf.core.progress.StatePublisher.publish", lambda *_a, **_k: True)
    monkeypatch.setattr(lj, "_child_generate_fn", lambda: lambda _prompt: "")
    for name in ("VAF_USER_SCOPE_ID", "VAF_USER_ROLE", "VAF_TASK_ID", "VAF_IN_SUBAGENT_TERMINAL"):
        monkeypatch.delenv(name, raising=False)
    return seen


AGENT = SimpleNamespace(_generate_for_compaction=lambda _prompt: "")


def _learn_document(monkeypatch, path, scope, role):
    return LearnDocumentTool().run(path=str(path), document_title="Book", _agent=AGENT,
                                   user_scope_id=scope, user_role=role)


def _learn_attached(monkeypatch, path, scope, role):
    opened = []
    chat = SimpleNamespace(runtime_state={"sidebar_documents": [
        {"name": "Book", "path": str(path), "content": "preview"}]})
    monkeypatch.setattr("vaf.core.session.SessionManager.load",
                        lambda _self, chat_id: opened.append(chat_id) or chat)
    answer = LearnAttachedKnowledgeTool().run(confirm_learn=True, session_id=CHAT, _agent=AGENT,
                                              user_scope_id=scope, user_role=role)
    assert bool(opened) is (answer != NO_ACCOUNT), "whose chat it is was asked after opening it"
    return answer


TOOLS = {"learn_document": _learn_document, "learn_attached_knowledge": _learn_attached}


def _child(payload, env) -> str:
    """What the learn child does with what it was started with."""
    with pytest.MonkeyPatch.context() as patch:
        for name, value in env.items():
            patch.setenv(name, value)
        return lj.run_learn_job(payload)


def _job(path, scope=ALICE, role="user", **spec) -> str:
    env = {"VAF_USER_SCOPE_ID": scope, "VAF_USER_ROLE": role}
    return _child(lj.LearnJobSpec(path=str(path), document_title="Book", doc_tag="doc-book",
                                  **spec).to_json(), {k: v for k, v in env.items() if v})


def _pair(accounts, name="book.txt", make=lambda text: text.encode()) -> Path:
    """The same name in both accounts' folders, each with its own text."""
    for folder, text in zip(accounts, (MINE, OTHER)):
        (folder / "a" / "b" / name).write_bytes(make(text))
    return accounts[0] / "a" / "b" / name


def _replaced_by_link(accounts, below: str) -> None:
    mine, other = accounts
    (mine / below).rename(mine / "gone")
    _link(mine / below, other / below)


def _nothing_foreign(store, answer: str) -> None:
    assert not [t for t in store.texts if OTHER in t], store.texts
    assert OTHER not in answer and "cafe1234" not in answer, answer


def _ledgers() -> dict:
    folder = Platform.vaf_dir() / "subagent_queue" / "learn_ledgers"
    return {p.name: p.read_bytes() for p in folder.glob("*")} if folder.is_dir() else {}


# -- the account's own rule, at every read -----------------------------------------------------

@pytest.mark.parametrize("place", ["a/b/book.txt", "a/b", "a"])
def test_the_job_judges_the_document_again(accounts, store, monkeypatch, place):
    """The tool judged the account's own file; what lies there when the job reads is a link to
    another account's. MUTATION: open by path in `_learn_batches_async` - red. Leave out
    `user_jail` in `run_learn_job` - red."""
    path = _pair(accounts)
    assert _learn_document(monkeypatch, path, ALICE, "user") == "started"
    assert "Learned" in _child(*store.spawned[0]) and store.texts == [MINE]
    store.texts.clear()
    _replaced_by_link(accounts, place)
    answer = _child(*store.spawned[0])
    assert answer == f'"Book" was not learned: {OUTSIDE}' and store.texts == []
    _nothing_foreign(store, answer)


def test_the_job_reads_no_file_of_another_account(accounts, store):
    """MUTATION: leave out `user_jail` in `run_learn_job` - red."""
    _pair(accounts)
    answer = _job(accounts[1] / "a" / "b" / "book.txt")
    assert OUTSIDE in answer and store.texts == [] and _ledgers() == {}


def test_a_link_inside_the_accounts_own_folder_is_followed(accounts, store):
    """MUTATION: refuse ``entry.is_link`` in `open_stored` - red."""
    link = accounts[0] / "link.txt"
    _link(link, _pair(accounts))
    assert "Learned" in _job(link) and store.texts == [MINE]


# -- the file that is read is the one that was judged --------------------------------------------

def test_the_first_read_is_of_the_judged_file(accounts, handles, store):
    """Checksum and page count. MUTATION: judge with `walk_allowed(path).start()`, then open
    the path - red."""
    path = _pair(accounts)
    with _swapped_after_judging(accounts, "a/b"):
        answer = _job(path)
    assert CHANGED in answer and store.texts == [] and _ledgers() == {}
    _nothing_foreign(store, answer)


def test_a_batch_is_read_from_the_judged_file(accounts, handles, store):
    """MUTATION: judge with `walk_allowed(path).start()`, then open the path - red."""
    path = _pair(accounts, "book.pdf", lambda text: _book(_pages(text, 6)))
    swap = contextlib.ExitStack()

    def after(count):
        if count == 1:
            swap.enter_context(_swapped_after_judging(accounts, "a/b"))
    store.after = after
    with swap:
        answer = _job(path)
    assert '"Book" failed' in answer and CHANGED in answer
    assert len(store.texts) == 1 and f"{MINE} page 2 " in store.texts[0]
    _nothing_foreign(store, answer)


def test_the_tool_looks_into_the_judged_file(accounts, handles, store, monkeypatch):
    """MUTATION: hand `extract_pdf_markdown` the path in `LearnDocumentTool.run` - red. Leave
    out its own ``except PathEscape`` - red."""
    path = _pair(accounts, "book.pdf", lambda text: _book(_pages(text, 1)))
    read = []
    real = pdf_extract.extract_pdf_markdown
    monkeypatch.setattr(pdf_extract, "extract_pdf_markdown",
                        lambda *a, **k: read.append(real(*a, **k)) or read[-1])
    with _swapped_after_judging(accounts, "a/b"):
        answer = _learn_document(monkeypatch, path, ALICE, "user")
    assert answer == f"[ERROR] the file or its folder {CHANGED}"
    assert read == [] and store.spawned == []


@pytest.mark.parametrize("read", ["first", "batch", "probe"])
def test_what_was_opened_is_what_is_read(accounts, handles, store, monkeypatch, read):
    """The exchange comes once the judged file is open: what is read is still that file, and the
    next read is refused. MUTATION, for each of the three: open the path a second time after
    `open_stored` - red."""
    if os.name == "nt":
        pytest.skip("a folder with an open file in it cannot be moved there")
    path = _pair(accounts, "book.pdf", lambda text: _book(_pages(text, 6)))
    own = hashlib.sha256(path.read_bytes()).hexdigest()
    real, opened, probed = JudgedEntry.open, [], []
    extract = pdf_extract.extract_pdf_markdown

    def open_it(entry):
        fh = real(entry)
        opened.append(entry)
        if len(opened) == (3 if read == "batch" else 1):       # the checksum, batch 1, batch 2
            _replaced_by_link(accounts, "a/b")
        return fh

    monkeypatch.setattr(JudgedEntry, "open", open_it)
    if read == "probe":
        monkeypatch.setattr(pdf_extract, "extract_pdf_markdown",
                            lambda *a, **k: probed.append(extract(*a, **k)) or probed[-1])
        assert _learn_document(monkeypatch, path, ALICE, "user") == "started"
        assert MINE in probed[0]["markdown"] and OTHER not in probed[0]["markdown"]
        return
    answer = _job(path)
    assert '"Book" failed' in answer and OUTSIDE in answer
    _nothing_foreign(store, answer)
    assert LearnLedger.load("doc-book", ALICE).content_sha256 == own
    assert len(store.texts) == (2 if read == "batch" else 0)


# -- a refused document changes nothing ----------------------------------------------------------

def test_a_refused_document_leaves_what_is_stored(accounts, store):
    """MUTATION: move the first open below the ``force_relearn`` block - red."""
    path = _pair(accounts)
    LearnLedger(doc_tag="doc-book", source_path=str(path), content_sha256="x",
                user_scope_id=ALICE, session_id="", total_pages=1, batch_pages=1,
                total_batches=1, status="stopped").save()
    before = _ledgers()
    assert len(before) == 1
    _replaced_by_link(accounts, "a/b/book.txt")
    answer = _job(path, force_relearn=True)
    assert OUTSIDE in answer and str(path) not in answer
    assert store.deleted == [] and store.texts == [] and _ledgers() == before


def test_an_exchange_between_batches_keeps_what_is_finished(accounts, store):
    """MUTATION: open the path without judging it for the batches - red."""
    path = _pair(accounts, "book.pdf", lambda text: _book(_pages(text, 6)))
    store.after = lambda count: count == 1 and _replaced_by_link(accounts, "a/b")
    answer = _job(path)
    assert '"Book" failed' in answer and OUTSIDE in answer
    _nothing_foreign(store, answer)
    ledger = LearnLedger.load("doc-book", ALICE)
    assert ledger.status == "failed" and ledger.done_batch_indices() == {0}

    mine = accounts[0]
    (mine / "a" / "b").unlink()
    (mine / "gone").rename(mine / "a" / "b")
    store.after = lambda _count: None
    assert "6 of 6 page(s)" in _job(path)
    assert store.offsets == [0, 1, 2]
    for text, first in zip(store.texts, (1, 3, 5)):
        assert f"{MINE} page {first} " in text and f"{MINE} page {first + 1} " in text
    assert _ledgers() == {}


# -- the account ---------------------------------------------------------------------------------

@pytest.mark.parametrize("scope", ["not-a-scope", "   ", "ab12cd34", f" {ALICE}"])
@pytest.mark.parametrize("lane", [*TOOLS, "child"])
def test_an_account_nobody_can_name_learns_nothing(accounts, store, monkeypatch, lane, scope):
    """The document lies where the file jail of that text would allow it, so it is the account
    alone that is refused. MUTATION: return None on the ``ValueError`` in `learn_scope` - red."""
    folder = accounts[0].parent / scope.replace("-", "").lower()[:8]
    if folder.name.strip():
        folder.mkdir(exist_ok=True)
    else:
        folder = accounts[0]
    path = folder / "book.txt"
    path.write_text(MINE, encoding="utf-8")
    if lane == "child":
        answer = _job(path, scope)
    else:
        store.inline = True
        answer = TOOLS[lane](monkeypatch, path, scope, "user")
    assert answer == NO_ACCOUNT
    assert store.texts == [] and store.spawned == [] and _ledgers() == {}


@pytest.mark.parametrize("lane", [*TOOLS, "child"])
def test_another_accounts_scope_reaches_only_that_accounts_files(accounts, store, monkeypatch,
                                                                 lane):
    """MUTATION: leave out `user_jail` in `run_learn_job` - red for the child."""
    path = _pair(accounts)
    stranger = "cafe1234-0000-0000-0000-000000000000"
    answer = (_job(path, stranger) if lane == "child"
              else TOOLS[lane](monkeypatch, path, stranger, "user"))
    assert OUTSIDE in answer
    assert store.texts == [] and store.spawned == []


def test_whose_document_it_is():
    """MUTATION: refuse the owner's own spelling in `learn_scope` - red (below, too)."""
    assert lj.learn_scope(None) is None and lj.learn_scope("") is None
    assert str(lj.learn_scope(ALICE)) == ALICE
    assert lj.learn_scope(lj.learn_scope(ALICE)) == lj.learn_scope(ALICE)


READERS = {
    "no account": (None, None),
    "the owner": ("OWNER", None),
    "an owner whose scope is no UUID": ("the-owner", None),
    "a second administrator": (SECOND_ADMIN, "admin"),
}


@pytest.mark.parametrize("who", READERS)
@pytest.mark.parametrize("tool", TOOLS)
def test_an_administrator_learns_a_document_outside_their_folder(accounts, store, monkeypatch,
                                                                 tool, who):
    """In the call and in the child, which gets the account as it came. MUTATION, one at a
    time: leave ``user_role`` out of what `learn_attached_knowledge` hands over - red; out of
    the child's jail - red; hand the child the parsed scope - red for the owner."""
    scope, role = READERS[who]
    if scope == "OWNER":
        scope = get_local_admin_scope_id()
    elif scope == "the-owner":
        store.owner = scope
    path = _pair(accounts)
    stored = None if scope in (None, "the-owner") else scope

    assert TOOLS[tool](monkeypatch, path, scope, role) == "started"
    payload, env = store.spawned[0]
    assert env == {"VAF_USER_SCOPE_ID": scope or "", "VAF_USER_ROLE": role or ""}
    assert "Learned" in _child(payload, env)
    store.inline = True
    assert "Learned" in TOOLS[tool](monkeypatch, path, scope, role)
    assert store.texts == [MINE, MINE]
    assert [s and str(s) for s in store.scopes] == [stored, stored]


@pytest.mark.parametrize("tool", TOOLS)
def test_the_child_gets_the_callers_account_and_none_of_the_environment(accounts, store,
                                                                        monkeypatch, tool):
    """The child inherits this process's environment, so what the caller has not is written
    empty. MUTATION: fall back to ``VAF_USER_ROLE`` of the process in `LearnDocumentTool.run` -
    red. Leave an empty role or scope out of the child's values - red."""
    path = _pair(accounts)
    for name, value in (("VAF_USER_SCOPE_ID", SECOND_ADMIN), ("VAF_USER_ROLE", "admin")):
        monkeypatch.setenv(name, value)
    for scope in (ALICE, None):
        assert TOOLS[tool](monkeypatch, path, scope, None) == "started"
        payload, env = store.spawned.pop()
        assert env == {"VAF_USER_SCOPE_ID": scope or "", "VAF_USER_ROLE": ""}
        assert "Learned" in _child(payload, env)
    assert [s and str(s) for s in store.scopes] == [ALICE, None]
    # The jail of the child is the ordinary account's, as the tool's is.
    _child(lj.LearnJobSpec(path=str(accounts[1] / "a" / "b" / "book.txt")).to_json(),
           {"VAF_USER_SCOPE_ID": ALICE, "VAF_USER_ROLE": ""})
    assert store.texts == [MINE, MINE]


@pytest.mark.parametrize("lane", [*TOOLS, "child"])
def test_a_role_without_an_account_learns_nothing(accounts, store, monkeypatch, lane):
    """No account reads as the machine owner, and an ordinary role says it is not. MUTATION:
    leave the role out of `learn_scope` - red; out of what one of the three hands it - red."""
    path = _pair(accounts)
    for role, learned in (("user", False), ("admin", True), ("", True)):
        answer = (_job(path, None, role) if lane == "child"
                  else TOOLS[lane](monkeypatch, path, None, role))
        assert (answer != NO_ACCOUNT) is learned, answer
        assert bool(store.texts or store.spawned) is learned
        store.texts.clear()
        store.spawned.clear()


def test_the_attached_tool_is_told_the_role():
    """The dispatcher assigns what is declared. MUTATION: take ``user_role`` out of the
    declaration - red."""
    assert "user_role" in LearnAttachedKnowledgeTool.identity_kwargs


# -- the learn button ----------------------------------------------------------------------------

@pytest.fixture
def server():
    """Asked for before `store`: the server's modules take `get_db` at import, and one imported
    under the stand-in would keep it for every later test."""
    from server_app import shared_app
    return shared_app()


def _press(server, monkeypatch, path, scope, role):
    """The button, through the real /ws handler: (the answer, the checksums looked up)."""
    import jwt
    from starlette.testclient import TestClient

    looked_up = []

    async def standing(_scope):
        return "unknown", ""

    async def completed(digest, user_scope_id, source=None):
        looked_up.append((digest, str(user_scope_id)))

    chat = SimpleNamespace(runtime_state={"sidebar_documents": [
        {"id": "d" * 32, "name": "book.txt", "path": str(path)}]})
    monkeypatch.setattr("vaf.auth.permissions.account_standing_async", standing)
    monkeypatch.setattr("vaf.auth.crypto.get_jwt_secret", lambda: "s" * 32)
    monkeypatch.setattr(lj, "find_completed_learn", completed)
    monkeypatch.setattr("vaf.harness.web_server._ws_session_owner_ok", lambda *_a, **_k: (True, chat))
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "alice", "user_scope_id": scope, "username": "alice",
                        "role": role}, "s" * 32, algorithm="HS256")
    client = TestClient(server, client=("127.0.0.1", 40002))
    with client.websocket_connect(f"/ws?token={token}") as ws:
        ws.send_text(json.dumps({"type": "learn_document_start", "sessionId": CHAT,
                                 "name": "book.txt"}))
        while True:
            frame = ws.receive_json()
            if str(frame.get("type", "")).startswith("learn_"):
                return frame, looked_up


STARTED = {"type": "learn_started", "sessionId": CHAT, "id": "d" * 32, "name": "book.txt",
           "taskId": "t1"}
DENIED = {"type": "learn_denied", "sessionId": CHAT, "id": "d" * 32, "name": "book.txt",
          "reason": "no_persisted_file"}


@pytest.mark.parametrize("case", ["own file", "linked file", "linked folder",
                                  "linked folder, second administrator"])
def test_the_learn_button_starts_for_a_file_the_account_may_read(server, accounts, store,
                                                                 monkeypatch, case):
    """MUTATION: checksum the path without judging it - red for the linked folder. Leave the
    role out of the handler's jail - red for the administrator."""
    mine, other = accounts
    who = (SECOND_ADMIN, "admin") if "administrator" in case else (ALICE, "user")
    if "administrator" in case:
        mine = mine.parent / SECOND_ADMIN[:8]
    for folder, text in ((mine, MINE), (other, OTHER)):
        (folder / CHAT / "attachments").mkdir(parents=True)
        (folder / CHAT / "attachments" / "book.txt").write_text(text, encoding="utf-8")
    attached = mine / CHAT / "attachments"
    path, text = attached / "book.txt", MINE
    if case == "linked file":
        path.unlink()
        _link(path, other / CHAT / "attachments" / "book.txt")
    elif case != "own file":
        attached.rename(mine / "gone")
        _link(attached, other / CHAT / "attachments")
        text = OTHER
    frame, looked_up = _press(server, monkeypatch, path, *who)
    if case in ("own file", "linked folder, second administrator"):
        assert frame == STARTED
        assert looked_up == [(hashlib.sha256(text.encode()).hexdigest(), who[0])]
        assert "Learned" in _child(*store.spawned[0]) and store.texts == [text]
    else:
        assert frame == DENIED and store.spawned == [] and looked_up == []


def test_the_button_hands_the_child_the_connections_account(server, accounts, store, monkeypatch):
    """And the document it learns. MUTATIONS: leave an empty role out of the child's values in the
    handler - red; leave the document's id out of the job - red."""
    monkeypatch.setenv("VAF_USER_ROLE", "admin")
    attached = accounts[0] / CHAT / "attachments"
    attached.mkdir(parents=True)
    (attached / "book.txt").write_text(MINE, encoding="utf-8")
    assert _press(server, monkeypatch, attached / "book.txt", ALICE, None)[0] == STARTED
    assert store.spawned[0][1] == {"VAF_USER_SCOPE_ID": ALICE, "VAF_USER_ROLE": ""}
    assert json.loads(store.spawned[0][0])["document_id"] == "d" * 32


NOT_NAMED = ("The tool 'learn_document' is not enabled for your account. "
             "An administrator can enable it in user management.")


@pytest.mark.parametrize("allowed, down, who, reason", [
    (["learn_document"], False, (ALICE, "user"), None),
    (["read_file"], False, (ALICE, "user"), "tool_not_allowed"),
    (["learn_document"], True, (ALICE, "user"), "permission_unreadable"),
    (["read_file"], True, (SECOND_ADMIN, "admin"), None)])
def test_the_button_asks_for_the_tool(server, accounts, store, monkeypatch, allowed, down, who, reason):
    """The button does what `learn_document` does, so the account's list decides it, off the event
    loop. MUTATIONS: drop the question from the handler - red for both refusals; ask it without
    the role - red for the administrator; ask it on the loop - red."""
    from vaf.core import tool_dispatch
    account_store = install(monkeypatch)
    account_store.permissions[who[0]] = {"tools": allowed}
    account_store.down = down
    asked, real = [], tool_dispatch.account_refusal

    def ask(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            asked.append("on the loop")
        except RuntimeError:
            asked.append("on a thread")
        return real(*args, **kwargs)
    monkeypatch.setattr(tool_dispatch, "account_refusal", ask)
    attached = accounts[0].parent / who[0][:8] / CHAT / "attachments"
    attached.mkdir(parents=True)
    (attached / "book.txt").write_text(MINE, encoding="utf-8")
    frame, looked_up = _press(server, monkeypatch, attached / "book.txt", *who)
    assert asked == ["on a thread"]
    if reason is None:
        assert frame == STARTED and len(store.spawned) == 1
        return
    assert (frame["type"], frame["reason"]) == ("learn_denied", reason)
    assert store.spawned == [] and looked_up == []
    if reason == "tool_not_allowed":
        assert frame["message"] == NOT_NAMED
    else:
        assert "could not be read just now" in frame["message"]


# -- a document uploaded in Settings ---------------------------------------------------------------

def test_a_document_uploaded_for_the_front_office_is_learned(accounts, store):
    """It lies in VAF's own data folder, which is closed to the file tools' rule. MUTATION:
    leave out ``open_document`` in `start_background_learn` - red."""
    path = Platform.vaf_dir() / "users" / "alice" / "front_office" / "knowledge" / "book.txt"
    path.parent.mkdir(parents=True)
    path.write_text(MINE, encoding="utf-8")
    with pytest.raises(PathEscape):
        open_stored(path)
    done, outcomes = threading.Event(), []
    assert lj.start_background_learn(
        lj.LearnJobSpec(path=str(path), document_title="Book", doc_tag="doc-fo-book",
                        source="front_office"),
        user_scope_id=ALICE, on_done=lambda outcome: outcomes.append(outcome) or done.set())
    assert done.wait(30)
    assert outcomes[0].status == "complete", outcomes[0].error
    assert store.texts == [MINE]


# -- what an open document reads as ------------------------------------------------------------------

def test_a_long_book_is_learned_whole(accounts, store):
    """MUTATION: leave out ``first_page`` in `_extract_batch` - red."""
    path = accounts[0] / "book.pdf"
    path.write_bytes(_book(_pages(MINE, 120)))
    answer = _job(path)
    assert "120 of 120 page(s)" in answer and len(store.texts) == 60
    assert store.texts == [
        pdf_extract.extract_pdf_markdown(path, first_page=first, max_pages=2)["markdown"]
        for first in range(1, 121, 2)]
    for page in range(1, 121):
        assert f"{MINE} page {page} " in store.texts[(page - 1) // 2]


def test_a_scanned_book_is_read_from_its_pictures(accounts, store, monkeypatch):
    """MUTATION: ``ocr_fallback=False`` in `_extract_batch` - red."""
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL")
    monkeypatch.setattr(pdf_extract, "resolve_ocr_engine", lambda: ("vision", ""))
    monkeypatch.setattr("vaf.core.vision_infer.vision_infer", lambda *_a, **_k: "READ " * 20)
    path = accounts[0] / "book.pdf"
    path.write_bytes(_book(["x"]))
    assert "Learned" in _job(path)
    assert len(store.texts) == 1 and "READ READ" in store.texts[0]


def test_a_text_file_is_read_with_one_kind_of_line_end(accounts, store):
    """One newline for every kind of line end, and a mark for bytes that are no UTF-8.
    MUTATION: ``errors="strict"`` in `_extract_batch` - red; ``newline=""`` - red."""
    path = accounts[0] / "book.txt"
    path.write_bytes(b"one\r\ntwo\rthree\n\xff end \xc3\xa4")
    assert "Learned" in _job(path)
    assert store.texts == ["one\ntwo\nthree\n\ufffd end \u00e4"]


def test_the_checksum_is_of_the_whole_open_file():
    """MUTATION: leave out the seek in `file_sha256` - red."""
    from vaf.core.learn_ledger import file_sha256
    fh = io.BytesIO(b"abc" * 1000)
    fh.seek(5)
    assert file_sha256(fh) == hashlib.sha256(b"abc" * 1000).hexdigest()


# -- who asked for it ----------------------------------------------------------------------------

@pytest.mark.parametrize("lane", ["a file", "text only"])
@pytest.mark.parametrize("asked_by", ["veyllo_app", None])
def test_what_another_agent_asked_to_learn_carries_its_origin(accounts, store, monkeypatch,
                                                              lane, asked_by):
    """The chat's attachments, through the real dispatcher: with a file (the learn job, in a
    child) and with the stored text alone. An origin among the model's own arguments counts for
    nothing. MUTATION: drop "request_origin" from the tool's `identity_kwargs` - red; leave it out
    of either call in `LearnAttachedKnowledgeTool.run` - red for that lane; hand over a fixed
    value - red."""
    from vaf.core.tool_dispatch import ToolCaller
    path = _pair(accounts)
    document = {"name": "Book", "path": str(path) if lane == "a file" else "", "content": MINE}
    monkeypatch.setattr("vaf.core.session.SessionManager.load", lambda _self, _chat: SimpleNamespace(
        runtime_state={"sidebar_documents": [document]}))
    monkeypatch.setattr("vaf.core.trust.get_tool_policy", lambda *_a, **_k: "always")

    class _WithAgent(LearnAttachedKnowledgeTool):
        """`_agent` is the chat agent's own lane key; the caller here has no agent to give."""
        def run(self, **kwargs):
            return super().run(**{**kwargs, "_agent": AGENT})

    tool = _WithAgent()
    answer = ToolCaller({tool.name: tool}, user_scope_id=ALICE, user_role="user", session_id=CHAT,
                        request_origin=asked_by).execute(
        tool.name, {"confirm_learn": True, "request_origin": "somebody"})
    if lane == "a file":
        [(payload, env)] = store.spawned
        answer = _child(payload, env)
    assert "Learned" in answer
    assert store.texts == [MINE] and store.origins == [asked_by]
