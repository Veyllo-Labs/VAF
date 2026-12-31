# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An attached document keeps its identity: `vaf/core/attachment_list.py` and its writers.

A browser has no file bytes after a reload, so it can only NAME the documents a chat has. The
server tests run over the real socket, with the chat on disk; the page's half is in
tests/test_sidebar_documents_web.py.
"""
import asyncio
import base64
import json
import random
import re
from pathlib import Path

import pytest

from vaf.core import attachment_list
from vaf.core.attachment_list import document_id, match, with_ids

from test_document_preview_queue import (DOCX_MIME, OTHER, SCOPE, SID, _bob, _config,
                                         _Converter, _docx_bytes, _files, _odt_bytes,
                                         _own_report, _Renderings, _until)
from test_document_preview_queue import _fresh_registry, upload  # noqa: F401 - fixtures


def _data(text):
    return base64.b64encode(text.encode()).decode()


def _upload(name, text, **more):
    return {"name": name, "mimeType": "text/plain", "data": _data(text), **more}


def _reader(monkeypatch):
    """The reader says what the file holds, so a text shows whose bytes were read."""
    read = []

    def _read(tool, path, *_args, **_kwargs):
        read.append(Path(path).read_bytes().decode())
        return f"text of {read[-1]}"
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file", _read)
    return read


def _set(ws, *documents):
    ws.send_text(json.dumps({"type": "set_sidebar_documents", "sessionId": SID,
                             "documents": list(documents)}))
    return _until(ws, "sidebar_documents_set")[-1]["contents"]


def _stored(server, sid=SID):
    chat = server.session_mgr.load(sid, restore_state=False, repoint=False)
    return (chat.runtime_state or {}).get("sidebar_documents") or []


def _reopened(ws):
    """The chat as a page that was just reloaded gets it."""
    ws.send_text(json.dumps({"type": "load_session", "id": SID}))
    return _until(ws, "sidebar_documents_restored")[-1]["contents"]


def _named(doc):
    return {k: doc[k] for k in ("id", "name", "mimeType")}


# ── a reload ─────────────────────────────────────────────────────────────────

def test_a_file_added_after_a_reload_leaves_the_others_as_they_were(monkeypatch, tmp_path):
    """MEASURED BEFORE: both were stored with empty text and a new empty file each. MUTATION:
    treat an entry whose id the chat has as an upload - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        read = _reader(monkeypatch)
        _set(ws, _upload("a.txt", "one"), _upload("b.txt", "two"))
        before, files = _stored(server), _files(tmp_path)
        shown = _reopened(ws)
        answer = _set(ws, *map(_named, shown), _upload("c.txt", "three", id="c" * 32))
        after = _stored(server)
    assert after[:2] == before and [d["content"] for d in before] == ["text of one", "text of two"]
    assert [d["name"] for d in after] == ["a.txt", "b.txt", "c.txt"]
    assert read == ["one", "two", "three"]
    assert len(files) == 2 and set(files) < set(_files(tmp_path)) and len(_files(tmp_path)) == 3
    # The answer names what was kept and brings no bytes for it; the chat stores neither.
    assert [d.get("kept") for d in answer] == [True, True, None]
    assert ["data" in d for d in answer] == [False, False, True]
    assert answer[2]["id"] == after[2]["id"] == "c" * 32
    assert not any({"kept", "data"} & set(d) for d in after)


def test_removing_one_after_a_reload_keeps_the_others(monkeypatch, tmp_path):
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        _set(ws, _upload("a.txt", "one"), _upload("b.txt", "two"))
        before = _stored(server)
        _set(ws, _named(_reopened(ws)[1]))
        assert _stored(server) == before[1:]


def _page(body, *given):
    """The page's own list functions (`m`), over what the server answered."""
    from test_sidebar_documents_web import _js
    return _js(f"(([{', '.join('abc'[:len(given)])}]) => {body})({json.dumps(given)})")


