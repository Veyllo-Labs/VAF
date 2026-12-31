# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Word editor's own words and its page on a phone (web/components/NativeDocxEditor.tsx).

`test_i18n_locale_style.py` counts hard-coded copy, but it skips a single word such as "Save",
and the toolbar is made of those. The phone view scales the page: only there, and never in what
Print and PDF are given.
"""
import re
from pathlib import Path

_SRC = (Path(__file__).resolve().parents[1] / "web/components/NativeDocxEditor.tsx").read_bytes(
).decode("utf-8").replace("\r\n", "\n")
_COMPONENT = _SRC[_SRC.index("export default function NativeDocxEditor("):]


def _slice(start, end):
    at = _COMPONENT.index(start)
    return _COMPONENT[at:_COMPONENT.index(end, at)]


def test_every_word_on_screen_comes_from_a_catalogue():
    """One-word literals too. "PDF" is the same word in all seven languages."""
    attributes = re.findall(r'\b(?:title|placeholder|aria-label)="[^"]*"', _COMPONENT)
    assert not attributes, attributes
    text = [t.strip() for t in re.findall(r"(?:/>|\)\}|[a-z0-9\"}]>)\s*([A-Z][A-Za-z .]+?)\s*</", _COMPONENT)]
    text += [t.strip() for t in re.findall(r"\}\s+([A-Z][A-Za-z]+)\s*\n\s*</button>", _COMPONENT)]
    assert set(text) <= {"PDF"}, sorted(set(text) - {"PDF"})


def test_the_style_names_written_to_the_file_stay_words_own():
    """The option's value is what a save writes into the .docx; only the label is translated."""
    options = re.findall(r"<option value=(\"[^\"]*\"|\{[^}]*\})>(.*?)</option>", _COMPONENT)
    styles = [(value, label) for value, label in options if value.startswith('"')]
    assert styles == [
        ('"Normal"', "{t('styleNormal')}"),
        ('"Title"', "{t('styleTitle')}"),
        ('"Heading 1"', "{t('styleHeading', { level: 1 })}"),
        ('"Heading 2"', "{t('styleHeading', { level: 2 })}"),
        ('"Heading 3"', "{t('styleHeading', { level: 3 })}"),
    ]


def test_the_page_is_scaled_only_on_a_phone_and_one_tap_undoes_it():
    effect = _slice("if (!isMobile || actualSize || !scrollArea) {", "}, [isMobile, actualSize, scrollArea]);")
    assert effect.startswith("if (!isMobile || actualSize || !scrollArea) { setPageZoom(null); return; }")
    # Never larger than the original.
    assert "setPageZoom(Math.min(1, room / (A4_WIDTH_MM * MM_TO_PX)))" in effect
    assert "observer.disconnect()" in effect
    button = _slice("onClick={() => setActualSize((v) => !v)}", "</button>")
    assert "md:hidden" in button
    assert "actualSize ? t('fitWidth') : t('actualSize')" in button


def test_print_and_pdf_never_see_the_scale():
    """The export takes the CONTENT of the preview element, so a style on the element itself
    stays out of it. A scale on a page inside would be printed."""
    assert _COMPONENT.count("zoom:") == 1
    preview = _slice("<div ref={previewRef}", ">\n")
    assert "style={pageZoom === null ? undefined : { zoom: pageZoom }}" in preview
    export = _slice("const buildPrintHtml = (): string => {", "\n  };")
    assert "const root = previewRef.current;" in export
    assert "<body>${clone.innerHTML}</body>" in export and "outerHTML" not in export
