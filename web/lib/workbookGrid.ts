// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * The spreadsheet viewer's pure half: the workbook model's types and everything that turns
 * one page of it into a grid, with no React. The model is the server's
 * (vaf/core/workbook_model.py, served by GET /api/file/xlsx-model); the display text of
 * every cell is rendered there, in the reader's locale, so nothing here formats a number.
 *
 * Everything that comes from the file is untrusted geometry and text:
 * - merges are clipped to the page before anything iterates them, so a merge over the whole
 *   sheet costs at most the page's cells, and all merges together do at most
 *   `MERGE_WORK_PER_CELL` steps per page cell, however many the file has; overlapping merges
 *   never throw (the first wins);
 * - a colour reaches CSS only as `#RRGGBB` (`safeHex`), and only in `color`,
 *   `backgroundColor` and the border colours, never as a shorthand or `url(...)`;
 * - a font name keeps only letters, digits, space, `_` and `-`;
 * - a hyperlink becomes a link only for http, https and mailto (`safeHref`).
 *
 * The types mirror the dataclasses field by field; tests/test_spreadsheet_viewer_web.py
 * fails when the two drift. One field per line, which that guard reads.
 */

// ---- the model (mirror of vaf/core/workbook_model.py) ---------------------------------------

export interface WorkbookWarning {
    id: string;
    code: string;
    message: string;
    severity: 'info' | 'warning';
    sheet: string;
}

export interface SheetInfo {
    index: number;
    name: string;
    state: string;
    kind: 'worksheet' | 'chartsheet';
    max_row: number;
    max_col: number;
    tab_color: string;
}

export interface ColumnInfo {
    index: number;
    letter: string;
    width_px: number;
    hidden: boolean;
}

export interface RowInfo {
    index: number;
    height_px: number;
    hidden: boolean;
}

export interface MergedRange {
    min_row: number;
    min_col: number;
    max_row: number;
    max_col: number;
}

export interface BorderSide {
    style: string;
    color: string;
}

export interface CellModel {
    row: number;
    col: number;
    ref: string;
    kind: 'empty' | 'number' | 'text' | 'bool' | 'date' | 'error';
    value: unknown;
    formula: string;
    display: string;
    display_color: string;
    align: string;
    style: number;
    hyperlink: string;
}

export interface CellStyle {
    bold: boolean;
    italic: boolean;
    underline: string;
    strike: boolean;
    font_name: string;
    font_size_pt: number | null;
    font_color: string;
    fill_color: string;
    align_h: string;
    align_v: string;
    wrap: boolean;
    indent: number;
    border_top: BorderSide | null;
    border_right: BorderSide | null;
    border_bottom: BorderSide | null;
    border_left: BorderSide | null;
    number_format: string;
}

export interface SheetWindow {
    index: number;
    name: string;
    first_row: number;
    first_col: number;
    last_row: number;
    last_col: number;
    max_row: number;
    max_col: number;
    truncated: boolean;
    frozen_rows: number;
    frozen_cols: number;
    show_gridlines: boolean;
    default_col_width_px: number;
    default_row_height_px: number;
    columns: ColumnInfo[];
    rows: RowInfo[];
    merges: MergedRange[];
    cells: CellModel[];
}

/** What a calculated read did (the route asks `calculate=cached`, then `on`): the
 *  framework's `WorkbookCalculation`. */
export interface WorkbookCalculation {
    state: 'calculated' | 'pending' | 'failed' | 'unavailable' | 'off';
    engine: 'container' | 'host' | '';
    reason_code: string;
    formulas: number;
    calculated: number;
    not_calculated: number;
}

export interface WorkbookModel {
    schema_version: number;
    source_format: 'xlsx' | 'xlsm';
    locale: string;
    date1904: boolean;
    active_sheet: number;
    sheets: SheetInfo[];
    sheet: SheetWindow | null;
    styles: CellStyle[];
    warnings: WorkbookWarning[];
    calculation?: WorkbookCalculation | null;
}

// ---- which files and which paths ----------------------------------------------------------

/** An Excel workbook the viewer shows, by its name or path (Windows or POSIX). */
export function isSpreadsheetFile(path: string): boolean {
    return /\.(xlsx|xlsm)$/i.test(path || '');
}

/** The real path of an attached workbook, or null. By the path, not the name: the server saves
 *  a PDF under a workbook's name as `.pdf`. It marks an attachment it could not persist with a
 *  sentence instead of a path, which is not absolute. */
export function spreadsheetPath(doc: { name?: string; path?: unknown }): string | null {
    const path = typeof doc.path === 'string' ? doc.path : '';
    if (!isSpreadsheetFile(path)) return null;
    return /^(\/|[A-Za-z]:[\\/])/.test(path) ? path : null;
}

/** How a page asks for calculated values: `cached` uses a calculation the server already
 *  made for this file and starts none, `on` calculates formulas without a saved value. */
export type CalcMode = 'cached' | 'on';

/** The route of one page of one sheet. `locale` is the reader's UI language: the server
 *  renders numbers and dates in it, and without it every reader would get en-US. */
export function modelUrl(base: string, path: string, sheet: number | null, firstRow: number, locale: string, calculate: CalcMode = 'cached'): string {
    const q = new URLSearchParams({ path, first_row: String(Math.max(1, Math.floor(firstRow) || 1)) });
    if (sheet != null && sheet >= 0) q.set('sheet', String(Math.floor(sheet)));
    if (locale) q.set('locale', locale);
    q.set('calculate', calculate === 'on' ? 'on' : 'cached');
    return `${base}/api/file/xlsx-model?${q.toString()}`;
}

/** One answer of the route, as `fetch` gives it. */
export interface PageAnswer {
    ok: boolean;
    status: number;
    body: unknown;
    headers: { get(name: string): string | null };
}

/** A page in two steps: asked `cached` first, so the grid shows at once; when that answer
 *  says the calculation is `pending`, the same page is asked again with `on`, exactly once,
 *  and its answer replaces the first. `isLatest` is the viewer's latest-only gate: a newer
 *  switch or page drops both answers. `first` is `on` for Try again after a busy server. */
export async function loadPage(fetchPage: (calculate: CalcMode) => Promise<PageAnswer>, isLatest: () => boolean,
                               onAnswer: (answer: PageAnswer, calculate: CalcMode) => void, first: CalcMode = 'cached'): Promise<void> {
    const answer = await fetchPage(first);
    if (!isLatest()) return;
    onAnswer(answer, first);
    const body = answer.body as WorkbookModel | null;
    if (first !== 'cached' || !answer.ok || !body || typeof body !== 'object' || body.calculation?.state !== 'pending') return;
    const calculated = await fetchPage('on');
    if (!isLatest()) return;
    onAnswer(calculated, 'on');
}

