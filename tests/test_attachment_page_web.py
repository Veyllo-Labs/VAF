# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The page of an attachment when its chat is opened again: the web UI's half.

`web/lib/attachmentPage.ts` and `withPage` run in node. The document viewer itself runs in
headless Chromium under the app's own React, over a `fetch` whose answers the test gives, with
the page's own `onPageLoaded`; skipped without node, Playwright or a browser. The server's half
is in tests/test_attachment_page.py."""
import json
import random
import re
from pathlib import Path

import pytest

from test_live_view_web import _between, _launch_chromium, _playwright_api, _run, _transpiled

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
MODULE = WEB / "lib" / "attachmentPage.ts"
DOCUMENTS = WEB / "lib" / "sidebarDocuments.ts"
VIEWER = WEB / "components" / "DocumentViewer.tsx"
PAGE = WEB / "app" / "page.tsx"
NO_PATH = "Hochgeladen über Web-UI (kein lokaler Pfad)"
KEYS = {"pageLoading", "pageStillLoading", "pageLater", "pageUnavailable", "pageDenied", "pageGone",
        "retry"}


# ── where a page is loaded from ─────────────────────────────────────────────

def test_the_paths_suffix_says_how_a_page_is_loaded():
    """A PDF attached under a Word name is saved as a `.pdf`. MUTATIONS: decide by the name -
    red; do not look at `htmlContent` - red; nor at `data` - red; take a sentence - red."""
    cases = [
        ({"name": "letter.docx", "path": "/x/1_letter.pdf"}, "/api/file?path=%2Fx%2F1_letter.pdf"),
        ({"name": "Report", "path": "/x/a b&c.docx"}, "/api/file/as-pdf?path=%2Fx%2Fa+b%26c.docx"),
        ({"name": "a", "path": "C:\\x\\a.PPTX"}, "/api/file/as-pdf?path=C%3A%5Cx%5Ca.PPTX"),
        *(({"name": "a", "path": f"/x/a{s}"}, f"/api/file/as-pdf?path=%2Fx%2Fa{s}")
          for s in (".odt", ".ods", ".odp")),
        *(({"name": "a.pdf", "path": p}, None) for p in (
            NO_PATH, "Cloud (nextcloud): plan.pdf", "Blocked by the security scanner (not saved)",
            "plan.pdf", "", None, 7, "/x/a.xlsx", "/x/a.xlsm", "/x/a.md", "/x/pdf")),
        ({"name": "a.pdf"}, None),
        ({"name": "a.pdf", "path": "/x/a.pdf", "data": "AAAA"}, None),
        ({"name": "a.docx", "path": "/x/a.docx", "htmlContent": "<p>why</p>"}, None),
    ]
    out = _run(MODULE, f"{json.dumps([doc for doc, _ in cases])}.map(m.pageSource)")
    assert out == [url for _, url in cases]


def _fuzz(draws, seed):
    """Stored entries of every kind; what may never come out of one."""
    rng = random.Random(seed)
    stems = ["", "a", "a b", "ü", "%2F", "a?path=/etc", "a&b=c#d", "a\n", "a+b", "..", "x.pdf/y"]
    ends = ["", ".pdf", ".PDF", ".docx", ".pptx", ".odt", ".ods", ".odp", ".xlsx", ".pdf ", ".pd", ".md"]
    heads = ["/", "/home/user/", "C:\\", "c:/", "", "\\\\host\\share\\", "Cloud (x): ", "http://h/", " /", NO_PATH]
    docs = []
    for _ in range(draws):
        text = rng.choice(heads) + rng.choice(stems) + rng.choice(ends)
        doc = {"id": "i", "path": rng.choice([text, text, text, text, None, 3, ["/a.pdf"], {}])}
        for key in ("data", "htmlContent"):
            if rng.random() < 0.15:
                doc[key] = rng.choice(["", "x"])
        docs.append(doc)
    return docs


_FUZZ = """JSON.parse(fs.readFileSync(process.env.FUZZ_DOCS, 'utf8')).filter(doc => {
    const url = m.pageSource(doc);
    if (url === null) return typeof doc.path === 'string' && /^\\/[a-z]*\\.pdf$/.test(doc.path)
        && doc.data === undefined && !doc.htmlContent;
    const at = new URL(url, 'http://vaf');
    return doc.data !== undefined || !!doc.htmlContent || !/^(\\/|[A-Za-z]:[\\\\/])/.test(doc.path)
        || at.searchParams.get('path') !== doc.path || [...at.searchParams].length !== 1
        || at.pathname !== (/\\.pdf$/i.test(doc.path) ? '/api/file' : '/api/file/as-pdf') || at.hash;
})"""


def test_page_source_on_random_entries(tmp_path, monkeypatch):
    """MUTATIONS: no encoding of the path - red; any path that holds a slash - red."""
    docs = tmp_path / "docs.json"     # more than a command line takes, in a larger run
    docs.write_text(json.dumps(_fuzz(500, 969)), encoding="utf-8")
    monkeypatch.setenv("FUZZ_DOCS", str(docs))
    assert _run(MODULE, _FUZZ) == []


# ── the answer ────────────────────────────────────────────────────────────────

def _answers(cases):
    """What `loadPage` makes of each answer, and what was asked and given up."""
    from test_live_view_web import _TS
    import shutil
    import subprocess
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    script = """
const m = {exports: {}}; new Function('module', 'exports', process.argv[1])(m, m.exports);
const load = async (c) => {
  let asked = null, left = false;
  global.fetch = async (url, init) => {
    asked = [url, init.credentials, init.cache];
    if (c.offline) throw new TypeError('no network');
    const body = c.status === 200 ? new Blob([c.body, new Uint8Array(c.size || 0)]).stream() : c.body || 'no';
    const res = new Response(body, {status: c.status || 200, headers: c.length ? {'Content-Length': String(c.length)} : {}});
    if (c.length) { const cancel = res.body.cancel.bind(res.body); res.body.cancel = () => { left = true; return cancel(); }; }
    return res;
  };
  const got = await m.exports.loadPage('/api/file?path=x');
  return {got: typeof got === 'string' ? got : [got.type, got.size], asked, left};
};
(async () => { const out = []; for (const c of JSON.parse(process.argv[2])) out.push(await load(c));
  process.stdout.write(JSON.stringify(out)); })();
