# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The document preview waits its turn for Gotenberg in the `gotenberg` fair queue.

Gotenberg converts one document at a time (one LibreOffice). Conversions now take turns
by person, a viewer that waits longer than half a second hears its place
(`document_preview_wait`), and a conversion the queue refuses shows the document in the
simpler layout at once (`document_preview_busy`) instead of starting the host's own
LibreOffice next to it. Only the converter URL is faked; any other POST goes to the
real `requests.post` untouched (other tests' heartbeat threads post too).
"""
import asyncio
import base64
import contextlib
import hashlib
import io
import json
import re
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.fair_queue as fair_queue
from vaf.core.config import Config
from server_app import shared_app

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "app" / "page.tsx"
VIEWER = ROOT / "web" / "components" / "DocumentViewer.tsx"
URL = "http://gotenberg.invalid:3000"
CONVERT = URL + "/forms/libreoffice/convert"
SCOPE = "ab12cd34-0000-4000-8000-000000000001"
OTHER = "ab12cd34-0000-4000-8000-000000000002"
SID = "web-chat-0031"


@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch):
    monkeypatch.setattr(fair_queue, "_registry", {})


class _Converter:
    """A fake Gotenberg at CONVERT only: counts concurrency and answers a PDF (or the
    status set in `status`)."""

    def __init__(self, monkeypatch, *, delay=0.1, status=200):
        import requests

        self.delay, self.status = delay, status
        self.now = self.peak = self.calls = 0
        self.lock = threading.Lock()
        real_post = requests.post

        def post(url, *args, **kwargs):
            if url != CONVERT:
                return real_post(url, *args, **kwargs)
            with self.lock:
                self.calls += 1
                self.now += 1
                self.peak = max(self.peak, self.now)
            try:
                time.sleep(self.delay)
            finally:
                with self.lock:
                    self.now -= 1
            ok = self.status == 200
            return type("R", (), {"status_code": self.status, "content": b"%PDF-1.4 fake",
                                  "headers": {"content-type": "application/pdf" if ok
                                              else "text/plain"}})()

        monkeypatch.setattr(requests, "post", post)


def _config(monkeypatch, url=URL):
    real_get = Config.get.__func__

    def get(cls, key, default=None):
        if key == "document_conversion_docker_url":
            return url
        if key == "attachment_rag_enabled":
            return False
        return real_get(cls, key, default)

    monkeypatch.setattr(Config, "get", classmethod(get))


@contextlib.contextmanager
def _held(key=OTHER):
    """Another person's conversion holds the preview's one slot until the block ends."""
    from vaf.harness import web_server as ws

    holding, let_go = threading.Event(), threading.Event()

    def hold():
        with ws._gotenberg_queue().slot(key):
            holding.set()
            let_go.wait(10)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert holding.wait(5)
    try:
        yield let_go
    finally:
        let_go.set()
        t.join(5)


def _docx_bytes():
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph("Quarterly numbers in a real document.")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture
def upload(tmp_path, monkeypatch):
    """process_files_to_sidebar_list with the attachment folder in tmp_path, a cheap
    librarian, and the host LibreOffice replaced by a spy."""
    from vaf.harness import web_server as ws

    attach_dir = tmp_path / "attachments"
    attach_dir.mkdir()
    monkeypatch.setattr("vaf.core.session.get_session_attachments_dir",
                        lambda session_id, user_scope_id=None, create=True: attach_dir)
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, chunking=True, first_page=None, last_page=None, queue_key=None:
                        "extracted text of the document")
    host = []
    monkeypatch.setattr(ws, "_docx_to_pdf_via_libreoffice",
                        lambda path: host.append(path) or None)
    _config(monkeypatch)
    events = []

    async def notify(payload):
        events.append(dict(payload))

    def run(name, data, mime, *, with_notify=True, scope=SCOPE):
        files = [{"name": name, "data": base64.b64encode(data).decode(), "mimeType": mime}]
        return asyncio.run(ws.process_files_to_sidebar_list(
            files, session_id=SID, user_scope_id=scope,
            notify=notify if with_notify else None))

    return {"run": run, "host": host, "events": events}


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ── one at a time ─────────────────────────────────────────────────────────────

def test_one_preview_at_a_time(monkeypatch, tmp_path):
    """Three conversions at once reach the converter one after another.
    MUTATION: remove the slot around the POST - red (peak 3)."""
    from vaf.harness import web_server as ws

    _config(monkeypatch)
    fake = _Converter(monkeypatch, delay=0.15)
    doc = tmp_path / "a.docx"
    doc.write_bytes(b"x")
    results = []
    threads = [threading.Thread(
        target=lambda k=k: results.append(ws._office_to_pdf_via_gotenberg(
            str(doc), "a.docx", user_key=k)), daemon=True)
        for k in ("scope-a", "scope-b", "scope-c")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert fake.calls == 3 and fake.peak == 1, (fake.calls, fake.peak)
    assert results == [b"%PDF-1.4 fake"] * 3
    assert ws._gotenberg_queue().metrics()["served"] == 3


def test_no_url_takes_no_slot(monkeypatch, tmp_path):
    """Without a converter configured nothing waits: the answer is None at once, even
    while somebody holds the slot. MUTATION: take the slot before the URL check - red."""
    from vaf.harness import web_server as ws

    _config(monkeypatch, url="")
    monkeypatch.setattr(ws, "GOTENBERG_WAIT_S", 0.3)
    doc = tmp_path / "a.docx"
    doc.write_bytes(b"x")
    with _held():
        started = time.monotonic()
        assert ws._office_to_pdf_via_gotenberg(str(doc), "a.docx", user_key=SCOPE) is None
        assert time.monotonic() - started < 0.2
    assert ws._gotenberg_queue().metrics()["refused"]["timeout"] == 0


# ── busy keeps the upload ─────────────────────────────────────────────────────

def test_busy_keeps_the_upload_and_skips_the_host_converter(upload, monkeypatch):
    """A DOCX whose preview cannot get the converter in time keeps its text, its own
    bytes and the simple HTML layout; the host LibreOffice is not started next to the
    busy one. MUTATIONS: fall through to the host converter on busy (red); drop the
    entry on busy (red)."""
    from vaf.harness import web_server as ws

    monkeypatch.setattr(ws, "GOTENBERG_WAIT_S", 0.3)
    _Converter(monkeypatch)
    data = _docx_bytes()
    with _held():
        out = upload["run"]("report.docx", data, DOCX_MIME)
    assert len(out) == 1, out
    entry = out[0]
    assert entry["name"] == "report.docx"
    assert entry["content"].startswith("extracted text of the document")
    assert entry["data"] == base64.b64encode(data).decode()
    assert entry["mimeType"] == DOCX_MIME
    assert "Quarterly numbers" in entry["htmlContent"]
    assert upload["host"] == [], "the host LibreOffice ran next to the busy converter"
    busy = [e for e in upload["events"] if e["type"] == "document_preview_busy"]
    assert busy == [{"type": "document_preview_busy", "name": "report.docx",
                     "sessionId": SID, "reason": "timeout"}], upload["events"]


def _odt_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.text", zipfile.ZIP_STORED)
        zf.writestr("content.xml", "<office:document-content xmlns:office='urn:o'/>")
    return buf.getvalue()


def test_busy_odt_says_the_converter_is_busy(upload, monkeypatch):
    """An ODT has no reader and no HTML converter of its own: on busy it carries no
    htmlContent, so the viewer shows the sentence the agent gets too, and never the "not
    running" one, which would not be true. MUTATIONS: read the file itself - red; one sentence
    for both cases - red."""
    from vaf.harness import web_server as ws

    monkeypatch.setattr(ws, "GOTENBERG_WAIT_S", 0.3)
    _Converter(monkeypatch)
    with _held():
        out = upload["run"]("notes.odt", _odt_bytes(),
                            "application/vnd.oasis.opendocument.text")
    entry = out[0]
    assert "htmlContent" not in entry, entry.get("htmlContent")
    assert entry["content"] == ("[ERROR] notes.odt: the document converter is busy. "
                                "Attach the file again in a moment.")
    assert entry["mimeType"] == "application/vnd.oasis.opendocument.text"


def test_no_place_is_shown_after_busy(tmp_path, monkeypatch):
    """A place held back in its grace is never shown once the queue refused that file,
    also while the next file waits (each file asks its own outcome). Two DOCX behind a
    held slot, each refused at 0.3 s, inside the 0.5 s grace; the loop runs on past
    every timer. MUTATIONS: no still_waiting (red); still_waiting reading one flag shared
    by the files of the loop (red)."""
    from vaf.harness import web_server as ws

    attach_dir = tmp_path / "attachments"
    attach_dir.mkdir()
    monkeypatch.setattr("vaf.core.session.get_session_attachments_dir",
                        lambda session_id, user_scope_id=None, create=True: attach_dir)
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, chunking=True, first_page=None, last_page=None, queue_key=None:
                        "extracted text of the document")
    monkeypatch.setattr(ws, "_docx_to_pdf_via_libreoffice", lambda path: None)
    monkeypatch.setattr(ws, "GOTENBERG_WAIT_S", 0.3)
    monkeypatch.setattr(ws, "PREVIEW_WAIT_GRACE_S", 0.5)
    _config(monkeypatch)
    _Converter(monkeypatch)
    events = []

    async def notify(payload):
        events.append(dict(payload))

    data = base64.b64encode(_docx_bytes()).decode()
    files = [{"name": f"{n}.docx", "data": data, "mimeType": DOCX_MIME} for n in ("one", "two")]

    async def main():
        out = await ws.process_files_to_sidebar_list(files, session_id=SID,
                                                     user_scope_id=SCOPE, notify=notify)
        await asyncio.sleep(1.0)        # every held-back timer has fired by now
        return out

    with _held():
        out = asyncio.run(main())
    assert len(out) == 2
    kinds = [(e["type"], e["name"]) for e in events]
    assert kinds == [("document_preview_busy", "one.docx"),
                     ("document_preview_busy", "two.docx")], kinds


def test_a_failure_still_tries_the_host_converter(upload, monkeypatch):
    """A converter that answers an error is not a busy queue: the host LibreOffice is
    still tried, as before."""
    _Converter(monkeypatch, status=500)
    out = upload["run"]("report.docx", _docx_bytes(), DOCX_MIME)
    assert len(upload["host"]) == 1
    assert "htmlContent" in out[0]
    assert not [e for e in upload["events"] if e["type"] == "document_preview_busy"]


# ── the event over the real socket ────────────────────────────────────────────

def _wait_until(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


@contextlib.contextmanager
def _bob(monkeypatch, tmp_path):
    """The real WebSocket handler, signed in as Bob, with his chat on disk."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    import vaf.auth.permissions as permissions
    import vaf.core.session as session_mod
    import vaf.harness.web_server as real_server

    sessions_dir = tmp_path / "ws-sessions"
    sessions_dir.mkdir()
    attach_dir = tmp_path / "attachments"
    attach_dir.mkdir()
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: sessions_dir)
    monkeypatch.setattr(session_mod, "get_session_attachments_dir",
                        lambda session_id, user_scope_id=None, create=True: attach_dir)
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, chunking=True, first_page=None, last_page=None, queue_key=None:
                        "extracted text of the document")
    mgr = session_mod.SessionManager(storage_dir=str(sessions_dir))
    monkeypatch.setattr(real_server, "session_mgr", mgr)
    s = mgr.new(name="Bobs Chat", user_scope_id=SCOPE)
    s.id = SID
    mgr.save(s)

    async def _unknown(scope):
        return ("unknown", "")
    monkeypatch.setattr(permissions, "account_standing_async", _unknown)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    _config(monkeypatch)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "2", "user_scope_id": SCOPE, "username": "bob", "role": "user"},
                       "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("127.0.0.1", 40001)).websocket_connect(
            f"/ws?token={token}") as ws:
        yield ws, real_server