def test_a_workspace_file_opened_again_is_read_again(monkeypatch, tmp_path):
    """The page's list goes to the server as it is sent. MUTATION: an id made of the path alone,
    without its random part - red, the chat keeps the text from before."""
    from test_sidebar_documents_web import _ids
    first, again = _ids(["/work/plan.txt"] * 2)
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        shown = _set(ws, _upload("plan.txt", "old", id=first))
        held = _page("m.answeredPanel({ isOpen: true, documents: [a] }, b).documents",
                     _upload("plan.txt", "old", id=first), shown)
        assert held[0]["saved"] is True
        answer = _set(ws, *_page("m.documentsToSend(m.withOpenedFile(a, b))", held,
                                 _upload("plan.txt", "new", id=again)))
        stored, = _stored(server)
    assert stored["content"] == "text of new" and base64.b64decode(answer[0]["data"]) == b"new"


def test_attachments_closed_without_a_connection_are_gone_after_it(monkeypatch, tmp_path):
    """The chat is loaded again first, with the list from before. MUTATIONS: restore over a list
    emptied here - red; send nothing for an empty one - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        shown = _set(ws, _upload("a.txt", "one"), _upload("b.txt", "two"))
        closed = _page("({ ...m.changedPanel(m.answeredPanel({ isOpen: true, documents: [] }, a), [], false),"
                       " isOpen: false })", shown)
        back = _page("m.restoredPanel(a, b)", closed, _reopened(ws))
        assert back == closed and _page("m.mustSend(a, false)", back) is True
        assert len(_stored(server)) == 2
        answer = _set(ws, *_page("m.documentsToSend(a.documents)", back))
        assert _stored(server) == []
    assert _page("m.answeredPanel(a, b)", back, answer) == {"isOpen": False, "documents": []}


def test_a_client_without_ids_names_what_the_chat_has(monkeypatch, tmp_path):
    """Two of one name each stay themselves. MUTATIONS: no lookup by name - red; one stored
    entry for both - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        _set(ws, _upload("a.txt", "one"), _upload("a.txt", "two"), _upload("b.txt", "three"))
        before = _stored(server)
        _set(ws, {"name": "b.txt"}, {"name": "a.txt", "mimeType": "text/plain"}, {"name": "a.txt"})
        assert _stored(server) == [before[2], before[0], before[1]]


def test_a_document_the_chat_no_longer_has_is_not_stored_empty(monkeypatch, tmp_path):
    """Another tab removed it. MUTATION: take the entry for an upload - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        _set(ws, _upload("a.txt", "one"), _upload("b.txt", "two"))
        a, b = _stored(server)
        _set(ws, _named(b))
        answer = _set(ws, _named(a), _named(b))
        assert [d["id"] for d in answer] == [b["id"]] and _stored(server) == [b]
        # And when nothing is left of the list, the chat has none.
        assert _set(ws, _named(a)) == [] and _stored(server) == []
        assert len(_files(tmp_path)) == 2


def test_a_chat_stored_without_ids_gets_the_same_ones_each_time(monkeypatch, tmp_path):
    """Reading it writes nothing, and the next list still finds its documents. MUTATION: random
    ids for entries that have none - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        _set(ws, _upload("a.txt", "one"), _upload("a.txt", "two"))
        chat = server.session_mgr.load(SID)
        old = [{k: v for k, v in d.items() if k != "id"} for d in _stored(server)]
        old.append(dict(old[0]))        # a twin in every field
        chat.runtime_state["sidebar_documents"] = old
        server.session_mgr.save(chat, sync_state=False)
        first, second = _reopened(ws), _reopened(ws)
        assert _stored(server) == old
        assert first == second and len({d["id"] for d in first}) == 3
        _set(ws, *map(_named, first[1:]))
        assert _stored(server) == first[1:]


# ── what a client may say about a document ───────────────────────────────────

