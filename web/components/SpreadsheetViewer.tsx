'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * The spreadsheet viewer: an Excel workbook shown the way Excel shows it, read-only. Sheet
 * tabs, a formula bar, fills, fonts, number formats, column widths, merged cells, frozen
 * panes, row and column headers, a download button and full screen.
 *
 * The model comes from GET /api/file/xlsx-model, one page of one sheet at a time, with the
 * display text already rendered in the reader's language (`useLocale()`); a locale tag in
 * a number format wins there. Everything that turns the model into a grid is pure and
 * tested on its own in web/lib/workbookGrid.ts; this file only draws it.
 *
 * - `variant="dock"`: the viewer is the whole right-hand panel, with the dark header.
 * - `variant="embedded"`: inside a Document Viewer card, which already shows the name and
 *   owns Close; a one-line toolbar carries the badge, Download and Full screen.
 *
 * The paper (formula bar, grid, tabs) is a document and stays light in dark mode
 * (`vaf-doc-paper`); cell colours are the file's own.
 */

import React, { memo, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocale, useTranslations } from 'next-intl';
import { Check, ChevronLeft, ChevronRight, Download, FileSpreadsheet, Loader2, Maximize2, MessageSquarePlus, Minimize2, X } from 'lucide-react';
import { cn, getApiBase } from '@/lib/utils';
import { latestGate } from '@/lib/latestOnly';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import {
    type CellModel,
    type CellStyle,
    type FrozenCarry,
    type GridLayout,
    type WorkbookModel,
    FONT_FALLBACK,
    cellCss,
    cellReferenceText,
    columnLetter,
    errorKey,
    formatBadge,
    formulaBarText,
    frozenCarry,
    frozenOffsets,
    key,
    layoutWindow,
    modelUrl,
    pageLinks,
    rowClip,
    rowHeaderWidthPx,
    safeHex,
    safeHref,
    spillPx,
    STICKY_HEIGHT_SHARE,
    STICKY_WIDTH_SHARE,
    validSelection,
    visibleTabs,
    warningCodes,
} from '@/lib/workbookGrid';

export { isSpreadsheetFile } from '@/lib/workbookGrid';

export type SpreadsheetViewerProps = {
    filePath: string;
    title?: string;
    variant: 'dock' | 'embedded';
    onClose?: () => void;
    /** The page's one binary download lane (the desktop window's native Save, else a blob). */
    onDownload: (path: string, name: string) => void;
    /** Bumped when the file changed on disk (the agent rewrote it): the page loads again. */
    reloadKey?: number;
    /** The viewer may not read this file (403) or it is gone (404), so the caller can show
     *  what it has instead (the Document Viewer: the attachment's text, as before). */
    onUnavailable?: () => void;
    /** Adds the selected cell (its reference and what it shows) to the chat, read-only: the
     *  Document Viewer's "select, then attach" for a workbook. */
    onInsertCell?: (text: string) => void;
};

const COL_HEADER_PX = 20;
const GRIDLINE = '#e2e2e2';
const HEADER_BG = '#f3f3f3';
const HEADER_FG = '#555555';
const HEADER_LINE = '#d0d0d0';
const FREEZE_LINE = '#9a9a9a';
const SELECT = '#217346';
const SELECTED_HEADER_BG = '#d8eadf';
/** What `.vaf-xl-grid td` in globals.css already says; such a value is not repeated inline. */
const DEFAULT_CELL_CSS: Array<[string, string]> = [
    ['fontFamily', FONT_FALLBACK], ['fontSize', '14.67px'], ['verticalAlign', 'bottom'],
    ['whiteSpace', 'nowrap'], ['textAlign', 'left'],
];

let measureContext: CanvasRenderingContext2D | null | undefined;

/** The width of `text` in `font`, from the browser's own text metrics, before any layout;
 *  null where there is no canvas. */
function textWidth(text: string, font: string): number | null {
    if (measureContext === undefined) {
        try {
            measureContext = document.createElement('canvas').getContext('2d');
        } catch {
            measureContext = null;
        }
    }
    if (!measureContext) return null;
    measureContext.font = font;
    return measureContext.measureText(text).width;
}

/** A number or date wider than its column shows as a row of #, as in Excel, never cut in
 *  half. Decided from the text metrics before layout: measuring the laid-out cells and
 *  marking them made a dense page lay itself out twice (7.9 s against 3.1 s measured).
 *  Where Calibri and Carlito are missing, Excel's widths decide (the fallback's scaled to
 *  Calibri's digits), and a number that fits there but not in the wider fallback is drawn
 *  narrowed to the column (`squeeze`), never overflowing it. */
export function fitNumber(text: string, css: React.CSSProperties, widthPx: number): { text: string; squeeze?: number; roomPx?: number } {
    const font = `${css.fontStyle || 'normal'} ${css.fontWeight || '400'} ${css.fontSize || '14.67px'} ${css.fontFamily || FONT_FALLBACK}`;
    const room = widthPx - 6 - (typeof css.paddingLeft === 'string' ? parseFloat(css.paddingLeft) - 3 || 0 : 0);
    const measured = textWidth(text, font);
    if (measured === null || measured <= room) return { text };
    if (measured * metricScale() <= room) return { text, squeeze: Math.max(0.5, room / measured), roomPx: room };
    const hash = textWidth('#', font) || 8;
    return { text: '#'.repeat(Math.max(1, Math.floor(room / hash))) };
}