def _until(ws, kind, timeout=15.0):
    """Frames up to and including the first of `kind`, read in a thread so a missing
    frame is a red test and not a hang."""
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
    assert seen and seen[-1].get("type") == kind, f"no {kind}: {[m.get('type') for m in seen]}"
    return seen


def _upload_frame():
    data = base64.b64encode(_docx_bytes()).decode()
    return json.dumps({"type": "set_sidebar_documents", "sessionId": SID,
                       "documents": [{"name": "report.docx", "data": data,
                                      "mimeType": DOCX_MIME}]})


def test_the_upload_hears_its_place(monkeypatch, tmp_path):
    """Waiting longer than the grace, the uploading socket hears the place, then the
    grant, then the documents. MUTATION: no on_wait at the conversion - red."""
    _Converter(monkeypatch, delay=0.05)
    with _held() as let_go, _bob(monkeypatch, tmp_path) as (ws, _server):
        sent_at = time.monotonic()
        ws.send_text(_upload_frame())
        first = _until(ws, "document_preview_wait")[-1]
        assert time.monotonic() - sent_at >= 0.4, "the place came before the grace"
        assert first["sessionId"] == SID and first["name"] == "report.docx"
        assert first["position"] >= 1 and isinstance(first["waited_ms"], int)
        assert "eta_ms" in first
        let_go.set()
        rest = _until(ws, "sidebar_documents_set")
    waits = [m for m in rest if m.get("type") == "document_preview_wait"]
    assert waits and waits[-1]["position"] == 0, [m.get("type") for m in rest]
    doc = rest[-1]["contents"][0]
    assert doc["mimeType"] == "application/pdf"


