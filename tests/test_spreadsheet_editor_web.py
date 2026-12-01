# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The grid editor's browser half (web/lib/workbookEdit.ts, web/lib/workbookGrid.ts,
SpreadsheetEditor.tsx, SpreadsheetViewer.tsx, EditorFileBanner.tsx, web/app/page.tsx).

The typing rules, the draft and its operations are the web's REAL code, transpiled with the
app's own TypeScript and run in node (the pattern of tests/test_spreadsheet_viewer_web.py);
skipped without node. Two surfaces are fuzzed with a fixed seed: the typed-text parser with
its inverse and the JSON it sends (checked against F-516's own Python typing), and the
transform from a draft to operations. `VAF_FUZZ_DRAWS` raises the draw counts outside the
suite. The wiring in the components and the page is pinned at the source.

MUTATIONS, each turns the named test red:
- the decimal separator "." everywhere -> test_parse_cell_input_table;
- accept 31.02.2026 (no calendar check) -> test_parse_cell_input_table;
- trim what follows a leading ' -> test_parse_cell_input_table;
- drop the ' prefix in inputText for a date-like text -> test_input_text_round_trip;
- send "" for a gap instead of null, one operation per cell -> test_draft_to_operations_rows_and_gaps;
- no draft cap -> test_draft_cap;
- no ' for a text that starts with = -> test_to_operation_value_matches_f516_typing;
- settleDraft clears everything -> test_settle_draft;
- adopt a different revision while dirty -> test_revision_after_load;
- pad on every page, or columns while max_col > last_col -> test_edit_padding_only_where_safe;
- change tr.decimal in TS only -> test_locale_input_mirrors_excel_numfmt;
- drop a reason code's key -> test_every_recalc_reason_code_has_words;
- bind window keydown, drop the escape layer's level -> test_editor_static_rules;
- leave the viewer branch in document_ready, forget sheetDraft: null -> test_page_wiring_editor;
- put savedFrom before the conflict -> test_banner_copy_saved_notice;
- drop one key in ko.json -> test_grid_editor_keys.
"""
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EDIT = ROOT / "web" / "lib" / "workbookEdit.ts"
GRID = ROOT / "web" / "lib" / "workbookGrid.ts"
EDITOR = ROOT / "web" / "components" / "SpreadsheetEditor.tsx"
VIEWER = ROOT / "web" / "components" / "SpreadsheetViewer.tsx"
BANNER = ROOT / "web" / "components" / "EditorFileBanner.tsx"
DOCEDIT = ROOT / "web" / "components" / "DocumentEditor.tsx"
DOCVIEW = ROOT / "web" / "components" / "DocumentViewer.tsx"
EDITOR_FILE = ROOT / "web" / "lib" / "editorFile.ts"
PAGE = ROOT / "web" / "app" / "page.tsx"
MESSAGES = ROOT / "web" / "messages"
_TS = ROOT / "web" / "node_modules" / "typescript"
LOCALES = ("de", "en", "ja", "ko", "th", "tr", "zh")


def _src(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


_SCRIPT = (
    "const ts = require(process.argv[1]);"
    "const fs = require('fs');"
    "const cache = {};"
    "const load = (file) => { const src = fs.readFileSync(file, 'utf8');"
    " const js = ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,"
    " target: ts.ScriptTarget.ES2019}}).outputText;"
    " const m = {exports: {}}; new Function('module', 'exports', 'require', js)(m, m.exports, req);"
    " return m.exports; };"
    "function req(name) { if (name === '@/lib/workbookGrid') return cache.g || (cache.g = load(process.argv[2]));"
    " throw new Error('no module ' + name); }"
    "const g = req('@/lib/workbookGrid');"
    "const x = load(process.argv[3]);"
    "const d = JSON.parse(fs.readFileSync(0, 'utf8'));"
    "const r = new Function('x', 'g', 'd', 'return (' + process.argv[4] + ');')(x, g, d);"
    "process.stdout.write(JSON.stringify(r === undefined ? null : r));"
)


def _js(expr: str, data=None):
    """Evaluate ``expr`` with workbookEdit as ``x``, workbookGrid as ``g`` and ``data`` as ``d``."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    out = subprocess.run(["node", "-e", _SCRIPT, str(_TS), str(GRID), str(EDIT), expr],
                         input=json.dumps(data), capture_output=True, text=True, check=True,
                         timeout=300).stdout
    return json.loads(out)


def _draws(default: int) -> int:
    return int(os.environ.get("VAF_FUZZ_DRAWS", default))


# ---- AC 1: typing is parsed like Excel, per locale ----------------------------------------

_TABLE = [
    ("en", "1,798.25", {"kind": "number", "value": 1798.25}),
    ("de", "1.798,25", {"kind": "number", "value": 1798.25}),
    ("tr", "1.798,25", {"kind": "number", "value": 1798.25}),
    ("en", "1,5", {"kind": "text", "value": "1,5"}),
    ("de", "1,5", {"kind": "number", "value": 1.5}),
    ("de", "1.3.2026", {"kind": "date", "iso": "2026-03-01"}),
    ("en", "3/1/2026", {"kind": "date", "iso": "2026-03-01"}),
    ("th", "1/3/2026", {"kind": "date", "iso": "2026-03-01"}),
    ("ja", "2026/3/1", {"kind": "date", "iso": "2026-03-01"}),
    ("zh", "2026-3-1", {"kind": "date", "iso": "2026-03-01"}),
    ("de", "31.02.2026", {"kind": "text", "value": "31.02.2026"}),
    ("en", "2/29/2025", {"kind": "text", "value": "2/29/2025"}),
    ("en", "2/29/2024", {"kind": "date", "iso": "2024-02-29"}),
    ("en", "00123", {"kind": "number", "value": 123}),
    ("en", "'00123", {"kind": "text", "value": "00123"}),
    ("en", "'  kept as typed  ", {"kind": "text", "value": "  kept as typed  "}),
    ("en", "=SUM(B2:B4)", {"kind": "formula", "text": "=SUM(B2:B4)"}),
    ("en", "=", {"kind": "text", "value": "="}),
    ("en", "true", {"kind": "bool", "value": True}),
    ("de", "FALSE", {"kind": "bool", "value": False}),
    ("en", "2026-03-01T14:30", {"kind": "date", "iso": "2026-03-01T14:30"}),
    ("en", "2026-03-01T24:30", {"kind": "text", "value": "2026-03-01T24:30"}),
    ("en", "1899-12-31", {"kind": "text", "value": "1899-12-31"}),
    ("en", " 12 ", {"kind": "number", "value": 12}),
    ("en", "   ", {"kind": "empty"}),
    ("en", "", {"kind": "empty"}),
    ("en", "1E+21", {"kind": "number", "value": 1e21}),
    ("en", "1e308", {"kind": "text", "value": "1e308"}),
    ("en", "-0.5", {"kind": "number", "value": -0.5}),
    ("en", "12%", {"kind": "text", "value": "12%"}),
    ("de", "12 €", {"kind": "text", "value": "12 €"}),
    ("xx", "1,798.25", {"kind": "number", "value": 1798.25}),
    ("de-AT", "1.798,25", {"kind": "number", "value": 1798.25}),
]


def test_parse_cell_input_table():
    got = _js("d.map(([l, t]) => x.parseCellInput(t, l))", [[l, t] for l, t, _ in _TABLE])
    for (locale, text, want), have in zip(_TABLE, got):
        assert have == want, (locale, text, have)


# ---- AC 2: the round trip, fuzz 1 ---------------------------------------------------------

_FUZZ_1 = r"""
(() => {
  let s = d.seed >>> 0;
  const rnd = () => { s = (s + 0x6D2B79F5) >>> 0; let t = s; t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const pick = (a) => a[Math.floor(rnd() * a.length)];
  const locales = ['de', 'en', 'ja', 'ko', 'th', 'tr', 'zh'];
  const pad = (n) => String(n).padStart(2, '0');
  const realDate = () => { const y = 1900 + Math.floor(rnd() * 8100); const m = 1 + Math.floor(rnd() * 12);
    const dim = new Date(Date.UTC(y, m, 0)).getUTCDate(); const day = 1 + Math.floor(rnd() * dim);
    return `${y}-${pad(m)}-${pad(day)}`; };
  const number = () => { switch (Math.floor(rnd() * 7)) {
    case 0: return (rnd() - 0.5) * 1e6;
    case 1: return Math.floor((rnd() - 0.5) * 1e9);
    case 2: return (rnd() - 0.5) * Math.pow(10, Math.floor(rnd() * 600) - 300);
    case 3: return -0;
    case 4: return Number((rnd() * 1e5).toPrecision(17));
    case 5: return (rnd() < 0.5 ? -1 : 1) * Math.pow(10, 307) * rnd();
    default: return Math.round(rnd() * 1e15) / 1e2; } };
  const alphabet = '0123456789.,+-eE/\'= :;TtFfRrUuAaLlSsxyzäöüß€%"日本語ไทย\n#';
  const anyText = () => { let t = ''; const n = Math.floor(rnd() * 20); for (let i = 0; i < n; i++) t += alphabet[Math.floor(rnd() * alphabet.length)]; return t; };
  const lookAlike = (l) => pick(['1,798.25', '1.798,25', '3/1/2026', '1.3.2026', '2026-03-01',
    '2026-03-01T10:00', 'TRUE', 'false', '=A1', "'x", ' padded ', '00123', '', '1e5', '=']);
  const input = (l) => { switch (Math.floor(rnd() * 8)) {
    case 0: return { kind: 'empty' };
    case 1: return { kind: 'formula', text: pick(['=SUM(A1:A3)', '=A1+1', '=B4*2', '=IF(A1>0,"yes","no")', '=1/0']) };
    case 2: { const v = number(); return Math.abs(v) < 1e308 ? { kind: 'number', value: Number(v.toPrecision(15)) } : { kind: 'empty' }; }
    case 3: return { kind: 'bool', value: rnd() < 0.5 };
    case 4: { const iso = realDate(); return rnd() < 0.5 ? { kind: 'date', iso } : { kind: 'date', iso: `${iso}T${pad(Math.floor(rnd() * 24))}:${pad(Math.floor(rnd() * 60))}${rnd() < 0.5 ? ':' + pad(Math.floor(rnd() * 60)) : ''}` }; }
    case 5: return { kind: 'text', value: lookAlike(l) };
    default: return { kind: 'text', value: anyText() }; } };
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const mismatches = [];
  const ops = [];
  for (let i = 0; i < d.draws; i++) {
    const l = pick(locales);
    const want = input(l);
    const typed = x.inputText(want, l);
    const back = x.parseCellInput(typed, l);
    if (!same(back, want)) mismatches.push({ l, want, typed, back });
    const raw = anyText() + (rnd() < 0.3 ? lookAlike(l) : '');
    try { const r = x.parseCellInput(raw, l);
      if (r.kind === 'number' && !Number.isFinite(r.value)) mismatches.push({ l, raw, r });
    } catch (e) { mismatches.push({ l, raw, error: String(e) }); }
    if (i < d.ops) ops.push({ input: want, value: x.toOperationValue(want) });
  }
  return { mismatches: mismatches.slice(0, 10), count: mismatches.length, ops };
})()
"""