/** The least height a workbook card in the Document Viewer gets, however short the panel. */
export const SHEET_CARD_MIN_PX = 320;

/** The height of a workbook card in the Document Viewer: the content area as measured, less
 *  what surrounds the card there (`chromePx`: the area's padding, the name line, the card's
 *  own padding), so a single workbook fills the visible panel with its tabs at the bottom and
 *  follows a resize. At least `SHEET_CARD_MIN_PX`; that least before the first measurement. */
export function sheetCardHeightPx(areaPx: number, chromePx: number): number {
    const area = Number(areaPx);
    if (!(area > 0) || !isFinite(area)) return SHEET_CARD_MIN_PX;
    return Math.max(SHEET_CARD_MIN_PX, Math.floor(area - Math.max(0, Number(chromePx) || 0)));
}

/** The format badge's word: the file's own extension, upper case. */
export function formatBadge(path: string): string {
    return /\.xlsm$/i.test(path || '') ? 'XLSM' : 'XLSX';
}

/** The sheets that get a tab: the visible ones, and the one on screen even when it is
 *  hidden. A very hidden sheet is never offered. */
export function visibleTabs(sheets: SheetInfo[], current: number): SheetInfo[] {
    return (sheets || []).filter(s => s.state === 'visible' || (s.index === current && s.state !== 'veryHidden'));
}

/** A column's letters from its number (1 = A, 27 = AA). */
export function columnLetter(col: number): string {
    let n = Math.max(1, Math.floor(col));
    let out = '';
    while (n > 0) {
        const r = (n - 1) % 26;
        out = String.fromCharCode(65 + r) + out;
        n = Math.floor((n - 1) / 26);
    }
    return out;
}

// ---- the grid ------------------------------------------------------------------------------

/** The merges' whole work in `layoutWindow` is at most this many steps per page cell. */
export const MERGE_WORK_PER_CELL = 4;

/** The height Excel gives a row from its largest font when the file stores none: about
 *  1.3125 times the font size (Calibri 11 pt: 15 pt; 16 pt: 21 pt), in pixels. */
export function autoRowHeightPx(pt: number): number {
    return Math.ceil(pt * 1.3125 * 96 / 72);
}

/** The most rows a sheet's frozen band is ever built from: one page. It bounds the cost (a
 *  file can freeze thousands; 4,000 cost 2.2 s to lay out, every one sticky). What stays
 *  sticky is bounded by height on top of it (`stickyCut`). */
export const FROZEN_ROWS_MAX = 250;

/** How far a frozen band may reach into the grid: rows stay sticky while they fit in this
 *  share of its height, columns in this share of its width. A band taller than that hides
 *  what scrolls under it (250 frozen rows are 5,000 px against a 772 px grid); everything
 *  past it scrolls as ordinary rows and columns, so every cell can be reached. */
export const STICKY_HEIGHT_SHARE = 1 / 3;
export const STICKY_WIDTH_SHARE = 1 / 2;

/** The last frozen line (row or column number, at most `frozen`) that stays sticky: the
 *  frozen lines in order, as long as their sizes together fit in `budgetPx`. 0 when not even
 *  the first fits; `frozen` when the budget is not finite. */
export function stickyCut(lines: GridLine[], frozen: number, budgetPx: number): number {
    if (!(frozen > 0)) return 0;
    if (!Number.isFinite(budgetPx)) return frozen;
    let used = 0;
    let cut = 0;
    for (const line of lines) {
        if (line.index > frozen) break;
        used += line.size;
        if (used > budgetPx) return cut;
        cut = line.index;
    }
    return frozen;
}

function frozenRowsOf(n: number): number {
    return Math.min(FROZEN_ROWS_MAX, Math.max(0, Math.floor(n) || 0));
}

/** The display is at least this large, so a small table still reads as a sheet. */
export const MIN_GRID_COLS = 12;
export const MIN_GRID_ROWS = 40;
/** Empty rows a fill adds at most: the grid's own box decides, this bounds a very tall one. */
export const FILL_ROWS_MAX = 200;

/** Rows from an earlier page of the same sheet that stay on top: its frozen rows, with the
 *  styles of that page (every page's style list is its own). */
export interface FrozenCarry {
    rows: RowInfo[];
    cells: CellModel[];
    merges: MergedRange[];
    frozen_rows: number;
    styles: CellStyle[];
}

export interface GridLine {
    index: number;
    size: number;
    /** The file stores this row's height: it is drawn at exactly that height. */
    fixed?: boolean;
}

export interface MergeAnchor {
    rowSpan: number;
    colSpan: number;
    /** The merge's last row and column as clipped, for the borders of its right and bottom edge. */
    lastRow: number;
    lastCol: number;
    /** A merge split at the frozen columns: its text is laid out over the whole merge
     *  (`textWidthPx`) and each piece shows its part of it, shifted left by the width of the
     *  pieces before it (`textOffsetPx`), so the title reads as one line across the edge. */
    textWidthPx?: number;
    textOffsetPx?: number;
}

/** The merge a drawn piece belongs to, as the workbook has it: its top-left cell (where its
 *  value lives), its last row and column, and whether that top-left cell is on this page
 *  (`own`). A merge split at a freeze edge is drawn as several pieces; they share this. */
export interface LogicalMerge {
    row: number;
    col: number;
    lastRow: number;
    lastCol: number;
    own: boolean;
}

export interface GridLayout {
    rows: GridLine[];
    cols: GridLine[];
    cells: Map<string, CellModel>;
    /** The styles every cell's `style` indexes: the page's own, then the carried page's. */
    styles: CellStyle[];
    anchors: Map<string, MergeAnchor>;
    covered: Set<string>;
    frozenRows: number;
    frozenCols: number;
    /** Each drawn piece of a merge, by its anchor key, to the merge it belongs to. */
    logical: Map<string, LogicalMerge>;
    /** The piece that shows a merge's text, by the key of the merge's top-left cell. */
    leads: Map<string, string>;
}

export function key(row: number, col: number): string {
    return `${row},${col}`;
}

/** An ascending list cut after `edge`: the part up to it and the part past it, each only
 *  when it has entries. */
function splitAt(lines: number[], edge: number): number[][] {
    if (!(edge > 0) || lines[0] > edge || lines[lines.length - 1] <= edge) return [lines];
    const cut = lines.findIndex(v => v > edge);
    return [lines.slice(0, cut), lines.slice(cut)];
}