def test_a_quick_preview_shows_no_place(monkeypatch, tmp_path):
    """A conversion granted within the grace never flashes a place.
    MUTATION: grace_s=0 at the conversion - red."""
    from vaf.harness import web_server as ws_mod

    _Converter(monkeypatch, delay=0.05)
    queued = []

    def let_go_soon(let_go):
        # Granted 0.15 s after the conversion queued, well inside the 0.5 s grace.
        queued.append(_wait_until(lambda: ws_mod._gotenberg_queue().metrics()["waiting"] == 1))
        time.sleep(0.15)
        let_go.set()

    with _held() as let_go, _bob(monkeypatch, tmp_path) as (ws, _server):
        threading.Thread(target=let_go_soon, args=(let_go,), daemon=True).start()
        ws.send_text(_upload_frame())
        frames = _until(ws, "sidebar_documents_set")
    assert queued == [True], "the conversion never waited: the test proves nothing"
    assert not [m for m in frames if m.get("type") == "document_preview_wait"], frames


def test_busy_is_announced_before_the_documents(monkeypatch, tmp_path):
    """A refused preview says so before the documents arrive, so the viewer can tell
    why it shows the simpler layout. MUTATIONS: no document_preview_busy (red); send it
    after sidebar_documents_set (red)."""
    from vaf.harness import web_server as ws_mod

    monkeypatch.setattr(ws_mod, "GOTENBERG_WAIT_S", 0.3)
    _Converter(monkeypatch)
    with _held(), _bob(monkeypatch, tmp_path) as (ws, _server):
        ws.send_text(_upload_frame())
        frames = _until(ws, "sidebar_documents_set")
    kinds = [m.get("type") for m in frames]
    assert "document_preview_busy" in kinds, kinds
    busy = frames[kinds.index("document_preview_busy")]
    assert busy == {"type": "document_preview_busy", "sessionId": SID,
                    "name": "report.docx", "reason": "timeout"}
    assert frames[-1]["contents"][0]["mimeType"] == DOCX_MIME