let metricScaleValue: number | undefined;

/** 1 where Calibri or its metric twin Carlito is installed. Elsewhere the fallback (Arial)
 *  is wider, and a number that fits in Excel would turn into ####: its widths are scaled
 *  to Calibri's digit width (7 px at 11 pt). */
function metricScale(): number {
    if (metricScaleValue !== undefined) return metricScaleValue;
    const sample = '0123456789,.';
    const plain = textWidth(sample, '14.67px monospace');
    const has = (family: string) => {
        const w = textWidth(sample, `14.67px ${family}, monospace`);
        return w !== null && plain !== null && Math.abs(w - plain) > 0.5;
    };
    if (plain === null || has('Calibri') || has('Carlito')) {
        metricScaleValue = 1;
    } else {
        const digits = textWidth('0000000000', `14.67px ${FONT_FALLBACK}`);
        metricScaleValue = digits && digits > 70 ? 70 / digits : 1;
    }
    return metricScaleValue;
}

type Selected = { row: number; col: number } | null;
type Failure = { key: string } | null;

type RowProps = {
    row: { index: number; size: number };
    layout: GridLayout;
    styles: CellStyle[];
    gridlines: boolean;
    top: number | undefined;
    left: Map<number, number>;
    lastFrozenRow: boolean;
    lastFrozenCol: number;
    rowHeaderPx: number;
    selectedCol: number;
    /** The id prefix of the grid's cells, for the selected cell's `aria-activedescendant`. */
    gridId: string;
};

function shadow(parts: Array<string | false>): string | undefined {
    const list = parts.filter(Boolean) as string[];
    return list.length ? list.join(', ') : undefined;
}

