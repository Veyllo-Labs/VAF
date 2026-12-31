# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The page's half of an attached document's identity (web/lib/sidebarDocuments.ts): the web's
real code, transpiled with the app's own TypeScript and run in node; skipped without node.
The server's half is in tests/test_attachment_identity.py."""
import json
import re
from pathlib import Path

from test_live_view_web import _run

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "web" / "lib" / "sidebarDocuments.ts"
PAGE = ROOT / "web" / "app" / "page.tsx"
VIEWER = ROOT / "web" / "components" / "DocumentViewer.tsx"


def _js(body):
    return _run(MODULE, body)


def _merge(prev, contents, **options):
    return _js(f"m.mergeDocuments({json.dumps(prev)}, {json.dumps(contents)}, {json.dumps(options)})")


def _doc(key, **more):
    return {"id": key, "name": "report.docx", "mimeType": "text/plain", "data": f"bytes-{key}", **more}


def _entry(key, **more):
    return {"id": key, "name": "report.docx", "content": f"text-{key}", "path": f"/x/{key}", **more}


def test_two_files_of_one_name_keep_their_own_bytes():
    """In another order, when one is gone, and when the answer is about an earlier list.
    MUTATIONS: find the document by name - red; by its place - red."""
    prev = [_doc("a", saved=True), _doc("b", saved=True), _doc("new")]
    for contents in ([_entry("b"), _entry("a")], [_entry("b")]):
        out = _merge(prev, contents)
        assert [d["id"] for d in out] == [e["id"] for e in contents] + ["new"]
        assert all(d["data"] == f"bytes-{d['id']}" for d in out)
        assert all(d["content"] == f"text-{d['id']}" for d in out[:-1])
        # What the answer does not name is still on its way, and is sent with its bytes again.
        assert not out[-1].get("saved") and all(d["saved"] for d in out[:-1])
    # A late answer names one that was removed here meanwhile: with no bytes of another.
    back, _b = _merge([_doc("b", saved=True)], [_entry("a"), _entry("b")])
    assert back["id"] == "a" and "data" not in back


def test_the_bytes_of_a_refused_file_go_and_a_kept_ones_stay():
    """MUTATIONS: ignore `kept` - red; keep the bytes in any case - red."""
    kept, refused = _merge([_doc("a"), _doc("b")], [_entry("a", kept=True),
                                                    _entry("b", htmlContent="<p>too large</p>")])
    assert kept["data"] == "bytes-a" and kept["mimeType"] == "text/plain"
    assert "data" not in refused and "mimeType" not in refused
    assert refused["htmlContent"] == "<p>too large</p>" and refused["saved"] is True


def test_what_the_server_made_replaces_what_was_attached():
    """A PDF for an Office file, and a report's new text; the page's own clean text stays.
    MUTATION: keep the old text - red."""
    prev = [_doc("a", saved=True, content="old"), _doc("b", ownText=True, content="# clean")]
    a, b = _merge(prev, [_entry("a", data="PDF", mimeType="application/pdf"),
                         _entry("b", data="same", mimeType="text/markdown")])
    assert (a["data"], a["mimeType"], a["content"]) == ("PDF", "application/pdf", "text-a")
    assert b["content"] == "# clean" and b["ownText"] is True


def test_a_list_that_was_not_stored_takes_nothing_away():
    """The frame says `error`: the next list must carry the new file again, as it was attached.
    MUTATION: treat it as stored - red."""
    prev = [_doc("a", saved=True), _doc("b", content=""), _doc("c", saved=True)]
    out = _merge(prev, [_entry("a", kept=True), _entry("b", data="PDF", mimeType="application/pdf")],
                 stored=False)
    assert [d["id"] for d in out] == ["a", "b", "c"]
    assert out[1]["data"] == "bytes-b" and not out[1].get("saved")
    assert out[1]["content"] == "text-b"
    sent = _js(f"m.documentsToSend({json.dumps(out)})")
    assert ["data" in d for d in sent] == [False, True, False]


def test_a_reopened_chat_shows_its_documents_as_they_were():
    """`path` draws an attached workbook, `htmlContent` says why a file has no preview, `id`
    names it to the server. MUTATIONS: leave one of the three out - red."""
    entry = _entry("a", htmlContent="<p>why</p>", mimeType="x/y")
    doc, = _js(f"m.restoreDocuments({json.dumps([entry])})")
    assert doc == {**entry, "saved": True}
    # The same three after a list was set.
    doc, = _merge([], [entry])
    assert doc == {**entry, "saved": True}
    no_path, = _merge([], [_entry("a", path=5)])
    assert "path" not in no_path
    assert _js(f"m.documentsToSend({json.dumps([doc])})") == [
        {"id": "a", "name": "report.docx", "mimeType": "x/y"}]


def test_no_bytes_under_another_id_on_random_lists():
    """MUTATION: find the document by its place - red."""
    assert _js("""(() => {
        let s = 924; const rnd = n => Math.floor((s = (s * 48271) % 2147483647) / 2147483647 * n);
        const wrong = [];
        const some = make => { const ids = [0,1,2,3,4,5].filter(() => rnd(2));
            ids.sort(() => rnd(2) ? 1 : -1); return ids.map(make); };
        for (let k = 0; k < 500; k++) {
            const prev = some(i => ({ id: 'd' + i, name: 'n' + i % 2, saved: !!rnd(2),
                ...(rnd(4) && { data: 'held d' + i }) }));
            const contents = some(i => ({ id: 'd' + i, name: 'n' + i % 2, content: 'c', kept: !!rnd(2),
                ...(rnd(2) && { data: 'sent d' + i }) }));
            const out = m.mergeDocuments(prev, contents, { stored: !!rnd(5) });
            const ids = out.map(d => d.id);
            if (new Set(ids).size !== ids.length || out.some(d => d.data && !d.data.endsWith(' ' + d.id))
                || contents.some(c => !ids.includes(c.id))
                || prev.some(p => !p.saved && !ids.includes(p.id))) wrong.push([prev, contents, out]);
        }
        return wrong;
    })()""") == []


def test_the_page_sends_its_lists_through_the_one_function():
    """No list is thinned out by which documents still have bytes: after a reload that emptied
    the chat. MUTATION: `newList.filter(d => d.data)` back in the removal - red."""
    src = PAGE.read_text(encoding="utf-8")
    sent = [re.search(r"documents: (.+?),?\n", src[at.end():at.end() + 300] + "\n").group(1)
            for at in re.finditer(r"type: 'set_sidebar_documents',(?! sessionId)", src)]
    assert sent == ["documentsToSend(newList)"] * 4 + ["documentsToSend(documentViewerState.documents)"]
    assert src.count("'set_sidebar_documents', sessionId: currentSessionId, documents: [] }") == 1
    assert not re.search(r"filter\(d => d\.data\)", src)
    remove = src[src.index("const handleDocumentViewerRemove"):]
    remove = remove[:remove.index("const handleDocumentViewerClose")]
    assert "const newList = prev.documents.filter(d => d.id !== id);" in remove
    # Coming back to a chat sends nothing the server has.
    assert "if (documentViewerState.documents.every(d => d.saved)) return;" in src
    # Two files of one name: the learn button names the one it stands beside.
    learn = src[src.index("onLearnDocument={(name, id) => {"):]
    assert re.search(r"type: 'learn_document_start',\s+sessionId: currentSessionId,\s+name,\s+id,", learn[:600])
    viewer = VIEWER.read_text(encoding="utf-8")
    assert "onLearnDocument(doc.name, doc.id)" in viewer
    assert "listExpanded && hasReasonOnly && 'md:pr-[280px]'" in viewer