# ── whose turn ────────────────────────────────────────────────────────────────

def _spy_slot_keys(monkeypatch):
    keys = []
    real_slot = fair_queue.ResourceQueue.slot

    def slot(self, key=None, **kwargs):
        if self.name == "gotenberg":
            keys.append(key)
        return real_slot(self, key, **kwargs)

    monkeypatch.setattr(fair_queue.ResourceQueue, "slot", slot)
    return keys


def test_the_preview_waits_under_the_callers_scope(monkeypatch, tmp_path):
    """The socket's upload waits as the connection's account, not in one shared
    bucket. MUTATION: omit user_key (everybody "default") - red."""
    _Converter(monkeypatch, delay=0.01)
    keys = _spy_slot_keys(monkeypatch)
    with _bob(monkeypatch, tmp_path) as (ws, _server):
        ws.send_text(_upload_frame())
        _until(ws, "sidebar_documents_set")
    assert keys == [SCOPE], keys


def test_the_report_viewer_sends_to_its_session_only(monkeypatch, tmp_path):
    """A report opened in the viewer waits as the session's recorded owner, and its
    preview events go to that session's viewers only: never a broadcast to every
    connection, never the room reroute. MUTATIONS: omit user_key (red); send through
    _push_session_update (red)."""
    import vaf.core.session as session_mod
    from vaf.harness import web_server as ws

    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    mgr = session_mod.SessionManager(storage_dir=str(sessions_dir))
    monkeypatch.setattr(ws, "session_mgr", mgr)
    s = mgr.new(name="Report chat", user_scope_id=OTHER)
    s.id = SID
    mgr.save(s)
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, chunking=True, first_page=None, last_page=None, queue_key=None:
                        "extracted text of the document")
    monkeypatch.setattr(ws, "_docx_to_pdf_via_libreoffice", lambda path: None)
    monkeypatch.setattr(ws, "GOTENBERG_WAIT_S", 0.3)
    # A grace far beyond the test: the exact event list cannot depend on how fast the
    # busy path runs against the held-back place.
    monkeypatch.setattr(ws, "PREVIEW_WAIT_GRACE_S", 60.0)
    _config(monkeypatch)
    _Converter(monkeypatch)
    keys = _spy_slot_keys(monkeypatch)
    sent, wide = [], []

    async def to_session(session_id, message):
        sent.append((session_id, dict(message)))

    async def broadcast(message):
        wide.append(("broadcast", dict(message)))

    def rerouted(session_id, data):
        wide.append(("_push_session_update", dict(data)))

    monkeypatch.setattr(ws.manager, "broadcast_to_session", to_session)
    monkeypatch.setattr(ws.manager, "broadcast", broadcast)
    monkeypatch.setattr(ws.manager, "_push_session_update", rerouted)
    report = _own_report(monkeypatch, tmp_path)
    with _held(key="someone-else"):
        asyncio.run(ws._open_report_in_viewer(SID, str(report), "report.docx"))
    assert keys == ["someone-else", OTHER], keys
    assert wide == [], wide
    kinds = [m["type"] for _, m in sent]
    assert kinds == ["document_preview_busy", "sidebar_documents_set"], kinds
    assert all(sid == SID for sid, _ in sent)


@pytest.mark.parametrize("before, index", [(OTHER, [OTHER]), (None, [])])
def test_the_report_index_takes_the_owner_of_the_chat(monkeypatch, tmp_path, before, index):
    """The attachment index is keyed on the owner of the chat the report was read for. A chat
    that has another owner after the wait than before it gets neither the report nor an index.
    MUTATION: index without the owner - red; do not compare the owners - red."""
    import vaf.core.session as session_mod
    from vaf.harness import web_server as ws

    class _Sessions:
        def __init__(self):
            self.reads = 0

        def load(self, session_id):
            self.reads += 1
            s = session_mod.Session(id=session_id, name="Report chat")
            s.metadata = {"user_scope_id": before if self.reads == 1 else OTHER}
            return s

        def save(self, session, sync_state=False):
            pass

    monkeypatch.setattr(ws, "session_mgr", _Sessions())
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, chunking=True, first_page=None, last_page=None, queue_key=None:
                        "extracted text of the document")
    _config(monkeypatch, url="")
    real_get = Config.get.__func__

    def get(cls, key, default=None):
        if key == "attachment_rag_enabled":
            return True
        return real_get(cls, key, default)

    monkeypatch.setattr(Config, "get", classmethod(get))
    indexed = []

    async def quiet(*args, **kwargs):
        return None

    monkeypatch.setattr(ws, "_notify_attachment_index", quiet)
    monkeypatch.setattr(ws, "_spawn_attachment_index",
                        lambda manager, session_id, scope, contents: indexed.append(scope))
    monkeypatch.setattr(ws.manager, "broadcast_to_session", quiet)
    report = _own_report(monkeypatch, tmp_path).with_name("report.md")
    report.write_bytes(b"# Report")
    asyncio.run(ws._open_report_in_viewer(SID, str(report), "report.md"))
    assert indexed == index, indexed


