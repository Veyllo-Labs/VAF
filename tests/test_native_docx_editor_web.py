# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Word editor's own words and its page on a phone (web/components/NativeDocxEditor.tsx).

`test_i18n_locale_style.py` counts hard-coded copy, but it skips a single word such as "Save",
and the toolbar is made of those. The phone view scales the page: only there, and never in what
Print and PDF are given.

Selecting and editing a paragraph is run, not read: the file's own code, transpiled with the
app's TypeScript, in node; skipped without node.
"""
import json
import re
from pathlib import Path

from test_live_view_web import _run

_LIB = Path(__file__).resolve().parents[1] / "web/lib/docxNative.ts"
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


def _editor(tmp_path, body, setup=""):
    """The editor's real pagination `pages(section)`, the selection a click on a page's block
    makes `click(section, block)`, whether that selection is `dropped(...)` again, and
    `edit(document, selection, updater)`, what a commit writes."""
    click = re.search(r"onSelect=\{\(\) => setSelectedBlock\((\{ kind: 'block',.*?\})\)\}>", _COMPONENT).group(1)
    check = _slice("    if (!documentModel || !selectedBlock) return;\n    const section",
                   "  }, [documentModel, allPages, selectedBlock]);")
    commit = _slice("const updateSelectedParagraph = ", "\n  // ── Global toolbar")
    module = tmp_path / "editor.ts"
    module.write_bytes((
        _LIB.read_bytes().decode("utf-8")
        + _SRC[_SRC.index("const MM_TO_PX"):_SRC.index("export default function NativeDocxEditor(")]
        + """
export const pages = (section) => splitBlocksIntoPages(section);
export function click(section, shown, si = 0) {
  const { key, block, originalIndex: bi, sliceIndex } = shown;
  return (""" + click + """);
}
export function dropped(documentModel, selectedBlock) {
  let out = false;
  const allPages = documentModel.sections.flatMap((s, sectionIndex) => pages(s).map((blocks) => ({ sectionIndex, blocks })));
  const setSelectedBlock = (next) => { if (next === null) out = true; };
  (() => {""" + check + """})();
  return out;
}
export function edit(documentModel, selectedBlock, updater) {
  const selectedRenderedBlock = pages(documentModel.sections[selectedBlock.sectionIndex]).flat()
    .find((b) => b.key === selectedBlock.renderKey);
  let out = null;
  const updateDocument = (change) => { out = change(JSON.parse(JSON.stringify(documentModel))); };
  """ + commit + """
  updateSelectedParagraph(updater);
  return out;
}
""").encode("utf-8"))
    return _run(module, body, setup)


def _paragraph(key, *texts, **more):
    runs = [{"id": f"{key}-run-{i}", "text": text, "bold": i % 2 == 1, "italic": False,
             "underline": False, "font_name": "", "font_size_pt": None, "color": "", "highlight": ""}
            for i, text in enumerate(texts)]
    return {"id": key, "type": "paragraph", "style_name": "Normal", "alignment": "left",
            "list_kind": "none", "list_level": 0, "page_break_before": False,
            "keep_with_next": False, "keep_together": False, "runs": runs, **more}


def _document():
    blocks = [_paragraph("p0", "Report", style_name="Heading 1"),
              _paragraph("p1", "An ordinary paragraph."),
              _paragraph("p2", "One line of a paragraph that is longer than a page. " * 150),
              {"id": "b3", "type": "page_break"},
              _paragraph("p4", "Plain, ", "bold", " and plain."),
              _paragraph("p5", "")]
    properties = {"page_width_twips": 11906, "page_height_twips": 16838, "margin_top_twips": 1440,
                  "margin_right_twips": 1440, "margin_bottom_twips": 1440, "margin_left_twips": 1440}
    return {"sections": [{"id": "s0", "properties": properties, "header": {"paragraphs": []},
                          "footer": {"paragraphs": []}, "blocks": blocks}]}


def test_a_click_on_any_part_of_a_paragraph_keeps_it_selected(tmp_path):
    """MUTATION: `blockId: block.id`, the id of the slice a page shows - red."""
    setup = f"const doc = {json.dumps(_document())}; const s = doc.sections[0];"
    out = _editor(tmp_path, "m.pages(s).map((page, n) => page.map((b) => "
                            "[n, b.originalIndex, m.dropped(doc, m.click(s, b))]))", setup)
    shown = [row for page in out for row in page]
    assert {row[1] for row in shown} == {0, 1, 2, 4, 5}
    # The long one is on two pages, the one after the page break on a later page than it.
    assert len({n for n, index, _ in shown if index == 2}) >= 2
    assert min(n for n, index, _ in shown if index == 4) > max(n for n, index, _ in shown if index == 2)
    assert [row for row in shown if row[2]] == []


def test_the_selection_goes_when_another_block_sits_there(tmp_path):
    """After an undo or an agent's edit. MUTATION: remember no id at all - red."""
    setup = (f"const doc = {json.dumps(_document())}; const s = doc.sections[0];"
             "const at = m.click(s, m.pages(s).flat().find((b) => b.originalIndex === 1));"
             "const later = JSON.parse(JSON.stringify(doc)); later.sections[0].blocks.splice(1, 1);")
    assert _editor(tmp_path, "[m.dropped(doc, at), m.dropped(later, at)]", setup) == [False, True]


