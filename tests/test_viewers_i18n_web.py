# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The workspace window and the file viewers and editors: their words come from the catalogues,
the document viewer's surround follows the theme while the pages stay white, and what a finger
presses is 44 px high.

That no word is written straight into a viewer's JSX is held by the ratchet at zero
(tests/test_i18n_locale_style.py). Here is what that scan does not see: a word chosen by a
condition, and the window's part of page.tsx.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _web_source import scan_copy, strip_js_comments

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
_TS = WEB / "node_modules" / "typescript"
_VIEWERS = ("DocumentViewer", "PdfWithHighlights", "DocumentEditor", "NativeDocxEditor",
            "SpreadsheetViewer", "SpreadsheetEditor", "CodeViewer", "HtmlViewer", "ImageViewer",
            "EditorFileBanner")


def _src(rel):
    return (WEB / rel).read_text(encoding="utf-8")


def _window():
    """The workspace window's markup in the page."""
    page = _src("app/page.tsx")
    start = page.index("{isWorkspaceModalOpen && (workspaceView === 'index'")
    return page[start:page.index("{isContextModalOpen && contextStats && (", start)]


# Names of the DOM and of the drag protocol, which no reader sees.
_WINDOW_LITERALS = {"Enter", "DownloadURL"}


def test_the_workspace_window_has_no_words_of_its_own():
    """MUTATION: write `Close` or `cond ? 'Uploading…' : 'Upload'` into the window."""
    left = [t for t in scan_copy(_window())
            if t not in _WINDOW_LITERALS and re.search(r"[A-Za-z]{3}", t)
            # The scan reads code between two generics as text; a sentence has no code in it.
            and not re.search(r"[;`$]|\w\(|=>|\?\.", t)]
    assert left == []


def test_a_long_folder_name_is_shortened_in_the_path_bar():
    """MUTATION: `shrink-0` on the root button, which cuts the name off without an ellipsis."""
    window = _window()
    root = window[window.index("onClick={() => navigateWorkspace('')}"):]
    root = root[:root.index("</button>")]
    assert "cn('truncate " in root and "title={workspaceInfo.name}" in root


def test_the_clear_button_does_not_cover_the_search_text():
    """44 px wide and 8 px from the edge on a touch screen. MUTATION: `pr-8` alone."""
    window = _window()
    field = window[window.index("placeholder={tWorkspace('searchPlaceholder')}"):]
    assert "[@media(pointer:coarse)]:pr-[52px]" in field[:field.index("/>")]
    clear = field[field.index("setWorkspaceSearch('')"):]
    assert "touch-target" in clear[:200] and "right-2" in clear[:200]


def test_the_page_label_is_no_part_of_the_documents_text():
    """A marked passage is kept as offsets into the text, and a label's length changes with the
    language. MUTATION: write the label between the tags."""
    wrap = _src("components/DocumentViewer.tsx")
    wrap = wrap[wrap.index("function wrapDocxAsDocument("):]
    wrap = wrap[:wrap.index("\n}\n")]
    assert ".docx-page-label::before{content:attr(data-label);}" in wrap
    labels = re.findall(r'<span class="docx-page-label"([^>]*)>(.*?)</span>', wrap)
    assert [text for _, text in labels] == ["", ""]
    assert all(" data-label=" in attrs for attrs, _ in labels)


def test_the_close_question_follows_the_language():
    """MUTATION: drop `t` from the callback's dependencies."""
    src = _src("components/DocumentEditor.tsx")
    close = src[src.index("const handleRequestClose = useCallback("):]
    close = close[close.index("closeConfirm"):]
    assert "t" in re.split(r"\W+", re.search(r"\}, \[([^\]]*)\]\);", close).group(1))


def test_the_folder_view_keeps_its_rows_on_a_phone():
    """The path has room, and Close stays beside a long name. MUTATIONS: show the item count on a
    phone; take `max-md:flex-1` off the heading; put `px-2` alone on the Word editor's tools."""
    window = _window()
    count = window[:window.index("{tWorkspace('items', { count: workspaceInfo.dirs.length")]
    assert "max-md:hidden" in count[count.rindex("<span"):]
    heading = window[window.index("<h3"):]
    assert "max-md:flex-1" in heading[:heading.index(">")]
    assert "px-2 py-1 shrink-0 max-md:px-1" in _src("components/NativeDocxEditor.tsx")