def test_input_text_round_trip():
    """For every input and locale, typing what the formula bar shows gives the same input
    back (numbers at the 15 digits a cell keeps); the parser never throws on random text and
    never answers a number that is not finite. Fixed seed; VAF_FUZZ_DRAWS raises the count."""
    fixed = [
        {"kind": "text", "value": "2026-03-01"}, {"kind": "text", "value": "3/1/2026"},
        {"kind": "text", "value": "=x"}, {"kind": "text", "value": "'a"},
        {"kind": "text", "value": "TRUE"}, {"kind": "text", "value": " lead"},
        {"kind": "text", "value": ""}, {"kind": "text", "value": "00123"},
        {"kind": "number", "value": 1798.25}, {"kind": "number", "value": 1e21},
        {"kind": "number", "value": 1e-7}, {"kind": "date", "iso": "2026-03-01"},
        {"kind": "date", "iso": "2026-03-01T14:30:05"}, {"kind": "bool", "value": False},
        {"kind": "formula", "text": "=SUM(B2:B4)"}, {"kind": "empty"},
    ]
    got = _js("d.inputs.flatMap(i => d.locales.map(l => [l, x.inputText(i, l), x.parseCellInput(x.inputText(i, l), l)]))",
              {"inputs": fixed, "locales": list(LOCALES)})
    expected = [i for i in fixed for _ in LOCALES]
    for (locale, typed, back), want in zip(got, expected):
        assert back == want, (locale, typed, back, want)
    shown = _js("[x.inputText({kind: 'date', iso: '2026-03-01'}, 'de'), x.inputText({kind: 'date', iso: '2026-03-01'}, 'en'),"
                " x.inputText({kind: 'number', value: 1798.25}, 'de'), x.inputText({kind: 'text', value: '2026-03-01'}, 'en')]")
    assert shown == ["01.03.2026", "3/1/2026", "1798,25", "'2026-03-01"]
    result = _js(_FUZZ_1, {"seed": 20261130, "draws": _draws(3000), "ops": 0})
    assert result["count"] == 0, result["mismatches"]


# ---- AC 3: operations F-516 understands -----------------------------------------------------

def _f516_typed(value):
    """What `edit_workbook`'s own set_values typing makes of ``value`` (vaf/core/
    workbook_edit.py `_store`), as an input of workbookEdit.ts."""
    openpyxl = pytest.importorskip("openpyxl")
    from vaf.core.workbook_edit import _Applied, _store
    wb = openpyxl.Workbook()
    ws = wb.active
    cell = ws["A1"]
    _store(cell, value, _Applied(), ws)
    v = cell.value
    if v is None or v == "" and cell.data_type != "s":
        return {"kind": "empty"}
    if cell.data_type == "e":
        # An Excel error value, not a text: never the same as a typed literal "#DIV/0!".
        return {"kind": "error", "value": v}
    if cell.data_type == "f":
        return {"kind": "formula", "text": v}
    if isinstance(v, bool):
        return {"kind": "bool", "value": v}
    if isinstance(v, (int, float)):
        return {"kind": "number", "value": v}
    if isinstance(v, _dt.datetime):
        if isinstance(value, str) and len(value) == 10:
            return {"kind": "date", "iso": v.date().isoformat()}
        return {"kind": "date", "iso": v.isoformat()[:len(value)]}
    if isinstance(v, _dt.date):
        return {"kind": "date", "iso": v.isoformat()}
    assert cell.data_type == "s", (value, cell.data_type)
    return {"kind": "text", "value": v}


def test_to_operation_value_matches_f516_typing():
    """Every value the draft sends is typed by F-516 into exactly the input it came from:
    a text that looks like a formula, a date or starts with ' keeps its ' prefix, plain text
    does not. The fuzz draws are fed to F-516's own Python typing (cross-language oracle).
    MUTATION: drop the ' for a text that starts with = - red."""
    got = _js("['=x', \"'a\", '2026-03-01', 'plain', ''].map(v => x.toOperationValue({kind: 'text', value: v}))")
    assert got == ["'=x", "''a", "'2026-03-01", "plain", "'"]
    # A typed error code is a text, stored as one, never an error value.
    for literal in ("#DIV/0!", "#N/A", "#REF!"):
        text = {"kind": "text", "value": literal}
        assert _f516_typed(_js("x.toOperationValue(d)", text)) == text
    result = _js(_FUZZ_1, {"seed": 20261131, "draws": _draws(3000), "ops": _draws(3000)})
    mismatches = []
    for op in result["ops"]:
        want = op["input"]
        have = _f516_typed(op["value"])
        if want["kind"] == "number" and have["kind"] == "number":
            same = float(have["value"]) == float(want["value"])
        else:
            same = have == want
        if not same:
            mismatches.append((want, op["value"], have))
    assert not mismatches, mismatches[:10]


def test_draft_to_operations_rows_and_gaps():
    """One set_values per sheet and row, null in the gaps, ordered by sheet then row, and
    cells[i] naming each range. MUTATION: "" for a gap - red; one operation per cell - red."""
    entries = [
        {"sheetIndex": 1, "sheetName": "Months", "row": 2, "col": 1, "input": {"kind": "number", "value": 5}},
        {"sheetIndex": 0, "sheetName": "Overview 2026", "row": 4, "col": 4, "input": {"kind": "text", "value": "=x"}},
        {"sheetIndex": 0, "sheetName": "Overview 2026", "row": 4, "col": 2, "input": {"kind": "number", "value": 2000.5}},
        {"sheetIndex": 0, "sheetName": "Overview 2026", "row": 3, "col": 28, "input": {"kind": "empty"}},
    ]
    got = _js("x.draftToOperations(d.reduce((dr, e) => x.draftWith(dr, e), x.EMPTY_DRAFT))", entries)
    assert got["operations"] == [
        {"op": "set_values", "sheet": "Overview 2026", "start": "AB3", "values": [[""]]},
        {"op": "set_values", "sheet": "Overview 2026", "start": "B4", "values": [[2000.5, None, "'=x"]]},
        {"op": "set_values", "sheet": "Months", "start": "A2", "values": [[5]]},
    ]
    assert got["cells"] == ["AB3", "B4:D4", "A2"]


def test_draft_cap():
    """A commit that would make a 201st row is refused and the draft keeps 200; another cell
    in a row already in the draft still goes in; typing the file's own value back takes the
    cell out. MUTATION: no cap - red."""
    got = _js("""(() => {
        let dr = x.EMPTY_DRAFT;
        for (let r = 1; r <= 200; r++) dr = x.draftAfterCommit(dr, {sheetIndex: 0, sheetName: 'S', row: r, col: 1},
            {kind: 'number', value: r}, {kind: 'empty'}).draft;
        const refused = x.draftAfterCommit(dr, {sheetIndex: 0, sheetName: 'S', row: 201, col: 1}, {kind: 'number', value: 1}, {kind: 'empty'});
        const sameRow = x.draftAfterCommit(dr, {sheetIndex: 0, sheetName: 'S', row: 5, col: 9}, {kind: 'number', value: 1}, {kind: 'empty'});
        const back = x.draftAfterCommit(dr, {sheetIndex: 0, sheetName: 'S', row: 7, col: 1}, {kind: 'empty'}, {kind: 'empty'});
        const unchanged = x.draftAfterCommit(dr, {sheetIndex: 0, sheetName: 'S', row: 7, col: 1}, {kind: 'number', value: 7}, {kind: 'empty'});
        return [x.draftRows(dr), refused.full, x.draftRows(refused.draft), refused.draft === dr,
                sameRow.full, x.draftSize(sameRow.draft), x.draftSize(back.draft), unchanged,
                x.draftToOperations(dr).operations.length];
    })()""")
    assert got == [200, True, 200, True, False, 201, 199, None, 200]