/** The entries of an ascending list from `lo` to `hi`, found by bisection: a merge costs its
 *  own visible lines, not a pass over the page's. */
function between(sorted: number[], lo: number, hi: number): number[] {
    let a = 0;
    let b = sorted.length;
    while (a < b) {
        const m = (a + b) >> 1;
        if (sorted[m] < lo) a = m + 1; else b = m;
    }
    let end = a;
    while (end < sorted.length && sorted[end] <= hi) end++;
    return sorted.slice(a, end);
}

/** The last row of a sheet, and the columns one page of the route spans (A to CV). */
export const SHEET_MAX_ROW = 1048576;
export const PAGE_COLS = 100;

/** Room to type into, below and to the right of the data, while the grid edits. */
export interface EditPadding {
    editRows?: number;
    editCols?: number;
}

/** The grid's measured box: empty rows and columns are drawn until it is full, as a
 *  spreadsheet program fills its window. */
export interface GridFill {
    heightPx?: number;
    widthPx?: number;
}

/** A measured size of the grid in steps of 20 px, rounded down: every new step lays the
 *  page out again, and the empty grid drawn to it never runs past the real box. */
export function measuredStep(px: number): number {
    const value = Number(px);
    return value > 0 && isFinite(value) ? Math.floor(value / 20) * 20 : 0;
}

/** The room the fill may use in the grid's measured box: its height less the column
 *  letters' row, its width less the row numbers' column at its widest for the rows a fill
 *  can add after `lastRow`, so the cells never run past the edge. */
export function fillBox(box: { h: number; w: number }, lastRow: number, colHeaderPx: number): GridFill {
    const last = Math.min(SHEET_MAX_ROW, Math.max(1, Math.floor(Number(lastRow) || 1)) + FILL_ROWS_MAX);
    return {
        heightPx: Math.max(0, box.h - colHeaderPx),
        widthPx: Math.max(0, box.w - rowHeaderWidthPx(last)),
    };
}

/** The rendered rows and columns of a page (hidden ones left out), the cells by coordinate,
 *  and the merges as anchors with their spans. With a carry, the frozen rows of the sheet's
 *  first page come first, so a frozen header stays on page 2 and later.
 *
 *  `edit` adds empty rows and columns to type into, only where nothing of the sheet can lie
 *  under them: rows on the sheet's last page, columns when every used column is on the
 *  page, and never past row 1,048,576 or the page's hundredth column. A padded cell past
 *  data the page does not show would look empty while it is not. Without `edit` the layout
 *  is the viewer's.
 *
 *  `fill` (the grid's measured box) adds default-sized empty rows and columns while a whole
 *  one still fits its height and width, under the same rule as `edit` (rows only on the
 *  sheet's last page, columns only when every used column is on the page), at most
 *  `FILL_ROWS_MAX` rows and within the same caps; with a box (a measured zero included)
 *  the fixed minimum of `MIN_GRID_ROWS` and `MIN_GRID_COLS` is not drawn. Without `fill`
 *  nothing changes. */