def test_the_empty_messages_are_readable_in_both_themes():
    """`text-gray-400` folds to a darker gray in dark than `text-gray-300`, which does not fold.
    MUTATION: `text-gray-300` alone, or no `dark:` class."""
    window = _window()
    for key in ("noWorkspaces", "noMatches", "emptyFolder"):
        before = window[:window.index(f"tWorkspace('{key}'")]
        assert "text-gray-400 dark:text-gray-300" in before[before.rindex("<div"):], key


def test_the_workspace_window_carries_no_long_dash():
    shown = strip_js_comments(_window())
    assert "\u2014" not in shown and "\u2013" not in shown


_CHOSEN = re.compile(r"(?:\?|:|\|\||\?\?)\s*(['\"])([A-Z][a-z]+(?:[ .…][^'\"\n]*)?)\1")
# A font is a value the file holds, and `Table Grid` / `Normal` are Word's names of its styles.
_VALUES = {"Arial", "Times New Roman", "Table Grid", "Normal", "Enter", "Escape", "Calibri", "Carlito"}


@pytest.mark.parametrize("name", _VIEWERS)
def test_a_viewer_chooses_no_english_word_by_a_condition(name):
    """`mdPreview ? 'Source' : 'Preview'` is copy the JSX scan cannot see. The one function that
    only measures a block's height (`createPreviewNode`) is not shown to anybody.
    MUTATION: put the literal back."""
    src = strip_js_comments(_src(f"components/{name}.tsx"))
    if name == "NativeDocxEditor":
        a = src.index("function createPreviewNode(")
        src = src[:a] + src[src.index("\n}\n", a):]
    # A URL, a style or a key is no word: only what starts like a sentence is matched.
    left = [m.group(2) for m in _CHOSEN.finditer(src) if m.group(2) not in _VALUES]
    assert left == []


def test_the_space_around_a_page_follows_the_theme_and_the_page_does_not():
    """MUTATIONS: drop `dark:bg-gray-50` from a surround; drop `vaf-doc-paper` from a page; give
    the Word document's own body a colour."""
    viewer, pdf = _src("components/DocumentViewer.tsx"), _src("components/PdfWithHighlights.tsx")
    for src in (viewer, pdf):
        surrounds = re.findall(r"(?<!:)bg-gray-300[^\"'`]*", src)
        assert surrounds and all("dark:bg-gray-50" in s for s in surrounds)
    assert "vaf-doc-paper" in pdf
    frame = viewer[viewer.index("[color-scheme:light]"):]
    frame = frame[:frame.index("\n")]
    # A document without sheets of its own (a reason instead of a preview) is one white page.
    assert "pages ? 'bg-gray-300 dark:bg-gray-50' : 'rounded vaf-doc-paper bg-white'" in frame
    assert "background:transparent !important" in viewer[viewer.index("function wrapDocxAsDocument"):]
    assert "pages={!doc.htmlContent}" in viewer


@pytest.mark.parametrize("name, light, places", [
    ("NativeDocxEditor", "bg-gray-200", 1), ("DocumentEditor", "bg-gray-200", 2),
    ("ImageViewer", "bg-[#EEF0F3]", 1)])
def test_the_space_around_a_sheet_or_picture_follows_the_theme(name, light, places):
    """MUTATIONS: drop `dark:bg-gray-50` in one of them; put the fixed gray back."""
    src = _src(f"components/{name}.tsx")
    around = re.findall(r'"[^"\n]*(?:overflow-auto|min-h-\[297mm\])[^"\n]*\bbg-[^"\n]*"', src)
    around = [c for c in around if light in c.split() or "[#e5e7eb]" in c]
    assert len(around) == places
    assert all(light in c.strip('"').split() and "dark:bg-gray-50" in c.split('"')[1].split() for c in around)


def test_the_a4_sheet_stays_white_on_a_transparent_page():
    """The frame shows its own background around the sheet. MUTATIONS: paint `html` gray again, or plain `transparent`; leave
    a block the file brought along in place; take `[color-scheme:light]` off the frame."""
    src = _src("components/DocumentEditor.tsx")
    style = src[src.index("const A4_EDITOR_STYLE = `"):]
    style = style[:style.index("`;")]
    screen, printed = style.split("@media print {")
    page = screen[screen.index("html { width"):]
    page = page[:page.index("}")]
    # A plain `transparent` lets the body's white spread over the whole frame.
    assert "background: linear-gradient(transparent, transparent) !important" in page and "color-scheme: light !important" in page
    assert "background: #ffffff !important" in screen[screen.index("html body {"):]
    assert "html { background: #ffffff !important; }" in printed
    ensure = src[src.index("function ensureA4EditorStyles("):]
    ensure = ensure[:ensure.index("\n}\n")]
    assert "doc.querySelectorAll('style[data-a4]').forEach((old) => old.remove());" in ensure
    assert "return;" not in ensure
    frame = src[src.index("ref={attachFrame}"):]
    assert "[color-scheme:light]" in frame[:frame.index("/>")]


