# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The page's half of an attached document's identity (web/lib/sidebarDocuments.ts): the web's
real code, transpiled with the app's own TypeScript and run in node; skipped without node.
The server's half is in tests/test_attachment_identity.py."""
import json
import re
import subprocess
from pathlib import Path

from test_live_view_web import _TS, _run, _run_branches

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
    doc, = _js(f"m.restoredPanel({{ isOpen: false, documents: [] }}, {json.dumps([entry])}).documents")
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
    assert src.count("type: 'set_sidebar_documents'") == src.count("documentsToSend(documents)") == 1
    # Every change of the list says whether it went out.
    assert src.count("unsent: !sendSidebarDocuments(newList) }") == 3
    assert "const unsent = !sendSidebarDocuments(newList);" in src
    assert "const unsent = !sendSidebarDocuments([]);" in src
    assert not re.search(r"filter\(d => d\.data\)", src)
    remove = src[src.index("const handleDocumentViewerRemove"):]
    remove = remove[:remove.index("const handleDocumentViewerClose")]
    assert "const newList = prev.documents.filter(d => d.id !== id);" in remove
    # The socket is set while it still connects, so the send waits for `status`.
    assert "}, [currentSessionId, status, sendSidebarDocuments, documentViewerState]);" in src
    # A workspace file never takes the place of another document with its name.
    opener = src[src.index("const openWorkspaceFileAt"):src.index("const openWorkspaceFile =")]
    assert "const id = await openedFileId(full);" in opener and "randomUUID" not in opener
    assert "withOpenedFile(prev.documents, entry)" in opener
    # Two files of one name: the learn button names the one it stands beside.
    learn = src[src.index("onLearnDocument={(name, id) => {"):]
    assert re.search(r"type: 'learn_document_start',\s+sessionId: currentSessionId,\s+name,\s+id,", learn[:600])
    viewer = VIEWER.read_text(encoding="utf-8")
    assert "onLearnDocument(doc.name, doc.id)" in viewer
    assert "listExpanded && hasReasonOnly && 'md:pr-[280px]'" in viewer


def test_a_change_made_without_a_connection_is_sent_later():
    """A removal leaves only stored documents behind, so nothing but the mark tells that the chat
    still has the list before. MUTATIONS: ask only for documents not yet stored - red; keep the
    mark after an answer - red; restore over an emptied list - red."""
    a, b = _doc("a", saved=True), _doc("b", saved=True)
    out = _js(f"""(() => {{
        const [a, b] = {json.dumps([a, b])};
        const panel = (documents, unsent) => ({{ isOpen: true, documents, unsent }});
        const emptied = panel([], true);
        return {{
            send: [mk(panel([a], true), true), mk(panel([], true), true), mk(panel([a, b]), false),
                   mk(panel([a, {{ ...b, saved: false }}]), false), mk(panel([a, {{ ...b, saved: false }}]), true)],
            answered: m.answeredPanel(panel([a], true), [a]).unsent,
            kept: m.restoredPanel(emptied, [a, b]) === emptied,
            fresh: m.restoredPanel(panel([]), [a, b]).documents.map(d => d.id),
        }};
        function mk(state, synced) {{ return m.mustSend(state, synced); }}
    }})()""")
    assert out == {"send": [True, True, False, True, False], "answered": False, "kept": True,
                   "fresh": ["a", "b"]}


def test_a_file_opened_again_replaces_itself_and_nothing_else():
    """Known by its path, after a reload too (the server keeps the id). MUTATIONS: replace by
    name - red; the random part in the comparison - red; the path in the id - red."""
    from vaf.core.attachment_list import _valid
    wanted = ["/work/a/report.docx", "/work/a/report.docx", "/work/b/report.docx"]
    first, again, other = _ids(wanted)
    assert len({first, again, other}) == 3 and all(_valid(i) == i for i in (first, again, other))
    assert "report" not in first and "work" not in first
    docs = [_doc("a" * 32), {**_doc(first), "saved": True}, _doc(other)]
    out = _js(f"m.withOpenedFile({json.dumps(docs)}, {json.dumps(_doc(again))})")
    assert [d["id"] for d in out] == ["a" * 32, other, again]


def _ids(paths):
    _js("0")    # skips without node
    script = ("const ts = require(process.argv[1]); const mod = {exports: {}};"
              "new Function('module', 'exports', ts.transpileModule(require('fs').readFileSync("
              "process.argv[2], 'utf8'), {compilerOptions: {module: ts.ModuleKind.CommonJS,"
              " target: ts.ScriptTarget.ES2019}}).outputText)(mod, mod.exports);"
              "Promise.all(JSON.parse(process.argv[3]).map(mod.exports.openedFileId))"
              ".then(ids => process.stdout.write(JSON.stringify(ids)));")
    res = subprocess.run(["node", "-e", script, str(_TS), str(MODULE), json.dumps(paths)],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_learn_button_belongs_to_its_document():
    """Two of one name: the state is the document's own, by the `id` in every learn frame, and
    `docName` is a title that no file name equals. MEASURED BEFORE: `done` came for "report",
    the button waited under "report.docx" and turned on. MUTATIONS: key any of the three frames
    or the viewer by the name - red."""
    frames = [
        {"type": "learn_started", "id": "a", "name": "report.docx", "taskId": "t"},
        {"type": "learn_state", "docId": "b", "docName": "report", "batch": 1, "batchesTotal": 1,
         "phase": "done"},
        {"type": "learn_state", "docId": "", "docName": "report", "batch": 1, "batchesTotal": 1,
         "phase": "done"},
        {"type": "learn_denied", "id": "c", "name": "report.docx", "reason": "already_learned"},
    ]
    out = _run_branches(
        PAGE, "else if (data.type === 'learn_state') {", "else if (data.type === 'browser_state') {",
        frames,
        "(() => { const state = { learn: {} }; return { state, eventBelongsHere: () => true,"
        " learnCursorActiveRef: { current: false }, learnTaskIdRef: { current: null },"
        " tMain: k => k, setLearnDocStates: f => { state.learn = f(state.learn); } }; })()")
    assert out["state"]["learn"] == {"a": "learning", "b": "learned", "c": "learned"}
    assert "learnStates?.[doc.name]" not in VIEWER.read_text(encoding="utf-8")
    page = PAGE.read_text(encoding="utf-8")
    assert "setLearnDocStates(prev => ({ ...prev, [id]: 'learning' }));" in page