export function layoutWindow(window: SheetWindow, carry?: FrozenCarry | null, styles: CellStyle[] = [],
                             sticky: { rowsPx?: number; colsPx?: number } = {}, edit: EditPadding = {},
                             fill: GridFill = {}): GridLayout {
    const firstCol = window.first_col;
    // A box that was measured, a zero included (a grid under 40 px high has no room for one
    // more row), is not an omitted one.
    const measured = (px: unknown) => px !== undefined && px !== null && Number.isFinite(Number(px));
    const hasFillHeight = measured(fill.heightPx);
    const hasFillWidth = measured(fill.widthPx);
    const fillHeight = hasFillHeight ? Math.max(0, Number(fill.heightPx)) : 0;
    const fillWidth = hasFillWidth ? Math.max(0, Number(fill.widthPx)) : 0;
    // A measured box decides how much empty grid shows: the fixed minimum would overflow a
    // short box and leave a scrollbar on a sheet that fits. It is drawn only without a box.
    let lastCol = Math.max(window.last_col, firstCol + (hasFillWidth ? 1 : MIN_GRID_COLS) - 1);
    let lastRow = Math.max(window.last_row, window.first_row + (hasFillHeight ? 1 : MIN_GRID_ROWS) - 1);
    const editRows = Math.max(0, Math.floor(Number(edit.editRows) || 0));
    const editCols = Math.max(0, Math.floor(Number(edit.editCols) || 0));
    if (editRows > 0 && window.last_row >= window.max_row) {
        lastRow = Math.min(SHEET_MAX_ROW, Math.max(lastRow, window.last_row + editRows));
    }
    if (editCols > 0 && window.max_col <= window.last_col) {
        lastCol = Math.min(firstCol + PAGE_COLS - 1, Math.max(lastCol, window.last_col + editCols));
    }
    const carryRows = carry ? frozenRowsOf(carry.frozen_rows) : 0;
    const useCarry = !!carry && carryRows > 0 && window.first_row > carryRows;

    const colInfo = new Map<number, ColumnInfo>();
    for (const c of window.columns || []) colInfo.set(c.index, c);
    const cols: GridLine[] = [];
    for (let c = firstCol; c <= lastCol; c++) {
        const info = colInfo.get(c);
        if (info?.hidden) continue;
        cols.push({ index: c, size: info ? info.width_px : window.default_col_width_px });
    }
    if (fillWidth > 0 && window.max_col <= window.last_col) {
        const colLimit = firstCol + PAGE_COLS - 1;
        const step = Math.max(1, window.default_col_width_px);
        let width = cols.reduce((sum, c) => sum + c.size, 0);
        // Only whole columns that fit: one that crosses the edge would leave a scrollbar.
        for (let c = lastCol + 1; c <= colLimit && width + step <= fillWidth; c++) {
            cols.push({ index: c, size: window.default_col_width_px });
            width += step;
            lastCol = c;
        }
    }

    const rowInfo = new Map<number, RowInfo>();
    const cells = new Map<string, CellModel>();
    const allStyles = [...(styles || [])];
    // [first, last, merges] per band: the carried frozen rows, then the page itself.
    const bands: Array<[number, number, MergedRange[]]> = [];
    if (useCarry && carry) {
        for (const r of carry.rows || []) if (r.index <= carryRows) rowInfo.set(r.index, r);
        // A carried cell names its style in the carried page's list, which follows the page's own.
        const offset = allStyles.length;
        allStyles.push(...(carry.styles || []));
        for (const cell of carry.cells || []) {
            if (cell.row <= carryRows) cells.set(key(cell.row, cell.col), { ...cell, style: cell.style + offset });
        }
        bands.push([1, carryRows, carry.merges || []]);
    }
    for (const r of window.rows || []) rowInfo.set(r.index, r);
    for (const cell of window.cells || []) cells.set(key(cell.row, cell.col), cell);
    bands.push([window.first_row, lastRow, window.merges || []]);

    // A row without a stored height is as tall as its largest font makes it in Excel, not the
    // sheet's default: the table would grow it anyway, and the frozen rows' sticky offsets
    // must add up what is really drawn.
    const largestPt = new Map<number, number>();
    for (const cell of cells.values()) {
        const pt = allStyles[cell.style]?.font_size_pt;
        if (typeof pt === 'number' && isFinite(pt) && pt > (largestPt.get(cell.row) ?? 0)) largestPt.set(cell.row, Math.min(pt, 409));
    }
    const rows: GridLine[] = [];
    for (const [first, last] of bands) {
        for (let r = first; r <= last; r++) {
            const info = rowInfo.get(r);
            if (info?.hidden) continue;
            const auto = largestPt.has(r) ? autoRowHeightPx(largestPt.get(r) as number) : 0;
            rows.push({ index: r, size: info ? info.height_px : Math.max(window.default_row_height_px, auto), fixed: !!info });
        }
    }

    // The frozen band, bounded by height: rows past the cut scroll as ordinary rows. On a
    // later page the carried rows past it are left out (the first page has them).
    let rowCut = stickyCut(rows, useCarry ? carryRows : frozenRowsOf(window.frozen_rows), sticky.rowsPx ?? Infinity);
    if (useCarry) {
        for (let i = rows.length - 1; i >= 0; i--) if (rows[i].index <= carryRows && rows[i].index > rowCut) rows.splice(i, 1);
        bands[0][1] = rowCut;
    }
    // The fill is counted on the rows that are drawn, after the carried rows past the band
    // are left out; only whole rows that fit are added.
    if (fillHeight > 0 && window.last_row >= window.max_row) {
        const step = Math.max(1, window.default_row_height_px);
        let height = rows.reduce((sum, r) => sum + r.size, 0);
        const rowLimit = Math.min(SHEET_MAX_ROW, lastRow + FILL_ROWS_MAX);
        for (let r = lastRow + 1; r <= rowLimit && height + step <= fillHeight; r++) {
            rows.push({ index: r, size: window.default_row_height_px, fixed: false });
            height += step;
            lastRow = r;
        }
        bands[bands.length - 1][1] = lastRow;
        // On a page without carried rows the fill rows can lie inside the frozen band (a
        // short sheet that freezes more rows than it has): the band is cut again over the
        // rows now drawn, so it never passes its budget. Carried rows were cut above, and
        // the fill lies past them.
        if (!useCarry) rowCut = stickyCut(rows, frozenRowsOf(window.frozen_rows), sticky.rowsPx ?? Infinity);
    }
    const colCut = stickyCut(cols, Math.max(0, window.frozen_cols), sticky.colsPx ?? Infinity);

    const visibleCols = cols.map(c => c.index);
    const anchors = new Map<string, MergeAnchor>();
    const covered = new Set<string>();
    const logical = new Map<string, LogicalMerge>();
    const leads = new Map<string, string>();
    // The merges' whole work (the lines each one spans, the cells it checks and claims) is
    // held to a few times the page's cells. Each merge is clipped and bounded by the page,
    // but many merges that each collide with an earlier one only at their far corner were
    // scanned almost whole before they were refused: 5,000 took 7.2 s. The server refuses
    // such a file early (its package check counts merge areas), but the client does not rely
    // on that. Past the budget the remaining merges are drawn as plain cells.
    let budget = MERGE_WORK_PER_CELL * Math.max(1, rows.length * visibleCols.length);
    const frozenRowEdge = rowCut;
    const frozenColEdge = colCut;
    const colWidth = new Map(cols.map(c => [c.index, c.size] as [number, number]));
    const hit = (r: number, c: number) => {
        const k = key(r, c);
        return covered.has(k) || anchors.has(k);
    };
    bandLoop:
    for (const [first, last, merges] of bands) {
        const bandRows = rows.filter(r => r.index >= first && r.index <= last).map(r => r.index);
        for (const m of merges) {
            budget -= 1;
            if (budget <= 0) break bandLoop;
            // Clip BEFORE iterating: a merge over the whole sheet costs the page's cells.
            const r0 = Math.max(Math.min(m.min_row, m.max_row), first);
            const r1 = Math.min(Math.max(m.min_row, m.max_row), last);
            const c0 = Math.max(Math.min(m.min_col, m.max_col), firstCol);
            const c1 = Math.min(Math.max(m.min_col, m.max_col), lastCol);
            if (!(r0 <= r1 && c0 <= c1)) continue;
            const mRows = between(bandRows, r0, r1);
            const mCols = between(visibleCols, c0, c1);
            budget -= mRows.length + mCols.length;
            if (mRows.length === 0 || mCols.length === 0) continue;
            if (mRows.length === 1 && mCols.length === 1 && m.min_row === m.max_row && m.min_col === m.max_col) continue;
            // A malformed file can overlap merges: the first in list order wins. An earlier
            // merge's anchor is not in `covered`, so it is asked for on its own.
            // The four corners first: a collision there is found without a scan.
            const rEnd = mRows[mRows.length - 1];
            const cEnd = mCols[mCols.length - 1];
            let overlaps = hit(mRows[0], mCols[0]) || hit(mRows[0], cEnd) || hit(rEnd, mCols[0]) || hit(rEnd, cEnd);
            const area = mRows.length * mCols.length;
            if (!overlaps && budget < 2 * area) break bandLoop;
            for (let i = 0; !overlaps && i < mRows.length; i++) {
                for (let j = 0; j < mCols.length; j++) {
                    budget -= 1;
                    if (hit(mRows[i], mCols[j])) { overlaps = true; break; }
                }
            }
            if (overlaps) continue;
            budget -= area;
            for (const r of mRows) for (const c of mCols) covered.add(key(r, c));
            const realTop = Math.min(m.min_row, m.max_row);
            const realLeft = Math.min(m.min_col, m.max_col);
            const ownContent = realTop >= first && realLeft >= firstCol;
            const merge: LogicalMerge = {
                row: realTop, col: realLeft, lastRow: Math.max(m.min_row, m.max_row),
                lastCol: Math.max(m.min_col, m.max_col), own: ownContent,
            };
            const top = ownContent ? cells.get(key(realTop, realLeft)) : undefined;
            // A merge that crosses a freeze edge is drawn as one piece on each side of it:
            // the frozen piece stays put with the rest of the frozen band, the other scrolls.
            // As one cell it could stay put on neither axis, and what scrolled under the band
            // showed through the hole it left there.
            const rowPieces = splitAt(mRows, frozenRowEdge);
            const colPieces = splitAt(mCols, frozenColEdge);
            const widthOf = (lines: number[]) => lines.reduce((sum, c) => sum + (colWidth.get(c) ?? 0), 0);
            const fullWidth = colPieces.length > 1 ? widthOf(mCols) : 0;
            let offset = 0;
            rowPieces.forEach((pr, i) => colPieces.forEach((pc, j) => {
                const anchorKey = key(pr[0], pc[0]);
                covered.delete(anchorKey);
                // The first row of pieces carries the text: across the column edge it runs on.
                const lead = i === 0 && (j === 0 || fullWidth > 0);
                const anchor: MergeAnchor = {
                    rowSpan: pr.length,
                    colSpan: pc.length,
                    lastRow: pr[pr.length - 1],
                    lastCol: pc[pc.length - 1],
                };
                if (fullWidth > 0 && i === 0) {
                    anchor.textWidthPx = fullWidth;
                    anchor.textOffsetPx = offset;
                    offset += widthOf(pc);
                }
                anchors.set(anchorKey, anchor);
                logical.set(anchorKey, merge);
                if (i === 0 && j === 0) leads.set(key(realTop, realLeft), anchorKey);
                if (lead && ownContent) {
                    // The content is the real top-left cell's, drawn at the first visible cell.
                    if (top && anchorKey !== key(realTop, realLeft)) cells.set(anchorKey, { ...top, row: pr[0], col: pc[0] });
                } else if (top) {
                    // The other pieces carry the merge's fill and borders, not its text.
                    cells.set(anchorKey, { ...top, row: pr[0], col: pc[0], kind: 'empty', value: null, formula: '', display: '', hyperlink: '' });
                } else {
                    cells.delete(anchorKey);
                }
            }));
        }
    }

    return { rows, cols, cells, styles: allStyles, anchors, covered, frozenRows: rowCut, frozenCols: colCut, logical, leads };
}