def test_a_transparent_picture_is_backed_with_white():
    """`bg-white` folds to a dark tone. MUTATION: take the backing off, or write `dark:bg-white`."""
    src = _src("components/ImageViewer.tsx")
    picture = src[src.index("<img"):]
    assert "dark:bg-[#fff]" in picture[:picture.index("/>")]


@pytest.mark.parametrize("name, load, reason", [
    ("NativeDocxEditor", "const loadModel = useCallback(",
     "throw new Error(refusalText(false, payload, t('loadError'))"),
    ("DocumentEditor", "const loadDocument = async", "throw new Error(detail || tw('loadError'));")])
def test_a_refused_load_shows_the_servers_reason(name, load, reason):
    """MUTATION: throw the general sentence alone."""
    src = _src(f"components/{name}.tsx")
    body = src[src.index(load):]
    body = body[:body.index("finally")]
    assert reason in body
    if name == "DocumentEditor":
        assert "if (typeof parsed?.detail === 'string') detail = parsed.detail;" in body


def test_the_word_editors_box_has_one_frame():
    """The selected block draws the blue frame; a rounded, lighter field in it draws a second
    edge. MUTATION: give the field `rounded-lg bg-white/90` back."""
    src = _src("components/NativeDocxEditor.tsx")
    field = src[src.index("className=\"block w-full resize-none overflow-hidden"):]
    field = field[:field.index('"', 11)].split()
    assert "border-0" in field and "bg-transparent" in field
    assert not [c for c in field if c.startswith(("rounded", "ring", "shadow", "bg-white"))]


def _buttons(src):
    """Every `<button>` as (its opening tag, what it draws)."""
    for m in re.finditer(r"<button\b", src):
        i, depth = m.end(), 0
        while src[i] != ">" or depth:
            depth += (src[i] == "{") - (src[i] == "}")
            i += 1
        yield src[m.start():i + 1], src[i + 1:src.index("</button>", i)]


@pytest.mark.parametrize("name, start, end", [
    ("NativeDocxEditor", "{/* Toolbar", "<EditorFileBanner"),
    ("DocumentEditor", "const toolbar = (", "// Attachments (no right-side list)"),
])
def test_every_control_of_an_editors_toolbar_is_a_touch_target(name, start, end):
    """Save, Print and PDF, the format icons and the fields: 44 px on a touch device, unchanged
    elsewhere (the helpers live in the coarse-pointer block). On a phone the format tools are one
    row that scrolls. MUTATIONS: take `touch-target` off one button or off `ToggleBtn`; drop
    `TOOLBAR_TOOLS`."""
    src = strip_js_comments(_src(f"components/{name}.tsx").replace("{/* Toolbar", "TOOLBAR_START"))
    a = src.index(start.replace("{/* Toolbar", "TOOLBAR_START"))
    full = _src(f"components/{name}.tsx")
    bar = full[full.index(start):]
    bar = bar[:bar.index(end)]
    assert a >= 0
    buttons = list(_buttons(bar))
    assert len(buttons) >= 8
    assert [t for t, _ in buttons if "touch-target" not in t] == []
    fields = re.findall(r"<(?:select|input)\b.*?className=\"([^\"]*)\"", bar, re.S)
    assert len(fields) == 3 and all(re.search(r"touch-(height|target)", f) for f in fields)
    assert "<div className={TOOLBAR_TOOLS}>" in bar
    # The person's own work is never scrolled away: Save stands outside that row.
    assert bar.index("</div>") < bar.index("saveDocument()")
    if name == "NativeDocxEditor":
        toggle = full[full.index("function ToggleBtn("):]
        assert "cn('touch-target " in toggle[:toggle.index("\n}")]
        tools = re.search(r"TOOLBAR_TOOLS = '([^']*)'", full).group(1).split()
        # Nothing but `contents` counts from `md` up: the desktop bar is laid out as before.
        assert [c for c in tools if not c.startswith("max-md:")] == ["contents", "scrollbar-hide"]
        assert "max-md:overflow-x-auto" in tools


@pytest.mark.parametrize("name, end, count", [
    ("CodeViewer", "<EditorFileBanner", 7), ("HtmlViewer", "{/* ── Content area", 4)])