"""
    res = subprocess.run(["node", "-e", script, _transpiled(MODULE), json.dumps(cases)],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_every_answer_is_a_page_or_a_reason():
    """MUTATIONS: 503 as gone - red; one answer for both codes of a 503 - red; 403 as gone, though
    the file is there - red; take a body that is no PDF - red; read a body that is too
    large - red; no limit without a Content-Length - red."""
    limit = 100 * 1024 * 1024
    gone = [{"status": s} for s in (400, 404, 413, 422)]
    later = [{"status": s} for s in (401, 429, 500, 502, 503)] + [{"offline": True}]
    coded = [{"status": 403}, *({"status": 503, "body": json.dumps({"detail": d})} for d in (
        {"code": "preview_unavailable"}, {"code": "preview_busy"}, "text", None))]
    out = _answers([*gone, *later, *coded,
                    {"status": 200, "body": "\n%PDF-1.4 pages"},
                    {"status": 200, "body": "<!doctype html>"},
                    {"status": 200, "body": " " * 1024 + "%PDF-1.4"},
                    {"status": 200, "body": "%PDF-1.4", "length": limit + 1},
                    {"status": 200, "body": "%PDF-1.4", "size": limit}])
    got = [o["got"] for o in out]
    assert got[:4] == ["gone"] * 4 and got[4:10] == ["later"] * 6
    assert got[10:15] == ["denied", "unavailable", "later", "later", "later"]
    assert got[15:] == [["application/pdf", 15], "gone", "gone", "gone", "gone"]
    assert out[18]["left"] is True
    assert all(o["asked"] == ["/api/file?path=x", "include", "no-store"] for o in out)


# ── the document it belongs to ─────────────────────────────────────────────────

def test_a_page_goes_to_its_own_document_only():
    """Two of one name, one removed meanwhile, one opened anew. A later list of the server keeps
    the page, and the page's list never sends it. MUTATIONS: match by name - red; by id alone -
    red; over a file that is there - red; without `saved` it is sent - red."""
    docs = [{"id": i, "name": "report.docx", "path": f"/x/{i}.docx", "content": i, "saved": True}
            for i in "ab"]
    out = _run(DOCUMENTS, f"""(() => {{
        const docs = {json.dumps(docs)};
        const shown = m.withPage(docs, 'b', '/x/b.docx', 'PDF');
        const later = m.mergeDocuments(shown, [...docs, {{id: 'c', name: 'new.txt', data: 'NEW'}}]
            .map(d => ({{...d, kept: d.id !== 'c'}})));
        return {{shown, later, sent: m.documentsToSend(later),
            again: m.withPage(shown, 'b', '/x/b.docx', 'OTHER'),
            removed: m.withPage(docs.slice(0, 1), 'b', '/x/b.docx', 'PDF'),
            moved: m.withPage(docs, 'b', '/x/before.docx', 'PDF')}};
    }})()""")
    page = {"data": "PDF", "mimeType": "application/pdf"}
    assert out["shown"] == [docs[0], {**docs[1], **page}] == out["again"]
    assert out["removed"] == docs[:1] and out["moved"] == docs
    assert [d.get("data") for d in out["later"]] == [None, "PDF", "NEW"]
    assert out["later"][1]["mimeType"] == "application/pdf"
    assert ["data" in d for d in out["sent"]] == [False, False, False]


def test_the_next_document_of_the_agent_leaves_the_one_before_its_file():
    """`sidebar_documents_set` has `data` for the new document only, and no `kept`. Also for a file
    the page could not load again, from a folder the server does not hand out. MUTATION: without
    `data` the file goes - red."""
    one = {"id": "a", "name": "one.pdf", "path": "/srv/one.pdf", "content": "1", "data": "ONE"}
    two = {"id": "b", "name": "two.pdf", "path": "/srv/two.pdf", "content": "2", "data": "TWO"}
    first = {k: v for k, v in one.items() if k != "data"}
    out = _run(DOCUMENTS, f"m.mergeDocuments(m.mergeDocuments([], [{json.dumps(one)}]), "
                          f"[{json.dumps(first)}, {json.dumps(two)}])")
    assert [d["data"] for d in out] == ["ONE", "TWO"]


# ── the viewer ────────────────────────────────────────────────────────────────

_APP = r"""([viewer, page, grid, documents, handler]) => {
    const React = window.React, h = React.createElement;
    const load = (js, req) => { const m = {exports: {}};
        new Function('module', 'exports', 'require', js)(m, m.exports, req); return m.exports; };
    const list = load(documents, () => ({}));
    const icons = new Proxy({}, {get: (_t, name) => name === '__esModule' ? true : p => h('i', {className: p.className})});
    const stubs = {
        'react': {...React, default: React},
        'next-intl': {useTranslations: ns => (key, v) => `${ns}.${key}${v?.name ? ' ' + v.name : ''}`},
        'next/dynamic': {__esModule: true, default: () => p => h('div', {className: 'pdf', 'data-of': p.documentId}, p.src)},
        'mammoth': {}, 'lucide-react': icons,
        '@/lib/utils': {cn: (...c) => c.filter(Boolean).join(' ')},
        '@/lib/markdownImages': {}, '@/lib/workbookGrid': load(grid, () => ({})),
        '@/lib/attachmentPage': load(page, () => ({})),
        '@/components/SpreadsheetViewer': {__esModule: true, default: () => null},
    };
    const DocumentViewer = load(viewer, name => { if (!(name in stubs)) throw new Error(name); return stubs[name]; }).default;
    window.asked = []; window.most = 0;
    const open = () => window.asked.filter(a => a.state === 'open').length;
    window.fetch = (url, {signal}) => new Promise((resolve, reject) => {
        const ask = {path: new URL(url, 'http://x').searchParams.get('path'), state: 'open'};
        window.asked.push(ask); window.most = Math.max(window.most, open());
        const end = (state, then) => { if (ask.state === 'open') { ask.state = state; then(); } };
        ask.answer = (status, text = '%PDF-1.4 ' + ask.path) => end('answered', () => resolve(new Response(text, {status})));
        signal.addEventListener('abort', () => end('aborted', () => reject(new DOMException('', 'AbortError'))));
    });
    window.asking = () => window.asked.filter(a => a.state === 'open').map(a => a.path);
    window.answer = (...a) => window.asked.find(x => x.state === 'open').answer(...a);
    function App() {
        const [chat, setChat] = React.useState('one');
        const [chats, setChats] = React.useState(window.__chats);
        const [isOpen, setOpen] = React.useState(true);
        const currentSessionId = chat, useCallback = React.useCallback;
        // The page keeps a panel per chat; here it is the list alone.
        const store = useCallback((sid, change) => setChats(prev => ({...prev, [sid]: change({documents: prev[sid]}).documents})), []);
        const onPageLoaded = new Function('useCallback', 'currentSessionId', 'setDocumentViewerStateForSession',
            'withPage', handler + '; return handleDocumentPageLoaded;')(useCallback, currentSessionId, store, list.withPage);
        Object.assign(window, {setChat, setChats, setOpen, chats});
        return h(DocumentViewer, {isOpen, onClose() {}, onAddFiles() {}, documents: chats[chat],
            onRemoveDocument: id => setChats(prev => ({...prev, [chat]: prev[chat].filter(d => d.id !== id)})), onPageLoaded});
    }
    ReactDOM.createRoot(document.getElementById('root')).render(h(App));
}"""

# What the test needs of the layout: an area of 600 px with cards of 700 px, so the first two are
# within one height of what is on screen.
_CSS = ("<style>*{box-sizing:border-box}.overflow-auto{overflow:auto;height:600px}"
        "[data-card]{height:700px;overflow:hidden}</style>")


def _docs(*names, chat="x"):
    return [{"id": f"id-{n}", "name": f"{n}.pdf", "path": f"/{chat}/{n}.pdf", "content": f"text of {n}",
             "saved": True} for n in names]


@pytest.fixture(scope="module")
def viewer():
    """Opens the viewer over the chats given: `one` is on screen."""
    umd = [WEB / "node_modules" / name / "umd" / f"{name}.development.js" for name in ("react", "react-dom")]
    if not all(file.is_file() for file in umd):
        pytest.skip("web/node_modules has no React")
    handler = _between(PAGE.read_text(encoding="utf-8"),
                       "const handleDocumentPageLoaded = useCallback(", "/** Tells the server")
    args = [_transpiled(VIEWER), _transpiled(MODULE), _transpiled(WEB / "lib" / "workbookGrid.ts"),
            _transpiled(DOCUMENTS), handler.replace(": string", "")]
    sync_api = _playwright_api()
    with sync_api.sync_playwright() as pw:
        browser = _launch_chromium(pw)
        try:
            page = browser.new_page()

            def fresh(**chats):
                page.goto("about:blank")
                page.set_content("<!doctype html><html><body>" + _CSS + "<div id='root'></div></body></html>")
                for file in umd:
                    page.add_script_tag(path=str(file))
                page.evaluate("chats => { window.__chats = chats; }", chats)
                page.evaluate(_APP, args)
                return page
            yield fresh
        finally:
            browser.close()


def _waits(page, *paths):
    page.wait_for_function("want => JSON.stringify(asking()) === want", arg=json.dumps(list(paths),
                                                                      separators=(",", ":")), timeout=5000)


def _pages(page):
    return page.eval_on_selector_all(".pdf", "all => all.map(e => e.dataset.of)")


def test_one_page_at_a_time_and_only_near_the_screen(viewer):
    """Five attachments of a reopened chat. MUTATIONS: load every one that is near - red; load
    also what is far below - red; give up the one that is scrolled away - red."""
    page = viewer(one=_docs(*"abcde"))
    _waits(page, "/x/a.pdf")
    assert page.locator(".animate-spin").count() == 5
    page.evaluate("answer(200)")
    _waits(page, "/x/b.pdf")
    # Scrolled away, it is still finished first; then what is on screen now, from the top.
    page.evaluate("document.querySelector('.overflow-auto').scrollTop = 1e6")
    page.wait_for_timeout(200)
    _waits(page, "/x/b.pdf")
    page.evaluate("answer(200)")
    page.wait_for_function("asking().length === 1 && asking()[0] !== '/x/b.pdf'")
    left = page.evaluate("asking()[0]")
    assert left in ("/x/c.pdf", "/x/d.pdf")
    page.evaluate("document.querySelector('.overflow-auto').scrollTop = 0")
    page.evaluate("answer(200)")
    page.wait_for_timeout(300)
    asked = page.evaluate("asked.map(a => [a.path, a.state])")
    assert page.evaluate("most") == 1 and all(state != "aborted" for _, state in asked)
    assert ["/x/e.pdf", "answered"] not in asked
    assert _pages(page)[:2] == ["id-a", "id-b"]


def test_nothing_is_loaded_far_below(viewer):
    """MUTATION: no look at what is near - red."""
    page = viewer(one=_docs(*"abcde"))
    for path in ("/x/a.pdf", "/x/b.pdf"):
        _waits(page, path)
        page.evaluate("answer(200)")
    page.wait_for_function("document.querySelectorAll('.pdf').length === 2")
    page.wait_for_timeout(300)
    assert page.evaluate("asking()") == [] and _pages(page) == ["id-a", "id-b"]


def test_a_page_of_another_chat_stays_in_its_chat(viewer):
    """The same report is open in both: one id, one path. The request of the chat that is left is
    given up and made again for the one on screen. MUTATIONS: `onPageLoaded` for the chat that is
    current when the answer comes, one function for all - red; do not start again with it - red."""
    report = _docs("report")
    page = viewer(one=report, two=[dict(report[0])])
    _waits(page, "/x/report.pdf")
    page.evaluate("setChat('two')")
    page.wait_for_function("asked.length === 2")
    assert page.evaluate("asked.map(a => a.state)") == ["aborted", "open"]
    page.evaluate("answer(200)")
    page.wait_for_function("document.querySelectorAll('.pdf').length === 1")
    assert page.evaluate("[!!chats.one[0].data, !!chats.two[0].data]") == [False, True]


@pytest.mark.parametrize("end", ["removed", "closed"])
def test_a_request_nobody_waits_for_is_given_up(viewer, end):
    """MUTATIONS: no abort - red; load while the viewer is closed - red."""
    page = viewer(one=_docs(*"ab"))
    _waits(page, "/x/a.pdf")
    if end == "removed":
        page.click("[aria-label='documentViewer.removeNamed a.pdf']")
        _waits(page, "/x/b.pdf")
    else:
        page.evaluate("setOpen(false)")
        _waits(page)
    assert page.evaluate("asked[0].state") == "aborted" and page.evaluate("most") == 1


def test_a_page_that_is_not_there_says_so_above_the_text(viewer):
    """`gone` has no button; `later` has one, which asks again; the next document is loaded
    meanwhile. The open list keeps clear of both lines. MUTATIONS: one state for both - red; do
    not remember it - red (asked without end); no room for the line - red."""
    page = viewer(one=_docs(*"ab"))
    _waits(page, "/x/a.pdf")
    page.evaluate("answer(404)")
    _waits(page, "/x/b.pdf")
    page.evaluate("answer(503)")
    a, b = page.locator("[data-card=id-a]"), page.locator("[data-card=id-b]")
    b.get_by_text("documentViewer.pageLater").wait_for()
    assert "documentViewer.pageGone" in a.inner_text() and "text of a" in a.inner_text()
    assert a.locator("button").count() == 0 and "text of b" in b.inner_text()
    assert page.evaluate("asking()") == []
    assert page.locator(".md\\:pr-\\[280px\\]").count() == 1
    b.locator("button").click()
    _waits(page, "/x/b.pdf")
    assert "documentViewer.pageLoading" in b.inner_text()
    page.evaluate("answer(200)")
    page.wait_for_function("document.querySelectorAll('.pdf').length === 1")
    assert _pages(page) == ["id-b"]


@pytest.mark.parametrize("status, code, text, again", [
    (503, "preview_busy", "pageLater", True), (503, "preview_unavailable", "pageUnavailable", True),
    (403, "", "pageDenied", False), (404, "", "pageGone", False)])
def test_every_reason_has_its_own_sentence(viewer, status, code, text, again):
    """The button is large enough for a finger. MUTATIONS: one sentence for two reasons - red; a
    button where asking again cannot help - red; no `touch-target` - red."""
    page = viewer(one=_docs("a"))
    _waits(page, "/x/a.pdf")
    page.evaluate("([s, code]) => answer(s, JSON.stringify({detail: {code}}))", [status, code])
    notice = page.locator("[data-card=id-a] [role=status]")
    notice.wait_for()
    assert f"documentViewer.{text}" in notice.inner_text()
    assert notice.locator("button.touch-target").count() == notice.locator("button").count() == again


def test_a_card_that_moves_up_still_gets_its_page(viewer):
    """The document above it is removed, then it is scrolled to. MUTATION: the place in the list
    in the card's key - red (another element, which nothing watches)."""
    shown = [{**d, "data": "AAAA", "mimeType": "application/pdf"} for d in _docs(*"abc")]
    page = viewer(one=[*shown, *_docs("d")])
    page.wait_for_function("document.querySelectorAll('.pdf').length === 3")
    page.wait_for_timeout(200)
    assert page.evaluate("asked.length") == 0
    page.add_style_tag(content="[data-card]{height:2000px}")
    page.click("[aria-label='documentViewer.removeNamed a.pdf']")
    page.wait_for_timeout(200)
    assert page.evaluate("asked.length") == 0
    page.evaluate("document.querySelector('.overflow-auto').scrollTop = 1e6")
    _waits(page, "/x/d.pdf")