# ── the page ──────────────────────────────────────────────────────────────────

def test_page_forwards_and_shows_the_preview_place():
    """The page rebuilds every event field by field (an unforwarded field is silently
    dropped): pin each read, the clears and the prop. The place is kept per chat: the
    server sends it only when it changes, so a chat switch must not drop it, and the
    grant or busy of a chat not on screen must still reach the bookkeeping.
    MUTATIONS: drop the eta_ms read (red); drop the clear in sidebar_documents_set (red);
    clear every place on a chat switch again (red); drop the events from
    crossSessionAllowed (red); the red toast again (red)."""
    page = PAGE.read_text(encoding="utf-8")
    start = page.index("else if (data.type === 'document_preview_wait')")
    branch = page[start:page.index("else if (data.type === 'stt_wait')", start)]
    wait, busy = branch.split("else if (data.type === 'document_preview_busy')")
    for field in ("data.sessionId", "data.name", "data.position", "data.eta_ms"):
        assert field in wait, field
    assert "[previewSessionId]:" in wait and "clearDocPreviewWait(previewSessionId)" in wait
    assert "data.name" in busy and "tMain('docPreviewBusy'" in busy
    assert "clearDocPreviewWait(busySessionId)" in busy
    assert "busySessionId === activeSessionId" in busy
    assert "notice: true" in busy
    docs = page.index("data.type === 'sidebar_documents_set'")
    assert "clearDocPreviewWait(sid)" in page[docs:docs + 400]
    # A switch keeps every place; only a dropped socket clears them (its grants would go to
    # the dead socket), and the replay after the reconnect brings the live ones back.
    onclose = page[page.index("socket.onclose = () => {"):page.index("socket.onerror")]
    assert "setDocPreviewWaits({});" in onclose
    assert not re.search(r"setDocPreviewWaits?\((null|\{\})\)", page.replace(onclose, "")), \
        "a switch drops every place"
    assert "[currentSessionId]);" not in page[page.index("const [docPreviewWaits"):
                                              page.index("const docPreviewNotice")]
    assert "docPreviewWaits[currentSessionId]" in page
    allowed = page[page.index("const crossSessionAllowed = ("):]
    allowed = allowed[:allowed.index(");")]
    assert "'document_preview_wait'" in allowed and "'document_preview_busy'" in allowed
    assert "previewNotice={docPreviewNotice}" in page
    toast = page[page.index("{downloadToast.show && ("):]
    toast = toast[:toast.index("{downloadToast.message}")]
    assert "max-md:w-[calc(100vw-2rem)] max-md:max-w-none" in toast
    assert 'downloadToast.notice ? "bg-white border-gray-200 text-gray-800"' in toast
    for key in ("docPreviewWaiting", "docPreviewWaitingNoEta"):
        assert f"tMain('{key}'" in page, key
    viewer = VIEWER.read_text(encoding="utf-8")
    assert "previewNotice?: string" in viewer
    assert re.search(r'role="status"[^>]*title=\{previewNotice\}>\{previewNotice\}', viewer)
    # The h-12 header clips a wrapped row: with a notice it stays on one line, and on a phone
    # only the dot and the notice remain; without one the row keeps its classes.
    assert "previewNotice ? 'flex items-center gap-2 text-[10px] text-gray-500 flex-nowrap'" in viewer
    assert ": 'flex items-center gap-2 text-[10px] text-gray-500 flex-wrap'" in viewer
    assert viewer.count("previewNotice && 'max-md:hidden'") == 3