_FUZZ_2 = r"""
(() => {
  let s = d.seed >>> 0;
  const rnd = () => { s = (s + 0x6D2B79F5) >>> 0; let t = s; t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const bad = [];
  for (let i = 0; i < d.draws; i++) {
    const sheets = 1 + Math.floor(rnd() * 5);
    const n = Math.floor(rnd() * 401);
    let dr = x.EMPTY_DRAFT;
    const rowPool = Array.from({length: 1 + Math.floor(rnd() * 300)}, () => 1 + Math.floor(rnd() * 1048576));
    for (let k = 0; k < n; k++) {
      const sheetIndex = Math.floor(rnd() * sheets);
      dr = x.draftWith(dr, { sheetIndex, sheetName: 'S' + sheetIndex, row: rowPool[Math.floor(rnd() * rowPool.length)],
        col: 1 + Math.floor(rnd() * 100), input: { kind: 'number', value: k } });
    }
    let out;
    try { out = x.draftToOperations(dr); } catch (e) { bad.push(String(e)); continue; }
    const rows = new Set(Object.values(dr.entries).map(e => e.sheetIndex + ':' + e.row));
    if (out.operations.length > 200 || out.operations.length !== Math.min(200, rows.size)) bad.push('count');
    if (out.cells.length !== out.operations.length) bad.push('cells');
    const seen = new Set();
    const at = new Map(Object.values(dr.entries).map(e => [e.sheetName + ':' + e.row + ':' + e.col, e]));
    out.operations.forEach((op, i) => {
      const m = /^([A-Z]+)(\d+)$/.exec(op.start);
      const col0 = m[1].split('').reduce((a, c) => a * 26 + c.charCodeAt(0) - 64, 0);
      const row = Number(m[2]);
      const width = op.values[0].length;
      const last = g.columnLetter(col0 + width - 1) + row;
      if (out.cells[i] !== (width === 1 ? op.start : op.start + ':' + last)) bad.push('span ' + i);
      op.values[0].forEach((v, j) => {
        const e = at.get(op.sheet + ':' + row + ':' + (col0 + j));
        if (e) { if (v !== e.input.value) bad.push('value'); seen.add(x.draftKey(e.sheetIndex, e.row, e.col)); }
        else if (v !== null) bad.push('gap');
      });
      if (op.values[0][0] === null || op.values[0][width - 1] === null) bad.push('edge');
    });
    if (rows.size <= 200 && seen.size !== Object.keys(dr.entries).length) bad.push('missing');
    for (let i = 1; i < out.operations.length; i++) {
      const a = out.operations[i - 1], b = out.operations[i];
      const ka = [Number(a.sheet.slice(1)), Number(/\d+$/.exec(a.start)[0])], kb = [Number(b.sheet.slice(1)), Number(/\d+$/.exec(b.start)[0])];
      if (ka[0] > kb[0] || (ka[0] === kb[0] && ka[1] >= kb[1])) bad.push('order');
    }
  }
  return bad.slice(0, 10);
})()
"""


def test_draft_to_operations_fuzz():
    """Random drafts of 0 to 400 entries over 1 to 5 sheets, rows to 1,048,576, columns to
    100: every entry once at its column offset, null in every gap, never more than 200
    operations, cells[i] spanning operation i exactly, sorted, never a throw."""
    assert _js(_FUZZ_2, {"seed": 518, "draws": _draws(1000)}) == []


# ---- AC 9: the pure halves of the editing grid ------------------------------------------------

def _window(**kw):
    w = {"index": 0, "name": "S", "first_row": 1, "first_col": 1, "last_row": 10, "last_col": 5,
         "max_row": 10, "max_col": 5, "truncated": False, "frozen_rows": 0, "frozen_cols": 0,
         "show_gridlines": True, "default_col_width_px": 64, "default_row_height_px": 20,
         "columns": [], "rows": [], "merges": [], "cells": []}
    w.update(kw)
    return w


def test_step_selection():
    """Enter, Tab and the arrows step as F-515's arrows did: out of a merge on the side it is
    left, onto a merge's anchor, clamped to the drawn lines."""
    w = _window(merges=[{"min_row": 2, "min_col": 2, "max_row": 3, "max_col": 3}])
    got = _js("(() => { const l = g.layoutWindow(d); const s = (p, a, b) => g.stepSelection(l, p, a, b);"
              " return [s({row: 1, col: 2}, 1, 0), s({row: 2, col: 2}, 1, 0), s({row: 2, col: 2}, 0, 1),"
              " s({row: 2, col: 4}, 0, -1), s({row: 1, col: 1}, -1, 0), s({row: 1, col: 1}, 0, -1),"
              " s(null, 1, 0), s({row: 4, col: 3}, -1, 0), g.anchorOf(l, 3, 3)]; })()", w)
    assert got == [{"row": 2, "col": 2}, {"row": 4, "col": 2}, {"row": 2, "col": 4},
                   {"row": 2, "col": 2}, {"row": 1, "col": 1}, {"row": 1, "col": 1},
                   {"row": 1, "col": 1}, {"row": 2, "col": 2}, {"row": 2, "col": 2}]


def test_settle_draft():
    """What the save carried leaves the draft; an edit typed while it was out stays, the
    same cell changed again too. MUTATION: clear everything - red."""
    got = _js("""(() => {
        const e = (r, v) => ({sheetIndex: 0, sheetName: 'S', row: r, col: 1, input: {kind: 'number', value: v}});
        const sent = [e(1, 1), e(2, 2)].reduce((dr, x_) => x.draftWith(dr, x_), x.EMPTY_DRAFT);
        const now = [e(2, 20), e(3, 3)].reduce((dr, x_) => x.draftWith(dr, x_), sent);
        return Object.keys(x.settleDraft(now, sent).entries).sort();
    })()""")
    assert got == ["0:2:1", "0:3:1"]


def test_revision_after_load():
    """MUTATION: adopt a different revision while dirty - red."""
    got = _js("[x.revisionAfterLoad(null, 'b', true), x.revisionAfterLoad('a', 'a', true),"
              " x.revisionAfterLoad('a', 'b', true), x.revisionAfterLoad('a', 'b', false)]")
    assert got == [{"revision": "b", "external": False}, {"revision": "a", "external": False},
                   {"revision": "a", "external": True}, {"revision": "b", "external": False}]


def test_cell_input_of_and_the_bar_text():
    """The model cell as an input, and the bar text every viewer shows now: the formula, the
    number at 15 digits in the reader's separator, TRUE, the short date, the text."""
    cells = [
        {"kind": "number", "value": 1798.25, "formula": "=SUM(B4:B4)", "display": "1,798.25 €"},
        {"kind": "number", "value": 0.1 + 0.2, "formula": "", "display": "0.3"},
        {"kind": "bool", "value": True, "formula": "", "display": "TRUE"},
        {"kind": "date", "value": "2026-03-01T00:00:00", "formula": "", "display": "3/1/2026"},
        {"kind": "date", "value": "2026-03-01T14:30:00", "formula": "", "display": "3/1/26 2:30 PM"},
        {"kind": "date", "value": "PT90S", "formula": "", "display": "0:01:30"},
        {"kind": "error", "value": "#DIV/0!", "formula": "", "display": "#DIV/0!"},
        {"kind": "text", "value": "paid in cash", "formula": "", "display": "paid in cash"},
        {"kind": "text", "value": "=not a formula", "formula": "", "display": "=not a formula"},
        None,
    ]
    got = _js("d.map(c => x.barText(c, null, 'en')).concat([x.barText(d[1], null, 'de'),"
              " x.barText(d[3], null, 'de'), x.barText(d[0], {input: {kind: 'number', value: 5}}, 'en')])", cells)
    assert got == ["=SUM(B4:B4)", "0.3", "TRUE", "3/1/2026", "2026-03-01T14:30:00", "0:01:30",
                   "#DIV/0!", "paid in cash", "'=not a formula", "", "0,3", "01.03.2026", "5"]
    # Excel's formula bar: the reader's decimal separator, no grouping, 15 digits, E.
    number = {"kind": "number", "value": 1798.25, "formula": "", "display": "1.798,25 €"}
    huge = {"kind": "number", "value": 1e21, "formula": "", "display": "1E+21"}
    assert _js("[x.barText(d[0], null, 'de'), x.barText(d[0], null, 'tr'), x.barText(d[0], null, 'en'),"
               " x.barText(d[0], null), x.barText(d[1], null, 'de')]", [number, huge]) == [
        "1798,25", "1798,25", "1798.25", "1798.25", "1E+21"]


def test_draft_align():
    got = _js("[x.draftAlign({kind: 'number', value: 1}, null), x.draftAlign({kind: 'bool', value: true}, null),"
              " x.draftAlign({kind: 'text', value: 'a'}, null), x.draftAlign({kind: 'date', iso: '2026-03-01'}, {align_h: 'general'}),"
              " x.draftAlign({kind: 'number', value: 1}, {align_h: 'left'})]")
    assert got == ["right", "center", "left", "right", "left"]


# ---- AC 10: padding to type into ------------------------------------------------------------

