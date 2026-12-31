# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The page of an attachment when its chat is opened again: the server's half.

A chat stores the text and the path of an attachment, not its bytes. `/api/file` gives the PDF
back and `/api/file/as-pdf` makes an Office file's PDF again, from the file that was judged,
storing nothing. The report viewer and the tools `document_viewer` and `cloud_storage` store a
path a page can be loaded from. The converter is a stand-in; the page's half is in
tests/test_attachment_page_web.py.
"""
import asyncio
import base64
import contextlib
import os
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.session as session_mod
from vaf import QueueBusy
from vaf.core.platform import Platform
from vaf.harness import web_server

from test_attachment_identity import _reopened, _set, _stored
from test_checked_file_is_opened import (  # noqa: F401 - fixtures
    ALICE, MINE, OTHER, PLACES, _content, _pair, _pdf, _swapped_after_judging, accounts,
    handles)
from test_document_preview_queue import (DOCX_MIME, SCOPE, SID, _bob, _docx_bytes, _many_parts,
                                         _own_report, _pptx_bytes, _until)
from test_document_preview_queue import _fresh_registry  # noqa: F401 - fixture
from test_file_routes_open_the_judged_file import web  # noqa: F401 - fixture


class _Converters:
    """Gotenberg and the local LibreOffice as the route reaches them: what each was given, by
    whom, on which thread, and the answer set here."""

    def __init__(self, monkeypatch):
        self.asked, self.local = [], []
        self.pdf, self.local_pdf, self.busy = b"%PDF-1.4 pages", None, False
        monkeypatch.setattr(web_server, "_office_to_pdf_via_gotenberg", self._service)
        monkeypatch.setattr(web_server, "_docx_to_pdf_via_libreoffice", self._computer)

    def _service(self, path, filename, *, user_key=None, on_wait=None):
        self.asked.append(SimpleNamespace(data=Path(path).read_bytes(), path=path, name=filename,
                                          key=user_key, thread=threading.current_thread()))
        if self.busy:
            raise QueueBusy("full", 0)
        return self.pdf

    def _computer(self, path):
        self.local.append(path)
        return self.local_pdf


@pytest.fixture
def converters(monkeypatch):
    return _Converters(monkeypatch)


@pytest.fixture
def temporary(tmp_path, monkeypatch):
    """The folder the server's temporary files go to, for this test alone."""
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _as_pdf(web, path):
    return web.client.get("/api/file/as-pdf", params={"path": str(path)})


def _all_files(folder):
    return {str(p): p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}


# -- an attachment, after a reload ------------------------------------------------------------

@pytest.mark.parametrize("name, data, mime", [
    ("plan.pdf", lambda: _pdf("PLAN"), "application/pdf"),
    ("letter.docx", _docx_bytes, DOCX_MIME)], ids=["pdf", "docx"])
def test_the_path_of_a_reopened_chat_leads_to_the_page(accounts, web, converters, monkeypatch,
                                                       tmp_path, name, data, mime):
    """Attached over the real socket, the chat opened again, the page asked for: a PDF comes back
    as it was attached; an Office file as PDF, and neither the chat's folder nor its file is
    changed by that. MUTATIONS: store no `path` - red; keep the PDF beside the attachment - red."""
    data = data()
    with _bob(monkeypatch, tmp_path) as (ws, _server):
        folder = Platform.documents_dir() / "VAF_Projects" / SCOPE[:8] / SID / "attachments"
        folder.mkdir(parents=True)
        monkeypatch.setattr(session_mod, "get_session_attachments_dir", lambda *a, **k: folder)
        _set(ws, {"name": name, "mimeType": mime, "data": base64.b64encode(data).decode()})
        entry, = _reopened(ws)
        assert "data" not in entry
        before = _all_files(folder), _all_files(tmp_path / "ws-sessions")
        web.who.update(username="bob", user_scope_id=SCOPE)
        if name.endswith(".pdf"):
            answer = web.client.get("/api/file", params={"path": entry["path"]})
            assert answer.content == data
        else:
            converters.asked.clear()
            answer = _as_pdf(web, entry["path"])
            assert answer.content == b"%PDF-1.4 pages" and converters.asked[0].data == data
            assert answer.headers["Cache-Control"] == "no-store"
            assert answer.headers["Content-Disposition"].startswith("attachment;")
        assert answer.status_code == 200
        assert answer.headers["content-type"] == "application/pdf"
        assert (_all_files(folder), _all_files(tmp_path / "ws-sessions")) == before


# -- whose file, and which --------------------------------------------------------------------