def test_every_upload_lane_reads_as_its_person(upload, monkeypatch, tmp_path):
    """The sidebar upload, the chat upload and a Telegram document hand the reader their
    person's scope, so a workbook among them is read, calculated and cached as that person,
    never in the local admin's bucket. MUTATION: drop queue_key from any of the three - red
    (tests/test_workbook_text.py guards the source too)."""
    from vaf.api import telegram_bridge
    from vaf.harness import web_server as ws
    keys = []

    def read(self, path, enable_chunking=True, first_page=None, last_page=None,
             queue_key="missing"):
        keys.append(queue_key)
        return "extracted text of the document"

    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file", read)
    upload["run"]("notes.txt", b"plain text", "text/plain", with_notify=False)
    files = [{"name": "notes.txt", "data": base64.b64encode(b"plain text").decode(),
              "mimeType": "text/plain"}]
    asyncio.run(ws.process_uploaded_files(files, user_scope_id=OTHER))
    doc = tmp_path / "doc.txt"
    doc.write_text("plain text", encoding="utf-8")
    telegram_bridge._extract_document_text(str(doc), user_scope_id=SCOPE)
    assert keys == [SCOPE, OTHER, SCOPE], keys


def test_the_upload_helpers_take_the_scope_as_a_required_keyword():
    """The helpers every upload lane goes through cannot be called without the person: the
    scope is keyword-only with no default, so a forgotten one is a TypeError, not the
    local admin's bucket. MUTATION: give user_scope_id a default again - red."""
    import inspect

    from vaf.api import telegram_bridge
    from vaf.harness import web_server as ws
    for helper in (ws.process_uploaded_files, ws.process_files_to_sidebar_list,
                   telegram_bridge._extract_document_text):
        param = inspect.signature(helper).parameters["user_scope_id"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY, helper.__name__
        assert param.default is inspect.Parameter.empty, helper.__name__


# ── a file the readers refuse is not converted ────────────────────────────────

def _docx_of(document_type: bool) -> bytes:
    data = _docx_bytes()
    if not document_type:
        return data
    out = io.BytesIO(data)
    with zipfile.ZipFile(out, "a") as zf:
        zf.writestr("extra.xml", "<!DOCTYPE a><a/>")
    return out.getvalue()


def _many_parts(data: bytes) -> bytes:
    out = io.BytesIO(data)
    with zipfile.ZipFile(out, "a") as zf:
        for k in range(10_001):
            zf.writestr(f"e{k}", b"")
    return out.getvalue()


def _pptx_bytes():
    pptx = pytest.importorskip("pptx")
    buf = io.BytesIO()
    pptx.Presentation().save(buf)
    return buf.getvalue()


def _xlsx_bytes():
    openpyxl = pytest.importorskip("openpyxl")
    buf = io.BytesIO()
    openpyxl.Workbook().save(buf)
    return buf.getvalue()


_PARTS = "too large to open here (over 10,000 parts)"


@pytest.mark.parametrize("name, make, refusal", [
    ("a<b>.docx", lambda: _many_parts(_docx_bytes()), _PARTS),
    ("letter.docx", lambda: _docx_of(document_type=True), "not a valid Word file"),
    ("deck.pptx", lambda: _many_parts(_pptx_bytes()), _PARTS),
    ("notes.odt", lambda: _many_parts(_odt_bytes()), _PARTS),
    ("table.ods", lambda: _many_parts(_odt_bytes()), _PARTS),
    ("talk.odp", lambda: b"no package", "not a valid OpenDocument file"),
    ("book.xlsx", lambda: _many_parts(_xlsx_bytes()), _PARTS),
], ids=["docx", "docx_invalid", "pptx", "odt", "ods", "odp", "xlsx_without_a_path"])
def test_a_refused_file_reaches_no_converter(upload, monkeypatch, name, make, refusal):
    """Neither Gotenberg nor the host LibreOffice unpacks a file the package checks refuse; its
    entry shows why and carries no `data`, from which the viewer would convert a .docx itself.
    An OpenDocument file has no reader of its own, so its text for the model is the refusal
    too. MUTATIONS: check after the Gotenberg call (red); keep `data` (red); keep the text of
    an .odt (red)."""
    if name.endswith(".xlsx"):       # with a saved path the grid shows it, without a preview
        def no_folder(*a, **k):
            raise OSError("no folder")
        monkeypatch.setattr("vaf.core.session.get_session_attachments_dir", no_folder)
    converter = _Converter(monkeypatch, delay=0)
    (entry,) = upload["run"](name, make(), "application/octet-stream")
    assert converter.calls == 0 and upload["host"] == []
    assert "data" not in entry and "mimeType" not in entry
    assert refusal in entry["htmlContent"] and "<b>" not in entry["htmlContent"]
    if name.endswith((".odt", ".ods", ".odp")):
        assert entry["content"] == f"[ERROR] {name}: {refusal}"
    else:
        assert entry["content"].startswith("extracted text of the document")


# ── the list sent again ────────────────────────────────────────────────────────

class _Renderings:
    """A converter that makes another PDF at every call, and a reader that says what it read."""

    def __init__(self, monkeypatch):
        from vaf.harness import web_server as ws
        self.converted, self.read = [], []

        def convert(path, name, **_kwargs):
            self.converted.append(name)
            return b"%PDF-1.4 rendering " + str(len(self.converted)).encode()

        def read(tool, path, *_args, **_kwargs):
            data = Path(path).read_bytes()
            self.read.append(Path(path).suffix)
            return f"text of {data.decode()}" if data.startswith(b"%PDF") else (
                f"text {len(self.read)}")
        monkeypatch.setattr(ws, "_office_to_pdf_via_gotenberg", convert)
        monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file", read)


def _again(entries, stored):
    """The list as a client that knows no ids sends it when it changes: each document as it was
    answered. (VAF's page names the ones the chat has: tests/test_attachment_identity.py.)"""
    from vaf.harness import web_server as ws
    return asyncio.run(ws.process_files_to_sidebar_list(
        [{k: entry[k] for k in ("name", "data", "mimeType")} for entry in entries],
        session_id=SID, user_scope_id=SCOPE,
        chat=SimpleNamespace(id=SID, metadata={"user_scope_id": SCOPE}, runtime_state={
            "sidebar_documents": [{k: v for k, v in entry.items() if k != "data"}
                                  for entry in stored]})))


def _files(tmp_path):
    return sorted(p.name for p in (tmp_path / "attachments").iterdir())


def test_a_rendering_sent_again_is_the_document_it_was_made_of(upload, monkeypatch, tmp_path):
    """Its text and its file stay; nothing is read, converted or saved again. MUTATIONS: take
    no notice of the stored list - red; save it again - red; forget the digest at the
    conversion - red."""
    work = _Renderings(monkeypatch)
    first = upload["run"]("report.docx", _docx_bytes(), DOCX_MIME)
    saved = _files(tmp_path)
    for _ in range(2):
        again = _again(first, first)
        assert again == first and again[0]["mimeType"] == "application/pdf"
        first = again
    assert work.converted == ["report.docx"] and work.read == [".docx"]
    assert _files(tmp_path) == saved == [Path(first[0]["path"]).name]


def test_of_two_files_of_one_name_each_keeps_its_own_text(upload, monkeypatch, tmp_path):
    """Also when the first is removed, or the order changes. The same file attached twice can
    give the same PDF: each answer then takes the next entry. MUTATIONS: match by the name
    alone - red; use an entry twice - red."""
    _Renderings(monkeypatch)
    one, = upload["run"]("report.docx", _docx_bytes(), DOCX_MIME)
    two, = upload["run"]("report.docx", _docx_bytes(), DOCX_MIME)
    assert one["content"] != two["content"] and one["path"] != two["path"]
    assert _again([one, two], [one, two]) == [one, two]
    assert _again([two], [one, two]) == [two]
    assert _again([two, one], [one, two]) == [two, one]
    twin = {**one, "id": two["id"], "path": two["path"]}
    assert _again([one, twin], [one, twin]) == [one, twin]


def test_a_pdf_that_is_not_the_chats_own_rendering_is_read_as_a_pdf(upload, monkeypatch,
                                                                   tmp_path):
    """No entry of the chat, or one of the same name made of another file: never that file's
    text, and no "not a valid Word file". MUTATIONS: take the entry of the same name - red; or
    of the same digest - red; leave it under its Office suffix - red."""
    work = _Renderings(monkeypatch)
    other, = upload["run"]("report.docx", _docx_bytes(), DOCX_MIME)
    sent = {"name": "report.docx", "data": base64.b64encode(b"%PDF-1.7 older").decode(),
            "mimeType": "application/pdf"}
    digest = hashlib.sha256(b"%PDF-1.7 older").hexdigest()
    renamed = {**other, "name": "other.docx", "previewSha256": digest}
    for stored in ([], [other], [renamed]):
        entry, = _again([sent], stored)
        assert entry["content"] == "text of %PDF-1.7 older" and entry["data"] == sent["data"]
        assert entry["mimeType"] == "application/pdf" and "htmlContent" not in entry
        assert entry["path"] != other["path"] and entry["path"].endswith("_report.pdf")
    assert work.converted == ["report.docx"]


def test_a_package_that_starts_like_a_pdf_is_checked_as_a_package(upload, monkeypatch):
    """MUTATION: go by the first bytes alone - red."""
    converter = _Converter(monkeypatch, delay=0)
    out = io.BytesIO(b"%PDF-1.4\n" + _over_the_parts(_docx_bytes))
    entry, = upload["run"]("report.docx", out.getvalue(), DOCX_MIME)
    assert "too large to open here (over 10,000 parts)" in entry["htmlContent"]
    assert converter.calls == 0 and "data" not in entry


def _own_report(monkeypatch, tmp_path):
    """Where a report of `OTHER`'s chat lies: in that account's own project tree."""
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "documents_dir", staticmethod(lambda: tmp_path / "Documents"))
    report = tmp_path / "Documents" / "VAF_Projects" / OTHER[:8] / SID / "report.docx"
    report.parent.mkdir(parents=True)
    report.write_bytes(_docx_bytes())
    return report