_EDIT = """const doc = %s; const s = doc.sections[0];
const text = (d, i) => d.sections[0].blocks[i].runs.map((r) => r.text).join('');
const shown = (i) => m.pages(s).flat().filter((b) => b.originalIndex === i);
const type = (b, change) => m.edit(doc, m.click(s, b), () => ({ ...b.block,
  runs: b.block.runs.map((r, i) => i === 0 ? { ...r, text: change(r.text) } : { ...r }) }));"""


def test_an_edited_slice_goes_back_into_its_place(tmp_path):
    """MUTATION: write the whole text into the first run and keep the others - red."""
    setup = _EDIT % json.dumps(_document())
    first, last = _editor(tmp_path, "(() => { const parts = shown(2), e = parts[parts.length - 1];"
                                    "return [text(type(parts[0], (t) => 'New: ' + t), 2),"
                                    " text(type(e, (t) => t + 'The end.'), 2)]; })()", setup)
    whole = "One line of a paragraph that is longer than a page. " * 150
    assert first == "New: " + whole and last == whole + "The end."
    runs = _editor(tmp_path, "type(shown(4)[0], (t) => t.replace('and plain', 'and simple'))"
                             ".sections[0].blocks[4].runs.map((r) => [r.text, r.bold])", setup)
    assert runs == [["Plain, ", False], ["bold", True], [" and simple.", False]]


def test_the_toolbar_formats_the_whole_paragraph_and_only_what_was_pressed(tmp_path):
    """MUTATIONS: give the change to the first run only - red; give every field - red."""
    setup = _EDIT % json.dumps(_document())
    runs = _editor(tmp_path, "m.edit(doc, m.click(s, shown(4)[0]), (p) => ({ ...p, alignment: 'center',"
                             " runs: p.runs.map((r) => ({ ...r, italic: true })) }))"
                             ".sections[0].blocks[4].runs.map((r) => [r.text, r.bold, r.italic])", setup)
    assert runs == [["Plain, ", False, True], ["bold", True, True], [" and plain.", False, True]]