def test_a_client_changes_nothing_about_a_document_the_chat_has(monkeypatch, tmp_path):
    """Nor plants a path on a new one. MUTATION: take the sent fields over the stored ones -
    red."""
    planted = {"path": "/etc/hostname", "content": "planted", "htmlContent": "<b>planted</b>",
               "previewSha256": "0" * 64, "kept": True}
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        _set(ws, _upload("a.txt", "one"))
        before = _stored(server)
        answer = _set(ws, {**_upload("other.txt", "new bytes"), **planted, "id": before[0]["id"]},
                      {**_upload("b.txt", "two"), **planted})
        after = _stored(server)
    assert after[:1] == before and answer[0] == {**before[0], "kept": True}
    assert after[1]["content"] == "text of two" and "kept" not in answer[1]
    assert Path(after[1]["path"]).parent == tmp_path / "attachments"
    assert not {"htmlContent", "previewSha256"} & set(after[1])


def test_ids_are_looked_up_in_the_accounts_own_chat_only(monkeypatch, tmp_path):
    """An id of another account's chat is an unknown one in the caller's own, and that chat
    itself stays closed. MUTATION: take an unknown id for an upload - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        foreign = server.session_mgr.new(name="Alice", user_scope_id=OTHER)
        foreign.id = "red654321"
        secret = {"id": "f" * 32, "name": "secret.txt", "content": "secret", "path": "x"}
        foreign.runtime_state = {"sidebar_documents": [secret]}
        server.session_mgr.save(foreign, sync_state=False)
        assert _set(ws, {"id": "f" * 32, "name": "secret.txt"}) == []
        ws.send_text(json.dumps({"type": "set_sidebar_documents", "sessionId": "red654321",
                                 "documents": [{"id": "f" * 32, "name": "secret.txt"}]}))
        frames = _until(ws, "sidebar_documents_denied")
        assert "secret" not in json.dumps([f for f in frames if "contents" in f])
        assert _stored(server, "red654321") == [secret]


def test_a_client_that_sends_every_file_each_time_is_answered_as_before(monkeypatch, tmp_path):
    """MUTATION: need an id for an upload - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        read = _reader(monkeypatch)
        for _ in range(2):
            answer = _set(ws, _upload("a.txt", "one"), _upload("empty.txt", ""))
            assert [d["name"] for d in answer] == ["a.txt", "empty.txt"]
            assert [d["content"] for d in answer] == ["text of one", "text of "]
            assert answer[0]["data"] == _data("one") and "kept" not in answer[0]
            assert [set(d) - {"data"} for d in answer] == [
                {"id", "name", "content", "path", "mimeType"}] * 2
            assert len({d["id"] for d in answer}) == 2
        assert read == ["one", "", "one", ""]