def test_edit_padding_only_where_safe():
    """20 rows only on the sheet's last page, 5 columns only when every used column is on
    the page, never past the page's 100th column; without the padding the layout is the
    viewer's. MUTATION: pad on every page - red; pad columns while max_col > last_col - red."""
    pad = {"editRows": 20, "editCols": 5}
    shape = "(l) => [l.rows.length, l.rows[l.rows.length - 1].index, l.cols[l.cols.length - 1].index]"
    last = _window(first_row=251, last_row=300, max_row=300, last_col=30, max_col=30)
    cut_rows = _window(first_row=1, last_row=250, max_row=900, last_col=30, max_col=30)
    cut_cols = _window(last_row=60, max_row=60, last_col=100, max_col=150)
    near = _window(last_row=60, max_row=60, last_col=97, max_col=97)
    # Columns cut below the page's hundredth (a narrower window): no padding either.
    cut_narrow = _window(last_row=60, max_row=60, last_col=30, max_col=40)
    got = _js(f"[d.w.map(w => ({shape})(g.layoutWindow(w, null, [], {{}}, d.pad))),"
              f" d.w.map(w => ({shape})(g.layoutWindow(w)))]",
              {"w": [last, cut_rows, cut_cols, near, cut_narrow], "pad": pad})
    padded, plain = got
    assert padded[4][2] == plain[4][2] == 30 and padded[4][1] == 80
    assert padded[0] == [70, 320, 35]
    assert padded[1] == plain[1] == [250, 250, 35] or padded[1][1] == 250
    assert padded[1][1] == plain[1][1] == 250
    assert padded[2][2] == plain[2][2] == 100
    assert padded[2][1] == 80
    assert padded[3][2] == 100
    assert plain[0] == [50, 300, 30]
    # Without the padding the layout is the viewer's, byte for byte.
    same = _js("JSON.stringify(g.layoutWindow(d)) === JSON.stringify(g.layoutWindow(d, null, [], {}, {}))"
               " && JSON.stringify([...g.layoutWindow(d).cells]) === JSON.stringify([...g.layoutWindow(d, undefined, [], {}).cells])",
               last)
    assert same is True


# ---- AC 14: the locale mirror -------------------------------------------------------------

def _builtin_order(fmt: str):
    sep = next(ch for ch in fmt if not ch.isalpha())
    parts = fmt.split(sep)
    order = "".join(p[0].upper() for p in parts)
    pad = any(p in ("dd", "mm") for p in parts)
    return order, sep, pad


def test_locale_input_mirrors_excel_numfmt():
    """LOCALE_INPUT carries, per locale of excel_numfmt.LOCALES, the separators and the
    order, separator and padding of the short date (builtins[14]). MUTATION: change
    tr.decimal in the TS only - red."""
    from vaf.core import excel_numfmt
    table = _js("x.LOCALE_INPUT")
    assert sorted(table) == sorted(excel_numfmt.LOCALES)
    for name in excel_numfmt.LOCALES:
        loc = excel_numfmt._LOCALES[name]
        order, sep, pad = _builtin_order(loc.builtins[14])
        assert table[name] == {"decimal": loc.decimal, "group": loc.group, "dateOrder": order,
                               "dateSep": sep, "pad": pad}, name


# ---- the recalculation answer reaches the person --------------------------------------------

def test_every_recalc_reason_code_has_words():
    """Every code `vaf.RECALC_REASON_CODES` holds is worded, in every catalogue, so a new
    code cannot ship silent. MUTATION: drop a code's key from the table or a catalogue -
    red."""
    import vaf
    keys = _js("x.RECALC_REASON_KEYS")
    codes = [c for c in vaf.RECALC_REASON_CODES if c]
    assert sorted(keys) == sorted(codes)
    for loc in LOCALES:
        sheet = json.loads((MESSAGES / f"{loc}.json").read_bytes())["spreadsheet"]
        missing = [keys[c] for c in codes if not str(sheet.get(keys[c], "")).strip()]
        assert not missing, (loc, missing)
        assert sheet.get("recalc_unknown"), loc


def test_recalc_notice():
    """Calculated, the errors by cell, or not calculated with the reason; every notice opens
    with the save itself, a workbook without formulas included; the save stands in every case
    (a notice, never a failed save). MUTATION: drop the "Saved." line - red."""
    got = _js("""[
      x.recalcNotice({state: 'calculated', reason_code: '', formulas: 3, calculated: 3, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice({state: 'calculated', reason_code: '', formulas: 3, calculated: 3, not_calculated: 1, pending: 0,
                      errors: [{sheet: 'Overview 2026', ref: 'C5', code: '#DIV/0!', written: true}], errors_more: 2}),
      x.recalcNotice({state: 'failed', reason_code: 'busy', formulas: 4, calculated: 0, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice({state: 'off', reason_code: 'off', formulas: 0, calculated: 0, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice({state: 'failed', reason_code: 'brand_new', formulas: 1, calculated: 0, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice(null),
      x.recalcNotice({state: 'no_formulas', reason_code: '', formulas: 0, calculated: 0, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice({state: 'calculated', reason_code: '', formulas: 2, calculated: 0, not_calculated: 2, pending: 0, errors: [], errors_more: 0}),
    ]""")
    assert got[0] == {"lines": [{"key": "recalcCalculated", "values": {"count": 3}}], "warn": False}
    assert got[1]["warn"] is True
    assert got[1]["lines"] == [
        {"key": "recalcErrorsMore", "values": {"cells": "'Overview 2026'!C5 #DIV/0!", "more": 2}},
        {"key": "recalcSomeNotCalculated", "values": {"count": 1}}]
    assert got[2] == {"lines": [{"key": "recalcNotCalculated", "values": {"count": 4},
                                 "reasonKey": "recalc_busy"}], "warn": True}
    assert got[3] == {"lines": [{"key": "saved"}], "warn": False}
    assert got[4]["lines"][0]["reasonKey"] == "recalc_unknown"
    assert got[5] == {"lines": [], "warn": False}
    assert got[6] == {"lines": [{"key": "saved"}], "warn": False}
    assert got[7] == {"lines": [{"key": "saved"}, {"key": "recalcSomeNotCalculated", "values": {"count": 2}}],
                      "warn": True}


def test_the_reason_is_part_of_its_message():
    """The reason goes into its message through {reason}, so each language joins the
    sentences its own way (Korean and Japanese have no space for numbers and units, which
    is no gap between sentences). MUTATION: join with common.unitSeparator again - red."""
    editor = _src(EDITOR)
    assert "reason: t(line.reasonKey)" in editor and "unitSeparator" not in editor
    for loc in LOCALES:
        sheet = json.loads((MESSAGES / f"{loc}.json").read_bytes())["spreadsheet"]
        assert "{reason}" in sheet["recalcNotCalculated"], loc
        # A list of error codes ends without a full stop: #DIV/0! needs none after it.
        assert not sheet["recalcErrors"].rstrip().endswith(("{cells}.", "{cells}。")), loc
    de = json.loads((MESSAGES / "de.json").read_bytes())["spreadsheet"]
    assert all("Rechner" not in v for k, v in de.items() if k.startswith("recalc_"))


def test_save_failures_are_worded():
    got = _js("[[413, 'too_large'], [429, 'save_in_progress'], [503, 'reader_busy'], [422, 'invalid'],"
              " [422, 'too_large'], [400, 'attachment_without_chat'], [500, 'error']]"
              ".map(([s, c]) => x.saveFailureKey(c, s))")
    assert got == [{"ns": "spreadsheet", "key": "saveTooLarge"},
                   {"ns": "spreadsheet", "key": "saveInProgress"},
                   {"ns": "editorFile", "key": "readerBusySave"},
                   {"ns": "spreadsheet", "key": "saveUnreadable"},
                   {"ns": "spreadsheet", "key": "saveWorkbookTooLarge"},
                   {"ns": "spreadsheet", "key": "attachmentWithoutChat"}, None]
    for loc in LOCALES:
        cat = json.loads((MESSAGES / f"{loc}.json").read_bytes())
        for item in got:
            if item:
                assert cat[item["ns"]].get(item["key"]), (loc, item)


# ---- AC 15: the catalogues ----------------------------------------------------------------

_SPREADSHEET_KEYS = ("edit", "editTitle", "save", "saveTitle", "saving", "unsaved", "pendingMark",
                     "cellEditor", "formulaInput", "draftFull", "saved", "conflictCellsNote",
                     "saveUnreadable",
                     "saveTooLarge", "saveInProgress", "saveWorkbookTooLarge",
                     "attachmentWithoutChat", "recalcCalculated", "recalcErrors",
                     "recalcErrorsMore", "recalcNotCalculated", "recalcSomeNotCalculated",
                     "recalc_unknown")
_EDITOR_FILE_KEYS = ("copySavedTitle", "copySavedBody", "copySavedAttachment", "copySavedPlain",
                     "dismiss", "pdfNotEditable", "pdfEditableFormats",
                     "loss_charts", "loss_images", "loss_shapes", "loss_macros",
                     "loss_form_controls", "loss_slicers", "loss_external_links",
                     "loss_threaded_comments")
_DELETED = ("loss_formulas", "loss_numbers", "loss_merged_cells", "loss_images_or_charts",
            "loss_formatting", "loss_sheet_names",
            # No route the Document Editor uses runs the workbook reader any more.
            "readerBusyLoad", "readerUnavailable")


def test_grid_editor_keys():
    """MUTATION: drop one key in ko.json - red."""
    from vaf.core.workbook_edit import LOSS_CODES
    assert {f"loss_{c}" for c in LOSS_CODES} <= set(_EDITOR_FILE_KEYS)
    for loc in LOCALES:
        cat = json.loads((MESSAGES / f"{loc}.json").read_bytes())
        for key in _SPREADSHEET_KEYS:
            assert str(cat["spreadsheet"].get(key, "")).strip(), (loc, key)
        for key in _EDITOR_FILE_KEYS:
            assert str(cat["editorFile"].get(key, "")).strip(), (loc, key)
        assert not set(_DELETED) & set(cat["editorFile"]), loc
        assert "operationRefused" not in cat["spreadsheet"], loc