def test_text_that_stays_keeps_its_run():
    """MUTATIONS: put what is added into the first run - red; take everything between the first
    and the last change as one - red; compare the halves of an emoji - red."""
    def replaced(texts, text):
        runs = [{"id": str(i), "text": t} for i, t in enumerate(texts)]
        return _run(_LIB, f"m.replaceRunsText({json.dumps(runs)}, {json.dumps(text)}).map((r) => [r.text, +r.id])")

    cases = {"abCDef!": ["ab", "CD", "ef!"], "abXDef": ["ab", "XD", "ef"], "abCDxef": ["ab", "CDx", "ef"],
             "zabCDef": ["zab", "CD", "ef"], "abef": ["ab", "ef"], "aZf": ["aZ", "f"], "": [""]}
    for text, want in cases.items():
        assert [t for t, _ in replaced(("ab", "CD", "ef"), text)] == want
    # Two changes in one visit to the box: what stands between them stays as it was.
    assert replaced(["Plain, ", "bold", " and plain."], "Plain; bold and plain!") == [
        ["Plain; ", 0], ["bold", 1], [" and plain!", 2]]
    assert replaced(["Note:", " the meeting is on monday"], "Notes: the meeting is on Monday") == [
        ["Notes:", 0], [" the meeting is on Monday", 1]]
    assert replaced(["\u4eca\u65e5\u306f", "\u6674", "\u308c\u3067\u3059"],
                    "\u660e\u65e5\u306f\u6674\u308c\u3067\u3057") == [
        ["\u660e\u65e5\u306f", 0], ["\u6674", 1], ["\u308c\u3067\u3057", 2]]
    # Two emoji that share their second half, in runs of their own.
    assert replaced(["e", "e\U0001fa00b"], "\U0001f600b") == [["\U0001f600", 0], ["b", 1]]
    # A rewritten sentence has no stray letters of the bold word it had.
    assert replaced(["we saw ", "bold", " text"], "lob dollar") == [["lob dollar", 0]]


_FUZZ_RUNS = r"""(() => {
  let x = SEED; const next = (n) => { x ^= x << 13; x ^= x >>> 17; x ^= x << 5; return (x >>> 0) % n; };
  const bits = ['ab', 'b', 'Cd', ' ', ' ', ' ', ',', '.', '7', '\u00e9', '\u65e5', '\u0e01', '\ud83d\ude00',
                '\ud83d\ude01', '\ud83e\ude00'];
  const some = (n) => Array.from({ length: next(n) }, () => bits[next(bits.length)]).join('');
  const half = (t) => /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/.test(t);
  // Another reading of what a word is: letters, or digits, of a script with spaces, else one character.
  const words = (chars) => { const out = []; let kind = null;
    chars.forEach(([c, mark]) => { const k = /[a-z\u00e9]/i.test(c) ? 'l' : /[0-9]/.test(c) ? 'd' : null;
      if (k && k === kind) { const w = out[out.length - 1]; w[0] += c; w[1].push(mark); } else out.push([c, [mark]]);
      kind = k; }); return out; };
  const common = (a, b) => { let row = new Array(b.length + 1).fill(0);
    a.forEach((p) => { const now = [0]; b.forEach((q, j) => now.push(p === q ? row[j] + 1 : Math.max(row[j + 1], now[j]))); row = now; });
    return row[b.length]; };
  let kept = 0;
  for (let k = 0; k < DRAWS; k += 1) {
    const runs = Array.from({ length: 1 + next(4) }, (_, i) => ({ id: String(i), text: some(9) }));
    let marked = runs.flatMap((r) => Array.from(r.text)).map((c, i) => [c, i]);
    for (let n = 1 + next(3); n > 0; n -= 1) {
      const from = next(marked.length + 1);
      marked.splice(from, next(Math.min(5, marked.length - from + 1)), ...Array.from(some(4)).map((c) => [c, -1]));
    }
    const text = marked.map(([c]) => c).join('');
    const out = m.replaceRunsText(runs, text);
    // Words nothing was typed into, cut out of or joined to: that many at least keep their runs.
    const was = words(runs.flatMap((r) => Array.from(r.text)).map((c, i) => [c, i]));
    const whole = new Set(was.map((w) => w[1].join()));
    const stay = words(marked).filter((w) => whole.has(w[1].join())).length;
    const owned = (rs) => words(rs.flatMap((r) => Array.from(r.text).map((c) => [c, r.id]))).map((w) => w.join());
    kept += stay;
    if (out.map((r) => r.text).join('') !== text || out.some((r) => half(r.text)) || common(owned(runs), owned(out)) < stay)
      return [runs, text, out, stay];
  }
  return kept;
})()"""