def test_the_pdf_of_an_office_file_attached_as_a_new_document(monkeypatch, tmp_path):
    """A client that sends its own id waits for the answer under it, and a document that was
    named is not found a second time by its PDF. MUTATIONS: ask the digest for every client -
    red; or among the documents already named - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _Renderings(monkeypatch)
        first, = _set(ws, {"name": "report.docx", "mimeType": DOCX_MIME,
                           "data": base64.b64encode(_docx_bytes()).decode()})
        pdf = {k: first[k] for k in ("name", "data", "mimeType")}
        kept, twin = _set(ws, _named(first), pdf)
        assert kept["id"] == first["id"] != twin["id"] and kept["path"] != twin["path"]
        new, = _set(ws, {**pdf, "id": "n" * 32})
        assert new["id"] == "n" * 32 and new["path"] not in (kept["path"], twin["path"])


def test_a_refused_or_broken_file_has_an_id_too(upload, monkeypatch):  # noqa: F811
    """Its answer must find the document on screen. MUTATION: leave the id out of one of the
    three - red."""
    from vaf.harness import web_server as ws

    class _Verdict:
        blocked = True

        def message(self, name):
            return "known"

    def _run(**sent):
        return asyncio.run(ws.process_files_to_sidebar_list(
            [{"id": "n" * 32, "mimeType": "text/plain", **sent}], session_id=SID,
            user_scope_id=SCOPE))
    broken, = _run(name="a.txt", data="abcde")
    assert broken["id"] == "n" * 32 and broken["content"].startswith("[ERROR] Failed")
    unnamed, = _run(name=5, data=_data("x"))
    assert unnamed["id"] == "n" * 32 and unnamed["name"] == "5"
    with monkeypatch.context() as m:
        m.setattr(ws, "_MAX_ATTACH_BYTES", 3)
        large, = _run(name="a.txt", data=_data("large"))
    assert large["id"] == "n" * 32 and "upload limit" in large["content"]
    monkeypatch.setattr(ws, "_inspect_attachment", lambda *a, **k: _Verdict())
    blocked, = _run(name="a.txt", data=_data("x"))
    assert blocked["id"] == "n" * 32 and blocked["content"] == "[BLOCKED] known"


# ── the other writers ────────────────────────────────────────────────────────

def test_a_report_leaves_an_attachment_of_its_name_alone(monkeypatch, tmp_path):
    """Opened again it takes its own place, with its new text. MUTATIONS: replace by name -
    red; append - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _Renderings(monkeypatch)
        report = _own_report(monkeypatch, tmp_path)
        mine = report.parents[2] / SCOPE[:8] / SID / "report.docx"
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_bytes(_docx_bytes())
        _set(ws, {"name": "report.docx", "mimeType": DOCX_MIME,
                  "data": base64.b64encode(_docx_bytes()).decode()})
        own, = _stored(server)
        asyncio.run(server._open_report_in_viewer(SID, str(mine), "report.docx"))
        first = _until(ws, "sidebar_documents_set")[-1]["contents"]
        _set(ws, *map(_named, first), _upload("last.txt", "last"))
        asyncio.run(server._open_report_in_viewer(SID, str(mine), "report.docx"))
        again = _until(ws, "sidebar_documents_set")[-1]["contents"]
        stored = _stored(server)
    assert [d["name"] for d in stored] == ["report.docx", "report.docx", "last.txt"]
    assert stored[0] == own and [d["id"] for d in again] == [d["id"] for d in stored]
    assert first[1]["id"] == again[1]["id"] != own["id"]
    assert first[1]["content"] != again[1]["content"] == stored[1]["content"]
    assert "data" in again[1] and "data" not in stored[1]


def test_a_second_cloud_file_of_the_same_name_opens_too(monkeypatch):
    """"Already open" is said of the file in the cloud. An entry stored before documents had ids
    is known by its label, as far as that goes. MUTATIONS: decide by name - red; no look at an
    old entry - red; by the label for every entry - red."""
    from types import SimpleNamespace

    import vaf.tools.cloud_storage as cloud
    names = {}

    class _Provider:
        def authenticate(self):
            return True

        def get_file_metadata(self, file_id):
            return SimpleNamespace(name=names.get(file_id, "plan.pdf"), is_folder=False, size=0,
                                   mime_type="application/pdf")

        def download_file(self, file_id, path):
            Path(path).write_bytes(file_id.encode())

    chat = SimpleNamespace(runtime_state={"sidebar_documents": []})
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda *a, **k: SimpleNamespace(
        load_or_new=lambda *a, **k: chat, save=lambda *a, **k: None))
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: SID)
    monkeypatch.setattr("vaf.core.agent_events.publish", lambda *a, **k: None)
    monkeypatch.setattr(cloud, "create_cloud_provider", lambda *a, **k: _Provider())
    _reader(monkeypatch)

    def _show(file_id, account="acc-1"):
        return cloud._action_show_in_viewer("alice", account, "nextcloud", file_id)
    assert "has been opened" in _show("f-1") and "has been opened" in _show("f-2")
    assert "has been opened" in _show("f-1", account="acc-2")
    assert "already open" in _show("f-2")
    docs = chat.runtime_state["sidebar_documents"]
    assert [d["content"] for d in docs] == ["text of f-1", "text of f-2", "text of f-1"]
    assert len({d["id"] for d in docs}) == 3
    del docs[0]["id"]
    docs[0]["path"] = "Cloud (nextcloud): plan.pdf"
    assert "already open" in _show("f-9") and len(chat.runtime_state["sidebar_documents"]) == 3
    # Another file's opening stores the id the old entry got: it is still known by its label.
    names["f-10"] = "last.pdf"
    assert "has been opened" in _show("f-10")
    assert "already open" in _show("f-9") and len(chat.runtime_state["sidebar_documents"]) == 4