def test_another_accounts_file_is_refused_the_same_whether_it_is_there(accounts, web, converters):
    """MUTATION: build the path without `_allowed_file_path` - red."""
    theirs = _pair(accounts, "f.docx", "docx").parents[2].with_name("cafe1234") / "a" / "b" / "f.docx"
    assert theirs.is_file()
    answers = [_as_pdf(web, p) for p in (theirs, theirs.with_name("none.docx"))]
    assert [(a.status_code, a.json()) for a in answers] == [(403, {"detail": "Access denied"})] * 2
    assert converters.asked == []


@pytest.mark.parametrize("place", PLACES)
def test_the_file_that_was_judged_is_converted(accounts, handles, web, converters, place):
    """Another account's is put in its place right after the judgement. MUTATION: convert
    ``target`` instead of the open file - red."""
    path = _pair(accounts, "f.docx", "docx")
    with _swapped_after_judging(accounts, PLACES[place].format(path.name)):
        answer = _as_pdf(web, path)
    assert answer.status_code == 404 and converters.asked == []
    assert "cafe1234" not in answer.text


@pytest.mark.skipif(os.name == "nt", reason="an open file is not moved away there")
def test_a_file_replaced_after_it_was_opened_is_not_converted(accounts, web, converters,
                                                             monkeypatch):
    """MUTATION: convert ``target`` instead of the open file - red."""
    path = _pair(accounts, "f.docx", "docx")
    mine, real = path.read_bytes(), web_server._open_allowed_file

    def then_replaced(*args):
        fh = real(*args)
        path.rename(path.with_name("gone"))
        path.write_bytes(_content("docx", OTHER))
        return fh
    monkeypatch.setattr(web_server, "_open_allowed_file", then_replaced)
    assert _as_pdf(web, path).status_code == 200
    assert [asked.data for asked in converters.asked] == [mine]


# -- what is not converted --------------------------------------------------------------------

@pytest.mark.parametrize("name, make, status, words", [
    ("many.docx", lambda: _many_parts(_docx_bytes()), 422,
     "too large to open here (over 10,000 parts)"),
    ("many.pptx", lambda: _many_parts(_pptx_bytes()), 422,
     "too large to open here (over 10,000 parts)"),
    ("none.odt", lambda: b"no package", 422, "not a valid OpenDocument file"),
    ("large.docx", lambda: b"x" * 2001, 413, "Too large to show here"),
    ("notes.txt", lambda: b"text", 400, "Only Office files"),
])
def test_a_refused_file_reaches_no_converter(accounts, web, converters, temporary, monkeypatch,
                                             name, make, status, words):
    """MUTATIONS: convert before the package checks - red; no size limit - red; take any suffix -
    red; leave the temporary file when it is refused - red."""
    if status == 413:
        monkeypatch.setattr(web_server, "_MAX_ATTACH_BYTES", 2000)
    path = accounts[0] / name
    path.write_bytes(make())
    answer = _as_pdf(web, path)
    assert answer.status_code == status and answer.json()["detail"].startswith(words)
    assert converters.asked == converters.local == [] and _all_files(temporary) == {}


# -- the converter ----------------------------------------------------------------------------

def test_a_busy_queue_starts_no_second_converter(accounts, web, converters, temporary):
    """MUTATIONS: go on to the local LibreOffice on `QueueBusy` - red; one code for both - red."""
    converters.busy = True
    answer = _as_pdf(web, _pair(accounts, "f.docx", "docx"))
    assert answer.status_code == 503 and answer.json()["detail"]["code"] == "preview_busy"
    assert converters.local == [] and _all_files(temporary) == {}


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_without_the_service_a_word_file_has_a_second_chance(accounts, web, converters, temporary,
                                                             kind):
    """MUTATIONS: no local LibreOffice for a .docx - red; one code for both - red."""
    converters.pdf = None
    path = _pair(accounts, f"f.{kind}", kind)
    answer = _as_pdf(web, path)
    assert answer.status_code == 503
    assert answer.json()["detail"]["code"] == "preview_unavailable"
    assert len(converters.local) == (kind == "docx")
    converters.local_pdf = b"%PDF-1.4 local"
    answer = _as_pdf(web, path)
    assert answer.content == b"%PDF-1.4 local" if kind == "docx" else answer.status_code == 503
    assert _all_files(temporary) == {}