def _fuzz_runs(seed, draws):
    return _run(_LIB, _FUZZ_RUNS.replace("SEED", str(seed)).replace("DRAWS", str(draws)))


def test_fuzz_the_words_nobody_touched_keep_their_runs():
    """One to three separate splices per draw. The text is always the one asked for, no run holds
    half a character, and as many words keep their runs as were left alone."""
    kept = _fuzz_runs(11, 3000)
    assert isinstance(kept, int) and kept > 3000, kept


def test_a_large_rewrite_is_bounded():
    """10,000 other words in place of 10,000: beyond the bound the text is one change."""
    out = _run(_LIB, "(() => { const t = Date.now(); const words = (c) => Array.from({ length: 10000 }, (_, i) => c + i).join(' ');"
                     "const runs = m.replaceRunsText([{ text: 'x ' + words('a') }, { text: ' end' }], words('b') + ' end');"
                     "return [runs.map((r) => r.text).join('') === words('b') + ' end', Date.now() - t]; })()")
    assert out[0] is True and out[1] < 5000


def test_one_unbroken_word_is_compared_in_a_moment():
    """MEASURED: 31 seconds for a word of 200,000 characters. MUTATION: take the letters that
    stay out of the front of the list one by one - red."""
    out = _run(_LIB, "(() => { const t = Date.now(); const long = 'ab'.repeat(100000);"
                     "const runs = m.replaceRunsText([{ text: long }, { text: 'c' }], long + 'Xc');"
                     "return [runs[0].text === long + 'X' && runs[1].text === 'c', Date.now() - t]; })()")
    assert out[0] is True and out[1] < 5000


def test_a_heading_or_header_is_edited_whole(tmp_path):
    """The box holds the text of every run, and a commit gives it back to them; the toolbar
    formats a header as it does the text. MUTATIONS: show the first run only - red; keep one run
    of a header - red."""
    box = _SRC[_SRC.index("  const editableSafe = "):_SRC.index("  const [draftText, setDraftText]")]
    commit = _SRC[_SRC.index("      const commitDraft = () => {"):_SRC.index("      return (\n        <textarea")]
    doc = _document()
    doc["sections"][0]["blocks"][0] = _paragraph("p0", "Chapter ", "One", style_name="Heading 1")
    doc["sections"][0]["header"]["paragraphs"] = [_paragraph("h0", "Report ", "2026", " draft")]
    setup = (_EDIT % json.dumps(doc)).replace("const type =", "const old =") + f"""
      const ensureParagraphHasRun = (p) => p, flattenParagraphText = m.flattenParagraphText;
      const typed = (editableParagraph, change) => {{ let out = null; const onParagraphChange = (p) => {{ out = p; }};
        {box} const draftText = change(editableRun.text); {commit} commitDraft(); return [editableRun.text, out]; }};
      const runs = (p) => p.runs.map((r) => [r.text, r.bold, r.italic]);
      const header = {{ kind: 'header', sectionIndex: 0, paragraphIndex: 0 }};"""
    out = _editor(tmp_path, """(() => {
      const h = shown(0)[0]; const [title, edited] = typed(h.block, (t) => t + ' and Two');
      const [head, again] = typed(s.header.paragraphs[0], (t) => t.replace('Report', 'Letter').replace('draft', 'final'));
      const italic = (p) => ({ ...p, runs: p.runs.map((r, i) => i === 0 ? { ...r, italic: true } : r) });
      return [title, runs(m.edit(doc, m.click(s, h), () => edited).sections[0].blocks[0]),
              head, runs(m.edit(doc, header, () => again).sections[0].header.paragraphs[0]),
              runs(m.edit(doc, header, italic).sections[0].header.paragraphs[0])]; })()""", setup)
    assert out == ["Chapter One", [["Chapter ", False, False], ["One and Two", True, False]],
                   "Report 2026 draft",
                   [["Letter ", False, False], ["2026", True, False], [" final", False, False]],
                   [["Report ", False, True], ["2026", True, True], [" draft", False, True]]]


