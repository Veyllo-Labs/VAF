# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Code Viewer header and the custom tool editor on a phone (web/components/CodeViewer.tsx,
web/components/settings/CustomToolEditor.tsx; docs/web-ui/MOBILE_UI.md, "The code viewer and
the custom tool editor").

Below `lg` the Code Viewer lives only in the dock's full-screen sheet, whose back chevron sits
at `top-2 left-2` over the header's first 44 px; at 390 px the badge and the button labels left
the file name 0 to 31 px. The tool editor kept its 256 px Visibility column beside a 134 px code
column. Every fix is a `max-md:` or `max-lg:` class (or a label wrapped in a span that carries
one), so the desktop layout is unchanged; the base class strings are pinned below as literals
so a bare class slipped in next to the variants fails.

web/ has no test runner, so the wiring is pinned at the source; the measured widths live in
MOBILE_UI.md.

MUTATIONS, each turns the named test red:
- drop `max-lg:pl-12` from the viewer header -> test_code_viewer_header_clears_the_sheet_chevron;
- unwrap `Save` back to a bare text node -> test_code_viewer_labels_fold_below_md;
- drop `max-md:hidden` from the language badge -> test_code_viewer_labels_fold_below_md;
- delete `title="Download file"` -> test_icon_only_buttons_keep_their_names;
- delete `aria-label="Download"` -> test_icon_only_buttons_keep_their_names;
- drop `max-md:flex-col` from the body row -> test_tool_editor_stacks_the_sidebar_below_md;
- drop `max-md:w-full` from the sidebar -> test_tool_editor_stacks_the_sidebar_below_md;
- drop `max-md:truncate` from the title -> test_tool_editor_stacks_the_sidebar_below_md;
- drop the title's `title={toolName ?? undefined}` -> test_tool_editor_stacks_the_sidebar_below_md;
- drop `max-md:min-h-[10rem]` from the Monaco wrapper -> test_tool_editor_code_keeps_a_floor_on_a_short_screen;
- drop `max-md:[contain:size]` from the Monaco wrapper -> test_tool_editor_code_keeps_a_floor_on_a_short_screen;
- drop `max-md:overflow-y-auto` from the body row -> test_tool_editor_code_keeps_a_floor_on_a_short_screen;
- put `max-md:min-h-0` back on the code column -> test_tool_editor_code_keeps_a_floor_on_a_short_screen;
- add a bare `min-w-0` to the file-name span -> test_desktop_class_strings_unchanged;
- add a bare `min-h-0` to the Monaco wrapper -> test_desktop_class_strings_unchanged;
- remove `px-6` from the editor header -> test_desktop_class_strings_unchanged;
- drop `max-md:flex-wrap` from the editor footer -> test_tool_editor_footer_gives_an_error_its_own_row_on_a_phone;
- write `empty:hidden` without its prefix -> test_tool_editor_footer_gives_an_error_its_own_row_on_a_phone;
- drop `max-md:ml-auto` from the button group -> test_tool_editor_footer_gives_an_error_its_own_row_on_a_phone;
- add a bare `flex-wrap` to the editor footer -> test_desktop_class_strings_unchanged.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VIEWER = ROOT / "web" / "components" / "CodeViewer.tsx"
EDITOR = ROOT / "web" / "components" / "settings" / "CustomToolEditor.tsx"
SHEET_TWIN = ROOT / "web" / "components" / "SpreadsheetViewer.tsx"

_VARIANT = re.compile(r"^max-(md|lg):")