/** The frozen rows of a page, kept for the later pages of the same sheet. */
export function frozenCarry(window: SheetWindow, styles: CellStyle[]): FrozenCarry | null {
    const n = frozenRowsOf(window.frozen_rows);
    if (!(n > 0) || window.first_row !== 1) return null;
    return {
        frozen_rows: n,
        styles: styles || [],
        rows: (window.rows || []).filter(r => r.index <= n),
        cells: (window.cells || []).filter(c => c.row <= n),
        merges: (window.merges || []).filter(m => Math.min(m.min_row, m.max_row) <= n),
    };
}

/** The sticky offsets of the frozen rows (`top`) and columns (`left`), cumulative from the
 *  headers. */
export function frozenOffsets(layout: GridLayout, colHeaderPx: number, rowHeaderPx: number): {
    top: Map<number, number>; left: Map<number, number>;
} {
    const top = new Map<number, number>();
    const left = new Map<number, number>();
    let y = colHeaderPx;
    for (const r of layout.rows) {
        if (r.index > layout.frozenRows) break;
        top.set(r.index, y);
        y += r.size;
    }
    let x = rowHeaderPx;
    for (const c of layout.cols) {
        if (c.index > layout.frozenCols) break;
        left.set(c.index, x);
        x += c.size;
    }
    return { top, left };
}

/** The row-number column's width for the largest row number on screen. */
export function rowHeaderWidthPx(lastRow: number): number {
    const digits = String(Math.max(1, Math.floor(lastRow || 1))).length;
    return Math.max(32, digits * 8 + 16);
}

// ---- styles to CSS -------------------------------------------------------------------------

const HEX = /^#[0-9A-Fa-f]{6}$/;

/** A colour from the file, or undefined: only `#RRGGBB` reaches CSS. */
export function safeHex(color: unknown): string | undefined {
    return typeof color === 'string' && HEX.test(color) ? color : undefined;
}

/** Every key `cellCss` may produce. */
export const CELL_CSS_KEYS = [
    'fontWeight', 'fontStyle', 'textDecoration', 'fontSize', 'fontFamily', 'color',
    'backgroundColor', 'textAlign', 'verticalAlign', 'whiteSpace', 'paddingLeft',
    'borderTopStyle', 'borderTopWidth', 'borderTopColor',
    'borderRightStyle', 'borderRightWidth', 'borderRightColor',
    'borderBottomStyle', 'borderBottomWidth', 'borderBottomColor',
    'borderLeftStyle', 'borderLeftWidth', 'borderLeftColor',
] as const;

export type CellCss = Partial<Record<(typeof CELL_CSS_KEYS)[number], string>>;

export const FONT_FALLBACK = 'Calibri, Carlito, Arial, sans-serif';

/** Excel's border styles as CSS: width, style, colour (an empty colour is black). */
export function borderCss(side: BorderSide | null | undefined): { width: string; style: string; color: string } | null {
    if (!side || typeof side !== 'object') return null;
    const map: Record<string, [string, string]> = {
        thin: ['1px', 'solid'],
        hair: ['1px', 'dotted'],
        medium: ['2px', 'solid'],
        thick: ['3px', 'solid'],
        dashed: ['1px', 'dashed'],
        mediumDashed: ['2px', 'dashed'],
        dotted: ['1px', 'dotted'],
        double: ['3px', 'double'],
        dashDot: ['1px', 'dashed'],
        dashDotDot: ['1px', 'dashed'],
        slantDashDot: ['2px', 'dashed'],
        mediumDashDot: ['2px', 'dashed'],
        mediumDashDotDot: ['2px', 'dashed'],
    };
    const style = typeof side.style === 'string' ? side.style : '';
    if (!Object.prototype.hasOwnProperty.call(map, style)) return null;
    const [width, css] = map[style];
    return { width, style: css, color: safeHex(side.color) ?? '#000000' };
}

const H_ALIGN: Record<string, string> = {
    left: 'left', right: 'right', center: 'center', centerContinuous: 'center',
    justify: 'justify', distributed: 'justify', fill: 'left', general: 'left',
};
const V_ALIGN: Record<string, string> = {
    top: 'top', center: 'middle', bottom: 'bottom', justify: 'middle', distributed: 'middle',
};