def _cell(key, *texts, across=1, down=1):
    return {"id": key, "column_span": across, "row_span": down,
            "paragraphs": [_paragraph(f"{key}-p-{i}", text) for i, text in enumerate(texts)]}


def _table(*rows):
    return {"id": "table-0", "type": "table", "style_name": "", "rows": [
        {"id": f"r{i}", "cells": list(cells)} for i, cells in enumerate(rows)]}


def _with(*blocks, header=(), sections=1):
    doc = _document()
    doc["sections"] = [{**doc["sections"][0], "id": f"section-{n}", "blocks": list(blocks) if not n else [],
                        "header": {"paragraphs": list(header)}} for n in range(sections)]
    return doc


def _replaced(doc, old, new, nth=0):
    """What the agent's edit of ``old``, a stretch of the document's text, leaves: the text of
    each cell, header paragraph and other block."""
    return _run(_LIB, f"""(() => {{
      const doc = {json.dumps(doc)}; const ranges = m.collectBlockRanges(doc);
      let all = ''; ranges.forEach((r) => {{ all = all.padEnd(r.start, '\\n') + r.text; }});
      const parts = all.split({json.dumps(old)}); const start = parts.slice(0, {nth} + 1).join({json.dumps(old)}).length;
      if (parts.length < {nth} + 2) throw new Error('not there: ' + all);
      const next = m.replaceTextInNativeDocx(doc, start, start + {len(old)}, {json.dumps(new)});
      const text = (p) => m.flattenParagraphText(p);
      return next.sections.map((s) => [...s.header.paragraphs.map(text), ...s.blocks.map((b) => b.type === 'table'
        ? b.rows.map((r) => r.cells.map((c) => c.paragraphs.map(text).join('/')))
        : b.type === 'paragraph' ? b.runs.map((r) => r.text) : b.alt_text ?? '')]); }})()""")


def test_an_edit_of_the_agent_reaches_the_text_of_a_table():
    """MEASURED: the agent's edit of a table's text changed nothing, and the tool said it had.
    MUTATION: drop the branch for tables - red."""
    doc = _with(_paragraph("paragraph-9", "Before"), _table(
        [_cell("a", "Item"), _cell("b", "Price")],
        [_cell("c", ""), _cell("d", "")], [_cell("e", "Tea", "green"), _cell("f", "3 Euro")]))

    def table(old, new, nth=0):
        before, rows = _replaced(doc, old, new, nth)[0]
        return before, rows

    empty = ["", ""]
    assert table("Price", "Cost") == (["Before"], [["Item", "Cost"], empty, ["Tea/green", "3 Euro"]])
    assert table("green", "black")[1][2] == ["Tea/black", "3 Euro"]
    # Two cells in one stretch, each word in its cell; a cell nobody named keeps its paragraphs.
    assert table("Item | Price", "Item | Cost")[1][0] == ["Item", "Cost"]
    assert table("Price\nTea green | 3", "Cost\nTea green | 4")[1] == [["Item", "Cost"], empty, ["Tea/green", "4 Euro"]]
    # Another number of cells: no word is lost, what is left over stands in the last one.
    assert table("Item | Price", "One | Two | Three")[1][0] == ["One", "Two | Three"]
    assert table("Item | Price", "One")[1][0] == ["One", ""]
    assert table("Item | Price\nTea green | 3 Euro", "a\nb | c") == (["Before"], [["a", "b"], empty, ["c/", ""]])
    # Across the paragraph before the table.
    assert table("Before\nItem", "Now") == (["Now"], [["", "Price"], empty, ["Tea/green", "3 Euro"]])