# ---- AC 9 / 11 / 13: the components and the page, at the source -----------------------------

def test_editor_static_rules():
    """No HTML from the file, no window key listener, Escape through the layer at 61, the
    history of editHistory.ts, the one banner, the save through saveEditorFile to the grid
    route, and no draft text handed to the agent. MUTATION: bind window keydown - red; the
    escape layer at another level - red."""
    editor, viewer = _src(EDITOR), _src(VIEWER)
    for src in (editor, viewer):
        assert "dangerouslySetInnerHTML" not in src
        assert not re.search(r"addEventListener\(\s*['\"]keydown", src)
        assert "window.onkeydown" not in src and "document.onkeydown" not in src
    assert "useEscapeLayer({ active: !!edit, level: 61, onEscape: cancelEdit });" in viewer
    assert "from '@/lib/editHistory'" in editor and "recordStep(" in editor
    assert "undoStep(" in editor and "redoStep(" in editor
    assert "gridKeyCommand(" in viewer and "editKeyCommand(" in viewer
    assert "<EditorFileBanner" in editor
    assert "saveEditorFile(`${getApiBase()}/api/file/save-xlsx`" in editor
    assert not re.search(r"onContentChange\s*(\?\.)?\(|onContentChange=", editor)
    assert "onContentChange" not in _src(DOCEDIT)[_src(DOCEDIT).index("<SpreadsheetEditor"):_src(DOCEDIT).index("if (isDocxPath(props.filePath || ''))")]
    assert "session_id: sessionId ?? null" in editor
    # A commit that changes nothing records nothing; Delete empties the merge's cell.
    assert "if (ed.text !== ed.initial && !editing.onCommit(ed.target, ed.text, ed.original)) return false;" in viewer
    assert "case 'clear': {" in viewer
    # A click or tap on the selected cell edits it (touch), a double click too.
    assert "} else if (editing && selected && selected.row === at.row && selected.col === at.col) {" in viewer
    assert "onDoubleClick={onGridDoubleClick}" in viewer
    # The cell input and the formula bar: text areas (a line break survives), Excel's limit,
    # the edit keys in one handler.
    assert viewer.count("<textarea") == 2 and viewer.count('type="text"') == 0
    assert viewer.count("maxLength={CELL_TEXT_MAX}") == 2 and viewer.count("onKeyDown={onEditKeyDown}") == 2
    # The padding only while editing; the viewer's own layout otherwise.
    assert "editable ? EDIT_PADDING : undefined" in viewer
    assert "const EDIT_PADDING = { editRows: 20, editCols: 5 };" in viewer
    # The inline step logic is the pure module's now.
    assert "const anchorOf = useCallback(" not in viewer and "stepSelection(layout, selected, dRow, dCol)" in viewer
    # Every edit writes to the merge's top-left cell, also from a piece split at a freeze edge.
    assert viewer.count("editTarget(layout, ") >= 3
    # Every load reports its revision; the first failed load locks the save.
    assert "editingRef.current?.onLoaded(next, res.headers.get('X-VAF-Revision'));" in viewer
    assert "canSave: dirty && !saving && !loadFailed" in editor
    # A refused cell is worded from its code, never from the agent's English sentence, and
    # is not offered again as it is.
    assert "refusalMessage({ code: refusal.refusal, cell: refusal.cell, function: refusal.function }, range)" in editor
    assert "setSaveError(t(message.key, message.values));" in editor and "setFocus(" in editor
    assert "outcome.error ?? ''" not in editor
    assert "onRetrySave={retryable ? () => void save() : undefined}" in editor
    # The save starts a new history and settles what it carried; a copy retargets.
    assert "apply({ draft: rest, history: createEditHistory<SheetDraft>() });" in editor
    assert "savedFrom: { path: filePath, lost: outcome.lost, attachment: outcome.attachmentCopy }" in editor
    used = set(re.findall(r"\bt\('([A-Za-z_]+)'", editor + viewer))
    en = json.loads((MESSAGES / "en.json").read_bytes())["spreadsheet"]
    assert used and used <= set(en), used - set(en)


def test_viewer_without_editing_draws_as_before():
    """Edit and editing are opt-in: the Edit button only with onEdit and never while
    editing, and the formula bar is the read-only text without `editing`."""
    viewer = _src(VIEWER)
    assert "const editButton = (dark: boolean) => onEdit && !editing && (" in viewer
    assert "{editButton(true)}" in viewer and "{editButton(false)}" in viewer
    assert re.search(r"\{editing \? \(\s+// The formula bar edits the selected cell", viewer)
    assert '<span className="max-md:hidden">{t(\'edit\')}</span>' in viewer
    assert "PenLine" in viewer


def test_page_wiring_editor():
    """MUTATION: leave F-515's viewer branch in document_ready - red; forget sheetDraft: null
    in onOpenPending - red."""
    src = _src(PAGE)
    ready = src[src.index("else if (data.type === 'document_ready')"):]
    ready = ready[:ready.index("else if (data.type === 'editor_apply_edit')")]
    assert "'xlsx', 'xlsm'" in ready and "openSpreadsheetViewer" not in ready
    assert "openInEditor(prev, fp, data.title || 'Document', 'agent')" in ready
    created = src[src.index("else if (data.type === 'file_created')"):]
    created = created[:created.index("else if (data.type ===", 10)]
    assert "if (isSpreadsheetFile(data.filePath)) {" in created
    assert ": prev.dirty ? { ...prev, externalChange: true }" in created
    assert "loadNonce: (prev.loadNonce ?? 0) + 1," in created and "sheetDraft: null," in created
    # Every site that drops the Word model drops the grid draft too.
    assert src.count("docxModel: null") == src.count("sheetDraft: null") - 1 >= 3
    for site in ("docxModel: null, sheetDraft: null, fileInfo: null",):
        assert src.count(site) == 2
    assert "openInEditor(prev, path, title || path.split(" in src
    assert src.count("function openInEditor(") == 1
    editor = src[src.index("<DocumentEditor\n"):]
    editor = editor[:editor.index("/>")]
    assert "onDownload={safeDownloadFile}" in editor and "sessionId={currentSessionId ?? undefined}" in editor
    assert "initialSheetDraft={documentEditorState.sheetDraft ?? null}" in editor
    assert "onSheetDraftChange={(sheetDraft) =>" in editor
    assert "onEdit={() => openSpreadsheetEditor(spreadsheetViewerState.filePath, spreadsheetViewerState.title)}" in src
    assert "onEditSpreadsheet={openSpreadsheetEditor}" in src
    # The editor closes the two viewers that would draw above it in the dock.
    opener = src[src.index("const openSpreadsheetEditor = useCallback("):]
    opener = opener[:opener.index("}, [")]
    assert "setSpreadsheetViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));" in opener
    assert "setDocumentViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));" in opener


def test_document_editor_dispatches_a_workbook_to_the_grid():
    src = _src(DOCEDIT)
    body = src[src.index("export default function DocumentEditor("):]
    assert body.index("isSpreadsheetFile(props.filePath || '')") < body.index("isDocxPath(props.filePath || '')")
    assert "sessionId={props.sessionId}" in body and "initialSheetDraft={props.initialSheetDraft}" in body
    assert "'/api/file/save-xlsx'" not in src and "Excel (.xlsx)" not in src


def test_document_viewer_edit_in_both_chains():
    src = _src(DOCVIEW)
    assert "onEdit={onEditSpreadsheet ? () => onEditSpreadsheet(sheetPath, doc.name) : undefined}" in src
    assert "onEdit={onEditSpreadsheet ? () => onEditSpreadsheet(sheetPathOverlay, doc.name) : undefined}" in src


def test_banner_copy_saved_notice():
    """The copy notice is the last of the banner's states, one line for an attachment, the
    reasons for a lossy save; Dismiss clears it. MUTATION: put savedFrom before the conflict
    - red; show the lossy text for an attachment copy - red."""
    src = _src(BANNER)
    order = [src.index(n) for n in ("if (loadFailed) {", "conflict?.code === 'copy_exists'",
                                    "} else if (conflict) {", "} else if (externalChange) {",
                                    "} else if (pendingFile) {", "} else if (saveError) {",
                                    "} else if (info && info.loss.length > 0) {",
                                    "} else if (info?.savedFrom) {")]
    assert order == sorted(order)
    branch = src[src.index("} else if (info?.savedFrom) {"):src.index("} else {\n        return null;")]
    assert branch.index("if (info.savedFrom.attachment) {") < branch.index("title = t('copySavedAttachment', { file, copy });") \
        < branch.index("} else {") < branch.index("t('copySavedBody', { file, reasons: lost, copy })")
    assert "actions.push({ label: t('dismiss'), onClick: onDismissSavedFrom })" in branch
    editor = _src(EDITOR)
    assert "onDismissSavedFrom={() => fileInfoRef.current && setFileInfo({ ...fileInfoRef.current, savedFrom: null })}" in editor
    lib = _src(EDITOR_FILE)
    assert "attachmentCopy: payload.attachment_copy === true," in lib
    assert "fileInfoFromResponse" in lib and "savedFrom" not in lib[lib.index("export function fileInfoFromResponse"):lib.index("/** POST one save.")]