/** One row of the grid. Memoised: a click re-renders only the rows whose selection changed. */
const GridRow = memo(function GridRow({
    row, layout, styles, gridlines, top, left, lastFrozenRow, lastFrozenCol, rowHeaderPx, selectedCol, gridId,
}: RowProps) {
    const r = row.index;
    const frozenRow = top !== undefined;
    const tds: React.ReactNode[] = [];
    for (const col of layout.cols) {
        const c = col.index;
        const k = key(r, c);
        if (layout.covered.has(k)) continue;
        const anchor = layout.anchors.get(k);
        const cell: CellModel | undefined = layout.cells.get(k);
        const style = cell ? styles[cell.style] : undefined;
        // The pure module's keys are CSS property names with string values; React's types are narrower.
        const css = { ...cellCss(cell, style) } as React.CSSProperties;
        if (anchor) {
            // A merge's right and bottom edge carry the borders of the cells on that edge.
            const right = layout.cells.get(key(r, anchor.lastCol));
            const bottom = layout.cells.get(key(anchor.lastRow, c));
            const rc = right ? cellCss(right, styles[right.style]) : {};
            const bc = bottom ? cellCss(bottom, styles[bottom.style]) : {};
            if (rc.borderRightStyle) Object.assign(css, { borderRightStyle: rc.borderRightStyle, borderRightWidth: rc.borderRightWidth, borderRightColor: rc.borderRightColor });
            if (bc.borderBottomStyle) Object.assign(css, { borderBottomStyle: bc.borderBottomStyle, borderBottomWidth: bc.borderBottomWidth, borderBottomColor: bc.borderBottomColor });
        }
        const lastRowOfSpan = anchor ? anchor.lastRow : r;
        const lastColOfSpan = anchor ? anchor.lastCol : c;
        // Each axis on its own: a merge that crosses the freeze edge on one axis still stays
        // put on the other, and is never pinned on the axis it crosses.
        const stickyTop = frozenRow && (!anchor || layout.frozenRows >= anchor.lastRow);
        const frozenCol = left.has(c) && (!anchor || left.has(anchor.lastCol));
        const sticky = stickyTop || frozenCol;
        const filled = !!css.backgroundColor;
        const freezeLines = [
            lastFrozenRow && lastRowOfSpan === r && `inset 0 -1px 0 ${FREEZE_LINE}`,
            lastFrozenCol === lastColOfSpan && lastFrozenCol > 0 && `inset -1px 0 0 ${FREEZE_LINE}`,
        ];
        const gridline = gridlines && !filled;
        if (freezeLines.some(Boolean)) css.boxShadow = shadow([gridline && `inset -1px -1px 0 ${GRIDLINE}`, ...freezeLines]);
        if (sticky) {
            css.position = 'sticky';
            if (stickyTop) css.top = top;
            if (frozenCol) css.left = left.get(c);
            css.zIndex = stickyTop && frozenCol ? 12 : 10;
            if (!filled) css.backgroundColor = '#ffffff';
        }
        const spill = spillPx(cell, style, layout);
        // A title spilling over the empty cells of a frozen row must lie above them: each of
        // them is sticky with an opaque background of its own and would cover the text.
        if (sticky && spill > 0) css.zIndex = (css.zIndex as number) + 1;
        // A row that must keep its height (stored in the file, or frozen) clips its content;
        // any other row grows with wrapped text.
        const clip = rowClip(layout, r, anchor ? anchor.lastRow : r);
        const number = !!cell && (cell.kind === 'number' || cell.kind === 'date');
        let width = anchor?.textWidthPx ?? col.size;
        if (anchor && anchor.colSpan > 1 && !anchor.textWidthPx) {
            width = 0;
            for (const other of layout.cols) if (other.index >= c && other.index <= anchor.lastCol) width += other.size;
        }
        const fitted = number ? fitNumber(cell?.display ?? '', css, width) : { text: cell?.display ?? '' };
        const text = fitted.text;
        const href = safeHref(cell?.hyperlink);
        const selected = selectedCol === c;
        // The defaults live once in globals.css (`.vaf-xl-grid td`), not in 50,000 inline
        // styles: per-cell declarations were most of a dense page's style time.
        for (const [prop, value] of DEFAULT_CELL_CSS) {
            if ((css as Record<string, unknown>)[prop] === value) delete (css as Record<string, unknown>)[prop];
        }
        if (spill > 0) css.overflow = 'visible';
        if (selected) {
            css.outline = `2px solid ${SELECT}`;
            css.outlineOffset = '-2px';
        }
        tds.push(
            <td
                key={c}
                data-k={k}
                id={selected ? `${gridId}-cell` : undefined}
                role="gridcell"
                aria-colindex={c + 1}
                aria-selected={selected || undefined}
                className={gridline && !css.boxShadow ? 'vaf-xl-g' : undefined}
                rowSpan={anchor && anchor.rowSpan > 1 ? anchor.rowSpan : undefined}
                colSpan={anchor && anchor.colSpan > 1 ? anchor.colSpan : undefined}
                style={Object.keys(css).length ? css : undefined}
            >
                {text !== '' && (
                    <div style={clip !== undefined || spill > 0 || anchor?.textWidthPx ? {
                        maxHeight: clip,
                        // A merge split at the frozen columns: its text spans the whole merge, and
                        // this piece shows its part of it.
                        width: anchor?.textWidthPx ? anchor.textWidthPx - 6 : (spill > 0 ? col.size + spill - 6 : undefined),
                        marginLeft: anchor?.textOffsetPx ? -anchor.textOffsetPx : undefined,
                    } : undefined}>
                        {href ? (
                            <a href={href} target="_blank" rel="noopener noreferrer" style={{ color: 'inherit', textDecoration: 'inherit' }}>{text}</a>
                        ) : fitted.squeeze ? (
                            // A box exactly as wide as the room takes the cell's alignment (right
                            // for a number); the text inside it is narrowed from its left edge.
                            <span style={{ display: 'inline-block', width: fitted.roomPx, whiteSpace: 'nowrap', textAlign: 'left' }}>
                                <span style={{ display: 'inline-block', transform: `scaleX(${fitted.squeeze})`, transformOrigin: 'left' }}>{text}</span>
                            </span>
                        ) : text}
                    </div>
                )}
            </td>,
        );
    }
    const headerCss: React.CSSProperties = {
        position: 'sticky', left: 0, zIndex: frozenRow ? 35 : 20,
        top: frozenRow ? top : undefined,
        background: selectedCol >= 0 ? SELECTED_HEADER_BG : HEADER_BG,
        color: selectedCol >= 0 ? SELECT : HEADER_FG,
        fontWeight: selectedCol >= 0 ? 600 : 400,
        boxShadow: `inset -1px -1px 0 ${HEADER_LINE}`,
        fontSize: 11, textAlign: 'center', padding: 0, width: rowHeaderPx,
    };
    return (
        <tr style={{ height: row.size }} aria-rowindex={r + 1}>
            <th scope="row" role="rowheader" aria-colindex={1} style={headerCss}>{r}</th>
            {tds}
        </tr>
    );
});