def test_the_dark_viewers_header_buttons_are_44_px_high(name, end, count):
    """And the main ones 44 px wide; Undo, Redo and Reload leave the width to the file name
    (docs/web-ui/MOBILE_UI.md). MUTATIONS: take the class off one button; make Save or Close
    `touch-height`; draw the Download label on a phone."""
    src = _src(f"components/{name}.tsx")
    header = src[src.index("{/* ── Header"):]
    header = header[:header.index(end)]
    tags = [t for t, _ in _buttons(header)]
    assert len(tags) == count and [t for t in tags if not re.search("touch-(height|target)", t)] == []
    wide = [t + inner for t, inner in _buttons(header) if "touch-target" in t]
    for main in (["handleSave()"] if name == "CodeViewer" else []) + ["ts('download')", "onClick={onClose}"]:
        assert [w for w in wide if main in w], main
    # A longer word than `Download` (German has 13 letters) would leave the name 35 px.
    download = next(t + inner for t, inner in _buttons(header) if "ts('download')" in t + inner)
    assert "<span className=\"max-md:hidden\">{ts('download')}</span>" in download
    assert "aria-label={ts('download')}" in download


def test_the_touch_helpers_apply_to_a_coarse_pointer_only():
    css = _src("app/globals.css").replace("\r\n", "\n")
    for helper in (".touch-target {", ".touch-height {"):
        assert css.count(helper) == 1
        before = css[:css.index(helper)]
        block = before[before.rindex("\n@media"):]
        assert "pointer: coarse" in block.split("{")[0]


def test_the_workspace_windows_buttons_are_touch_targets():
    """All of them but two kinds. The ones a tile shows on hover are invisible until then: a larger
    invisible Delete beside a file name would be pressed by mistake, and on a phone a
    folder's are in the long-press menu. The parts of the folder path share one line and shrink with
    it; Back does the same step. MUTATION: take `touch-target` off Cancel or Delete."""
    small = [t for t, _ in _buttons(_window()) if "touch-target" not in t]
    assert [t for t in small if "e.stopPropagation()" not in t and "navigateWorkspace(" not in t] == []
    dialog = _window()[_window().index("tWorkspace('deleteWorkspaceTitle')"):]
    tags = [t for t, _ in _buttons(dialog[:dialog.index("tWorkspace('footerHint')")])]
    assert len(tags) == 2 and all("touch-target" in t for t in tags)


_RUN = r"""
const ts = require(process.argv[1]);
const lib = {exports: {}};
new Function('module', 'exports', 'fetch', ts.transpileModule(require('fs').readFileSync(process.argv[2], 'utf8'),
  {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020}}).outputText)(
  lib, lib.exports, async (url) => {
    if (url === 'down') throw new TypeError('Failed to fetch');
    const [status, body] = JSON.parse(url);
    return {ok: status < 400, status, statusText: 'Bad Gateway', headers: new Map(),
            json: async () => { if (body === null) throw new Error('no json'); return body; }};
  });
(async () => process.stdout.write(JSON.stringify({
  load: [403, 404, 500, undefined].map(lib.exports.fileLoadFailure),
  down: await lib.exports.saveEditorFile('down', {}),
  gateway: await lib.exports.saveEditorFile('[502, null]', {}),
  said: await lib.exports.saveEditorFile('[403, {"detail": "Access denied"}]', {}),
})))();
"""


def test_a_failure_without_a_sentence_is_left_to_the_editor():
    """The browser's `Failed to fetch` and the HTTP reason phrase are English: the answer then
    carries no text and the editor says its own. MUTATIONS: return the exception's message;
    fall back to `res.statusText`; map 403 to `notFound`."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    out = subprocess.run(["node", "-e", _RUN, str(_TS), str(WEB / "lib" / "editorFile.ts")],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["load"] == ["forbidden", "notFound", "loadFailedTitle", "loadFailedTitle"]
    assert got["down"] == {"ok": False}
    assert "error" not in got["gateway"] and got["gateway"]["status"] == 502
    assert got["said"]["error"] == "Access denied"


@pytest.mark.parametrize("name", ["DocumentEditor", "NativeDocxEditor", "SpreadsheetEditor", "CodeViewer"])
def test_a_save_without_a_sentence_says_that_saving_failed(name):
    """Not that the file could not be read. MUTATION: fall back to `t('error')` in the grid."""
    src = _src(f"components/{name}.tsx")
    fallback = re.findall(r"outcome\.error \|\| (\w+)\('(\w+)'\)", src)
    assert fallback and {key for _, key in fallback} == {"saveError"}