def test_an_edit_of_the_agent_is_never_dropped():
    """MUTATIONS, one each - red: collapse the runs to the first; edit one of the sections that
    show the header; count content the editor does not show as the place of the words."""
    words = _paragraph("paragraph-0", "Plain, ", "bold", " and plain.")
    assert _replaced(_with(words), "and plain", "and simple")[0] == [["Plain, ", "bold", " and simple."]]
    head = _paragraph("section-0-header-paragraph-0", "Report ", "2026")
    doc = _with(words, header=[head], sections=3)
    assert [s[0] for s in _replaced(doc, "2026", "2027", nth=1)] == ["Report 2027"] * 3
    # MEASURED: over two sections that show it, the second place emptied what the first had got.
    two = _with(words, header=[head], sections=2)
    two["sections"][1]["blocks"] = [_paragraph("paragraph-1", "End")]
    whole = "Report 2026\nPlain, bold and plain.\nReport 2026\nEnd"
    assert _replaced(two, whole, "All new") == [["All new", [""]], ["All new", [""]]]
    # One that only runs through a later place leaves the header, which stands before it.
    assert _replaced(two, "plain.\nReport 2026\nEnd", "end.") == [
        ["Report 2026", ["Plain, ", "bold", " and end."]], ["Report 2026", [""]]]
    # Nor does one that begins there: what is written behind it is not the text of every page.
    assert _replaced(two, "2026\nEnd", "2027 End") == [
        ["Report 2026", ["Plain, ", "bold", " and plain."]], ["Report 2026", ["2027 End"]]]
    hidden = {"id": "unsupported-1", "type": "unsupported", "label": "Block", "xml_tag": "", "xml_payload": ""}
    assert _replaced(_with(hidden), "[Block]", "words")[0] == ["", ["words"]]
    assert _replaced(_with(hidden, words), "[Block]\nPlain", "Simple")[0] == ["", ["Simple, ", "bold", " and plain."]]
    image = {"id": "image-1-0-0", "type": "image", "alt_text": "", "filename": "p.png"}
    assert _replaced(_with(image), "p.png", "A tree")[0] == ["A tree"]


_FUZZ_TABLE = r"""(() => {
  let x = 977; const next = (n) => { x ^= x << 13; x ^= x >>> 17; x ^= x << 5; return (x >>> 0) % n; };
  const bits = ['ab', ' ', 'C', '7', '|', ' | ', '\n', '.']; const letters = (t) => t.replace(/[\s|]/g, '');
  const some = (n) => Array.from({ length: next(n) }, () => bits[next(bits.length)]).join('');
  for (let k = 0; k < 4000; k += 1) {
    const cell = (id) => ({ id, column_span: 1, row_span: 1, paragraphs: Array.from({ length: 1 + next(2) }, (_, i) => ({
      id: id + i, runs: Array.from({ length: next(3) }, (_, j) => ({ id: id + i + j, text: some(4) })) })) });
    const table = { id: 'table-1', type: 'table', rows: Array.from({ length: 1 + next(3) }, (_, r) => ({ id: 'r' + r,
      cells: Array.from({ length: 1 + next(3) }, (_, c) => cell(r + '.' + c + '.')) })) };
    const doc = { sections: [{ header: { paragraphs: [] }, footer: { paragraphs: [] }, blocks: [table] }] };
    const text = m.flattenBlockText(table); if (!text) continue;
    const start = next(text.length), end = start + 1 + next(text.length - start), added = some(6);
    const after = m.flattenBlockText(m.replaceTextInNativeDocx(doc, start, end, added).sections[0].blocks[0]);
    // Whatever becomes of the bars and lines between cells, the words are those asked for.
    if (letters(after) !== letters(text.slice(0, start) + added + text.slice(end))) return [k, text, start, end, added, after];
  }
  return 'ok';
})()"""


def test_fuzz_the_agents_edits_of_a_table():
    assert _run(_LIB, _FUZZ_TABLE) == "ok"


def test_the_undo_steps_share_the_opened_file():
    """Up to 134 MB of text for a document of 100 MB, and one clone for each step. MUTATION:
    clone the whole model as JSON - red."""
    out = _run(_LIB, "(() => { const d = m.createEmptyNativeDocx(); d.source = Object('file');"
                     "const c = m.cloneNativeDocx(d); return [c.source === d.source, c.sections !== d.sections,"
                     "'source' in m.cloneNativeDocx(m.createEmptyNativeDocx())]; })()")
    assert out == [True, True, False]