@pytest.mark.parametrize("fails", [False, True])
def test_the_conversion_waits_for_its_person_off_the_event_loop(accounts, web, converters,
                                                                temporary, monkeypatch, fails):
    """MUTATIONS: ``user_key=None`` - red; call `_pdf_of_file` without a thread - red; drop the
    ``finally`` - red."""
    loops = []
    real = asyncio.to_thread

    async def seen(*args, **kwargs):
        loops.append(threading.current_thread())
        return await real(*args, **kwargs)
    monkeypatch.setattr(asyncio, "to_thread", seen)
    if fails:
        monkeypatch.setattr(web_server, "_docx_to_pdf_via_libreoffice", lambda path: 1 / 0)
        converters.pdf = None
        with pytest.raises(ZeroDivisionError):
            _as_pdf(web, _pair(accounts, "f.docx", "docx"))
    else:
        assert _as_pdf(web, _pair(accounts, "f.docx", "docx")).status_code == 200
    asked, = converters.asked
    assert (asked.key, asked.name) == (ALICE, "f.docx") and asked.path.endswith(".docx")
    assert Path(asked.path).parent == temporary and _all_files(temporary) == {}
    assert loops and asked.thread not in loops


def test_no_error_names_a_folder_of_the_server(accounts, web, converters, temporary, monkeypatch):
    """MUTATION: answer ``str(e)`` - red."""
    path = _pair(accounts, "f.docx", "docx")

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device", str(path))
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", full)
    answer = _as_pdf(web, path)
    assert answer.status_code == 500 and "No space left on device" in answer.text
    assert str(accounts[0]) not in answer.text and "VAF_Projects" not in answer.text


# -- the other writers of a chat's list --------------------------------------------------------

