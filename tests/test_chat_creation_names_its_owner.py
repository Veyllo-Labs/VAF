# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every lane that creates a chat file names its owner.

A chat file with no `metadata.user_scope_id` is the machine owner's (`is_session_owner`): the
open gate refuses it to every other account, and the boot claim (`claim_unscoped`) stamps the
admin scope on it for good. So a lane that creates a chat FOR an account and drops the owner
it knows locks that account out of its own chat: at once (while its first turn waits in the
queue) and permanently after a restart, because the runner never relabels an owned chat.
MEASURED BEFORE THE FIX: the web's first message into a fresh chat with side context (seven
branches), `send_telegram`'s outbound-first chat, `document_viewer` and `cloud_storage
show_in_viewer` into a chat with no file, and the report viewer all wrote such files; the
report viewer, `vaf run`'s prompt-lane fallback and, for the machine owner, the web's document
panel also replaced a chat that could not be read with an empty one.

`SessionManager.load_or_new(session_id, *, user_scope_id)` is the one way to open a chat that
may have no file yet, with the owner a required keyword. The guard at the end refuses a new
chat construction anywhere in `vaf/` that bypasses it or `new`.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core.task_queue import TaskQueue

REPO = Path(__file__).resolve().parents[1]
ADMIN = "12345678-1234-5678-1234-567812345678"     # synthetic machine owner
# ALICE and BOB share the first 8 hex digits, which is all `default_session_id` keeps, so
# they have the same default chat id; a test about another account's default chat uses CAROL.
ALICE = "ab12cd34-0000-4000-8000-000000000001"     # synthetic account
BOB = "ab12cd34-0000-4000-8000-000000000002"       # synthetic account
FRESH = "green123456"                              # a minted id with no file yet


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A scratch session store, with the machine owner's scope pinned."""
    import vaf.core.config as config_mod
    import vaf.core.session as session_mod
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions_dir)
    # The module-global manager a lookup creates would keep this scratch store for every
    # later test file; scoped here, it is dropped with the fixture.
    monkeypatch.setattr(session_mod, "_manager", None)
    monkeypatch.setattr(config_mod, "get_local_admin_scope_id", lambda: ADMIN)
    # The attachment index is another store; these tests are about the chat file.
    import vaf.memory.attachment_rag as attachment_rag

    async def _index_async(**kwargs):
        return None
    monkeypatch.setattr(attachment_rag, "index_session_attachments_sync", lambda **k: None)
    monkeypatch.setattr(attachment_rag, "index_session_attachments_async", _index_async)
    return session_mod.SessionManager(storage_dir=str(sessions_dir))


def _file(mgr, sid) -> Path:
    from vaf.core.session import session_file_paths
    for path in session_file_paths(mgr.storage_dir, sid):
        if path.exists():
            return path
    raise AssertionError(f"no file for {sid}")


def _has_file(mgr, sid) -> bool:
    from vaf.core.session import session_file_paths
    return any(p.exists() for p in session_file_paths(mgr.storage_dir, sid))


def _owner(mgr, sid):
    return (mgr.load(sid, restore_state=False, repoint=False).metadata or {}).get("user_scope_id")


def _unreadable(mgr, sid, owner=BOB) -> bytes:
    """A stored chat with one message and one damaged byte: it exists and cannot be read
    (encrypted, the tag no longer matches; plaintext, the byte is no valid UTF-8)."""
    s = mgr.new(name="Damaged", user_scope_id=owner)
    s.id = sid
    s.add_message("user", "a line that must survive")
    mgr.save(s, sync_state=False)
    path = _file(mgr, sid)
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    path.write_bytes(bytes(raw))
    with pytest.raises(Exception) as err:
        mgr.load(sid, restore_state=False, repoint=False)
    assert not isinstance(err.value, FileNotFoundError)
    return bytes(raw)


def _assert_owned_by(mgr, sid, scope):
    """The chat is the account's, the account's gate admits it, and a claim takes nothing."""
    from vaf.core.session import session_access_allowed
    assert _owner(mgr, sid) == scope, "the chat was created without its owner"
    allowed, _ = session_access_allowed(mgr, sid, user_scope_id=scope, is_admin=False)
    assert allowed, "the account is refused its own new chat"
    assert mgr.claim_unscoped(ADMIN) == 0, "a claim at boot took the account's chat"
    assert _owner(mgr, sid) == scope


# ── T1: the primitive ────────────────────────────────────────────────────────────────────

def test_a_missing_chat_is_created_with_the_owner_and_not_saved(store):
    """MUTATION: drop the stamp in load_or_new - red."""
    s = store.load_or_new(FRESH, user_scope_id=ALICE, repoint=False)
    assert s.id == FRESH and s.metadata["user_scope_id"] == ALICE
    assert not _has_file(store, FRESH), "load_or_new saved; the caller saves"
    assert store.current is None, "repoint=False moved the current session"
    s = store.load_or_new(FRESH, user_scope_id=ALICE, name="Named")
    assert store.current is s and s.name == "Named"
    store.save(s, sync_state=False)
    assert _owner(store, FRESH) == ALICE


@pytest.mark.parametrize("scope", [None, "", "  "])
def test_no_scope_records_no_owner(store, scope):
    s = store.load_or_new(FRESH, user_scope_id=scope)
    assert "user_scope_id" not in s.metadata


def test_an_existing_chat_keeps_its_owner_and_its_bytes(store):
    s = store.new(name="Bobs", user_scope_id=BOB)
    s.id = "red654321"
    s.add_message("user", "hello")
    store.save(s, sync_state=False)
    before = _file(store, "red654321").read_bytes()
    got = store.load_or_new("red654321", user_scope_id=ALICE)
    assert got.metadata["user_scope_id"] == BOB
    assert [m.content for m in got.messages] == ["hello"]
    assert _file(store, "red654321").read_bytes() == before


def test_an_unreadable_chat_raises_and_is_left_alone(store):
    """MUTATION: catch Exception instead of FileNotFoundError in load_or_new - red."""
    raw = _unreadable(store, "red654321")
    with pytest.raises(Exception) as err:
        store.load_or_new("red654321", user_scope_id=ALICE)
    assert not isinstance(err.value, FileNotFoundError)
    assert _file(store, "red654321").read_bytes() == raw


def test_an_id_that_names_no_file_is_refused(store):
    from vaf.core.session import InvalidSessionId
    with pytest.raises(InvalidSessionId):
        store.load_or_new("../escape", user_scope_id=ALICE)


def test_the_owner_is_a_required_keyword():
    """MUTATION: give user_scope_id a default of None - red."""
    from vaf.core.session import SessionManager
    param = inspect.signature(SessionManager.load_or_new).parameters["user_scope_id"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty


def test_append_background_message_creates_through_the_primitive(store):
    saved = store.append_background_message("telegram_777", "hi", create=True,
                                            name="Telegram 777", user_scope_id=ALICE)
    assert saved is not None and _owner(store, "telegram_777") == ALICE
    assert store.append_background_message("telegram_778", "hi") is None
    assert not _has_file(store, "telegram_778")


# ── T2: the web's first message into a fresh chat, through the real /ws handler ─────────

@pytest.fixture
def web(store, monkeypatch):
    import vaf.auth.crypto as crypto
    import vaf.auth.permissions as permissions
    import vaf.core.task_queue as tq_mod
    import vaf.harness.web_server as server

    monkeypatch.setattr(server, "session_mgr", store)

    async def _unknown(scope):
        return ("unknown", "")
    monkeypatch.setattr(permissions, "account_standing_async", _unknown)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    monkeypatch.setattr(tq_mod, "enqueue_system_command", lambda command, **k: None)
    monkeypatch.setattr(TaskQueue, "_instance", None)
    tq = TaskQueue()
    tq._legacy_mode = True
    yield SimpleNamespace(server=server, store=store, tq=tq)
    TaskQueue._instance = None


@contextlib.contextmanager
def _connect(scope, name):
    import jwt
    from starlette.testclient import TestClient
    from server_app import shared_app
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": name, "user_scope_id": scope, "username": name, "role": "user"},
                       "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("127.0.0.1", 40002)).websocket_connect(
            f"/ws?token={token}") as ws:
        yield ws


def _drain(ws, kind="history_update", timeout=10.0):
    """Read until the auto-load's frame, so the chat frame is handled after the connect."""
    seen = []

    def read():
        try:
            while True:
                msg = ws.receive_json()
                seen.append(msg)
                if msg.get("type") == kind:
                    return
        except Exception:
            return
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    assert seen and seen[-1].get("type") == kind, [m.get("type") for m in seen]


def _browser(monkeypatch):
    import vaf.core.browser_interactive as bi
    lease = SimpleNamespace(snapshot_context=lambda sid: {"url": "https://example.org/",
                                                          "selection": "picked"})
    monkeypatch.setattr(bi, "manager_for_session", lambda sid: lease)


def _vision(monkeypatch):
    import vaf.core.vision_infer as vi
    monkeypatch.setattr(vi, "vision_infer", lambda images, prompt: "a red square")


def _sidebar(monkeypatch):
    import vaf.harness.web_server as server

    async def _contents(docs, **kwargs):
        return [{"name": "notes.txt", "content": "notes as text", "data": "aGk="}]
    monkeypatch.setattr(server, "process_files_to_sidebar_list", _contents)


# (label, chat frame fields, patch, the runtime_state key it writes)
_SIDE_CONTEXT = [
    ("editor document", {"editorDocument": {"name": "Draft", "content": "Once upon a time"}},
     None, "editor_document"),
    ("code viewer", {"codeViewerFile": {"name": "a.py", "content": "print(1)"}},
     None, "code_viewer_file"),
    ("browser context", {}, _browser, "browser_context"),
    ("image viewer", {"imageViewerContext": {"description": "a cat on a mat"}},
     None, "image_viewer_context"),
    ("marked region", {"markedRegion": {"name": "a.png", "annotated": "data:image/png;base64,aGk="}},
     _vision, "marked_region_answer"),
    ("editor selections", {"editorSelections": [{"start": 0, "end": 4, "text": "Once"}]},
     None, "editor_selections"),
    ("sidebar documents", {"sidebarDocuments": [{"name": "notes.txt", "data": "aGk=",
                                                 "mimeType": "text/plain"}]},
     _sidebar, "sidebar_documents"),
]


@pytest.mark.parametrize("label,fields,patch,key", _SIDE_CONTEXT, ids=[c[0] for c in _SIDE_CONTEXT])
def test_a_first_message_with_side_context_creates_the_accounts_chat(web, monkeypatch, label,
                                                                     fields, patch, key):
    """The account sends its first message into a fresh minted id with side context; the
    turn stays queued, so the window in which the account was refused is open.
    MUTATION: build that branch's chat with `Session(id=session_id, ...)` and no owner - that
    parameter red (and the guard below)."""
    if patch:
        patch(monkeypatch)
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        ws.send_text(json.dumps({"type": "chat", "content": "what do you see", "sessionId": FRESH,
                                 **fields}))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not web.tq.is_busy_for_session(FRESH):
            time.sleep(0.02)
        assert web.tq.is_busy_for_session(FRESH), "the turn was not queued"
    stored = web.store.load(FRESH, restore_state=False, repoint=False)
    assert key in (stored.runtime_state or {}), f"the {label} was not stored"
    _assert_owned_by(web.store, FRESH, ALICE)


def test_a_document_in_a_message_is_looked_up_in_the_chats_own_list(web, monkeypatch):
    """MUTATION: hand over no stored list in the chat branch - red."""
    import vaf.harness.web_server as server
    seen = []

    async def _contents(docs, *, chat, **kwargs):
        seen.append(server._stored_sidebar_documents(chat))
        return []
    monkeypatch.setattr(server, "process_files_to_sidebar_list", _contents)
    own = {"name": "a.docx", "content": "its text", "path": "/x/a.docx", "previewSha256": "0" * 64}
    chat = web.store.load_or_new(FRESH, user_scope_id=ALICE, name="Chat")
    chat.runtime_state["sidebar_documents"] = [own]
    web.store.save(chat)
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        ws.send_text(json.dumps({"type": "chat", "content": "read it", "sessionId": FRESH,
                                 "sidebarDocuments": [{"name": "a.docx", "data": "aGk="}]}))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not web.tq.is_busy_for_session(FRESH):
            time.sleep(0.02)
    (stored,), = seen
    assert stored == {**own, "id": stored["id"]}


# ── T3: the tools ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def quiet_channel(monkeypatch):
    """No channel store, notification or outbound network for the send tools."""
    import vaf.core.channel_message_store as cms
    import vaf.core.user_notifications as un
    monkeypatch.setattr(cms, "append_message", lambda *a, **k: None)
    monkeypatch.setattr(un, "append_notification", lambda *a, **k: None)


def _telegram(monkeypatch, scope):
    import vaf.core.messaging_connections as mc
    import vaf.core.telegram_reply as tr
    import vaf.core.telegram_send as ts
    from vaf.tools.send_telegram import SendTelegramTool
    monkeypatch.setattr(mc, "get_telegram_chat_id", lambda s, u: "777")
    monkeypatch.setattr(tr, "has_telegram_reply_callback", lambda: False)
    monkeypatch.setattr(ts, "send_telegram_message", lambda *a, **k: (True, ""))
    out = SendTelegramTool().run(message="Your report is ready", user_scope_id=scope,
                                 username="alice")
    assert out == "Message sent to the user via Telegram.", out
    return "telegram_777"


def _discord(monkeypatch, scope):
    import vaf.core.discord_send as ds
    import vaf.core.messaging_connections as mc
    import vaf.tools.send_discord as sd
    monkeypatch.setattr(mc, "get_discord_user_id", lambda s, u: "888")
    monkeypatch.setattr(sd, "channel_secret", lambda name: "token")
    monkeypatch.setattr(ds, "send_discord_dm", lambda *a, **k: True)
    out = sd.SendDiscordTool().run(message="Your report is ready", user_scope_id=scope,
                                   username="alice")
    assert "sent" in out.lower(), out
    return "discord_888"


@pytest.mark.parametrize("send", [_telegram, _discord], ids=["telegram", "discord"])
def test_an_outbound_first_messenger_chat_belongs_to_the_tools_account(store, quiet_channel,
                                                                       monkeypatch, send):
    """MUTATION: pass user_scope_id=None in the tool's append - red."""
    sid = send(monkeypatch, ALICE)
    assert [m.content for m in store.load(sid).messages] == ["Your report is ready"]
    _assert_owned_by(store, sid, ALICE)


@pytest.mark.parametrize("send", [_telegram, _discord], ids=["telegram", "discord"])
def test_the_machine_owners_messenger_chat_records_no_owner(store, quiet_channel, monkeypatch,
                                                            send):
    sid = send(monkeypatch, None)
    assert _owner(store, sid) is None


def _current_chat(monkeypatch, sid=FRESH):
    import vaf.core.subagent_ipc as ipc
    monkeypatch.setattr(ipc, "get_current_session_id", lambda *a, **k: sid)
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, **k: "the document as text")


def test_document_viewer_creates_the_chat_for_its_account(store, monkeypatch, tmp_path):
    """MUTATION: pass user_scope_id=None to load_or_new in document_viewer - red."""
    from vaf.tools.document_viewer import DocumentViewerTool
    from vaf.tools.filesystem import walk_allowed
    _current_chat(monkeypatch)
    doc = tmp_path / "notes.txt"
    doc.write_bytes(b"hello")
    out = DocumentViewerTool()._open_in_viewer(walk_allowed(str(doc)).start(),
                                               user_scope_id=ALICE)
    assert "Error" not in out, out
    stored = store.load(FRESH, restore_state=False, repoint=False)
    assert [d["name"] for d in stored.runtime_state["sidebar_documents"]] == ["notes.txt"]
    _assert_owned_by(store, FRESH, ALICE)


def test_cloud_show_in_viewer_creates_the_chat_for_its_account(store, monkeypatch):
    """MUTATION: pass user_scope_id=None to load_or_new in cloud_storage - red."""
    import vaf.tools.cloud_storage as cloud

    class _Provider:
        def authenticate(self):
            return True

        def get_file_metadata(self, file_id):
            return SimpleNamespace(name="plan.pdf", is_folder=False, size=0, mime_type="application/pdf")

        def download_file(self, file_id, path):
            Path(path).write_bytes(b"%PDF-1.4")

    _current_chat(monkeypatch)
    monkeypatch.setattr(cloud, "create_cloud_provider", lambda *a, **k: _Provider())
    out = cloud._action_show_in_viewer("alice", "acc-1", "nextcloud", "f-1", user_scope_id=ALICE)
    assert "has been opened" in out, out
    stored = store.load(FRESH, restore_state=False, repoint=False)
    assert [d["name"] for d in stored.runtime_state["sidebar_documents"]] == ["plan.pdf"]
    _assert_owned_by(store, FRESH, ALICE)


# ── T4: the report viewer creates no chat and leaves an unreadable one alone ─────────────

@pytest.fixture
def report(store, monkeypatch, tmp_path):
    import vaf.harness.web_server as server
    monkeypatch.setattr(server, "session_mgr", store)
    sent = []

    async def _contents(docs, **kwargs):
        return [{"id": docs[0]["id"], "name": "report.md", "content": "the report", "data": "aGk="}]

    async def _to_session(session_id, message):
        sent.append((session_id, dict(message)))
    monkeypatch.setattr(server, "process_files_to_sidebar_list", _contents)
    monkeypatch.setattr(server.manager, "broadcast_to_session", _to_session)
    monkeypatch.setattr(server, "_spawn_attachment_index", lambda *a, **k: None)

    async def _quiet(*args, **kwargs):
        return None
    monkeypatch.setattr(server, "_notify_attachment_index", _quiet)
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "Documents"))
    path = tmp_path / "Documents" / "VAF_Projects" / ALICE[:8] / "report.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"# Report")
    return SimpleNamespace(server=server, sent=sent, path=str(path))


def test_the_report_viewer_shows_nothing_for_a_missing_chat_and_creates_none(store, report):
    """MUTATION: create the chat with load_or_new(..., user_scope_id=None) - red."""
    asyncio.run(report.server._open_report_in_viewer(FRESH, report.path, "report.md"))
    assert not _has_file(store, FRESH), "the report viewer created a chat it cannot attribute"
    assert report.sent == []


def test_the_report_viewer_leaves_an_unreadable_chat_alone(store, report):
    """MUTATION: catch Exception and build a session - red."""
    raw = _unreadable(store, "red654321")
    asyncio.run(report.server._open_report_in_viewer("red654321", report.path, "report.md"))
    assert _file(store, "red654321").read_bytes() == raw
    assert report.sent == []


def test_the_report_viewer_still_stores_into_an_existing_chat(store, report):
    s = store.new(name="Report chat", user_scope_id=ALICE)
    s.id = "yellow012345"
    store.save(s, sync_state=False)
    asyncio.run(report.server._open_report_in_viewer("yellow012345", report.path, "report.md"))
    stored = store.load("yellow012345", restore_state=False, repoint=False)
    doc, = stored.runtime_state["sidebar_documents"]
    assert doc["name"] == "report.md" and doc["id"].startswith("src-")
    assert _owner(store, "yellow012345") == ALICE


# ── T5: the document panel, through the real /ws handler ─────────────────────────────────

SENTINEL = "yellow012345"    # an id with no file; clearing it ends every read below
EARLIER = "chat_earlier"     # a readable chat the socket attaches to first


@pytest.fixture
def panel(web, monkeypatch, tmp_path):
    """The web fixture with indexing on, each chat's uploads in a scratch folder, and a
    converter that saves every upload there as the real one does and records its calls.
    `panel.during[sid]` runs while that chat's documents are converted."""
    import vaf.core.config as config_mod
    import vaf.core.session as session_mod
    import vaf.memory.attachment_rag as attachment_rag
    real_get = config_mod.Config.get.__func__

    def _get(cls, key, default=None):
        if key == "attachment_rag_enabled":
            return True
        return real_get(cls, key, default)
    monkeypatch.setattr(config_mod.Config, "get", classmethod(_get))

    def _folder(session_id, user_scope_id=None, create=True):
        folder = tmp_path / "uploads" / str(user_scope_id) / session_id
        if create:
            folder.mkdir(parents=True, exist_ok=True)
        return folder
    monkeypatch.setattr(session_mod, "get_session_attachments_dir", _folder)

    converted, during, indexed = [], {}, []

    async def _contents(docs, *, session_id=None, user_scope_id, notify=None, chat=None):
        stored = web.server._stored_sidebar_documents(chat)
        converted.append(session_id)
        out = []
        for doc in docs:
            if doc["name"] in [d["name"] for d in stored]:
                out += [d for d in stored if d["name"] == doc["name"]]
                continue
            path = _folder(session_id, user_scope_id) / f"1_ab12cd34_{doc['name']}"
            path.write_bytes(b"hi")
            out.append({"name": doc["name"], "content": "notes as text", "data": "aGk=",
                        "path": str(path)})
        if session_id in during:
            during[session_id]()
        return out
    monkeypatch.setattr(web.server, "process_files_to_sidebar_list", _contents)

    async def _quiet(*args, **kwargs):
        return None
    monkeypatch.setattr(web.server, "_notify_attachment_index", _quiet)
    monkeypatch.setattr(attachment_rag, "clear_session_attachments_async", _quiet)
    monkeypatch.setattr(web.server, "_spawn_attachment_index",
                        lambda manager, sid, scope, contents: indexed.append(sid))
    web.converted, web.during, web.indexed, web.folder = converted, during, indexed, _folder
    return web


def _attach(ws, sid, name="notes.txt", timeout=10.0):
    """Send one document for `sid`, then a clear for SENTINEL, and return the document
    panel's answers for `sid` up to the sentinel's answer. Commands on one socket are handled
    in order, so whatever the first command answers (also a second frame after a refusal)
    arrives before it."""
    return _ask(ws, sid, [{"name": name, "data": "aGk=", "mimeType": "text/plain"}], timeout)


def test_a_refused_list_takes_no_file_the_chat_already_had(panel):
    """A document sent again is answered with its stored path. When the list is then not
    stored, only this attempt's own upload is removed. MUTATION: remove the file of every
    answer - red."""
    _stored_chat(panel.store, FRESH, ALICE)

    def _break():
        _file(panel.store, FRESH).write_bytes(b"")
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        _attach(ws, FRESH, "first.txt")
        assert _uploads(panel, FRESH, ALICE) == ["1_ab12cd34_first.txt"]
        panel.during[FRESH] = _break
        frames = _ask(ws, FRESH, [{"name": name, "data": "aGk=", "mimeType": "text/plain"}
                                  for name in ("first.txt", "second.txt")])
    _assert_refused(frames, FRESH, "unreadable")
    assert _uploads(panel, FRESH, ALICE) == ["1_ab12cd34_first.txt"]


def _clear(ws, sid, timeout=10.0):
    """`_attach` with an empty list: the clear path."""
    return _ask(ws, sid, [], timeout)


def _ask(ws, sid, documents, timeout=10.0):
    ws.send_text(json.dumps({"type": "set_sidebar_documents", "sessionId": sid,
                             "documents": documents}))
    ws.send_text(json.dumps({"type": "set_sidebar_documents", "sessionId": SENTINEL,
                             "documents": []}))
    seen = []

    def read():
        try:
            while True:
                msg = ws.receive_json()
                seen.append(msg)
                if msg.get("type") == "sidebar_documents_set" and msg.get("sessionId") == SENTINEL:
                    return
        except Exception:
            return
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    assert seen and seen[-1].get("sessionId") == SENTINEL, [m.get("type") for m in seen]
    return [m for m in seen if m.get("sessionId") == sid
            and str(m.get("type", "")).startswith("sidebar_documents")]


def _stored_chat(mgr, sid, owner, message="keep me", name="Stored"):
    s = mgr.new(name=name, user_scope_id=owner)
    s.id = sid
    s.add_message("user", message)
    mgr.save(s, sync_state=False)
    return _file(mgr, sid).read_bytes()


def _empty_file(mgr, sid, owner) -> bytes:
    """A stored chat whose file was then truncated to 0 bytes (a crash before atomic writes)."""
    _stored_chat(mgr, sid, owner, message="a line the truncation lost")
    _file(mgr, sid).write_bytes(b"")
    with pytest.raises(Exception) as err:
        mgr.load(sid, restore_state=False, repoint=False)
    assert not isinstance(err.value, FileNotFoundError)
    return b""


def _sidebar_names(mgr, sid):
    stored = mgr.load(sid, restore_state=False, repoint=False)
    return [d["name"] for d in (stored.runtime_state or {}).get("sidebar_documents", [])]


def _uploads(panel, sid, scope):
    folder = panel.folder(sid, scope, create=False)
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def _assert_refused(frames, sid, reason):
    kinds = [m.get("type") for m in frames]
    assert kinds == ["sidebar_documents_denied"], kinds
    assert frames[0]["reason"] == reason, frames[0]
    assert frames[0]["sessionId"] == sid


def _answers(frames):
    return [(m.get("type"), m.get("reason")) for m in frames]


CAROL = "ef56ab12-0000-4000-8000-000000000003"    # an account whose default chat is not Alice's

# (label, id, what is stored under it before Alice asks: a readable chat, an unreadable one,
# or nothing). One class each of the ids the gate tells apart for an account: a channel chat,
# another account's default chat, a minted id, and an id that names no session file.
_GATE_CASES = [
    ("channel-foreign", "telegram_4242", "readable"),
    ("channel-foreign-unreadable", "telegram_7777", "unreadable"),
    ("channel-missing", "telegram_9999", None),
    ("whatsapp-missing", "whatsapp_bob_491555000111", None),
    ("default-foreign", "carol-default", "readable"),
    ("default-foreign-unreadable", "carol-default", "unreadable"),
    ("default-missing", "carol-default", None),
    ("minted-foreign", "red654321", "readable"),
    ("minted-foreign-unreadable", "red654321", "unreadable"),
    ("invalid", "../x", None),
]


@pytest.mark.parametrize("label,sid,stored", _GATE_CASES, ids=[c[0] for c in _GATE_CASES])
def test_the_gate_names_no_cause_for_a_chat_the_account_may_not_open(panel, label, sid, stored):
    """Every refusal of the ownership gate answers alike, with documents and with an empty
    list: another account's readable chat, its unreadable chat, an id the account may not
    claim and an invalid id. A different answer would let an account test which channel
    chats and which other accounts' default chats exist.
    MUTATIONS: answer `not_owned` when the gate loaded a chat - red; answer `unreadable`
    when the gate loaded nothing and the file exists - red."""
    from vaf.core.session import default_session_id
    if sid == "carol-default":
        sid = default_session_id(CAROL)
        assert sid != default_session_id(ALICE)
    owner = CAROL if sid == default_session_id(CAROL) else BOB
    raw = None
    if stored == "readable":
        raw = _stored_chat(panel.store, sid, owner)
    elif stored == "unreadable":
        raw = _unreadable(panel.store, sid, owner=owner)
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        attached = _attach(ws, sid)
        cleared = _clear(ws, sid)
    assert _answers(attached) == [("sidebar_documents_denied", "access_denied")], attached
    assert _answers(cleared) == [("sidebar_documents_denied", "access_denied")], cleared
    assert attached[0]["sessionId"] == sid and cleared[0]["sessionId"] == sid
    assert panel.converted == [] and sid not in panel.indexed
    assert _uploads(panel, sid, ALICE) == []
    if raw is not None:
        assert _file(panel.store, sid).read_bytes() == raw, "the refused chat was written"
    elif sid != "../x":
        assert not _has_file(panel.store, sid), "a refused id was claimed"


def test_the_old_combined_reason_is_gone():
    """The page and the docs read three reasons; the one that covered two causes is gone.
    MUTATION: send the old literal from the gate - red."""
    old = "not_owned" + "_or_unreadable"
    roots = [REPO / "vaf", REPO / "web" / "app", REPO / "web" / "lib", REPO / "tests",
             REPO / "docs"]
    hits = []
    for root in roots:
        for path in root.rglob("*"):
            if (path.suffix in {".py", ".ts", ".tsx", ".md", ".json"} and path.is_file()
                    and "node_modules" not in path.parts and old in path.read_text(
                        encoding="utf-8", errors="replace")):
                hits.append(path.relative_to(REPO).as_posix())
    assert hits == []


@pytest.mark.parametrize("damage", ["damaged", "empty"])
def test_the_document_panel_leaves_an_unreadable_chat_alone(panel, damage):
    """The machine owner passes the ownership gate for a file that cannot be read (the gate
    refuses only accounts), so the handler itself must refuse, before it converts or saves
    anything. Bob's file is the case the decryption error calls intact and recoverable. The
    socket stored a list into another chat first, and that chat keeps it.
    MUTATIONS: build `Session(id=session_id, ...)` with the caller's scope instead of
    refusing - red (the bytes change); drop the look before the conversion - red (the
    upload is converted and saved for a list that is never stored); answer `not_owned` for
    a load that raised - red; send the gate's `access_denied` from the first look - red."""
    sid = "red654321"
    _stored_chat(panel.store, EARLIER, BOB)
    raw = (_unreadable(panel.store, sid, owner=BOB) if damage == "damaged"
           else _empty_file(panel.store, sid, owner=BOB))
    with _connect(ADMIN, "owner") as ws:
        _drain(ws)
        assert [m["type"] for m in _attach(ws, EARLIER, "first.txt")] == ["sidebar_documents_set"]
        frames = _attach(ws, sid, "second.txt")
    assert _file(panel.store, sid).read_bytes() == raw, "the unreadable chat was overwritten"
    _assert_refused(frames, sid, "unreadable")
    assert _sidebar_names(panel.store, EARLIER) == ["first.txt"], "the refused list went elsewhere"
    assert panel.converted == [EARLIER], "a refused document was converted"
    assert _uploads(panel, sid, ADMIN) == [], "a refused upload was saved"
    assert sid not in panel.indexed, "a refused document was indexed"


def test_an_account_is_refused_its_own_unreadable_chat(panel):
    """The gate answers an account before any work, with the reason that names no cause:
    the owner of an unreadable file cannot be established, so the gate cannot tell this
    chat from another account's.
    MUTATIONS: drop the `send_json` of the gate's refusal - red (no frame); answer
    `unreadable` for a gate refusal of an existing file - red."""
    sid = "red654321"
    raw = _unreadable(panel.store, sid, owner=ALICE)
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, sid)
    assert _file(panel.store, sid).read_bytes() == raw
    _assert_refused(frames, sid, "access_denied")
    assert panel.converted == [] and sid not in panel.indexed


def test_a_free_id_taken_during_the_conversion_is_refused(panel):
    """The gate saw a free minted id, which an account may name. Another account's chat
    appears under it while the documents are converted (the conversion can wait in the
    preview queue); the chat as loaded for the save is Bob's, so nothing is stored, nothing
    is indexed, the upload saved for it is removed, and the chat opened earlier on the same
    socket keeps its own list.
    MUTATIONS: drop the ownership check of the loaded chat - red (Bob's chat gets Alice's
    documents); drop the removal of the uploads - red; save into the chat of the look
    before the conversion when the second open refuses - red (Bob's chat is written);
    swap the two reasons of `_sidebar_documents_chat` - red."""
    _stored_chat(panel.store, EARLIER, ALICE)
    bob = {}

    def _bob_takes_the_id():
        bob["raw"] = _stored_chat(panel.store, FRESH, BOB, message="Bob's first line")
    panel.during[FRESH] = _bob_takes_the_id
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        assert [m["type"] for m in _attach(ws, EARLIER, "first.txt")] == ["sidebar_documents_set"]
        frames = _attach(ws, FRESH, "second.txt")
    _assert_refused(frames, FRESH, "not_owned")
    assert _file(panel.store, FRESH).read_bytes() == bob["raw"], "Bob's chat was written"
    assert _owner(panel.store, FRESH) == BOB
    assert _sidebar_names(panel.store, EARLIER) == ["first.txt"], "the refused list went elsewhere"
    assert _uploads(panel, FRESH, ALICE) == [], "the refused upload was left in the folder"
    assert FRESH not in panel.indexed


@pytest.mark.parametrize("planted", ["readable", "damaged", "empty"])
def test_a_chat_planted_under_a_free_id_answers_alike_whatever_its_file_holds(panel, planted):
    """The gate passed a free minted id; another account's chat appears under it while the
    documents are converted. The answer is the same whether that chat's file can be read or
    not, else the account learns whether another account's chat is intact. Bob's file stays
    as it was, the upload is removed and nothing is indexed.
    MUTATION: answer a load that raised with `unreadable` also when the chat had no file
    when the attempt began - red (damaged, empty)."""
    bob = {}
    panel.during[FRESH] = lambda: bob.setdefault("raw", _plant(panel.store, FRESH, planted))
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, FRESH)
    _assert_refused(frames, FRESH, "not_owned")
    assert _file(panel.store, FRESH).read_bytes() == bob["raw"], "Bob's chat was written"
    assert _uploads(panel, FRESH, ALICE) == [], "the refused upload was left in the folder"
    assert FRESH not in panel.indexed


def _plant(mgr, sid, planted):
    if planted == "readable":
        return _stored_chat(mgr, sid, BOB, message="Bob's first line")
    if planted == "damaged":
        return _unreadable(mgr, sid, owner=BOB)
    return _empty_file(mgr, sid, BOB)


@pytest.mark.parametrize("planted", ["damaged", "empty"])
def test_an_admin_is_told_a_planted_chat_cannot_be_read(panel, planted):
    """The admin may open every chat, so the free id's new chat being unreadable is news it
    can act on, and nothing about it is hidden from the admin.
    MUTATION: drop the admin half of the planted-chat answer - red."""
    bob = {}
    panel.during[FRESH] = lambda: bob.setdefault("raw", _plant(panel.store, FRESH, planted))
    with _connect(ADMIN, "owner") as ws:
        _drain(ws)
        frames = _attach(ws, FRESH)
    _assert_refused(frames, FRESH, "unreadable")
    assert _file(panel.store, FRESH).read_bytes() == bob["raw"], "Bob's chat was written"
    assert _uploads(panel, FRESH, ADMIN) == [], "the refused upload was left in the folder"


@pytest.mark.parametrize("planted", ["readable", "damaged"])
def test_a_chat_planted_right_after_the_gate_answers_alike(panel, monkeypatch, planted):
    """Another account's chat is written under the free id right after the gate passed it
    and before the first look (a writer outside the event loop). Whether the account was let
    into a chat is the gate's own answer, not a second look at the store, so the answer is
    the same for a readable and a damaged chat, and nothing is converted.
    MUTATION: decide `had_file` by a look at the store after the gate - red (damaged)."""
    real_gate = panel.server._ws_session_owner_ok
    bob = {}

    def _gate(websocket, session_id, **kwargs):
        answer = real_gate(websocket, session_id, **kwargs)
        if session_id == FRESH and kwargs.get("allow_missing") and "raw" not in bob:
            bob["raw"] = _plant(panel.store, FRESH, planted)
        return answer
    monkeypatch.setattr(panel.server, "_ws_session_owner_ok", _gate)
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, FRESH)
    _assert_refused(frames, FRESH, "not_owned")
    assert _file(panel.store, FRESH).read_bytes() == bob["raw"], "Bob's chat was written"
    assert panel.converted == [], "a refused document was converted"
    assert _uploads(panel, FRESH, ALICE) == []


@pytest.mark.parametrize("role,scope,expected", [
    ("user", None, "not_owned"),
    ("user", "", "not_owned"),
    ("admin", None, None),
], ids=["no-scope", "empty-scope", "admin"])
def test_a_connection_without_a_scope_is_not_given_a_chat(web, monkeypatch, role, scope,
                                                          expected):
    """A non-admin connection without a scope would create a chat with no owner, which the
    owner rule reads as the machine owner's, so the chat as loaded is refused. The connect
    path makes such a connection the local admin or closes it, so this is the helper's own
    line behind that one, asked directly; the admin row shows the fake identity is what
    decides.
    MUTATION: let the owner check of a loaded chat pass when both scopes are missing - red."""
    monkeypatch.setattr(web.server.manager, "get_connection_user", lambda ws: scope)
    monkeypatch.setattr(web.server.manager, "get_connection_user_role", lambda ws: role)
    chat, reason = web.server._sidebar_documents_chat(object(), FRESH, scope, had_file=False,
                                                      first_look=True)
    assert reason == expected
    assert (chat is None) == (expected is not None)
    assert not _has_file(web.store, FRESH), "the first look saved a chat"


@pytest.mark.parametrize("scope,role,owner,expected", [
    (None, "user", "None", "not_owned"),
    ("", "user", "", "not_owned"),
    (ALICE, "user", ALICE, None),
], ids=["no-scope", "empty-scope", "owner"])
def test_a_connection_without_a_scope_cannot_store_into_a_planted_chat(panel, monkeypatch,
                                                                       scope, role, owner,
                                                                       expected):
    """A chat whose recorded owner is the text "None" or "" is written under a free id right
    after the gate passed it. The owner check of the chat as loaded is the one ownership
    rule, so a connection whose scope is None or "" does not match it as text: refused,
    the file untouched, nothing converted, no upload left.
    The connect path does not produce these identities (a localhost connection without a
    usable context becomes the local admin, and the network lane needs a token the server
    never mints), so the identity is forced after the connect: this pins the rule behind
    that line. No writer records such an owner either; the chat is planted by hand.
    MUTATION: restore the gate's hand comparison for a loaded chat - red (the document is
    stored into the planted chat)."""
    real_gate = panel.server._ws_session_owner_ok
    planted = {}

    def _gate(websocket, session_id, **kwargs):
        answer = real_gate(websocket, session_id, **kwargs)
        if session_id == FRESH and kwargs.get("allow_missing") and "raw" not in planted:
            s = panel.store.new(name="Planted", user_scope_id=ALICE)
            s.id = FRESH
            s.metadata["user_scope_id"] = owner
            s.add_message("user", "a planted line")
            panel.store.save(s, sync_state=False)
            planted["raw"] = _file(panel.store, FRESH).read_bytes()
        return answer
    monkeypatch.setattr(panel.server, "_ws_session_owner_ok", _gate)
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        monkeypatch.setattr(panel.server.manager, "get_connection_user", lambda w: scope)
        monkeypatch.setattr(panel.server.manager, "get_connection_user_role", lambda w: role)
        frames = _attach(ws, FRESH)
    assert _owner(panel.store, FRESH) == owner
    if expected is None:
        assert _answers(frames)[-1] == ("sidebar_documents_set", None), frames
        assert _sidebar_names(panel.store, FRESH) == ["notes.txt"]
        return
    _assert_refused(frames, FRESH, expected)
    assert _file(panel.store, FRESH).read_bytes() == planted["raw"], "the planted chat was written"
    assert panel.converted == [], "a refused document was converted"
    assert _uploads(panel, FRESH, scope) == []


def test_a_chat_damaged_during_the_conversion_is_refused_as_unreadable(panel):
    """The account's own chat passes the gate and the first look; its file is damaged while
    the documents are converted, so the open for the save raises. Nothing is stored or
    indexed, the damaged bytes stay as they are, and this attempt's upload is removed.
    MUTATIONS: answer the second open's refusal with `not_owned` - red; answer every load
    that raised for an account with `not_owned` - red; drop the removal of the uploads -
    red."""
    sid = "red654321"
    _stored_chat(panel.store, sid, ALICE)
    damaged = {}

    def _damage():
        path = _file(panel.store, sid)
        raw = bytearray(path.read_bytes())
        raw[len(raw) // 2] ^= 0xFF
        path.write_bytes(bytes(raw))
        damaged["raw"] = bytes(raw)
    panel.during[sid] = _damage
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, sid)
    _assert_refused(frames, sid, "unreadable")
    assert panel.converted == [sid]
    assert _file(panel.store, sid).read_bytes() == damaged["raw"], "the damaged chat was written"
    assert _uploads(panel, sid, ALICE) == [], "the refused upload was left in the folder"
    assert sid not in panel.indexed


def test_the_document_panel_creates_a_missing_chat_for_its_account(panel):
    """Attaching before the first message creates the chat; the chat turn then relies on the
    stored documents.
    MUTATIONS: `user_scope_id=None` in the handler's `load_or_new` - red; `load` instead of
    `load_or_new` - red (a missing chat is refused)."""
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, FRESH)
    assert [m.get("type") for m in frames] == ["sidebar_documents_set"], frames
    assert [d["name"] for d in frames[0]["contents"]] == ["notes.txt"]
    stored = panel.store.load(FRESH, restore_state=False, repoint=False)
    assert stored.name == f"Session {FRESH}"
    saved = stored.runtime_state["sidebar_documents"]
    assert [{k: v for k, v in d.items() if k != "path"} for d in saved] == [
        {"name": "notes.txt", "content": "notes as text"}]
    assert _uploads(panel, FRESH, ALICE) == [Path(saved[0]["path"]).name]
    _assert_owned_by(panel.store, FRESH, ALICE)
    assert FRESH in panel.indexed


def test_the_document_panel_stores_into_an_existing_chat(panel):
    """MUTATION: open the chat with `session_mgr.new(user_scope_id=...)` under the id - red
    (the message is lost)."""
    sid = "red654321"
    _stored_chat(panel.store, sid, ALICE, name="Alices")
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, sid)
    assert [m.get("type") for m in frames] == ["sidebar_documents_set"], frames
    stored = panel.store.load(sid, restore_state=False, repoint=False)
    assert [m.content for m in stored.messages] == ["keep me"]
    assert stored.name == "Alices"
    assert _sidebar_names(panel.store, sid) == ["notes.txt"]
    assert _owner(panel.store, sid) == ALICE
    assert sid in panel.indexed


def test_a_chat_written_during_the_conversion_is_saved_from_its_current_state(panel):
    """The chat is opened again for the save because the conversion can wait in the preview
    queue while the chat is written (a turn's answer lands meanwhile).
    MUTATION: save into the chat from the look before the conversion - red (the message
    written meanwhile is lost)."""
    sid = "red654321"
    _stored_chat(panel.store, sid, ALICE)

    def _answer_lands():
        chat = panel.store.load(sid, restore_state=False, repoint=False)
        chat.add_message("assistant", "written meanwhile")
        panel.store.save(chat, sync_state=False)
    panel.during[sid] = _answer_lands
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, sid)
    assert [m.get("type") for m in frames] == ["sidebar_documents_set"], frames
    stored = panel.store.load(sid, restore_state=False, repoint=False)
    assert [m.content for m in stored.messages] == ["keep me", "written meanwhile"]
    assert _sidebar_names(panel.store, sid) == ["notes.txt"]


@pytest.fixture
def real_upload(web, monkeypatch, tmp_path):
    """The web fixture with the real converter and the real attachments folder; only the
    documents root and the librarian's read are stubbed. `real_upload.during` runs inside
    the read, while the documents are converted."""
    import vaf.core.config as config_mod
    import vaf.memory.attachment_rag as attachment_rag
    from vaf.core.platform import Platform
    real_get = config_mod.Config.get.__func__

    def _get(cls, key, default=None):
        if key == "attachment_rag_enabled":
            return True
        return real_get(cls, key, default)
    monkeypatch.setattr(config_mod.Config, "get", classmethod(_get))
    documents = tmp_path / "Documents"
    documents.mkdir()
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: documents))
    during = []

    def _read(self, path, enable_chunking=True, **kwargs):
        for hook in during:
            hook()
        return "the document as text"
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file", _read)

    async def _quiet(*args, **kwargs):
        return None
    indexed = []
    monkeypatch.setattr(web.server, "_notify_attachment_index", _quiet)
    monkeypatch.setattr(attachment_rag, "clear_session_attachments_async", _quiet)
    monkeypatch.setattr(web.server, "_spawn_attachment_index",
                        lambda manager, sid, scope, contents: indexed.append(sid))
    web.during, web.indexed = during, indexed
    return web


def test_a_refused_upload_is_removed_and_older_files_stay(real_upload):
    """Through the real converter: the attempt's upload lands in the chat's real
    attachments folder, the free id is taken by another account during the conversion, and
    only that upload goes. A file the folder held before the attempt stays.
    MUTATION: empty the whole folder in `_discard_sidebar_uploads` - red (the older file is
    gone); skip the removal - red (the upload is left)."""
    from vaf.core.session import get_session_attachments_dir
    folder = get_session_attachments_dir(FRESH, ALICE, create=True)
    older = folder / "1700000000_ab12cd34_older.txt"
    older.write_bytes(b"from before")
    bob = {}

    def _bob_takes_the_id():
        bob["raw"] = _stored_chat(real_upload.store, FRESH, BOB, message="Bob's first line")
    real_upload.during.append(_bob_takes_the_id)
    with _connect(ALICE, "alice") as ws:
        _drain(ws)
        frames = _attach(ws, FRESH, "second.txt")
    _assert_refused(frames, FRESH, "not_owned")
    assert _file(real_upload.store, FRESH).read_bytes() == bob["raw"], "Bob's chat was written"
    assert sorted(p.name for p in folder.iterdir()) == [older.name], "the upload was left"
    assert older.read_bytes() == b"from before"
    assert FRESH not in real_upload.indexed


# ── T6: the guard ─────────────────────────────────────────────────────────────────────────

SESSION_MODULE = "vaf.core.session"
SESSION_FILE = "vaf/core/session.py"

# What the scan sees: `Session(...)` and `Session.from_dict(...)` (outside the store's own
# reader in vaf/core/session.py) by any name the module binds to the class - an import, an
# alias, the module imported whole or dotted, a relative import, a plain `X = Session` - and a
# star import of the module, which is refused because it binds names the scan cannot follow.
# NAMED BOUNDARY: a construction reached dynamically (`getattr(module, "Session")`,
# `importlib.import_module`), a chat copied with `dataclasses.replace` or `copy`, and a name
# re-bound through a function return are not seen. None of them occurs in vaf/ today, and each
# is a deliberate detour a review reads as one, where the forms above are the ones a
# hand-written fallback takes by habit.

# Sites that may construct a `Session` directly, with the number of constructions each holds.
# A site is (file, function), or (file, "function:type=<command>") for one branch of the web
# socket's command dispatch, which is one function for every command.
ALLOWED_CONSTRUCTIONS = {
    ("vaf/core/session.py", "new"): (1, "the primitive: a new chat with a minted id"),
    ("vaf/core/session.py", "load_or_new"): (1, "the primitive: a chat under a given id"),
    ("vaf/core/headless_runner.py", "new_session_for_task"):
        (1, "stamps the task's owner, username and messenger id from the task"),
}

# Receivers whose `.new(...)` makes no chat.
NOT_SESSION_NEW = {
    "hmac": "hmac.new, a message authentication code",
    "hashlib": "hashlib.new, a digest",
    "Image": "Image.new, a Pillow image (the tray icon)",
    "Frame": "Frame.new, an A2A room frame",
}


def _vaf_files():
    for path in sorted((REPO / "vaf").rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path.relative_to(REPO).as_posix(), path


def _module_of(rel: str) -> str:
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _absolute(rel: str, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    package = _module_of(rel).split(".")
    if not rel.endswith("__init__.py"):
        package = package[:-1]
    base = package[:len(package) - (node.level - 1)]
    return ".".join(base + ([node.module] if node.module else []))


def _session_names(rel: str, tree: ast.Module):
    """(names bound to the Session class, names bound to the vaf.core.session module)."""
    classes, modules = set(), set()
    if _module_of(rel) == SESSION_MODULE:
        classes.add("Session")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = _absolute(rel, node)
            for alias in node.names:
                if source == SESSION_MODULE and alias.name == "Session":
                    classes.add(alias.asname or alias.name)
                if source == "vaf.core" and alias.name == "session":
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == SESSION_MODULE:
                    modules.add(alias.asname or SESSION_MODULE)
    # A name bound from the class (`S2 = Session`, `S2 = m.Session`) is the class too, also
    # through a chain of such bindings.
    while True:
        targets = classes | {f"{m}.Session" for m in modules}
        bound = {t.id for node in ast.walk(tree) if isinstance(node, ast.Assign)
                 and _dotted(node.value) in targets
                 for t in node.targets if isinstance(t, ast.Name)} - classes
        if not bound:
            return classes, modules
        classes |= bound


def _dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return f"{inner}.{node.attr}" if inner else ""
    return ""


def _root(node):
    while isinstance(node, (ast.Attribute, ast.Call, ast.Subscript)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _command_branch(test) -> str | None:
    """`type == "<command>"`, the web socket's dispatch test."""
    if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "type"
            and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
            and isinstance(test.comparators[0], ast.Constant)
            and isinstance(test.comparators[0].value, str)):
        return test.comparators[0].value
    return None


def _calls_with_site(tree):
    """Every call, with the site it sits in: the innermost function, and the command branch
    of that function when it sits in the body of one."""
    out = []

    def visit(node, func, branch):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func, branch = node.name, None
        if isinstance(node, ast.Call):
            out.append((node, f"{func}:type={branch}" if branch else func))
        if isinstance(node, ast.If):
            visit(node.test, func, branch)
            command = _command_branch(node.test)
            for child in node.body:
                visit(child, func, command or branch)
            for child in node.orelse:
                visit(child, func, branch)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, func, branch)

    visit(tree, "<module>", None)
    return out


def _scan():
    parsed = []
    for rel, path in _vaf_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        parsed.append((rel, tree, _calls_with_site(tree)))
    return parsed


@pytest.fixture(scope="module")
def scanned():
    return _scan()


def _constructions(scanned):
    found = {}
    for rel, tree, calls in scanned:
        classes, modules = _session_names(rel, tree)
        targets = classes | {f"{m}.Session" for m in modules}
        if not targets:
            continue
        for call, site in calls:
            func = call.func
            built = _dotted(func) in targets or (
                rel != SESSION_FILE and isinstance(func, ast.Attribute)
                and func.attr == "from_dict" and _dotted(func.value) in targets)
            if built:
                found.setdefault((rel, site), []).append(call.lineno)
    return found


def _passes(call, keyword) -> bool:
    return any(k.arg == keyword for k in call.keywords)


def test_no_chat_is_constructed_outside_the_primitives(scanned):
    """(a) A chat built by hand is a chat whose owner nobody had to think about.
    MUTATIONS: add `Session(id="x")` to vaf/tools/send_telegram.py - red; add
    `Session.from_dict({"id": "x"})` there - red; add `S2 = Session` then `S2(id="x")` - red."""
    found = _constructions(scanned)
    bad = []
    for site, lines in sorted(found.items()):
        allowed = ALLOWED_CONSTRUCTIONS.get(site)
        if allowed is None or len(lines) != allowed[0]:
            bad.append(f"{site[0]}:{','.join(map(str, lines))} ({site[1]})")
    assert not bad, ("a chat is constructed by hand; open it with SessionManager.load_or_new("
                     "session_id, user_scope_id=<the owner>) or new(user_scope_id=...): "
                     + "; ".join(bad))


def test_every_new_and_load_or_new_names_the_owner(scanned):
    """(b) `new(...)` and `load_or_new(...)` with the owner stated, None for the machine owner.
    MUTATION: drop user_scope_id= from web_server.py's new_session branch - red."""
    bad = []
    seen_roots = set()
    for rel, _, calls in scanned:
        for call, site in calls:
            func = call.func
            if not isinstance(func, ast.Attribute) or func.attr not in ("new", "load_or_new"):
                continue
            root = _root(func.value)
            if func.attr == "new" and root in NOT_SESSION_NEW:
                seen_roots.add(root)
                continue
            if not _passes(call, "user_scope_id"):
                bad.append(f"{rel}:{call.lineno} ({site})")
    assert not bad, ("a chat is created without naming its owner; pass user_scope_id=<the "
                     "owner> (None only for the machine owner's own lanes), or add a receiver "
                     "that makes no chat to NOT_SESSION_NEW with its reason: " + "; ".join(bad))
    assert seen_roots == set(NOT_SESSION_NEW), (
        f"NOT_SESSION_NEW names receivers no longer used: {set(NOT_SESSION_NEW) - seen_roots}")


def test_every_creating_background_append_names_the_owner(scanned):
    """(c) MUTATION: drop user_scope_id= from _record_outbound's append - red."""
    bad = []
    for rel, _, calls in scanned:
        for call, site in calls:
            func = call.func
            if not (isinstance(func, ast.Attribute) and func.attr == "append_background_message"):
                continue
            create = next((k.value for k in call.keywords if k.arg == "create"), None)
            if create is None or (isinstance(create, ast.Constant) and not create.value):
                continue
            if not _passes(call, "user_scope_id"):
                bad.append(f"{rel}:{call.lineno} ({site})")
    assert not bad, ("append_background_message(create=True) creates the chat; pass "
                     "user_scope_id=<the owner>: " + "; ".join(bad))


def test_no_star_import_of_the_session_module(scanned):
    """(f) `from vaf.core.session import *` binds `Session` under no name the scan reads.
    MUTATION: add `from vaf.core.session import *` to a vaf/ module - red."""
    bad = [f"{rel}:{node.lineno}" for rel, tree, _ in scanned for node in ast.walk(tree)
           if isinstance(node, ast.ImportFrom) and _absolute(rel, node) == SESSION_MODULE
           and any(alias.name == "*" for alias in node.names)]
    assert not bad, f"import the names you need from {SESSION_MODULE}, not *: " + "; ".join(bad)


def test_no_new_chat_is_renamed_to_another_id(scanned):
    """(d) `s = mgr.new(...); s.id = other` was the hand copy of load_or_new that dropped the
    owner; `s = mgr.load(x); s.id = other` copies a chat under another id with its old owner.
    MUTATIONS: write `s = mgr.new(user_scope_id=None); s.id = "x"` in a vaf/ module - red;
    write `s = mgr.load("a"); s.id = "x"` - red."""
    bad = set()
    for rel, tree, _ in scanned:
        scopes = [tree] + [n for n in ast.walk(tree)
                           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for scope in scopes:
            made = set()
            for node in ast.walk(scope):
                if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                        and isinstance(node.value.func, ast.Attribute)
                        and node.value.func.attr in ("new", "load_or_new", "load")
                        and _root(node.value.func.value) not in NOT_SESSION_NEW):
                    made |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            for node in ast.walk(scope):
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if (isinstance(t, ast.Attribute) and t.attr == "id"
                                and isinstance(t.value, ast.Name) and t.value.id in made):
                            bad.add(f"{rel}:{node.lineno}")
    assert not bad, ("a new chat is given another id; open that id with "
                     "SessionManager.load_or_new(session_id, user_scope_id=...): "
                     + "; ".join(sorted(bad)))


def test_the_allowlist_has_no_stale_entry(scanned):
    """(e) An entry whose site holds no construction any more is removed, not kept as a
    licence for the next one."""
    found = _constructions(scanned)
    stale = [site for site in ALLOWED_CONSTRUCTIONS if site not in found]
    assert not stale, f"ALLOWED_CONSTRUCTIONS names sites without a construction: {stale}"