def _learn(ws, server, monkeypatch, **more):
    """The path the learn job was started for, or the reason it was not."""
    ws.send_text(json.dumps({"type": "learn_document_start", "sessionId": SID,
                             "name": "a.txt", **more}))
    frame = _until(ws, "learn_denied")[-1]
    return frame["reason"], frame["id"]


def test_learning_takes_the_document_of_the_id(monkeypatch, tmp_path):
    """Two of one name: the second one, whose file is there, is the one that is learned.
    MUTATIONS: look up by name only - red; no `id` in the answer - red."""
    with _bob(monkeypatch, tmp_path) as (ws, server):
        _reader(monkeypatch)
        _set(ws, _upload("a.txt", "one"), _upload("a.txt", "two"))
        first, second = _stored(server)
        Path(first["path"]).unlink()

        class _Busy:
            def has_live_task(self, *_a, **_k):
                return True
        monkeypatch.setattr("vaf.core.subagent_ipc.get_ipc", lambda: _Busy())
        # "already_learning" is asked only once the document's file was found.
        # The answer names the document, also to a client that asked by name.
        assert _learn(ws, server, monkeypatch, id=second["id"]) == ("already_learning", second["id"])
        assert _learn(ws, server, monkeypatch, id=first["id"]) == ("no_persisted_file", first["id"])
        assert _learn(ws, server, monkeypatch, id="u" * 32) == ("no_persisted_file", "u" * 32)
        assert _learn(ws, server, monkeypatch) == ("no_persisted_file", first["id"])
        assert _learn(ws, server, monkeypatch, id=["x"]) == ("no_persisted_file", first["id"])
        Path(first["path"]).write_text("one")
        assert _learn(ws, server, monkeypatch) == ("already_learning", first["id"])


# ── OpenDocument: no reader of its own ───────────────────────────────────────

_ODT = "application/vnd.oasis.opendocument.text"


def test_an_open_document_is_read_from_the_pdf_made_of_it(upload, monkeypatch):  # noqa: F811
    """MEASURED BEFORE: the agent got the zip package, `PK...mimetype`, also when the PDF was
    there. MUTATION: read the file itself - red."""
    work = _Renderings(monkeypatch)
    entry, = upload["run"]("notes.odt", _odt_bytes(), _ODT)
    assert entry["content"] == "text of %PDF-1.4 rendering 1" and work.read == [".pdf"]
    assert entry["path"].endswith("_notes.odt") and entry["mimeType"] == "application/pdf"


@pytest.mark.parametrize("name", ["notes.odt", "table.ods", "talk.odp"])
def test_without_a_converter_an_open_document_says_so(upload, monkeypatch, name):  # noqa: F811
    """MUTATION: read the file itself - red."""
    from vaf.tools.librarian import LibrarianTool
    _config(monkeypatch)
    _Converter(monkeypatch, delay=0, status=503)
    monkeypatch.setattr(LibrarianTool, "_read_file", lambda *a, **k: "PK zip")
    entry, = upload["run"](name, _odt_bytes(), _ODT)
    assert entry["content"] == (f"[ERROR] {name}: this OpenDocument file could not be "
                                "read, the document converter gave no result. Open Update and "
                                "Repair, or run vaf repair, then attach the file again.")


# ── the rules themselves ─────────────────────────────────────────────────────