function own(map: Record<string, string>, k: unknown): string | undefined {
    return typeof k === 'string' && Object.prototype.hasOwnProperty.call(map, k) ? map[k] : undefined;
}

/** A cell's CSS from its style. Only the keys in `CELL_CSS_KEYS`, every colour checked. */
export function cellCss(cell: CellModel | null | undefined, style: CellStyle | null | undefined): CellCss {
    const css: CellCss = {};
    const s = style && typeof style === 'object' ? style : null;
    if (s?.bold) css.fontWeight = '700';
    if (s?.italic) css.fontStyle = 'italic';
    const deco: string[] = [];
    if (s && typeof s.underline === 'string' && s.underline !== 'none' && s.underline !== '') {
        deco.push(s.underline === 'double' || s.underline === 'doubleAccounting' ? 'underline double' : 'underline');
    }
    if (s?.strike) deco.push('line-through');
    if (deco.length) css.textDecoration = deco.join(' ');
    const pt = s && typeof s.font_size_pt === 'number' && isFinite(s.font_size_pt) && s.font_size_pt > 0
        ? Math.min(s.font_size_pt, 409) : 11;
    css.fontSize = `${Math.round(pt * 96 / 72 * 100) / 100}px`;
    const name = s && typeof s.font_name === 'string' ? s.font_name.replace(/[^A-Za-z0-9 _-]/g, '').trim().slice(0, 64) : '';
    css.fontFamily = name ? `${name}, ${FONT_FALLBACK}` : FONT_FALLBACK;
    const color = safeHex(cell?.display_color) ?? safeHex(s?.font_color);
    if (color) css.color = color;
    const fill = safeHex(s?.fill_color);
    if (fill) css.backgroundColor = fill;
    const align = own(H_ALIGN, cell?.align) ?? own(H_ALIGN, s?.align_h);
    if (align) css.textAlign = align;
    css.verticalAlign = own(V_ALIGN, s?.align_v) ?? 'bottom';
    css.whiteSpace = s?.wrap ? 'normal' : 'nowrap';
    const indent = s && typeof s.indent === 'number' && isFinite(s.indent) ? Math.max(0, Math.min(s.indent, 250)) : 0;
    if (indent > 0) css.paddingLeft = `${indent * 9 + 3}px`;
    const sides: Array<['Top' | 'Right' | 'Bottom' | 'Left', BorderSide | null | undefined]> = [
        ['Top', s?.border_top], ['Right', s?.border_right], ['Bottom', s?.border_bottom], ['Left', s?.border_left],
    ];
    for (const [side, value] of sides) {
        const b = borderCss(value);
        if (!b) continue;
        css[`border${side}Style`] = b.style;
        css[`border${side}Width`] = b.width;
        css[`border${side}Color`] = b.color;
    }
    return css;
}

/** How many pixels a cell's text may run into the empty cells on its right, as Excel lets a
 *  left-aligned text that does not wrap. 0 when it clips: numbers never spill (Excel's `###`
 *  is not drawn), right and centred text do not spill here. */
export function spillPx(cell: CellModel | undefined, style: CellStyle | undefined, layout: GridLayout): number {
    if (!cell || cell.kind !== 'text' || !cell.display) return 0;
    if (style?.wrap) return 0;
    const align = cell.align || style?.align_h || 'general';
    if (align !== 'left' && align !== 'general') return 0;
    if (layout.anchors.has(key(cell.row, cell.col))) return 0;
    const at = layout.cols.findIndex(c => c.index === cell.col);
    if (at < 0) return 0;
    let px = 0;
    for (let i = at + 1; i < layout.cols.length; i++) {
        const k = key(cell.row, layout.cols[i].index);
        if (layout.covered.has(k) || layout.anchors.has(k)) break;
        const next = layout.cells.get(k);
        if (next && next.display !== '' && next.kind !== 'empty') break;
        px += layout.cols[i].size;
    }
    return px;
}

// ---- the links and the paging (the formula bar's text: web/lib/workbookEdit.ts barText) -------

const SAFE_SCHEMES = new Set(['http:', 'https:', 'mailto:']);

/** A hyperlink's target when it is a web or mail link, else null (the cell shows its text).
 *  Read with the WHATWG parser the browser applies to `href`; a place in the workbook
 *  (`#Sheet!A1`) has no scheme and stays text. */
export function safeHref(target: unknown): string | null {
    if (typeof target !== 'string' || target === '') return null;
    let parsed: URL;
    try {
        parsed = new URL(target);
    } catch {
        return null;
    }
    return SAFE_SCHEMES.has(parsed.protocol) ? target : null;
}

/** The most a cell puts into the chat. A cell holds up to 32,767 characters, and the chip
 *  shows 30 of them: text from the file the reader never saw must not ride into the
 *  model's context at full length under one click. The names around it are capped as well:
 *  a sheet name (Excel allows 31 characters, a file can hold any number) and a file name. */
export const REFERENCE_TEXT_MAX = 2000;
export const REFERENCE_SHEET_MAX = 100;
export const REFERENCE_FILE_MAX = 255;

/** At most `max` code points of `text`, then `…`. Cut by code point, never inside a
 *  surrogate pair: a lone surrogate in the chat makes the request's JSON encoding fail. */
export function capText(text: string, max: number): string {
    const points = Array.from(text);
    return points.length > max ? `${points.slice(0, max).join('')}…` : text;
}

/** `text` with every lone surrogate replaced by U+FFFD (what `toWellFormed` does where the
 *  engine has it): a lone surrogate from the file would fail the chat request's encoding. */
export function wellFormed(text: string): string {
    const native = (text as unknown as { toWellFormed?: () => string }).toWellFormed;
    if (typeof native === 'function') return native.call(text);
    let out = '';
    for (let i = 0; i < text.length; i++) {
        const unit = text.charCodeAt(i);
        if (unit >= 0xd800 && unit <= 0xdbff) {
            const next = text.charCodeAt(i + 1);
            if (next >= 0xdc00 && next <= 0xdfff) { out += text[i] + text[i + 1]; i++; continue; }
            out += '\uFFFD';
        } else if (unit >= 0xdc00 && unit <= 0xdfff) {
            out += '\uFFFD';
        } else {
            out += text[i];
        }
    }
    return out;
}

/** A cell as a reference and its content, for the chat, in Excel's form for a cell of a
 *  named workbook: `'[cash-book.xlsx]Overview 2026'!B5: 1,798.25 €`, with the formula after
 *  it when there is one, so two attached workbooks are told apart. A plain sheet name alone
 *  stays bare, anything else is quoted (a form Excel reads back). Every part is capped
 *  (`REFERENCE_SHEET_MAX`, `REFERENCE_FILE_MAX`, `REFERENCE_TEXT_MAX`) and the result is
 *  well formed. */