def test_a_reopened_report_has_its_page(accounts, web, converters, monkeypatch, tmp_path):
    """Its entry names the report itself, as it is sent and as it is stored. A blocked one names
    nothing. MUTATIONS: keep the sentence - red; name a blocked report's file - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        report = _own_report(monkeypatch, tmp_path)
        mine = report.parents[2] / SCOPE[:8] / SID / "report.docx"
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_bytes(_docx_bytes())
        asyncio.run(server._open_report_in_viewer(SID, str(mine), "Quarterly report"))
        sent, = _until(ws, "sidebar_documents_set")[-1]["contents"]
        entry, = _reopened(ws)
        assert sent["path"] == entry["path"] == os.path.realpath(mine)
        assert "data" in sent and "data" not in entry
        web.who.update(username="bob", user_scope_id=SCOPE)
        assert _as_pdf(web, entry["path"]).content == b"%PDF-1.4 pages"
        monkeypatch.setattr(server, "_inspect_attachment", lambda *a, **k: SimpleNamespace(
            blocked=True, message=lambda name: "known"))
        asyncio.run(server._open_report_in_viewer(SID, str(mine), "Quarterly report"))
        blocked, = _stored(server)
    assert blocked["path"] == "Blocked by the security scanner (not saved)"


@pytest.fixture
def chat(accounts, monkeypatch):
    """A chat of Alice's on disk with one attachment stored by an older version, whole, and what
    is published to its viewers."""
    chats = session_mod.SessionManager(storage_dir=str(accounts[0].parent / "chats"))
    stored = chats.new(name="Chat", user_scope_id=ALICE)
    stored.id = SID
    stored.runtime_state = {"sidebar_documents": [
        {"id": "a" * 32, "name": "old.pdf", "content": "old", "path": "/x/old.pdf", "data": "T0xE"}]}
    chats.save(stored)
    monkeypatch.setattr(session_mod, "SessionManager", lambda *a, **k: chats)
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: SID)
    sent = []
    monkeypatch.setattr("vaf.core.agent_events.publish",
                        lambda _sink, _kind, payload, **_k: sent.append(payload["contents"]))
    return SimpleNamespace(
        store=chats, sent=sent, folder=accounts[0] / SID / "attachments",
        docs=lambda: chats.load(SID).runtime_state["sidebar_documents"],
        raw=lambda: b"".join(_all_files(accounts[0].parent / "chats").values()))


@pytest.fixture
def cloud(monkeypatch):
    """Opens the file `f-1` of a cloud, a PDF, for Alice."""
    import vaf.tools.cloud_storage as tool
    provider = SimpleNamespace(
        authenticate=lambda: True, data=_pdf("CLOUD"),
        get_file_metadata=lambda file_id: SimpleNamespace(
            name="Plan 2026/Q1.pdf", is_folder=False, mime_type="application/pdf"),
        download_file=lambda file_id, path: Path(path).write_bytes(provider.data))
    monkeypatch.setattr(tool, "create_cloud_provider", lambda *a, **k: provider)
    provider.show = lambda: tool._action_show_in_viewer("alice", "acc-1", "nextcloud", "f-1",
                                                        user_scope_id=ALICE)
    return provider


def _view(path):
    from vaf.tools.document_viewer import DocumentViewerTool
    return DocumentViewerTool().run(path=str(path), user_scope_id=ALICE)


@pytest.mark.parametrize("tool", ["document_viewer", "cloud_storage"])
def test_a_chat_keeps_no_bytes_and_its_viewers_get_them_once(accounts, chat, cloud, tool):
    """Also the bytes an older version left there go. MUTATIONS, one per tool: store the entry
    whole - red; send the stored one - red."""
    if tool == "document_viewer":
        path = _pair(accounts, "f.pdf", "pdf")
        data, answer = path.read_bytes(), _view(path)
    else:
        data, answer = cloud.data, cloud.show()
    assert "has been opened" in answer
    assert ["data" in doc for doc in chat.docs()] == [False, False]
    assert b"T0xE" not in chat.raw() and base64.b64encode(data)[:60] not in chat.raw()
    (old, new), = chat.sent
    assert "data" not in old and base64.b64decode(new["data"]) == data
    assert Path(chat.docs()[1]["path"]).read_bytes() == data


def test_a_cloud_file_is_saved_with_its_chat(chat, cloud, web):
    """In the account's own chat folder, once, and its page loads from there. MUTATIONS: save
    before the question whether it is open - red; keep the label as `path` - red."""
    assert "has been opened" in cloud.show()
    entry = chat.docs()[1]
    saved, = chat.folder.iterdir()
    assert entry["path"] == str(saved) and saved.name.endswith("_Q1.pdf")
    assert web.client.get("/api/file", params={"path": entry["path"]}).content == cloud.data
    assert "already open" in cloud.show()
    assert list(chat.folder.iterdir()) == [saved] and len(chat.docs()) == 2


def test_a_known_bad_cloud_file_is_neither_saved_nor_shown(chat, cloud, monkeypatch):
    """MUTATION: do not ask `refuse_known_bad` - red; ask after the reader had it - red."""
    from vaf.core import threat_db
    asked, read = [], []
    monkeypatch.setattr(threat_db, "refuse_known_bad",
                        lambda data, **who: asked.append((data, who["origin"])) or True)
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda *a, **k: read.append(a) or "")
    answer = cloud.show()
    assert "known to be dangerous" in answer and "has been opened" not in answer
    assert asked == [(cloud.data, "cloud")] and read == []
    assert chat.sent == [] and len(chat.docs()) == 1 and not chat.folder.exists()


def test_a_cloud_file_no_chat_names_is_removed(chat, cloud, monkeypatch):
    """MUTATION: leave the file when the chat cannot be saved - red."""
    def refused(*args, **kwargs):
        assert len(list(chat.folder.iterdir())) == 1
        raise OSError("disk full")
    monkeypatch.setattr(chat.store, "save", refused)
    assert "Could not save to session" in cloud.show()
    assert list(chat.folder.iterdir()) == [] and chat.sent == []


@pytest.mark.parametrize("why", ["no folder", "disk full"])
def test_a_cloud_file_that_cannot_be_saved_is_still_shown(chat, cloud, monkeypatch, why):
    """Its `path` is the label then, which no page takes for one. MUTATION: let the error of the
    save end the call - red ("disk full")."""
    def fails(*args, **kwargs):
        if why == "disk full":
            raise OSError(28, "No space left on device")
    monkeypatch.setattr(session_mod, "save_chat_attachment", fails)
    assert "has been opened" in cloud.show()
    assert chat.docs()[1]["path"] == "Cloud (nextcloud): Plan 2026/Q1.pdf"


# -- the one writer of the attachments folder ---------------------------------------------------

def test_a_name_reaches_the_disk_in_plain_characters_only(accounts):
    """MUTATION: take the suffix as it came - red; the name - red."""
    one, two = (Path(session_mod.save_chat_attachment(b"x", "../a b/ü" + "n" * 90, ".p/d\nf", SID, ALICE))
                for _ in range(2))
    assert one != two and one.parent == two.parent == accounts[0] / SID / "attachments"
    assert one.name.split("_", 2)[2] == (".._a_b__" + "n" * 90)[:60] + ".p_d_f"


def test_a_write_that_fails_leaves_no_file(accounts, monkeypatch):
    """MUTATION: no `discard_written` - red."""
    from vaf.core import path_jail
    real = path_jail.open_for_write

    @contextlib.contextmanager
    def full(*args, **kwargs):
        with real(*args, **kwargs) as file:
            def write(_data):
                raise OSError(28, "No space left on device")
            yield SimpleNamespace(write=write, flush=file.flush, fileno=file.fileno,
                                  close=file.close)
    monkeypatch.setattr(path_jail, "open_for_write", full)
    with pytest.raises(OSError, match="No space"):
        session_mod.save_chat_attachment(b"x", "a", ".pdf", SID, ALICE)
    assert list((accounts[0] / SID / "attachments").iterdir()) == []


def test_a_chat_without_a_folder_saves_nothing():
    assert session_mod.save_chat_attachment(b"x", "a", ".pdf", "", ALICE) is None