def _src(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _class_after(src: str, anchor: str, tag: str) -> str:
    """The className of the first `<tag` element after the one occurrence of `anchor`."""
    assert src.count(anchor) == 1, f"anchor not unique: {anchor!r}"
    rest = src[src.index(anchor):]
    m = re.search(r"<" + tag + r"\b[^>]*?className=\"([^\"]*)\"", rest, re.S)
    assert m, f"no <{tag} className after {anchor!r}"
    return m.group(1)


def _block(src: str, anchor: str, end: str = "</button>") -> str:
    assert src.count(anchor) == 1, f"anchor not unique: {anchor!r}"
    start = src.index(anchor)
    return src[start:src.index(end, start) + len(end)]


def _tokens(cls: str) -> list[str]:
    return cls.split()


def _base(cls: str) -> str:
    return " ".join(t for t in cls.split() if not _VARIANT.match(t))


# The anchors of every element this change touches, with its class string before the change.
_VIEWER_HEADER = "{/* ── Header ──"
_VIEWER_BADGE = "{/* Language icon / badge */}"
_VIEWER_NAME = "{/* Filename */}"
_EDITOR_HEADER = "{/* ── Header ──"
_EDITOR_TITLE = 'id="custom-tool-editor-title"'
_EDITOR_BODY = "{/* ── Body"
_EDITOR_LEFT = "{/* Left: name input"
_EDITOR_SIDE = "{/* Right sidebar"
_EDITOR_CODE = "{/* Monaco code editor"
_EDITOR_FOOTER = "{/* ── Footer"
_EDITOR_ERROR = "{/* Backend error message */}"
_EDITOR_ACTIONS = "{/* Action buttons */}"


def _close_button(src: str) -> str:
    rest = src[src.index(_EDITOR_TITLE):]
    rest = rest[rest.index("</h2>"):]
    m = re.search(r"<button\b[^>]*?className=\"([^\"]*)\"", rest, re.S)
    assert m
    return m.group(1)


def _title(src: str) -> str:
    m = re.search(r'<h2 ' + re.escape(_EDITOR_TITLE) + r' className="([^"]*)"', src)
    assert m
    return m.group(1)


def test_code_viewer_header_clears_the_sheet_chevron():
    viewer = _src(VIEWER)
    header = _class_after(viewer, _VIEWER_HEADER, "div")
    assert "max-lg:pl-12" in _tokens(header)
    # The same rule the spreadsheet viewer's header carries under the same chevron.
    assert "max-lg:pl-12" in _tokens(_class_after(_src(SHEET_TWIN), "const header = (", "div"))


def test_code_viewer_labels_fold_below_md():
    viewer = _src(VIEWER)
    assert "max-md:hidden" in _tokens(_class_after(viewer, _VIEWER_BADGE, "span"))
    toggle = _block(viewer, "{/* Markdown preview toggle")
    assert "<span className=\"max-md:hidden\">{mdPreview ? tv('source') : tv('preview')}</span>" in toggle
    for label, word, anchor in (("Save", "tc('save')", "{/* Save button */}"),
                                ("Download", "ts('download')", "{/* Download button */}")):
        button = _block(viewer, anchor)
        assert f'<span className="max-md:hidden">{{{word}}}</span>' in button, label
        # No bare text node left beside the icon: it would keep its width on a phone.
        assert not re.search(r"\n\s*" + label + r"\s*\n", button), label
    # The file name keeps its room, and LIVE and Saved keep their words.
    assert "max-md:hidden" not in _class_after(viewer, _VIEWER_NAME, "span")
    live = _block(viewer, "{/* LIVE badge */}", "</span>\n        )}")
    assert "max-md:hidden" not in live


def test_icon_only_buttons_keep_their_names():
    """Below md the three buttons are icons. Each one's aria-label is the word the desktop
    shows, so the accessible name is the same on every width (a title alone shows no tooltip
    on a touch screen); the titles stay as the hover hint."""
    viewer = _src(VIEWER)
    save = _block(viewer, "{/* Save button */}")
    assert "title={ts('saveTitle', { shortcut: `${tc('ctrlKey')}+S` })}" in save
    assert "aria-label={tc('save')}" in save
    download = _block(viewer, "{/* Download button */}")
    assert "title={tv('downloadFile')}" in download and "aria-label={ts('download')}" in download
    toggle = _block(viewer, "{/* Markdown preview toggle")
    assert "title={mdPreview ? tv('showSource') : tv('showPreview')}" in toggle
    assert "aria-label={mdPreview ? tv('source') : tv('preview')}" in toggle


def test_tool_editor_stacks_the_sidebar_below_md():
    editor = _src(EDITOR)
    assert "max-md:flex-col" in _tokens(_class_after(editor, _EDITOR_BODY, "div"))
    side = _tokens(_class_after(editor, _EDITOR_SIDE, "div"))
    for token in ("max-md:w-full", "max-md:max-h-[38vh]", "max-md:border-l-0", "max-md:border-t"):
        assert token in side, token
    # The sidebar still scrolls inside its 38vh and does not shrink under the code.
    assert {"shrink-0", "overflow-y-auto"} <= set(side)
    # The close X stays inside a 390 px row beside a long tool name.
    header = _tokens(_class_after(editor, _EDITOR_HEADER, "div"))
    assert {"max-md:px-4", "max-md:gap-3"} <= set(header)
    assert {"max-md:min-w-0", "max-md:truncate"} <= set(_tokens(_title(editor)))
    # The truncated name stays reachable as the heading's hover hint.
    assert re.search(r'<h2 ' + re.escape(_EDITOR_TITLE) + r' className="[^"]*" title=\{toolName \?\? undefined\}>',
                     editor)
    assert "max-md:shrink-0" in _tokens(_close_button(editor))


def test_tool_editor_code_keeps_a_floor_on_a_short_screen():
    """At 568x320 the stacked body is 200 px: the fixed rows above the code and the
    Visibility panel left the editor 0 px. The code keeps a 10rem floor and the body scrolls."""
    editor = _src(EDITOR)
    assert "max-md:overflow-y-auto" in _tokens(_class_after(editor, _EDITOR_BODY, "div"))
    left = _tokens(_class_after(editor, _EDITOR_LEFT, "div"))
    # The column's floor is its min-content (the rows above the code plus the code's floor);
    # min-h-0 would let it shrink under the code again.
    assert "max-md:min-h-min" in left and "max-md:min-h-0" not in left
    code = _tokens(_class_after(editor, _EDITOR_CODE, "div"))
    # Without size containment the editor's last pixel height is the column's min-content,
    # so the column never gives it back (measured: 390x667 rotated to 667x390 kept 321 px of
    # code where the 160 px floor applies, and 568x320 rotated and back stayed at 206).
    assert {"max-md:min-h-[10rem]", "max-md:[contain:size]"} <= set(code)


def test_tool_editor_footer_gives_an_error_its_own_row_on_a_phone():
    """At 390 px the translated button labels left the server's error a 66 px column, five lines
    in the 56 px footer and cut off at the screen's edge. Below `md` the footer wraps, the error
    takes a row of its own above the buttons, and without an error the column is gone, so the
    footer keeps its 56 px. `empty:hidden` stays behind `max-md:`: on a desktop an empty column
    has to keep its place, or the buttons move to the left."""
    editor = _src(EDITOR)
    footer = _tokens(_class_after(editor, _EDITOR_FOOTER, "div"))
    for token in ("max-md:h-auto", "max-md:min-h-14", "max-md:flex-wrap", "max-md:gap-y-2", "max-md:py-2",
                  "max-md:px-4"):
        assert token in footer, token
    error = _tokens(_class_after(editor, _EDITOR_ERROR, "div"))
    assert {"max-md:mr-0", "max-md:basis-full", "max-md:empty:hidden"} <= set(error), error
    assert "empty:hidden" not in error, error
    assert "max-md:ml-auto" in _tokens(_class_after(editor, _EDITOR_ACTIONS, "div"))


def test_desktop_class_strings_unchanged():
    """Each touched element minus its max-md:/max-lg: tokens equals its string before the change."""
    viewer = _src(VIEWER)
    editor = _src(EDITOR)
    expected = [
        (_class_after(viewer, _VIEWER_HEADER, "div"),
         "flex items-center gap-2 px-3 py-2 bg-[#2d2d2d] border-b border-[#3e3e3e] shrink-0"),
        (_class_after(viewer, _VIEWER_BADGE, "span"),
         "text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#3e3e3e] text-[#9ca3af] uppercase shrink-0"),
        (_class_after(viewer, _VIEWER_NAME, "span"),
         "flex-1 text-sm font-medium text-gray-200 truncate"),
        (_class_after(editor, _EDITOR_HEADER, "div"),
         "h-16 border-b border-white/10 flex items-center justify-between px-6 shrink-0"),
        (_title(editor), "text-lg font-bold text-white"),
        (_close_button(editor),
         "p-2 text-gray-400 hover:text-white rounded-full hover:bg-white/10 transition-colors"),
        (_class_after(editor, _EDITOR_BODY, "div"), "flex flex-1 overflow-hidden"),
        (_class_after(editor, _EDITOR_LEFT, "div"), "flex flex-1 flex-col overflow-hidden"),
        (_class_after(editor, _EDITOR_CODE, "div"), "flex-1 overflow-hidden"),
        (_class_after(editor, _EDITOR_SIDE, "div"),
         "w-64 border-l border-white/10 flex flex-col shrink-0 overflow-y-auto bg-[#252526]"),
        (_class_after(editor, _EDITOR_FOOTER, "div"),
         "h-14 border-t border-white/10 flex items-center justify-between px-6 shrink-0 bg-[#1e1e1e]"),
        (_class_after(editor, _EDITOR_ERROR, "div"), "flex-1 mr-4"),
        (_class_after(editor, _EDITOR_ACTIONS, "div"), "flex items-center gap-2"),
    ]
    for got, base in expected:
        assert _base(got) == base, got