# ---- round 1: keys, merges, no silent loss, copy notices, refusals ---------------------------

_KEY = {"ctrlKey": False, "metaKey": False, "altKey": False, "shiftKey": False}


def test_ctrl_s_in_a_cell_commits_and_saves_the_first_edit():
    """Ctrl/Cmd+S while a cell is typed into commits it and asks for the save, also for the
    first edit of a clean workbook: the command carries no draft flags, and the viewer runs
    it without any (the editor saves its draft as it is now, this commit included). The
    chain the editor runs: the commit makes the draft, the save sends it. MUTATION: guard the
    save with the render's canSave/dirty again - red."""
    got = _js("""[
      x.editKeyCommand({key: 's', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false}),
      x.editKeyCommand({key: 'S', ctrlKey: false, metaKey: true, altKey: false, shiftKey: true}),
      x.editKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}),
      x.editKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: true}),
      x.editKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false}),
      x.editKeyCommand({key: 'Tab', ctrlKey: false, metaKey: false, altKey: false, shiftKey: true}),
      x.editKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, isComposing: true}),
      x.editKeyCommand({key: 'a', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}),
      (() => { const next = x.draftAfterCommit(x.EMPTY_DRAFT, {sheetIndex: 0, sheetName: 'S', row: 2, col: 2},
                 x.parseCellInput('5', 'en'), {kind: 'empty'});
               return x.draftToOperations(next.draft).operations; })(),
    ]""")
    assert got[0] == got[1] == {"kind": "commit", "move": None, "save": True}
    assert got[2] == {"kind": "commit", "move": [1, 0], "save": False}
    assert got[3] == {"kind": "commit", "move": [-1, 0], "save": False}
    assert got[4] == {"kind": "newline"}
    assert got[5] == {"kind": "commit", "move": [0, -1], "save": False}
    assert got[6] == {"kind": "none"} and got[7] == {"kind": "none"}
    assert got[8] == [{"op": "set_values", "sheet": "S", "start": "B2", "values": [[5]]}]
    viewer, editor = _src(VIEWER), _src(EDITOR)
    handler = viewer[viewer.index("const onEditKeyDown = "):viewer.index("// A refused operation selects")]
    assert "if (command.save) editing?.onSave();" in handler
    assert "canSave" not in handler and "dirty" not in handler
    assert "const sent = stateRef.current.draft;" in editor


def test_tab_leaves_an_idle_grid_and_the_grid_keys():
    """Tab is not taken on an idle grid, so a keyboard reaches the paging line and the sheet
    tabs; Enter moves, the shortcuts and the typing keys start what they start.
    MUTATION: take Tab on the idle grid again - red."""
    sel = "true"
    got = _js(f"""[
      x.gridKeyCommand({{key: 'Tab', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}}, true, {sel}),
      x.gridKeyCommand({{key: 'Tab', ctrlKey: false, metaKey: false, altKey: false, shiftKey: true}}, true, {sel}),
      x.gridKeyCommand({{key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: true}}, true, {sel}),
      x.gridKeyCommand({{key: 's', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false}}, true, {sel}),
      x.gridKeyCommand({{key: 'z', ctrlKey: true, metaKey: false, altKey: false, shiftKey: true}}, true, {sel}),
      x.gridKeyCommand({{key: 'F2', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}}, true, {sel}),
      x.gridKeyCommand({{key: 'Backspace', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}}, true, {sel}),
      x.gridKeyCommand({{key: '7', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}}, true, {sel}),
      x.gridKeyCommand({{key: '7', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, isComposing: true}}, true, {sel}),
      x.gridKeyCommand({{key: 'ArrowLeft', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}}, false, {sel}),
      x.gridKeyCommand({{key: '7', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false}}, false, {sel}),
    ]""")
    assert got[0] == got[1] == {"kind": "none"}
    assert got[2] == {"kind": "move", "move": [-1, 0]}
    assert got[3] == {"kind": "save"} and got[4] == {"kind": "redo"}
    assert got[5] == {"kind": "edit"} and got[6] == {"kind": "clear"}
    assert got[7] == {"kind": "type", "text": "7"} and got[8] == {"kind": "none"}
    assert got[9] == {"kind": "move", "move": [0, -1]} and got[10] == {"kind": "none"}
    viewer = _src(VIEWER)
    handler = viewer[viewer.index("const onGridKeyDown = "):viewer.index("useEffect(() => {\n        if (!selected || !scrollToSelection.current) return;")]
    assert "if (command.kind === 'none') return;" in handler and "'Tab'" not in handler


def test_a_load_without_a_revision_keeps_the_known_one():
    """A workbook over 20 MB is served without a revision: after a save the known one stays,
    so only the first save of such a workbook meets the conflict banner. MUTATION: adopt the
    missing revision - red."""
    got = _js("[x.revisionAfterLoad('a', null, false), x.revisionAfterLoad('a', null, true),"
              " x.revisionAfterLoad(null, null, false)]")
    assert got == [{"revision": "a", "external": False}, {"revision": "a", "external": False},
                   {"revision": None, "external": False}]


def test_refusal_words_cover_every_framework_code():
    """Every refusal code the framework names (`WorkbookOperationError.CODES`) is worded in
    every catalogue, with the cell, and the function where there is one; an unknown code reads
    as the general one; the cell comes from the route, else from the operation's range.
    MUTATION: drop a code from REFUSAL_KEYS - red."""
    import vaf
    keys = _js("x.REFUSAL_KEYS")
    assert sorted(keys) == sorted(vaf.WorkbookOperationError.CODES)
    for loc in LOCALES:
        sheet = json.loads((MESSAGES / f"{loc}.json").read_bytes())["spreadsheet"]
        for code, key_ in keys.items():
            text = sheet.get(key_, "")
            assert "{cell}" in text, (loc, key_)
            if code in ("refused_function", "unencoded_function"):
                assert "{name}" in text, (loc, key_)
    got = _js("[x.refusalMessage({code: 'refused_function', cell: 'C4', function: 'WEBSERVICE'}, 'B4:D4'),"
              " x.refusalMessage({code: 'brand_new', cell: '../x', function: '<b>'}, 'B4:D4'),"
              " x.refusalMessage(null, 'A1')]")
    assert got == [{"key": "refused_function", "values": {"cell": "C4", "name": "WEBSERVICE"}},
                   {"key": "refused_other", "values": {"cell": "B4:D4", "name": ""}},
                   {"key": "refused_other", "values": {"cell": "A1", "name": ""}}]


def test_a_merge_split_at_the_freeze_is_left_whole_and_edited_at_its_anchor():
    """A2:C2 with the freeze after column A is drawn as two pieces: a step right from either
    leaves the whole merge (D2), a step left from D2 lands on the scrolling piece, and an edit
    or Delete of either piece writes to A2. A merge whose top-left cell is above the page is
    not edited there. MUTATION: step from the drawn piece's own last column - red; write to
    the drawn piece - red."""
    w = _window(frozen_cols=1, merges=[{"min_row": 2, "min_col": 1, "max_row": 2, "max_col": 3}],
                cells=[{"row": 2, "col": 1, "ref": "A2", "kind": "text", "value": "title", "formula": "",
                        "display": "title", "display_color": "", "align": "", "style": 0, "hyperlink": ""}])
    got = _js("(() => { const l = g.layoutWindow(d); return ["
              " [...l.anchors.keys()].sort(), g.stepSelection(l, {row: 2, col: 1}, 0, 1),"
              " g.stepSelection(l, {row: 2, col: 2}, 0, 1), g.stepSelection(l, {row: 2, col: 4}, 0, -1),"
              " g.editTarget(l, 2, 2), g.editTarget(l, 2, 1), g.editTarget(l, 3, 3),"
              " l.leads.get('2,1')]; })()", w)
    anchors, right_a, right_b, left_d, edit_b, edit_a, plain, lead = got
    assert "2,1" in anchors and "2,2" in anchors
    assert right_a == right_b == {"row": 2, "col": 4}
    assert left_d == {"row": 2, "col": 2}
    assert edit_b == edit_a == {"row": 2, "col": 1, "own": True}
    assert plain == {"row": 3, "col": 3, "own": True}
    assert lead == "2,1"
    above = _window(first_row=5, last_row=20, max_row=20,
                    merges=[{"min_row": 3, "min_col": 1, "max_row": 6, "max_col": 2}])
    assert _js("g.editTarget(g.layoutWindow(d), 5, 1)", above) == {"row": 3, "col": 1, "own": False}
    viewer = _src(VIEWER)
    assert "if (!target.own) return;" in viewer


def test_no_typed_text_is_lost_while_editing():
    """A line break in a cell survives an edit (text areas; Alt+Enter puts one in); the edit
    carries its own target, so a page change or the reload after a save commits it to its
    cell instead of dropping it; a click elsewhere commits first and a refused commit keeps
    the selection; the input over a cell is not clipped by it. MUTATION: drop the edit on a
    page change again - red."""
    viewer = _src(VIEWER)
    effect = viewer[viewer.index("// A new page, sheet or reload while a cell is typed into"):viewer.index("const onEditKeyDown = ")]
    assert "if (!commitEdit()) setEdit({ ...ed, source: 'bar' });" in effect
    assert "editRef.current = null; setEditState(null); } }, [window_]);" not in viewer
    assert "target: { sheetIndex: window_.index, sheetName: window_.name, row: target.row, col: target.col }," in viewer
    down = viewer[viewer.index("const onGridMouseDown = "):viewer.index("const onGridDoubleClick = ")]
    assert down.index("if (!commitEdit()) {") < down.index("setSelected(at);")
    assert "focusEdit();" in down
    assert "if (typing) css.overflow = 'visible';" in viewer
    assert "setEdit({ ...ed, text: `${ed.text.slice(0, from)}\\n${ed.text.slice(to)}` });" in viewer
    got = _js("[x.parseCellInput('first\\nsecond!', 'en'), x.inputText({kind: 'text', value: 'a\\nb'}, 'de')]")
    assert got == [{"kind": "text", "value": "first\nsecond!"}, "a\nb"]