def test_a_new_block_never_splits_a_paragraph_from_its_picture():
    """MUTATION: put the block right behind the selected one - red."""
    ids = ["paragraph-1", "image-1-2-0", "page-break-1", "paragraph-10", "p-17", "p-18"]
    out = _run(_LIB, f"{json.dumps(ids)}.map((_, i, all) => m.indexBehind(all.map((id) => ({{ id }})), i))")
    assert out == [3, 3, 3, 4, 5, 6]


def test_a_merged_cell_has_its_places_in_the_grid():
    table = _table([_cell("a", "x", across=2, down=2), _cell("b", "y")], [_cell("c", "z", down=2)],
                   [_cell("d", "w", across=2)], [_cell("e", "v")])
    table["rows"][3]["grid_before"] = 1
    out = _run(_LIB, f"(() => {{ const g = m.tableGrid({json.dumps(table)});"
                     "return [g.columns, g.rows.map((r) => r.map((c) => c.column))]; })()")
    assert out == [3, [[0, 2], [2], [0], [1]]]


def test_the_page_its_measure_and_the_cell_boxes_all_show_the_merge():
    """MUTATION: leave the spans out of any of the three - red."""
    measured = _SRC[_SRC.index("function createPreviewNode("):_SRC.index("function createMeasureHost(")]
    assert "td.colSpan = cell.column_span;" in measured and "td.rowSpan = cell.row_span;" in measured
    assert "free.colSpan = row.grid_before;" in measured
    page = _SRC[_SRC.index("function DocxBlockPreview("):]
    assert "colSpan={cell.column_span} rowSpan={cell.row_span}" in page
    assert "<td colSpan={row.grid_before} />" in page
    boxes = _SRC[_SRC.index("function InlineTableEditor("):_SRC.index("function InlineImageEditor(")]
    assert "tableGrid(table)" in boxes and "gridColumn:" in boxes and "gridRow:" in boxes
    # A box is as high as its text and can be made higher: a flex basis of 0 would undo both.
    assert "'flex-auto resize-y [field-sizing:content] rounded" in boxes and "flex-1" not in boxes


def test_a_box_of_a_cell_edits_its_own_paragraph():
    """MEASURED: a cell had one box, whose text went into the first run of its first paragraph
    while the other paragraphs stayed, so the text stood there twice."""
    boxes = _SRC[_SRC.index("function InlineTableEditor("):_SRC.index("function InlineImageEditor(")]
    update = boxes[boxes.index("  const updateParagraph ="):boxes.index("  // The cells stand where")]
    table = _table([_cell("a", "x"), _cell("b", "first line", "second")])
    out = _run(_LIB, f"""(() => {{ const table = {json.dumps(table)}; let out = null;
      const onChange = (t, key) => {{ out = [t.rows[0].cells.map((c) => c.paragraphs.map((p) => m.flattenParagraphText(p))), key]; }};
      const ensureParagraphHasRun = (p) => p, replaceRunsText = m.replaceRunsText;
      {update.replace('ri: number, ci: number, pi: number, text: string', 'ri, ci, pi, text')}
      updateParagraph(0, 1, 0, 'first long line'); return out; }})()""")
    assert out == [[["x"], ["first long line", "second"]], "0:1:0"]


def test_a_save_into_the_copy_says_why():
    """The host shows the copy from then on; its notice names the file and what it kept.
    MUTATION: hand the parent the new file without `savedFrom` - red."""
    save = _slice("const saveDocument = async", "  // Native bridge")
    assert "savedFrom: { path: filePath, lost: outcome.lost }" in save
    banner = _COMPONENT[_COMPONENT.index("saveError={saveError}"):]
    banner = banner[:banner.index("/>")]
    assert "currentPath={filePath}" in banner and "savedFrom: null" in banner
    for lang in ("en", "de", "ja", "ko", "th", "tr", "zh"):
        said = json.loads((_LIB.parents[1] / f"messages/{lang}.json").read_text(encoding="utf-8"))["editorFile"]
        from vaf.core.office_convert import LOSS_CODES
        assert {f"loss_{code}" for code in LOSS_CODES["word"]} <= set(said), lang