export function cellReferenceText(sheet: string, ref: string, cell: CellModel | null | undefined, file?: string): string {
    const sheetName = capText(sheet, REFERENCE_SHEET_MAX);
    const fileName = file ? capText(file, REFERENCE_FILE_MAX) : '';
    const plain = (fileName ? `[${fileName}]` : '') + sheetName;
    const name = /^[A-Za-z_][A-Za-z0-9_.]*$/.test(sheetName) && !fileName ? sheetName : `'${plain.replace(/'/g, "''")}'`;
    const shown = cell?.display ?? '';
    const formula = cell?.formula ? ` (${cell.formula})` : '';
    return wellFormed(`${name}!${ref}: ${capText(`${shown}${formula}`, REFERENCE_TEXT_MAX)}`);
}

/** The height a cell's content is clipped to, or undefined where the row may grow. Only a
 *  row that must keep its height is clipped: one whose height the file stores (Excel clips
 *  there too) and a frozen row, whose height the sticky offsets add up. Any other row grows
 *  with wrapped text, as Excel's auto height does. */
export function rowClip(layout: GridLayout, firstRow: number, lastRow: number): number | undefined {
    // The rows are in ascending order: bisect to the first one, then walk only the span. A
    // walk over every row for every cell cost O(rows x cells).
    const rows = layout.rows;
    let a = 0;
    let b = rows.length;
    while (a < b) {
        const m = (a + b) >> 1;
        if (rows[m].index < firstRow) a = m + 1; else b = m;
    }
    let height = 0;
    for (let i = a; i < rows.length && rows[i].index <= lastRow; i++) {
        const line = rows[i];
        if (!line.fixed && line.index > layout.frozenRows) return undefined;
        height += line.size;
    }
    return height;
}

/** The selection to keep on a new page: the same cell when it is drawn, the merge it now
 *  lies in when a merge covers it, otherwise the page's first cell. */
export function validSelection(layout: GridLayout, sel: { row: number; col: number } | null): { row: number; col: number } | null {
    if (!sel) return firstCell(layout);
    const rowDrawn = layout.rows.some(r => r.index === sel.row);
    const colDrawn = layout.cols.some(c => c.index === sel.col);
    if (!rowDrawn || !colDrawn) return firstCell(layout);
    if (!layout.covered.has(key(sel.row, sel.col))) return sel;
    for (const [k, a] of layout.anchors) {
        const [ar, ac] = k.split(',').map(Number);
        if (sel.row >= ar && sel.row <= a.lastRow && sel.col >= ac && sel.col <= a.lastCol) return { row: ar, col: ac };
    }
    return firstCell(layout);
}

/** The merge a covered coordinate belongs to, as its anchor; the coordinate itself otherwise. */
export function anchorOf(layout: GridLayout, row: number, col: number): { row: number; col: number } {
    if (!layout.covered.has(key(row, col))) return { row, col };
    for (const [k, a] of layout.anchors) {
        const [ar, ac] = k.split(',').map(Number);
        if (row >= ar && row <= a.lastRow && col >= ac && col <= a.lastCol) return { row: ar, col: ac };
    }
    return { row, col };
}

/** The merge a drawn cell belongs to as the workbook has it, or null for a cell outside
 *  any merge: a piece split at a freeze edge answers the whole merge. */
export function logicalMergeOf(layout: GridLayout, row: number, col: number): LogicalMerge | null {
    const piece = anchorOf(layout, row, col);
    return layout.logical.get(key(piece.row, piece.col)) ?? null;
}

/** The cell an edit of a drawn cell writes to: a merge's top-left cell, wherever its drawn
 *  piece is (`own` false when that cell is not on this page), the cell itself otherwise. */
export function editTarget(layout: GridLayout, row: number, col: number): { row: number; col: number; own: boolean } {
    const merge = logicalMergeOf(layout, row, col);
    if (merge) return { row: merge.row, col: merge.col, own: merge.own };
    const piece = anchorOf(layout, row, col);
    return { row: piece.row, col: piece.col, own: true };
}

/** Whether an open edit stays open on a new layout (another page, a reload, a resize that
 *  moves the freeze edge): the drawn cell its input lies over is still drawn on the edit's
 *  sheet, not covered by a merge, and an edit there still writes the edit's own cell. When it
 *  is not, the caller commits what was typed to that cell instead of dropping it. */
export function editSurvives(layout: GridLayout, sheetIndex: number,
                             edit: { row: number; col: number; target: { sheetIndex: number; row: number; col: number } }): boolean {
    if (sheetIndex !== edit.target.sheetIndex) return false;
    if (!layout.rows.some(r => r.index === edit.row) || !layout.cols.some(c => c.index === edit.col)) return false;
    if (layout.covered.has(key(edit.row, edit.col))) return false;
    const target = editTarget(layout, edit.row, edit.col);
    return target.own && target.row === edit.target.row && target.col === edit.target.col;
}

/** The drawn pieces that show a cell's text, by the key of the cell: a merge split at the
 *  frozen columns shows its text across the pieces of its first row (each its own part of
 *  it), so an unsaved edit of the merge shows in all of them; any other merge in its lead
 *  piece; a plain cell in itself (not listed). */
export function textPieces(layout: GridLayout): Map<string, string[]> {
    const pieces = new Map<string, string[]>();
    for (const [cellKey, lead] of layout.leads) pieces.set(cellKey, [lead]);
    for (const [pieceKey, merge] of layout.logical) {
        const cellKey = key(merge.row, merge.col);
        const list = pieces.get(cellKey);
        if (!list || list.includes(pieceKey) || !layout.anchors.get(pieceKey)?.textWidthPx) continue;
        list.push(pieceKey);
    }
    return pieces;
}

/** The drawn line next to `from` in the direction `d` (+1 or -1), or `from`'s own drawn
 *  neighbour at the edge: the lines are ascending, and `from` need not be drawn. */
function nextLine(lines: number[], from: number, d: number, current: number): number {
    if (d > 0) {
        for (const v of lines) if (v > from) return v;
    } else {
        for (let i = lines.length - 1; i >= 0; i--) if (lines[i] < from) return lines[i];
    }
    return current;
}

/** One step of the selection: the arrows and Enter, which move as Excel moves. A step
 *  leaves a merge whole, on the side it is taken to, a merge split at a freeze edge too;
 *  it stays within the drawn rows and columns; it lands on a merge's anchor. Without a
 *  selection it starts on the first cell. */
