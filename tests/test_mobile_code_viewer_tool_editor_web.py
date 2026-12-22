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
- drop `max-md:flex-col` from the body row -> test_tool_editor_stacks_the_sidebar_below_md;
- drop `max-md:w-full` from the sidebar -> test_tool_editor_stacks_the_sidebar_below_md;
- drop `max-md:truncate` from the title -> test_tool_editor_stacks_the_sidebar_below_md;
- add a bare `min-w-0` to the file-name span -> test_desktop_class_strings_unchanged;
- remove `px-6` from the editor header -> test_desktop_class_strings_unchanged.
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
    assert "<span className=\"max-md:hidden\">{mdPreview ? 'Source' : 'Preview'}</span>" in toggle
    for label, anchor in (("Save", "{/* Save button */}"), ("Download", "{/* Download button */}")):
        button = _block(viewer, anchor)
        assert f'<span className="max-md:hidden">{label}</span>' in button, label
        # No bare text node left beside the icon: it would keep its width on a phone.
        assert not re.search(r"\n\s*" + label + r"\s*\n", button), label
    # The file name keeps its room, and LIVE and Saved keep their words.
    assert "max-md:hidden" not in _class_after(viewer, _VIEWER_NAME, "span")
    live = _block(viewer, "{/* LIVE badge */}", "</span>\n        )}")
    assert "max-md:hidden" not in live


def test_icon_only_buttons_keep_their_names():
    """Below md the three buttons are icons; their title is the accessible name."""
    viewer = _src(VIEWER)
    assert 'title="Save (Ctrl+S)"' in _block(viewer, "{/* Save button */}")
    assert 'title="Download file"' in _block(viewer, "{/* Download button */}")
    assert ("title={mdPreview ? 'Show Markdown source' : 'Show rendered preview'}"
            in _block(viewer, "{/* Markdown preview toggle"))


def test_tool_editor_stacks_the_sidebar_below_md():
    editor = _src(EDITOR)
    assert "max-md:flex-col" in _tokens(_class_after(editor, _EDITOR_BODY, "div"))
    assert "max-md:min-h-0" in _tokens(_class_after(editor, _EDITOR_LEFT, "div"))
    side = _tokens(_class_after(editor, _EDITOR_SIDE, "div"))
    for token in ("max-md:w-full", "max-md:max-h-[38vh]", "max-md:border-l-0", "max-md:border-t"):
        assert token in side, token
    # The sidebar still scrolls inside its 38vh and does not shrink under the code.
    assert {"shrink-0", "overflow-y-auto"} <= set(side)
    # The close X stays inside a 390 px row beside a long tool name.
    header = _tokens(_class_after(editor, _EDITOR_HEADER, "div"))
    assert {"max-md:px-4", "max-md:gap-3"} <= set(header)
    assert {"max-md:min-w-0", "max-md:truncate"} <= set(_tokens(_title(editor)))
    assert "max-md:shrink-0" in _tokens(_close_button(editor))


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
        (_class_after(editor, _EDITOR_SIDE, "div"),
         "w-64 border-l border-white/10 flex flex-col shrink-0 overflow-y-auto bg-[#252526]"),
    ]
    for got, base in expected:
        assert _base(got) == base, got