def test_copy_notices_say_only_what_happened():
    """Keep mine as a copy names no loss: one line, the copy and the original; a host that
    cannot follow a copy keeps the draft and names the copy. MUTATION: show the loss text for
    a copy that lost nothing - red."""
    banner, editor = _src(BANNER), _src(EDITOR)
    branch = banner[banner.index("} else if (info?.savedFrom) {"):banner.index("} else {\n        return null;")]
    assert branch.index("if (info.savedFrom.attachment) {") < branch.index(
        "} else if (!info.savedFrom.lost || info.savedFrom.lost.length === 0) {") < branch.index("t('copySavedBody'")
    assert "title = t('copySavedPlain', { copy, file });" in branch
    save = editor[editor.index("const save = useCallback("):editor.index("const reload = useCallback(")]
    assert save.index("if (elsewhere && !onRetarget) {") < save.index("const rest = settleDraft(")
    assert "setSavedElsewhere(outcome.path);" in save
    assert "conflictNote={t('conflictCellsNote')}" in editor
    assert "body = conflictNote ? `${t('conflictBody')}\\n${conflictNote}` : t('conflictBody');" in banner


def test_round_one_ui_details():
    """The grid's own focus ring is off while editing (the cell outline shows the focus);
    the badge yields its room to the name on a phone while editing; the pending mark is 6 px;
    the dismiss button sits on the notice's first line, its tap area laid over the row, not
    into it (a 44 px target made the one-line notice 48 px tall on a phone); the formula bar
    is one line high, so a second line never peeks out of its padding. MUTATION: put the tap
    area back into the row - red; padding on the bar's text area again - red."""
    viewer, editor = _src(VIEWER), _src(EDITOR)
    assert "!editing && 'focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#217346]'" in viewer
    assert "editing && 'max-md:hidden')}>{badge}</span>" in viewer
    assert "borderTop: `6px solid ${SELECT}`" in viewer
    notice = editor[editor.index("{notice.lines.length > 0 && ("):editor.index("const editing: SheetEditing = {")]
    box = '<span className="relative block h-4 w-4 shrink-0 self-start">'
    assert box in notice
    button = notice[notice.index(box):notice.index("</span>", notice.index(box))]
    assert "touch-target absolute left-1/2 top-1/2 z-10 flex -translate-x-1/2 -translate-y-1/2" in button
    assert "-my-" not in notice
    bar = viewer[viewer.index("// The formula bar edits the selected cell"):viewer.index(") : (", viewer.index("// The formula bar edits the selected cell"))]
    assert 'className="block w-full min-w-0 h-[18px] p-0 bg-white text-[12px] leading-[18px]' in bar
    assert "py-1" not in bar and "focus-within:ring-1 focus-within:ring-inset" in bar


def test_round_one_page_and_editor_wiring():
    """The file the agent opens shows in front of the code, HTML and image views (a code view
    with unsaved text stays: test_the_agent_never_closes_a_code_view_over_unsaved_text); the
    copy's own chip keeps the save's notice; a closed workbook editor draws nothing."""
    src = _src(PAGE)
    ready = src[src.index("else if (data.type === 'document_ready')"):src.index("else if (data.type === 'editor_apply_edit')")]
    for setter in ("setImageViewerState", "setHtmlViewerState"):
        assert f"{setter}(prev => (prev.isOpen ? {{ ...prev, isOpen: false }} : prev));" in ready, setter
    assert "savedFrom: prev.fileInfo.savedFrom, recalc: prev.fileInfo.recalc ?? null" in src
    doc = _src(DOCEDIT)
    branch = doc[doc.index("if (isSpreadsheetFile(props.filePath || '')) {"):doc.index("<SpreadsheetEditor")]
    assert "if (!props.isOpen) return null;" in branch
    assert "PDF files cannot be edited here." not in doc and doc.count("{tf('pdfNotEditable')}") == 2


# ---- round 2: advice a person can follow, no stale refusal, input methods, merges ----------

# The words each language uses for "the next save" in the retry advice of a recalculation
# that may work the next time.
_NEXT_SAVE = {"en": "Your next save", "de": "Beim nächsten Speichern", "ja": "次に保存するとき",
              "ko": "다음에 저장할 때", "th": "การบันทึกครั้งถัดไป", "tr": "Bir sonraki kaydetmede",
              "zh": "下次保存时"}
_RETRY_REASONS = ("recalc_unknown", "recalc_busy", "recalc_no_time", "recalc_not_started",
                  "recalc_no_result", "recalc_unreadable_result")


def test_the_recalc_advice_can_be_followed_by_a_clean_editor():
    """After a save the draft is empty and Save is off (`canSave: dirty && ...`, `save()`
    returns on an empty draft), so a reason that may pass says the NEXT save calculates
    again, never "save again", which a clean editor cannot do. MUTATION: put "Save again"
    back into one catalogue's reason - red."""
    editor = _src(EDITOR)
    assert "canSave: dirty && !saving && !loadFailed" in editor
    assert "if (draftSize(sent) === 0) return;" in editor
    for loc in LOCALES:
        sheet = json.loads((MESSAGES / f"{loc}.json").read_bytes())["spreadsheet"]
        for key in _RETRY_REASONS:
            assert _NEXT_SAVE[loc] in sheet[key], (loc, key, sheet[key])
    en = json.loads((MESSAGES / "en.json").read_bytes())["spreadsheet"]
    de = json.loads((MESSAGES / "de.json").read_bytes())["spreadsheet"]
    for key in [k for k in en if k.startswith("recalc_")]:
        assert "save again" not in en[key].lower(), key
        assert "Speichere" not in de[key], key


def test_the_conflict_note_quotes_the_buttons_it_names():
    """The second line of the conflict banner names the two buttons exactly as they read in
    each language, and says that Keep mine as a copy leaves the file as it is. MUTATION: the
    old German "Meine als Kopie behalten" - red."""
    for loc in LOCALES:
        cat = json.loads((MESSAGES / f"{loc}.json").read_bytes())
        note = cat["spreadsheet"]["conflictCellsNote"]
        for button in ("overwrite", "saveAsCopy"):
            assert cat["editorFile"][button] in note, (loc, button, note)
    en = json.loads((MESSAGES / "en.json").read_bytes())["spreadsheet"]["conflictCellsNote"]
    assert "copy of it, and the file stays as it is" in en


def test_round_two_wording():
    """The refusal of a program link names the character instead of a bare "(|)"; a too
    complex formula names table columns in brackets; the switched-off calculation leads with
    where to switch it on; the PDF note says Word and Excel are edited in their own format,
    not as HTML. MUTATION: the old "(|)" in any catalogue - red; the old PDF note - red."""
    for loc in LOCALES:
        cat = json.loads((MESSAGES / f"{loc}.json").read_bytes())
        sheet, files = cat["spreadsheet"], cat["editorFile"]
        assert "(|)" not in sheet["refused_dde_link"] and "（|）" not in sheet["refused_dde_link"], loc
        assert "|" in sheet["refused_dde_link"], loc
        assert "workbook_recalc" in sheet["recalc_off"], loc
        assert ".xlsx" in files["pdfEditableFormats"], loc
    en = json.loads((MESSAGES / "en.json").read_bytes())
    assert "table columns in square brackets" in en["spreadsheet"]["refused_formula_too_complex"]
    assert en["editorFile"]["pdfEditableFormats"].startswith("Word (.docx) is edited as a Word document")


def test_an_input_method_enter_never_commits():
    """Safari ends a composition before the confirming Enter's keydown, which then has
    `isComposing` false and `keyCode` 229: it confirms the conversion and commits nothing,
    in the cell and on the grid. MUTATION: decide by isComposing alone again - red."""
    got = _js("""[
      x.editKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, isComposing: false, keyCode: 229}),
      x.editKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, isComposing: false, keyCode: 13}),
      x.gridKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, isComposing: false, keyCode: 229}, true, true),
      x.gridKeyCommand({key: 'a', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, keyCode: 229}, true, true),
      x.gridKeyCommand({key: 'Enter', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, keyCode: 13}, true, true),
    ]""")
    assert got[0] == {"kind": "none"}
    assert got[1] == {"kind": "commit", "move": [1, 0], "save": False}
    assert got[2] == got[3] == {"kind": "none"}
    assert got[4] == {"kind": "move", "move": [1, 0]}
    viewer = _src(VIEWER)
    assert viewer.count("isComposing: e.nativeEvent.isComposing, keyCode: e.nativeEvent.keyCode") == 2


_SPLIT_TITLE = {"row": 1, "col": 1, "ref": "A1", "kind": "text", "value": "title", "formula": "",
                "display": "title", "display_color": "", "align": "", "style": 0, "hyperlink": ""}