def test_a_waiting_card_shows_its_text_in_the_end_and_then_the_page(viewer):
    """Meanwhile a line says that the page is still loading. MUTATIONS: wait without end - red; no
    line - red."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "WORKBOOK_PENDING_MS = 15000" in text
    page = viewer(one=_docs("a"))
    _waits(page, "/x/a.pdf")
    card = page.locator("[data-card=id-a]")
    assert "text of a" not in card.inner_text()
    card.get_by_text("text of a").wait_for(timeout=20000)
    assert card.locator("[role=status]").inner_text() == "documentViewer.pageStillLoading"
    assert card.locator("button").count() == card.locator(".animate-spin").count() == 0
    page.evaluate("answer(200)")
    page.wait_for_function("document.querySelectorAll('.pdf').length === 1")


def test_the_page_hands_the_viewer_its_function():
    """MUTATION: leave the prop out in page.tsx - red."""
    element = _between(PAGE.read_text(encoding="utf-8"), "<DocumentViewer\n", "/>\n")
    assert "onPageLoaded={handleDocumentPageLoaded}" in element


def test_the_words_are_there_in_every_language():
    """MUTATION: drop a key in one language - red."""
    files = sorted((WEB / "messages").glob("*.json"))
    assert len(files) == 7
    words = [json.loads(f.read_text(encoding="utf-8"))["documentViewer"] for f in files]
    assert all(set(w) >= KEYS and all(w.values()) for w in words)
    used = set(re.findall(r"'(page[A-Z]\w+|retry)'", _between(
        VIEWER.read_text(encoding="utf-8"), "function PageNotice(", "/** Still waiting")))
    assert used == KEYS


def test_the_text_sheet_gives_a_phone_its_width():
    """The sheet's 25 mm margins left 100 px for the text at 390 px, and the notice's button
    stood out of its box. Below `md` the margin is small; the desktop classes stay."""
    [sheet] = re.findall(r"'([^']*min-h-\[297mm\][^']*)'", VIEWER.read_text(encoding="utf-8"))
    assert {"py-[25mm]", "px-[25mm]", "max-md:p-4"} <= set(sheet.split())