export function stepSelection(layout: GridLayout, selected: { row: number; col: number } | null,
                              dRow: number, dCol: number): { row: number; col: number } | null {
    const rowIds = layout.rows.map(r => r.index);
    const colIds = layout.cols.map(c => c.index);
    if (!rowIds.length || !colIds.length) return null;
    if (!selected) return { row: rowIds[0], col: colIds[0] };
    const merge = logicalMergeOf(layout, selected.row, selected.col);
    const piece = layout.anchors.get(key(selected.row, selected.col));
    const top = merge ? merge.row : selected.row;
    const left = merge ? merge.col : selected.col;
    const bottom = merge ? merge.lastRow : piece ? piece.lastRow : selected.row;
    const right = merge ? merge.lastCol : piece ? piece.lastCol : selected.col;
    const row = dRow > 0 ? nextLine(rowIds, bottom, 1, selected.row)
        : dRow < 0 ? nextLine(rowIds, top, -1, selected.row) : selected.row;
    const col = dCol > 0 ? nextLine(colIds, right, 1, selected.col)
        : dCol < 0 ? nextLine(colIds, left, -1, selected.col) : selected.col;
    return anchorOf(layout, row, col);
}

/** The first cell of a page that is drawn: where the selection starts, as A1 in Excel. It is
 *  never covered by a merge: a merge's anchor is always its own first drawn cell. */
export function firstCell(layout: GridLayout): { row: number; col: number } | null {
    return layout.rows.length && layout.cols.length ? { row: layout.rows[0].index, col: layout.cols[0].index } : null;
}

/** Where the previous and the next page of a sheet start; null where there is none.
 *  `pageRows` is the server's page size (the route's `X-VAF-Page-Rows` header). */
export function pageLinks(window: SheetWindow, pageRows: number): { prev: number | null; next: number | null } {
    const size = pageRows > 0 ? pageRows : Math.max(1, window.last_row - window.first_row + 1);
    return {
        prev: window.first_row > 1 ? Math.max(1, window.first_row - size) : null,
        next: window.last_row < window.max_row ? window.last_row + 1 : null,
    };
}

/** The warnings the viewer explains, one note per code present, in a stable order. */
export const WARNING_CODES = [
    'charts', 'images', 'shapes', 'macros', 'form_controls', 'slicers', 'external_links',
    'threaded_comments', 'conditional_formatting', 'chartsheet', 'no_cached_values',
    'unknown_locale',
] as const;

export function warningCodes(warnings: WorkbookWarning[] | undefined): string[] {
    const present = new Set((warnings || []).map(w => w && w.code));
    return WARNING_CODES.filter(c => present.has(c));
}

/** The catalogue key (`spreadsheet.*`) for each reason code of `vaf.RECALC_REASON_CODES`,
 *  worded for a view: what happened, and that Excel or LibreOffice shows the values when the
 *  file is opened. Not the editor's words (`RECALC_REASON_KEYS`), which advise the next
 *  save. A guard test fails when the framework gains a code this table does not word. */
export const CALC_VIEW_REASON_KEYS: Record<string, string> = {
    unavailable: 'calcView_unavailable',
    no_container: 'calcView_no_container',
    no_soffice: 'calcView_no_soffice',
    off: 'calcView_off',
    skipped: 'calcView_skipped',
    busy: 'calcView_busy',
    no_time: 'calcView_no_time',
    timeout: 'calcView_timeout',
    not_started: 'calcView_not_started',
    no_result: 'calcView_no_result',
    too_large: 'calcView_too_large',
    unreadable_result: 'calcView_unreadable_result',
    unreadable_file: 'calcView_unreadable_file',
    too_complex: 'calcView_too_complex',
    refused_copy: 'calcView_refused_copy',
};

/** One line under the grid about the calculated values. `reason` is the catalogue key of
 *  the failure's words; `retry` offers Try again (a moment later the server may have room);
 *  `busy` shows a spinner while the values are being calculated. */
export interface CalcNote {
    key: 'calc_pending' | 'calc_done' | 'calc_partial' | 'calc_failed';
    reason?: string;
    retry?: boolean;
    busy?: boolean;
}

/** What the footer says about the calculated values; empty when the page asked for none or
 *  nothing was missing. `failed`: the last request failed (the calculated follow-up, or a
 *  switch that kept this page): then no line says a calculation is running, and no Try
 *  again of its own competes with the failure's, which asks for what failed. */
export function calcNotes(model: WorkbookModel | null | undefined, failed = false): CalcNote[] {
    const calc = model?.calculation;
    if (!calc || typeof calc !== 'object') return [];
    if (calc.state === 'pending') return failed ? [] : [{ key: 'calc_pending', busy: true }];
    if (calc.state === 'calculated') {
        const left = (model?.warnings || []).some(w => w && w.code === 'no_cached_values');
        return [{ key: left ? 'calc_partial' : 'calc_done' }];
    }
    const code = typeof calc.reason_code === 'string' ? calc.reason_code : '';
    return [{
        key: 'calc_failed',
        reason: Object.prototype.hasOwnProperty.call(CALC_VIEW_REASON_KEYS, code) ? CALC_VIEW_REASON_KEYS[code] : 'calcView_no_result',
        retry: !failed && (code === 'busy' || code === 'no_time'),
    }];
}

/** The key of a failed page request. The second, calculating request of a page that is
 *  already on screen failed: the values shown are the file's own, and the line says the
 *  calculation failed rather than that the workbook could not be read. No access and not
 *  found stay as they are (they hand the document back to its caller). */
export function failureKey(code: unknown, status: number, calculate: CalcMode, shown: boolean): string {
    const key = errorKey(code, status);
    if (calculate === 'on' && shown && key !== 'forbidden' && key !== 'notFound') return 'calcRequestFailed';
    return key;
}

/** The refusal codes the route answers with, mapped to the viewer's message keys. Anything
 *  else is the generic error. */
export function errorKey(code: unknown, status: number): string {
    switch (code) {
        case 'reader_busy': return 'readerBusy';
        case 'reader_unavailable': return 'readerUnavailable';
        case 'not_installed': return 'notInstalled';
        case 'invalid': return 'invalid';
        case 'xls': return 'oldFormat';
        case 'encrypted': return 'encrypted';
        case 'too_large':
        case 'too_many_cells': return 'tooLarge';
        case 'no_sheet': return 'noSheet';
        default:
            if (status === 403) return 'forbidden';
            if (status === 404) return 'notFound';
            return 'error';
    }
}
