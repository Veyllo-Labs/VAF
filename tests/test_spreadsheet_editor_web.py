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
  const alphabet = '0123456789.,+-eE/\'= :;TtFfRrUuAaLlSsxyzäöüß€%"日本語ไทย';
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
    return {"kind": "text", "value": v}


def test_to_operation_value_matches_f516_typing():
    """Every value the draft sends is typed by F-516 into exactly the input it came from:
    a text that looks like a formula, a date or starts with ' keeps its ' prefix, plain text
    does not. The fuzz draws are fed to F-516's own Python typing (cross-language oracle).
    MUTATION: drop the ' for a text that starts with = - red."""
    got = _js("['=x', \"'a\", '2026-03-01', 'plain', ''].map(v => x.toOperationValue({kind: 'text', value: v}))")
    assert got == ["'=x", "''a", "'2026-03-01", "plain", "'"]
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
    """Calculated, the errors by cell, or not calculated with the reason; the save stands in
    every case (a notice, never a failed save)."""
    got = _js("""[
      x.recalcNotice({state: 'calculated', reason_code: '', formulas: 3, calculated: 3, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice({state: 'calculated', reason_code: '', formulas: 3, calculated: 3, not_calculated: 1, pending: 0,
                      errors: [{sheet: 'Overview 2026', ref: 'C5', code: '#DIV/0!', written: true}], errors_more: 2}),
      x.recalcNotice({state: 'failed', reason_code: 'busy', formulas: 4, calculated: 0, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice({state: 'off', reason_code: 'off', formulas: 0, calculated: 0, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice({state: 'failed', reason_code: 'brand_new', formulas: 1, calculated: 0, not_calculated: 0, pending: 0, errors: [], errors_more: 0}),
      x.recalcNotice(null),
    ]""")
    assert got[0] == {"lines": [{"key": "recalcCalculated", "values": {"count": 3}}], "warn": False}
    assert got[1]["warn"] is True
    assert got[1]["lines"] == [
        {"key": "recalcErrorsMore", "values": {"cells": "'Overview 2026'!C5 #DIV/0!", "more": 2}},
        {"key": "recalcSomeNotCalculated", "values": {"count": 1}}]
    assert got[2] == {"lines": [{"key": "recalcNotCalculated", "values": {"count": 4},
                                 "reasonKey": "recalc_busy"}], "warn": True}
    assert got[3] == {"lines": [], "warn": False}
    assert got[4]["lines"][0]["reasonKey"] == "recalc_unknown"
    assert got[5] == {"lines": [], "warn": False}


def test_save_failures_are_worded():
    got = _js("[[413, 'too_large'], [429, 'save_in_progress'], [503, 'reader_busy'], [422, 'invalid'],"
              " [422, 'too_large'], [400, 'attachment_without_chat'], [500, 'error']]"
              ".map(([s, c]) => x.saveFailureKey(c, s))")
    assert got == [{"ns": "spreadsheet", "key": "saveTooLarge"},
                   {"ns": "spreadsheet", "key": "saveInProgress"},
                   {"ns": "editorFile", "key": "readerBusySave"},
                   {"ns": "spreadsheet", "key": "invalid"},
                   {"ns": "spreadsheet", "key": "saveWorkbookTooLarge"},
                   {"ns": "spreadsheet", "key": "attachmentWithoutChat"}, None]
    for loc in LOCALES:
        cat = json.loads((MESSAGES / f"{loc}.json").read_bytes())
        for item in got:
            if item:
                assert cat[item["ns"]].get(item["key"]), (loc, item)


# ---- AC 15: the catalogues ----------------------------------------------------------------

_SPREADSHEET_KEYS = ("edit", "editTitle", "save", "saveTitle", "saving", "unsaved", "pendingMark",
                     "cellEditor", "formulaInput", "draftFull", "operationRefused",
                     "saveTooLarge", "saveInProgress", "saveWorkbookTooLarge",
                     "attachmentWithoutChat", "recalcCalculated", "recalcErrors",
                     "recalcErrorsMore", "recalcNotCalculated", "recalcSomeNotCalculated",
                     "recalc_unknown")
_EDITOR_FILE_KEYS = ("copySavedTitle", "copySavedBody", "copySavedAttachment", "dismiss",
                     "loss_charts", "loss_images", "loss_shapes", "loss_macros",
                     "loss_form_controls", "loss_slicers", "loss_external_links",
                     "loss_threaded_comments")
_DELETED = ("loss_formulas", "loss_numbers", "loss_merged_cells", "loss_images_or_charts",
            "loss_formatting", "loss_sheet_names")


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
    assert "historyShortcut(e)" in viewer
    assert "<EditorFileBanner" in editor
    assert "saveEditorFile(`${getApiBase()}/api/file/save-xlsx`" in editor
    assert not re.search(r"onContentChange\s*(\?\.)?\(|onContentChange=", editor)
    assert "onContentChange" not in _src(DOCEDIT)[_src(DOCEDIT).index("<SpreadsheetEditor"):_src(DOCEDIT).index("if (isDocxPath(props.filePath || ''))")]
    assert "session_id: sessionId ?? null" in editor
    # A commit that changes nothing records nothing; Delete empties, keeping the style.
    assert "if (ed.text !== ed.initial) {" in viewer
    assert "if (e.key === 'Delete' || e.key === 'Backspace') {" in viewer
    # A printable key starts an edit; an input method does not.
    assert "e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey && !e.nativeEvent.isComposing" in viewer
    # A click or tap on the selected cell edits it (touch), a double click too.
    assert "editing && !editRef.current && selected && selected.row === row && selected.col === col" in viewer
    assert "onDoubleClick={onGridDoubleClick}" in viewer
    # The cell input and the formula bar: Excel's limit, the edit keys in one handler.
    assert viewer.count("maxLength={CELL_TEXT_MAX}") == 2 and viewer.count("onKeyDown={onEditKeyDown}") == 2
    # The padding only while editing; the viewer's own layout otherwise.
    assert "editable ? EDIT_PADDING : undefined" in viewer
    assert "const EDIT_PADDING = { editRows: 20, editCols: 5 };" in viewer
    # The inline step logic is the pure module's now.
    assert "const anchorOf = useCallback(" not in viewer and "stepSelection(layout, selected, dRow, dCol)" in viewer
    # Every load reports its revision; the first failed load locks the save.
    assert "editingRef.current?.onLoaded(next, res.headers.get('X-VAF-Revision'));" in viewer
    assert "canSave: dirty && !saving && !loadFailed" in editor
    # A refused operation names its cells and selects the first.
    assert "t('operationRefused', { range })" in editor and "setFocus(" in editor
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