def test_the_id_of_a_source_is_fixed_and_does_not_show_it():
    """MUTATION: the source in the id - red."""
    path = "/home/user/secret/report.docx"
    assert document_id(path) == document_id(path) != document_id(path + "x")
    assert not re.search("report|secret|home", document_id(path))
    assert document_id() != document_id()
    for made in (document_id(), document_id(path), with_ids([{"name": "a"}])[0]["id"]):
        assert attachment_list._valid(made) == made


def test_an_id_two_stored_entries_share_stays_with_the_first():
    one, two = with_ids([{"id": "a" * 32, "name": "a"}, {"id": "a" * 32, "name": "b"}])
    assert one["id"] == "a" * 32 != two["id"]
    assert with_ids(None) == [] and with_ids(["x", None, {"name": "a", "id": 5}])[0]["name"] == "a"


_IDS = ["k1-known-id", "k2-known-id", "k3-known-id", "fresh-id-one", "fresh-id-two",
        "short", "with space here", "", None, 7, ["list"], "x" * 65]
_NAMES = ["a.txt", "a.txt", "b.txt", "", None, 5]


def _draw(rng):
    def entry(keys):
        return {k: rng.choice(v) for k, v in keys.items() if rng.random() < 0.8}
    stored = [entry({"id": _IDS[:3] + _IDS[5:], "name": _NAMES, "path": ["p", "q"]})
              for _ in range(rng.randrange(6))]
    sent = [entry({"id": _IDS, "name": _NAMES, "data": [None, "", "eA==", 3], "path": ["z"]})
            if rng.random() < 0.93 else rng.choice([None, "text", 4, []])
            for _ in range(rng.randrange(8))]
    return sent, stored


def _check(sent, stored):
    known = with_ids(stored)
    assert len({d["id"] for d in known}) == len(known) == len(stored)
    before = json.dumps([sent, known])
    result = match(sent, known)
    assert json.dumps([sent, known]) == before and len(result) == len(sent)
    ids = [m.kept["id"] if m.kept else m.new_id for m in result if m.kept or m.new_id]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{8,64}", i) for i in [*ids, *(d["id"] for d in known)])
    of_id = {d["id"]: d for d in known}
    for entry, m in zip(sent, result):
        assert not (m.kept and m.new_id)
        if not isinstance(entry, dict):
            assert not m.kept and not m.new_id
            continue
        own = attachment_list._valid(entry.get("id"))
        if m.kept:
            assert m.kept is of_id[m.kept["id"]]
            assert own == m.kept["id"] or (not own and entry.get("data") is None)
        elif m.new_id:
            assert isinstance(entry.get("data"), str) and m.new_id not in of_id
        else:
            assert not isinstance(entry.get("data"), str)
        # A known id is a kept document unless an earlier entry took it.
        if own in of_id and not m.kept:
            assert own in ids


def test_match_on_random_lists():
    """One result for each entry, no stored document twice, no entry without `data` made new,
    nothing raises. MUTATIONS: use an entry twice - red; take any sent id - red."""
    rng = random.Random(924)
    for _ in range(2000):
        _check(*_draw(rng))


def test_match_takes_one_pass_over_twenty_thousand_of_one_name():
    """Counted in reads of a stored entry, not in time. MUTATION: search the whole list for the
    next unused one - red (it does not finish)."""
    reads = 0

    class _Counting(dict):
        def __getitem__(self, key):
            nonlocal reads
            reads += 1
            assert reads < 400_000, "not linear"
            return super().__getitem__(key)

        def get(self, key, default=None):
            nonlocal reads
            reads += 1
            assert reads < 400_000, "not linear"
            return super().get(key, default)

    count = 20_000
    stored = [_Counting(d) for d in with_ids([{"name": "a"}] * count)]
    # Half of them by id, from the back, so that a search by name keeps meeting used ones.
    sent = [{"id": dict.__getitem__(d, "id")} for d in stored[:count // 2]]
    sent += [{"name": "a"}] * (count - len(sent))
    result = match(sent, stored)
    assert all(m.kept for m in result) and len({id(m.kept) for m in result}) == count