def _over_the_parts(make) -> bytes:
    out = io.BytesIO(make())
    with zipfile.ZipFile(out, "a") as zf:
        for k in range(10_001):
            zf.writestr(f"e{k}", b"")
    return out.getvalue()


@pytest.mark.parametrize("opened_by", ["person", "agent"])
def test_a_second_attachment_leaves_the_first_as_it_was(monkeypatch, tmp_path, opened_by):
    """Over the real socket and the chat on disk, for a file the person attached and a report
    the agent opened. MUTATIONS: hand over no stored list in the handler - red; drop the digest
    from what is stored - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        work = _Renderings(monkeypatch)
        if opened_by == "person":
            ws.send_text(_upload_frame())
        else:
            report = _own_report(monkeypatch, tmp_path)
            _until(ws, "live_replay")  # the connection shows the chat from here on
            asyncio.run(server._open_report_in_viewer(SID, str(report), "report.docx"))
        first = _until(ws, "sidebar_documents_set")[-1]["contents"][0]
        ws.send_text(json.dumps({"type": "set_sidebar_documents", "sessionId": SID, "documents": [
            {k: first[k] for k in ("name", "data", "mimeType")},
            {"name": "notes.txt", "data": "aGk=", "mimeType": "text/plain"}]}))
        frames = _until(ws, "sidebar_documents_set")[-1]["contents"]
        stored = server.session_mgr.load(SID, restore_state=False, repoint=False)
        stored = stored.runtime_state["sidebar_documents"]
    assert frames[0] == first and frames[1]["name"] == "notes.txt"
    assert stored[0] == {k: v for k, v in first.items() if k != "data"}
    assert work.converted == ["report.docx"]


def test_the_viewer_shows_the_reason_for_every_kind_of_preview():
    """`htmlContent` is a preview or why there is none. MUTATION: drop one suffix in the
    viewer - red."""
    from vaf.harness import web_server as ws
    source = (PAGE.parents[1] / "components" / "DocumentViewer.tsx").read_text(encoding="utf-8")
    body = source[source.index("function isOfficeWithHtml("):]
    body = body[:body.index("\n}")]
    assert set(re.findall(r"'(\.[a-z]+)'", body)) == set(ws._PREVIEW_KINDS)


def test_an_open_document_without_a_converter_says_what_helps(upload, monkeypatch):
    """MUTATION: the German sentence again - red."""
    _Converter(monkeypatch, delay=0, status=503)
    entry, = upload["run"]("notes.odt", _odt_bytes(), "application/vnd.oasis.opendocument.text")
    assert ("No preview: the document converter gave none. Open Update and Repair, or run "
            "vaf repair, then attach the file again.") in entry["htmlContent"]


def test_an_ordinary_open_document_is_converted(upload, monkeypatch):
    """Older office programs wrote the manifest with a document type. No Python library parses
    it, so the XML rules of Word and PowerPoint do not apply. MUTATION: apply them - red."""
    converter = _Converter(monkeypatch, delay=0)
    out = io.BytesIO(_odt_bytes())
    with zipfile.ZipFile(out, "a") as zf:
        zf.writestr("META-INF/manifest.xml", '<!DOCTYPE manifest:manifest PUBLIC "-//OpenOffice'
                    '.org//DTD Manifest 1.0//EN" "Manifest.dtd"><manifest:manifest/>')
    (entry,) = upload["run"]("notes.odt", out.getvalue(),
                             "application/vnd.oasis.opendocument.text")
    assert converter.calls == 1 and entry["mimeType"] == "application/pdf"


def test_a_workbook_is_held_to_the_workbooks_size(upload, monkeypatch):
    """128 MB unpacked, as the workbook reader refuses it, not the 256 MB of a document.
    MUTATION: one cap for every kind - red."""
    def no_folder(*a, **k):
        raise OSError("no folder")
    monkeypatch.setattr("vaf.core.session.get_session_attachments_dir", no_folder)
    converter = _Converter(monkeypatch, delay=0)
    out = io.BytesIO(_xlsx_bytes())
    with zipfile.ZipFile(out, "a", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        with zf.open("xl/media/plain.bin", "w") as part:
            for _ in range(129):
                part.write(bytes(1 << 20))
    (entry,) = upload["run"]("book.xlsx", out.getvalue(), "application/octet-stream")
    assert converter.calls == 0
    assert "over 128 MB unpacked" in entry["htmlContent"]


def test_the_check_and_the_simple_layout_run_off_the_event_loop(upload, monkeypatch):
    """Unpacking and reading a large file takes seconds, in which every other user's stream
    would stand still. MUTATION: call `_preview_refusal` or `_document_html` directly - red."""
    from vaf.harness import web_server as ws

    _config(monkeypatch, url="")
    threads = []
    for name in ("_preview_refusal", "_document_html"):
        monkeypatch.setattr(ws, name, lambda *a, _real=getattr(ws, name), **k: (
            threads.append(threading.current_thread()) or _real(*a, **k)))
    for name, data in (("a.docx", _docx_bytes()), ("a.pptx", _pptx_bytes())):
        (entry,) = upload["run"](name, data, DOCX_MIME)
        assert "htmlContent" in entry
    assert len(threads) == 4 and threading.main_thread() not in threads