export default function SpreadsheetViewer({ filePath, title, variant, onClose, onDownload, reloadKey = 0, onUnavailable, onInsertCell }: SpreadsheetViewerProps) {
    const t = useTranslations('spreadsheet');
    // The UI language renders the numbers and dates on the server; a forgotten locale would
    // silently show every reader en-US.
    const locale = useLocale();
    const name = title || filePath.split(/[\\/]/).pop() || filePath;
    const badge = formatBadge(filePath || name);

    const [model, setModel] = useState<WorkbookModel | null>(null);
    const [pageRows, setPageRows] = useState(0);
    const [loading, setLoading] = useState(true);
    const [failure, setFailure] = useState<Failure>(null);
    const [sheet, setSheet] = useState<number | null>(null);
    const [firstRow, setFirstRow] = useState(1);
    const [attempt, setAttempt] = useState(0);
    const [selected, setSelected] = useState<Selected>(null);
    const [expanded, setExpanded] = useState(false);
    const gateRef = useRef(latestGate());
    const onUnavailableRef = useRef(onUnavailable);
    onUnavailableRef.current = onUnavailable;
    const carries = useRef(new Map<number, FrozenCarry | null>());
    const gridRef = useRef<HTMLDivElement>(null);
    const gridId = useId();
    // Full screen is a modal: focus moves into it, Tab stays inside, and leaving it (button
    // or Escape) gives focus back to the button that opened it.
    const fullscreenRef = useRef<HTMLDivElement>(null);
    const toggleRef = useRef<HTMLButtonElement>(null);
    const wasExpanded = useRef(false);
    // Only a keyboard move scrolls the grid to the selection: the first cell selected on open
    // (a merged title can be wider than a phone) must not move the sheet sideways.
    const scrollToSelection = useRef(false);

    useEffect(() => {
        // A changed file starts over on its first page: its frozen rows may be others now, and
        // only a first page brings them (a reload on page 2 would show it without them).
        carries.current = new Map();
        setFirstRow(1);
    }, [filePath, reloadKey]);

    useEffect(() => {
        const gate = gateRef.current;
        const token = gate.begin();
        setLoading(true);
        fetch(modelUrl(getApiBase(), filePath, sheet, firstRow, locale), { credentials: 'include', cache: 'no-store' })
            .then(async (res) => {
                const body = await res.json().catch(() => null);
                if (!gate.isLatest(token)) return;
                if (!res.ok || !body || typeof body !== 'object') {
                    const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : undefined;
                    const code = detail && typeof detail === 'object' ? (detail as { code?: unknown }).code : undefined;
                    const failed = errorKey(code, res.status);
                    setFailure({ key: failed });
                    // The switch failed and its page stays: a later reload keeps the selection,
                    // and Try again asks for the switch again (`retry`).
                    failedSwitch.current = resetSelection.current;
                    resetSelection.current = false;
                    setLoading(false);
                    if (failed === 'forbidden' || failed === 'notFound') onUnavailableRef.current?.();
                    return;
                }
                const next = body as WorkbookModel;
                if (next.sheet && next.sheet.first_row === 1) carries.current.set(next.sheet.index, frozenCarry(next.sheet, next.styles || []));
                setPageRows(Number(res.headers.get('X-VAF-Page-Rows')) || 0);
                setModel(next);
                // The reset belongs to this answer: only its first layout selects the first
                // cell, never a layout of the old page rebuilt for a new size meanwhile.
                if (resetSelection.current) resetFor.current = next;
                resetSelection.current = false;
                failedSwitch.current = false;
                setFailure(null);
                setLoading(false);
            })
            .catch(() => {
                if (!gate.isLatest(token)) return;
                setFailure({ key: 'error' });
                setLoading(false);
                // The switch failed and its page stays: a later reload keeps the selection,
                // and Try again asks for the switch again (`retry`).
                failedSwitch.current = resetSelection.current;
                resetSelection.current = false;
            });
    }, [filePath, sheet, firstRow, locale, reloadKey, attempt]);

    const exitFullscreen = useCallback(() => setExpanded(false), []);
    useEscapeLayer({ active: expanded, level: 60, onEscape: exitFullscreen });
    useEffect(() => {
        if (expanded) fullscreenRef.current?.focus();
        else if (wasExpanded.current) toggleRef.current?.focus();
        wasExpanded.current = expanded;
    }, [expanded]);
    const onFullscreenKeyDown = (e: React.KeyboardEvent) => {
        if (e.key !== 'Tab' || !fullscreenRef.current) return;
        const focusable = Array.from(fullscreenRef.current.querySelectorAll<HTMLElement>(
            'button:not([disabled]), [href], [tabindex]:not([tabindex="-1"])'));
        if (focusable.length === 0) return;
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        const active = document.activeElement;
        if (e.shiftKey && (active === first || active === fullscreenRef.current)) {
            e.preventDefault();
            last.focus();
        } else if (!e.shiftKey && active === last) {
            e.preventDefault();
            first.focus();
        }
    };

    const window_ = model?.sheet ?? null;
    const currentSheet = window_ ? window_.index : (sheet ?? model?.active_sheet ?? 0);
    const tabs = useMemo(() => visibleTabs(model?.sheets ?? [], currentSheet), [model, currentSheet]);
    // The frozen band may reach a third into the grid's height and half into its width (the
    // grid as measured; before the first measurement, what is safe on a phone).
    const [gridBox, setGridBox] = useState<{ h: number; w: number }>({ h: 690, w: 390 });
    useEffect(() => {
        const el = gridRef.current;
        if (!el || typeof ResizeObserver === 'undefined') return;
        const observer = new ResizeObserver(() => {
            // In steps of 20 px: every new size lays the page out again.
            const h = Math.round(el.clientHeight / 20) * 20;
            const w = Math.round(el.clientWidth / 20) * 20;
            setGridBox(prev => (prev.h === h && prev.w === w ? prev : { h, w }));
        });
        observer.observe(el);
        return () => observer.disconnect();
    }, [!!model?.sheet, expanded]); // eslint-disable-line react-hooks/exhaustive-deps
    const stickyBudget = useMemo(() => ({
        rowsPx: Math.max(COL_HEADER_PX, gridBox.h * STICKY_HEIGHT_SHARE),
        colsPx: Math.max(64, gridBox.w * STICKY_WIDTH_SHARE),
    }), [gridBox]);
    const layout = useMemo(() => (window_ ? layoutWindow(window_, carries.current.get(window_.index) ?? null, model?.styles ?? [], stickyBudget) : null), [window_, model, stickyBudget]);
    const lastRowIndex = layout && layout.rows.length ? layout.rows[layout.rows.length - 1].index : 1;
    const rowHeaderPx = rowHeaderWidthPx(lastRowIndex);
    const offsets = useMemo(() => (layout ? frozenOffsets(layout, COL_HEADER_PX, rowHeaderPx) : null), [layout, rowHeaderPx]);
    const styles = layout?.styles ?? [];

    const selectedCell = selected && layout ? layout.cells.get(key(selected.row, selected.col)) : undefined;
    const selectedRef = selected ? `${columnLetter(selected.col)}${selected.row}` : '';
    const barText = formulaBarText(selectedCell, locale);
    // The tab clicked lights up at once, before its sheet has arrived.
    const shownSheet = loading && sheet != null ? sheet : currentSheet;

    // Each new sheet or page opens with its first cell selected, as Excel opens on A1. Until
    // it arrives the old selection stays (a failed switch keeps the page and its selection);
    // a reload keeps the selected cell when it is still drawn, or the merge now holding it.
    // `resetSelection`: a switch to another sheet or page is asked for; `resetFor`: the answer
    // that switch got, whose first layout starts on its first cell; `failedSwitch`: the last
    // failed request was such a switch, so Try again asks for it again.
    const resetSelection = useRef(false);
    const resetFor = useRef<WorkbookModel | null>(null);
    const failedSwitch = useRef(false);
    useEffect(() => {
        if (!layout) return;
        const reset = resetFor.current !== null && resetFor.current === model;
        if (reset) resetFor.current = null;
        setSelected(prev => validSelection(layout, reset ? null : prev));
    }, [layout]); // eslint-disable-line react-hooks/exhaustive-deps
    // Try again: a failed switch is asked for again as a switch; a failed reload of the page
    // on screen keeps its selection.
    const retry = () => {
        resetSelection.current = failedSwitch.current;
        setAttempt(n => n + 1);
    };

    const selectSheet = (index: number) => {
        resetSelection.current = true;
        setFirstRow(1);
        // The same sheet again (its switch failed): ask again rather than change nothing.
        if (index === sheet) setAttempt(n => n + 1);
        setSheet(index);
        gridRef.current?.scrollTo({ top: 0, left: 0 });
    };
    const goToRow = (row: number) => {
        resetSelection.current = true;
        setFirstRow(row);
        gridRef.current?.scrollTo({ top: 0 });
    };

    /** The merge a covered coordinate belongs to, as its anchor; the coordinate itself otherwise. */
    const anchorOf = useCallback((row: number, col: number): { row: number; col: number } => {
        if (!layout || !layout.covered.has(key(row, col))) return { row, col };
        for (const [k, a] of layout.anchors) {
            const [ar, ac] = k.split(',').map(Number);
            if (row >= ar && row <= a.lastRow && col >= ac && col <= a.lastCol) return { row: ar, col: ac };
        }
        return { row, col };
    }, [layout]);

    const onGridMouseDown = (e: React.MouseEvent) => {
        const td = (e.target as HTMLElement).closest('td[data-k]');
        if (!td) return;
        const [row, col] = (td.getAttribute('data-k') || '').split(',').map(Number);
        if (Number.isFinite(row) && Number.isFinite(col)) setSelected({ row, col });
    };

    const onGridKeyDown = (e: React.KeyboardEvent) => {
        if (!layout) return;
        const moves: Record<string, [number, number]> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
        const move = moves[e.key];
        if (!move) return;
        e.preventDefault();
        const rowIds = layout.rows.map(r => r.index);
        const colIds = layout.cols.map(c => c.index);
        if (!selected) {
            if (rowIds.length && colIds.length) setSelected({ row: rowIds[0], col: colIds[0] });
            return;
        }
        // From a merge, a step leaves it on the side it was taken to.
        const a = layout.anchors.get(key(selected.row, selected.col));
        const fromRow = move[0] > 0 && a ? a.lastRow : selected.row;
        const fromCol = move[1] > 0 && a ? a.lastCol : selected.col;
        const ri = Math.max(0, Math.min(rowIds.length - 1, rowIds.indexOf(fromRow) + move[0]));
        const ci = Math.max(0, Math.min(colIds.length - 1, colIds.indexOf(fromCol) + move[1]));
        scrollToSelection.current = true;
        setSelected(anchorOf(rowIds[ri], colIds[ci]));
    };

    useEffect(() => {
        if (!selected || !scrollToSelection.current) return;
        scrollToSelection.current = false;
        const el = gridRef.current?.querySelector(`td[data-k="${selected.row},${selected.col}"]`);
        if (el && 'scrollIntoView' in el) (el as HTMLElement).scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }, [selected]);

    const links = window_ ? pageLinks(window_, pageRows) : { prev: null, next: null };
    const notes = warningCodes(model?.warnings).filter(code => !(code === 'chartsheet' && !window_));
    const nf = useMemo(() => new Intl.NumberFormat(locale), [locale]);
    const lastFrozenRowIndex = useMemo(() => {
        if (!layout || !offsets) return -1;
        let last = -1;
        for (const r of layout.rows) if (offsets.top.has(r.index)) last = r.index;
        return last;
    }, [layout, offsets]);
    const lastFrozenColIndex = useMemo(() => {
        if (!layout || !offsets) return 0;
        let last = 0;
        for (const c of layout.cols) if (offsets.left.has(c.index)) last = c.index;
        return last;
    }, [layout, offsets]);
    const tableWidth = layout ? rowHeaderPx + layout.cols.reduce((sum, c) => sum + c.size, 0) : 0;

    const downloadButton = (dark: boolean) => (
        <button
            type="button"
            onClick={() => onDownload(filePath, name)}
            title={t('downloadTitle', { name })}
            className={cn(
                'touch-target justify-center flex items-center gap-1 text-xs px-2 py-1 rounded transition-colors shrink-0',
                dark ? 'bg-[#3e3e3e] hover:bg-[#4e4e4e] text-gray-100' : 'border border-gray-200 bg-white text-gray-700 hover:bg-gray-50',
            )}
        >
            <Download className="w-3.5 h-3.5" />
            <span className="max-md:hidden">{t('download')}</span>
        </button>
    );

    const fullscreenButton = (dark: boolean) => (
        <button
            ref={toggleRef}
            type="button"
            onClick={() => setExpanded(v => !v)}
            title={expanded ? t('exitFullscreen') : t('fullscreen')}
            aria-label={expanded ? t('exitFullscreen') : t('fullscreen')}
            className={cn(
                'max-lg:hidden p-1 rounded transition-colors shrink-0',
                dark ? 'text-gray-300 hover:bg-[#3e3e3e] hover:text-white' : 'text-gray-500 hover:bg-gray-100 hover:text-gray-700',
            )}
        >
            {expanded ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
        </button>
    );

    // Add to chat says it worked: in full screen the chip it made is behind the dialog.
    // A count, not a flag: every insertion restarts the 1.5 s (a second click within them
    // changes the state again), and the cleanup ends the timer on unmount.
    const [addedCount, setAddedCount] = useState(0);
    const added = addedCount > 0;
    useEffect(() => {
        if (!addedCount) return;
        const timer = setTimeout(() => setAddedCount(0), 1500);
        return () => clearTimeout(timer);
    }, [addedCount]);
    const addToChatButton = (dark: boolean) => onInsertCell && (<>
        <button
            type="button"
            disabled={!selected || !window_}
            onClick={() => {
                if (!selected || !window_) return;
                onInsertCell(cellReferenceText(window_.name, selectedRef, selectedCell, name));
                setAddedCount(n => n + 1);
            }}
            title={t('addToChatTitle')}
            aria-label={t('addToChatTitle')}
            className={cn(
                'touch-target justify-center flex items-center gap-1 text-xs px-2 py-1 rounded disabled:opacity-40 shrink-0',
                dark ? 'bg-[#3e3e3e] hover:bg-[#4e4e4e] text-gray-100' : 'border border-gray-200 bg-white text-gray-700 hover:bg-gray-50',
            )}
        >
            {added ? <Check className="w-3.5 h-3.5" /> : <MessageSquarePlus className="w-3.5 h-3.5" />}
            <span className="max-md:hidden">{added ? t('added') : t('addToChat')}</span>
        </button>
        {/* Beside the button, not in it: a named button's children are not read out. */}
        <span className="sr-only" aria-live="polite">{added ? t('added') : ''}</span>
    </>);

    const header = (
        <div className="flex items-center gap-2 px-3 py-2 max-lg:pl-12 bg-[#2d2d2d] border-b border-[#3e3e3e] shrink-0 text-white">
            <FileSpreadsheet className="w-4 h-4 text-green-400 shrink-0" aria-hidden />
            <span className="flex-1 min-w-0 text-sm font-medium text-gray-200 truncate" title={filePath}>{name}</span>
            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-green-600/30 text-green-300 shrink-0">{badge}</span>
            {addToChatButton(true)}
            {downloadButton(true)}
            {fullscreenButton(true)}
            {variant === 'dock' && onClose && (
                <button
                    type="button"
                    onClick={() => { setExpanded(false); onClose(); }}
                    title={t('close')}
                    aria-label={t('close')}
                    className="touch-target flex items-center justify-center p-1 rounded hover:bg-[#3e3e3e] text-gray-300 hover:text-white transition-colors shrink-0"
                >
                    <X className="w-3.5 h-3.5" />
                </button>
            )}
        </div>
    );

    const toolbar = (
        <div className="flex items-center gap-2 px-2 py-1 border-b border-gray-200 bg-white shrink-0">
            <FileSpreadsheet className="w-3.5 h-3.5 text-green-600 shrink-0" aria-hidden />
            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-green-100 text-green-700 shrink-0">{badge}</span>
            <span className="flex-1" />
            {addToChatButton(false)}
            {downloadButton(false)}
            {fullscreenButton(false)}
        </div>
    );

    let body: React.ReactNode;
    if (failure && !model) {
        body = (
            <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center bg-white">
                <p className="text-sm font-semibold text-gray-900">{t('errorTitle')}</p>
                <p role="alert" className="text-sm text-gray-600 max-w-md">{t(failure.key)}</p>
                <div className="flex gap-2">
                    <button type="button" onClick={retry} className="text-xs px-3 py-1.5 rounded border border-gray-300 bg-white text-gray-700 hover:bg-gray-50">{t('retry')}</button>
                    <button type="button" onClick={() => onDownload(filePath, name)} className="text-xs px-3 py-1.5 rounded bg-[#217346] text-white hover:bg-[#1b5e3a]">{t('download')}</button>
                </div>
            </div>
        );
    } else if (!model) {
        body = (
            <div className="flex flex-1 items-center justify-center gap-2 text-gray-500 bg-white">
                <Loader2 className="w-5 h-5 animate-spin" />
                <span className="text-sm">{t('loading')}</span>
            </div>
        );
    } else {
        body = (
            <>
                {/* Formula bar */}
                <div className="flex items-stretch h-7 border-b border-[#d4d4d4] bg-white text-[12px] text-[#1f1f1f] shrink-0" role="group" aria-label={t('formulaBar')}>
                    <div className="w-20 shrink-0 px-2 flex items-center border-r border-[#d4d4d4] font-mono truncate" aria-label={t('nameBox')} title={t('nameBox')}>{selectedRef}</div>
                    <div className="px-2 flex items-center italic font-serif text-[#6b6b6b] border-r border-[#d4d4d4] shrink-0" aria-hidden>fx</div>
                    <div className="flex-1 min-w-0 px-2 flex items-center select-text" title={barText}>
                        <span className="truncate">{barText}</span>
                    </div>
                </div>
                {/* Grid */}
                {window_ && layout && offsets ? (
                    <div
                        ref={gridRef}
                        role="grid"
                        aria-label={t('grid', { name: window_.name })}
                        // Counted as the sheet is, with the header row and column: row r is
                        // aria-rowindex r + 1, column c aria-colindex c + 1, also on later pages.
                        aria-rowcount={Math.max(window_.max_row, lastRowIndex) + 1}
                        aria-colcount={Math.max(window_.max_col, layout.cols.length ? layout.cols[layout.cols.length - 1].index : 0) + 1}
                        aria-activedescendant={selected ? `${gridId}-cell` : undefined}
                        tabIndex={0}
                        onKeyDown={onGridKeyDown}
                        onMouseDown={onGridMouseDown}
                        // `isolate`: the sticky headers' z-indexes stay inside the grid, so they
                        // never draw over what sits beside it (the Document Viewer's list).
                        className="vaf-xl-grid relative isolate flex-1 min-h-0 overflow-auto bg-white focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#217346] overscroll-contain"
                    >
                        <table style={{ tableLayout: 'fixed', borderCollapse: 'collapse', width: tableWidth, color: '#000000', fontFamily: FONT_FALLBACK, fontSize: '14.67px' }}>
                            <colgroup>
                                <col style={{ width: rowHeaderPx }} />
                                {layout.cols.map(c => <col key={c.index} style={{ width: c.size }} />)}
                            </colgroup>
                            <thead>
                                <tr style={{ height: COL_HEADER_PX }} aria-rowindex={1}>
                                    <th style={{ position: 'sticky', top: 0, left: 0, zIndex: 40, background: HEADER_BG, boxShadow: `inset -1px -1px 0 ${HEADER_LINE}`, padding: 0 }} aria-hidden />
                                    {layout.cols.map(c => {
                                        const on = selected?.col === c.index;
                                        const frozen = offsets.left.has(c.index);
                                        return (
                                            <th
                                                key={c.index}
                                                scope="col"
                                                role="columnheader"
                                                aria-colindex={c.index + 1}
                                                style={{
                                                    position: 'sticky', top: 0, left: frozen ? offsets.left.get(c.index) : undefined,
                                                    zIndex: frozen ? 35 : 30,
                                                    background: on ? SELECTED_HEADER_BG : HEADER_BG,
                                                    color: on ? SELECT : HEADER_FG,
                                                    fontWeight: on ? 600 : 400,
                                                    boxShadow: shadow([`inset -1px -1px 0 ${HEADER_LINE}`, on && `inset 0 -2px 0 ${SELECT}`]),
                                                    fontSize: 11, padding: 0, textAlign: 'center', overflow: 'hidden', whiteSpace: 'nowrap',
                                                }}
                                            >
                                                {columnLetter(c.index)}
                                            </th>
                                        );
                                    })}
                                </tr>
                            </thead>
                            <tbody>
                                {layout.rows.map(r => (
                                    <GridRow
                                        key={r.index}
                                        row={r}
                                        layout={layout}
                                        styles={styles}
                                        gridlines={window_.show_gridlines}
                                        top={offsets.top.get(r.index)}
                                        left={offsets.left}
                                        lastFrozenRow={r.index === lastFrozenRowIndex}
                                        lastFrozenCol={lastFrozenColIndex}
                                        rowHeaderPx={rowHeaderPx}
                                        selectedCol={selected?.row === r.index ? selected.col : -1}
                                        gridId={gridId}
                                    />
                                ))}
                            </tbody>
                        </table>
                    </div>
                ) : (
                    <div className="flex flex-1 items-center justify-center p-6 text-sm text-gray-600 bg-white">{t('warn_chartsheet')}</div>
                )}
                {/* Paging and notes */}
                {(window_?.truncated || notes.length > 0 || failure || loading) && (
                    <div className="shrink-0 border-t border-[#d4d4d4] bg-[#fafafa] px-2 py-1 text-[11px] text-[#444] space-y-0.5">
                        {window_ && window_.truncated && window_.last_row >= window_.first_row && (
                            <div className="flex items-center gap-2 flex-wrap">
                                <span>{t('rowsOf', { first: nf.format(window_.first_row), last: nf.format(window_.last_row), total: nf.format(window_.max_row) })}</span>
                                <button type="button" disabled={links.prev == null || loading} onClick={() => links.prev != null && goToRow(links.prev)} className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-[#d4d4d4] bg-white disabled:opacity-40">
                                    <ChevronLeft className="w-3 h-3" />{t('previousRows')}
                                </button>
                                <button type="button" disabled={links.next == null || loading} onClick={() => links.next != null && goToRow(links.next)} className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-[#d4d4d4] bg-white disabled:opacity-40">
                                    {t('nextRows')}<ChevronRight className="w-3 h-3" />
                                </button>
                            </div>
                        )}
                        {loading && (
                            <div className="flex items-center gap-1.5">
                                <Loader2 className="w-3 h-3 animate-spin text-[#217346]" />
                                <span>{t('loadingPage')}</span>
                            </div>
                        )}
                        {window_ && window_.max_col > window_.last_col && (
                            <div>{t('columnsCut', { letter: columnLetter(window_.last_col) })}</div>
                        )}
                        {failure && !loading && (
                            // A failed sheet switch or page keeps the last good page on screen
                            // and says so, with a way to ask again.
                            <div role="alert" className="flex items-center gap-2 flex-wrap text-[#9a3412]">
                                <span>{t(failure.key)}</span>
                                <button type="button" onClick={retry} className="px-1.5 py-0.5 rounded border border-[#d4d4d4] bg-white text-[#444]">{t('retry')}</button>
                            </div>
                        )}
                        {notes.map(code => <div key={code}>{t(`warn_${code}`)}</div>)}
                    </div>
                )}
                {/* Sheet tabs */}
                <div role="tablist" aria-label={t('sheets')} className="flex items-stretch gap-px overflow-x-auto overscroll-x-contain bg-[#e9e9e9] border-t border-[#c8c8c8] px-2 shrink-0 h-8 max-md:h-11">
                    {tabs.map(s => {
                        const active = s.index === shownSheet;
                        const strip = safeHex(s.tab_color);
                        return (
                            <button
                                key={s.index}
                                type="button"
                                role="tab"
                                aria-selected={active}
                                onClick={() => { if (s.index !== shownSheet || failure) selectSheet(s.index); }}
                                className={cn(
                                    'px-3 text-[12px] whitespace-nowrap shrink-0 border-x border-transparent transition-colors',
                                    active ? 'bg-white font-semibold text-[#217346] border-[#c8c8c8]' : 'text-[#444] hover:bg-[#f5f5f5]',
                                )}
                                style={strip ? { boxShadow: `inset 0 -3px 0 ${strip}` } : (active ? { boxShadow: `inset 0 -2px 0 ${SELECT}` } : undefined)}
                            >
                                {s.name}
                            </button>
                        );
                    })}
                </div>
            </>
        );
    }

    // The paper (formula bar, grid, tabs) stays light in dark mode; the loading and error
    // states are the app's own text and fold with the theme.
    const paper = model
        ? <div className="vaf-doc-paper flex flex-1 min-h-0 flex-col bg-white">{body}</div>
        : <div className="flex flex-1 min-h-0 flex-col bg-white">{body}</div>;

    if (expanded && typeof document !== 'undefined') {
        // A portal: the dock carries a transform, which would trap a fixed child in it.
        return (
            <>
                {variant === 'embedded' ? <div className="h-full min-h-[200px]" /> : null}
                {createPortal(
                    <div
                        ref={fullscreenRef}
                        role="dialog"
                        aria-modal="true"
                        aria-label={name}
                        tabIndex={-1}
                        onKeyDown={onFullscreenKeyDown}
                        className="fixed inset-0 z-[60] flex flex-col bg-white focus:outline-none"
                    >
                        {header}
                        {paper}
                    </div>,
                    document.body,
                )}
            </>
        );
    }

    if (variant === 'embedded') {
        return (
            <div className="flex flex-col h-full min-h-0 w-full overflow-hidden rounded border border-gray-200 bg-white">
                {toolbar}
                {paper}
            </div>
        );
    }
    return (
        <div className="flex flex-col h-full w-full overflow-hidden bg-[#1e1e1e]">
            {header}
            {paper}
        </div>
    );
}