def test_an_open_edit_survives_only_while_its_cell_is_drawn():
    """The page-change check is the pure `editSurvives`: the input stays open while the cell
    it lies over is still drawn on its sheet, not covered, and still writes the same cell.
    A1:D1 split after frozen column B is drawn as A1 and C1; when the freeze edge moves to A
    (a narrower dock), C1 is covered by the new B1 piece, so an edit over C1 commits instead
    of losing its input. MUTATION: drop the covered check - red; keep the open edit without
    asking editSurvives (the old `if (drawn) return;` removed) - red."""
    w = _window(frozen_cols=2, merges=[{"min_row": 1, "min_col": 1, "max_row": 1, "max_col": 4}],
                cells=[_SPLIT_TITLE])
    got = _js("""(() => {
      const wide = g.layoutWindow(d);
      const narrow = g.layoutWindow(d, null, [], {colsPx: 100});
      const at = (row, col, tr, tc, sheet) => ({row, col, target: {sheetIndex: sheet ?? 0, row: tr, col: tc}});
      return [
        [...wide.anchors.keys()].sort(), [...narrow.anchors.keys()].sort(),
        g.editSurvives(wide, 0, at(1, 3, 1, 1)),
        g.editSurvives(narrow, 0, at(1, 3, 1, 1)),
        g.editSurvives(narrow, 0, at(1, 2, 1, 1)),
        g.editSurvives(wide, 1, at(1, 3, 1, 1)),
        g.editSurvives(wide, 0, at(3, 3, 3, 3)),
        g.editSurvives(wide, 0, at(400, 3, 400, 3)),
        g.editSurvives(wide, 0, at(1, 3, 1, 3)),
      ];
    })()""", w)
    wide, narrow = got[0], got[1]
    assert "1,3" in wide and "1,3" not in narrow and "1,2" in narrow
    assert got[2:] == [True, False, True, False, True, False, False]
    viewer = _src(VIEWER)
    effect = viewer[viewer.index("// A new page, sheet or reload while a cell is typed into"):viewer.index("const onEditKeyDown = ")]
    assert "if (editSurvives(layout, window_.index, ed)) return;" in effect
    assert effect.index("if (editSurvives(") < effect.index("if (!commitEdit()) setEdit(")


def test_a_merge_split_at_the_freeze_shows_its_draft_in_every_text_piece():
    """A1:D1 split after frozen column B shows its text across both pieces, so an unsaved edit
    of A1 shows in both (each its part of it), with the pending mark on the first; a merge
    split only by the frozen rows keeps its text in its lead piece. MUTATION: map the draft to
    the lead piece only - red."""
    w = _window(frozen_cols=2, merges=[{"min_row": 1, "min_col": 1, "max_row": 1, "max_col": 4}],
                cells=[_SPLIT_TITLE])
    rows = _window(frozen_rows=2, merges=[{"min_row": 1, "min_col": 1, "max_row": 4, "max_col": 2}],
                   cells=[_SPLIT_TITLE])
    got = _js("""[
      Object.fromEntries(g.textPieces(g.layoutWindow(d[0]))),
      Object.fromEntries(g.textPieces(g.layoutWindow(d[1]))),
    ]""", [w, rows])
    assert got[0] == {"1,1": ["1,1", "1,3"]}
    assert got[1] == {"1,1": ["1,1"]}
    viewer = _src(VIEWER)
    pending = viewer[viewer.index("const piecesByCell = useMemo("):viewer.index("const editCell = edit && layout")]
    assert "(piecesByCell.get(cellKey) ?? [cellKey]).forEach((drawn, i) => {" in pending
    assert "map.set(col, { text, align, mark: i === 0 });" in pending
    assert "{draft?.mark && (" in viewer and "draft?.mark && pendingLabel" in viewer


def test_a_refusal_goes_once_its_row_changes():
    """A refusal is about the row the refused save sent: it stays while that row holds the
    same cells, goes once the person changes it (typing, Undo, Redo), and a refusal of a row
    changed while the save was out is not shown. MUTATION: refusedRowUnchanged always true -
    red; forget the check after Undo/Redo - red."""
    got = _js("""(() => {
      const c = (row, col, text) => ({sheetIndex: 0, sheetName: 'S', row, col});
      const put = (dr, row, col, text) => x.draftAfterCommit(dr, c(row, col), x.parseCellInput(text, 'en'), {kind: 'empty'}).draft;
      const sent = put(put(x.EMPTY_DRAFT, 4, 3, '=WEBSERVICE("x")'), 7, 2, '5');
      return [
        x.refusedRowUnchanged(sent, sent, 'S', 4),
        x.refusedRowUnchanged(put(sent, 4, 3, '=1+1'), sent, 'S', 4),
        x.refusedRowUnchanged(put(sent, 4, 5, 'more'), sent, 'S', 4),
        x.refusedRowUnchanged(put(sent, 7, 2, '6'), sent, 'S', 4),
        x.refusedRowUnchanged(x.EMPTY_DRAFT, sent, 'S', 4),
        x.refusedRowUnchanged(sent, sent, 'Other', 4),
      ];
    })()""")
    assert got == [True, False, False, True, False, True]
    editor = _src(EDITOR)
    commit = editor[editor.index("const onCommit = useCallback("):editor.index("const stepHistory = useCallback(")]
    step = editor[editor.index("const stepHistory = useCallback("):editor.index("const onLoaded = useCallback(")]
    assert "dropStaleRefusal(next.draft);" in commit and "dropStaleRefusal(step.value);" in step
    save = editor[editor.index("const save = useCallback("):editor.index("const reload = useCallback(")]
    assert save.index("if (!refusedRowUnchanged(stateRef.current.draft, sent, op.sheet, row)) {") \
        < save.index("refusedRef.current = { sent, sheet: op.sheet, row };") < save.index("setSaveError(t(message.key, message.values));")


def test_the_agent_never_closes_a_code_view_over_unsaved_text():
    """The Code Viewer holds its unsaved text only while it is mounted; it tells the page
    whether it has any (`onDirtyChange`, on mount too), and the agent opening a document
    leaves such a view open in front of the editor. MUTATION: close it whatever it holds -
    red."""
    viewer = _src(ROOT / "web" / "components" / "CodeViewer.tsx")
    assert "onDirtyChange?: (dirty: boolean) => void;" in viewer
    assert "useEffect(() => { onDirtyChangeRef.current?.(isDirty); }, [isDirty]);" in viewer
    src = _src(PAGE)
    ready = src[src.index("else if (data.type === 'document_ready')"):src.index("else if (data.type === 'editor_apply_edit')")]
    assert "setCodeViewerState(prev => (prev.isOpen && !prev.dirty ? { ...prev, isOpen: false } : prev));" in ready
    assert "setCodeViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));" not in ready
    dock = src[src.index("<CodeViewer\n"):]
    dock = dock[:dock.index("/>")]
    assert "onDirtyChange={(dirty) => setCodeViewerState(prev => (prev.dirty === dirty ? prev : { ...prev, dirty }))}" in dock
    assert "onClose={() => setCodeViewerState(prev => ({ ...prev, isOpen: false, dirty: false }))}" in dock


_OPEN_CODE = (
    "const ts = require(process.argv[1]);"
    "const js = ts.transpileModule(process.argv[2], {compilerOptions: {module: ts.ModuleKind.CommonJS,"
    " target: ts.ScriptTarget.ES2019}}).outputText;"
    "const open = new Function(js + '; return openInCodeViewer;')();"
    "process.stdout.write(JSON.stringify(JSON.parse(process.argv[3]).map(c => open(...c))));"
)


def test_opening_the_same_code_file_again_keeps_its_unsaved_flag():
    """The Code Viewer stays mounted for the same open path and reports `dirty` only when it
    changes, so an open that replaces the page's state must carry the flag over, or the next
    document open closes the view over the text. Another file, or a closed view, starts
    clean. MUTATION: `dirty: false` for every open - red; one opener back to a whole-object
    `setCodeViewerState({ ... })` - red."""
    src = _src(PAGE)
    assert src.count("function openInCodeViewer(") == 1
    helper = src[src.index("function openInCodeViewer("):]
    helper = helper[:helper.index("\n}\n") + 2]
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    dirty_a = {"isOpen": True, "filePath": "/work/a.py", "title": "a.py", "dirty": True}
    cases = [
        [dirty_a, "/work/a.py", "a.py"],
        [dirty_a, "/work/b.py", "b.py"],
        [{**dirty_a, "isOpen": False}, "/work/a.py", "a.py"],
        [{"isOpen": True, "filePath": "notes.txt", "dirty": True}, "notes.txt", "notes.txt", "x"],
    ]
    out = subprocess.run(["node", "-e", _OPEN_CODE, str(_TS), helper, json.dumps(cases)],
                         capture_output=True, text=True, check=True, timeout=300).stdout
    got = json.loads(out)
    assert [g["dirty"] for g in got] == [True, False, False, True]
    assert got[1] == {"isOpen": True, "filePath": "/work/b.py", "title": "b.py", "dirty": False}
    assert got[3]["initialContent"] == "x"
    # Every opener goes through it: the workspace list, the agent's code file, a dropped
    # file and the file chip; none replaces the state whole.
    assert "setCodeViewerState({" not in src
    assert src.count("setCodeViewerState(prev => openInCodeViewer(prev, ") == 4
    ready = src[src.index("else if (data.type === 'document_ready')"):src.index("else if (data.type === 'editor_apply_edit')")]
    assert "setCodeViewerState(prev => openInCodeViewer(prev, fp, data.title || fp.split('/').pop() || 'Code'));" in ready
