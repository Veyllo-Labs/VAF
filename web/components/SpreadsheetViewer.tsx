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
 * a number format wins there. Each page is asked with `calculate=cached` first, so the grid
 * shows at once; when the server answers that the formulas without a saved value are still
 * to be calculated (`pending`), the same page is asked once more with `on` and replaces the
 * first answer (`loadPage`). The grid fills its box with empty rows and columns, as a
 * spreadsheet program fills its window. Everything that turns the model into a grid is pure and
 * tested on its own in web/lib/workbookGrid.ts; this file only draws it.
 *
 * - `variant="dock"`: the viewer is the whole right-hand panel, with the dark header.
 * - `variant="embedded"`: inside a Document Viewer card, which already shows the name and
 *   owns Close; a one-line toolbar carries the badge, Download and Full screen.
 *
 * `onEdit` adds an Edit button that opens the grid editor. `editing` turns this grid into
 * the editor's (web/components/SpreadsheetEditor.tsx): Save, Undo and Redo in the header,
 * the formula bar and an input over the cell to type into, pending cells marked until a
 * save loads them back. The editor owns the draft and the save; this file owns the grid,
 * the selection and the keys. What a typed text means is web/lib/workbookEdit.ts.
 *
 * The paper (formula bar, grid, tabs) is a document and stays light in dark mode
 * (`vaf-doc-paper`); cell colours are the file's own.
 */

import React, { memo, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocale, useTranslations } from 'next-intl';
import { Check, ChevronLeft, ChevronRight, Download, FileSpreadsheet, Loader2, Maximize2, MessageSquarePlus, Minimize2, PenLine, Redo2, Save, Undo2, X } from 'lucide-react';
import { cn, getApiBase } from '@/lib/utils';
import { latestGate } from '@/lib/latestOnly';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useEditShortcuts } from '@/hooks/useEditShortcuts';
import {
    type CellInput,
    type DraftEntry,
    type SheetDraft,
    CELL_TEXT_MAX,
    barText,
    cellInputOf,
    draftAlign,
    draftKey,
    editKeyCommand,
    gridKeyCommand,
    inputText,
} from '@/lib/workbookEdit';
import {
    type CellModel,
    type CalcMode,
    type CellStyle,
    type FrozenCarry,
    type GridLayout,
    type WorkbookModel,
    FONT_FALLBACK,
    anchorOf,
    calcNotes,
    cellCss,
    cellReferenceText,
    columnLetter,
    editSurvives,
    editTarget,
    formatBadge,
    frozenCarry,
    frozenOffsets,
    key,
    failureKey,
    fillBox,
    layoutWindow,
    loadPage,
    measuredStep,
    modelUrl,
    pageLinks,
    rowClip,
    rowHeaderWidthPx,
    safeHex,
    safeHref,
    spillPx,
    stepSelection,
    textPieces,
    STICKY_HEIGHT_SHARE,
    STICKY_WIDTH_SHARE,
    validSelection,
    visibleTabs,
    warningCodes,
} from '@/lib/workbookGrid';

export { isSpreadsheetFile } from '@/lib/workbookGrid';

/** The grid editor's half of the grid (web/components/SpreadsheetEditor.tsx). */
export type SheetEditing = {
    /** The cell edits not saved yet. */
    draft: SheetDraft;
    dirty: boolean;
    saving: boolean;
    canSave: boolean;
    canUndo: boolean;
    canRedo: boolean;
    onSave: () => void;
    onUndo: () => void;
    onRedo: () => void;
    /** A cell's typed text, with what the cell holds in the file. False: refused (the draft
     *  is full), and the edit stays open with its text. */
    onCommit: (cell: { sheetIndex: number; sheetName: string; row: number; col: number }, text: string, original: CellInput) => boolean;
    /** Every page that loaded, with the file's revision (`X-VAF-Revision`). */
    onLoaded: (model: WorkbookModel, revision: string | null) => void;
    /** The first page could not be loaded: nothing to save against. */
    onLoadFailed?: () => void;
    /** The file notice and what the last save said, above the formula bar. */
    banner?: React.ReactNode;
    /** Select this cell (the first of a refused operation); a new `nonce` asks again. */
    focus?: { sheetIndex: number; row: number; col: number; nonce: number } | null;
};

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
    /** Opens this workbook in the grid editor (the Edit button). */
    onEdit?: () => void;
    /** This grid is the editor's: see `SheetEditing`. */
    editing?: SheetEditing;
};

/** Room to type into while editing: empty rows below the data, columns to its right. */
const EDIT_PADDING = { editRows: 20, editCols: 5 };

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
    /** This row's cells with an unsaved edit: the text to show and where it sits. */
    pending?: Map<number, PendingText>;
    /** The column whose cell is being typed into, and the input over it. */
    editCol?: number;
    editor?: React.ReactNode;
    pendingLabel?: string;
};

/** An unsaved edit as a drawn cell shows it: the text, where it sits, and whether this cell
 *  carries the pending mark (the first piece of a merge split at a freeze edge does). */
type PendingText = { text: string; align: string; mark: boolean };

function shadow(parts: Array<string | false>): string | undefined {
    const list = parts.filter(Boolean) as string[];
    return list.length ? list.join(', ') : undefined;
}

/** One row of the grid. Memoised: a click re-renders only the rows whose selection changed. */
const GridRow = memo(function GridRow({
    row, layout, styles, gridlines, top, left, lastFrozenRow, lastFrozenCol, rowHeaderPx, selectedCol, gridId,
    pending, editCol = -1, editor, pendingLabel,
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
        // A cell with an unsaved edit shows what was typed, placed as Excel places it, until
        // the save loads the file's own display back.
        const draft = pending?.get(c);
        const fitted = draft ? { text: draft.text } : number ? fitNumber(cell?.display ?? '', css, width) : { text: cell?.display ?? '' };
        const text = fitted.text;
        const href = draft ? null : safeHref(cell?.hyperlink);
        if (draft) css.textAlign = draft.align as React.CSSProperties['textAlign'];
        const typing = editCol === c && !!editor;
        // The pending mark and the input over the cell are placed inside it.
        if ((draft || typing) && !css.position) css.position = 'relative';
        // The input over the cell may be wider and taller than the cell: it is not clipped.
        if (typing) css.overflow = 'visible';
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
        const described = draft?.mark && pendingLabel ? { 'aria-description': pendingLabel } : undefined;
        tds.push(
            <td
                key={c}
                data-k={k}
                {...described}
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
                {draft?.mark && (
                    <span aria-hidden style={{ position: 'absolute', top: 0, right: 0, width: 0, height: 0, borderTop: `6px solid ${SELECT}`, borderLeft: '6px solid transparent' }} />
                )}
                {typing && editor}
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

export default function SpreadsheetViewer({ filePath, title, variant, onClose, onDownload, reloadKey = 0, onUnavailable, onInsertCell, onEdit, editing }: SpreadsheetViewerProps) {
    const t = useTranslations('spreadsheet');
    const tc = useTranslations('common');
    const shortcuts = useEditShortcuts(tc('ctrlKey'));
    // The save key as the keyboard names it: the undo shortcut's modifier with S.
    const saveShortcut = shortcuts.undo.replace(/Z$/, 'S');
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
    // Whether a page is on screen, for the words of a failed calculating request: set where
    // an answer is stored (a model, once there, is only ever replaced), so it never depends
    // on whether that answer has rendered yet.
    const shownRef = useRef(false);
    // Try again after a busy calculation asks `on` at once, not `cached` first.
    const calcFirst = useRef<CalcMode>('cached');
    const onUnavailableRef = useRef(onUnavailable);
    onUnavailableRef.current = onUnavailable;
    // Through a ref: the editor hands new callbacks on every render, and a load must not
    // start again because of that.
    const editingRef = useRef(editing);
    editingRef.current = editing;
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
        const first = calcFirst.current;
        calcFirst.current = 'cached';
        const fetchPage = async (calculate: CalcMode) => {
            // A request that never got an answer is a failed answer of its step, so the
            // calculating step words its failure as its own.
            try {
                const res = await fetch(modelUrl(getApiBase(), filePath, sheet, firstRow, locale, calculate), { credentials: 'include', cache: 'no-store' });
                const body = await res.json().catch(() => null);
                return { ok: res.ok, status: res.status, body, headers: res.headers };
            } catch {
                return { ok: false, status: 0, body: null, headers: { get: () => null } };
            }
        };
        loadPage(fetchPage, () => gate.isLatest(token), (res, calculate) => {
                const body = res.body;
                if (!res.ok || !body || typeof body !== 'object') {
                    const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : undefined;
                    const code = detail && typeof detail === 'object' ? (detail as { code?: unknown }).code : undefined;
                    const failed = failureKey(code, res.status, calculate, shownRef.current);
                    setFailure({ key: failed });
                    // The switch failed and its page stays: a later reload keeps the selection,
                    // and Try again asks for the switch again (`retry`).
                    failedSwitch.current = resetSelection.current;
                    resetSelection.current = false;
                    setLoading(false);
                    if (failed === 'forbidden' || failed === 'notFound') onUnavailableRef.current?.();
                    editingRef.current?.onLoadFailed?.();
                    return;
                }
                // The calculated answer replaces the first like a reload: the selection stays
                // (the reset was spent on the first answer) and the editor gets the same
                // revision, the file's own.
                const next = body as WorkbookModel;
                editingRef.current?.onLoaded(next, res.headers.get('X-VAF-Revision'));
                if (next.sheet && next.sheet.first_row === 1) carries.current.set(next.sheet.index, frozenCarry(next.sheet, next.styles || []));
                setPageRows(Number(res.headers.get('X-VAF-Page-Rows')) || 0);
                setModel(next);
                shownRef.current = true;
                // The reset belongs to this answer: only its first layout selects the first
                // cell, never a layout of the old page rebuilt for a new size meanwhile.
                if (resetSelection.current) resetFor.current = next;
                resetSelection.current = false;
                failedSwitch.current = false;
                setFailure(null);
                setLoading(false);
            }, first)
            .catch(() => {
                if (!gate.isLatest(token)) return;
                setFailure({ key: 'error' });
                setLoading(false);
                // The switch failed and its page stays: a later reload keeps the selection,
                // and Try again asks for the switch again (`retry`).
                failedSwitch.current = resetSelection.current;
                resetSelection.current = false;
                editingRef.current?.onLoadFailed?.();
            });
    }, [filePath, sheet, firstRow, locale, reloadKey, attempt]);

    // Try again after a busy calculation: the page on screen, asked `on`, its selection kept.
    const retryCalculation = () => {
        calcFirst.current = 'on';
        resetSelection.current = false;
        setAttempt(n => n + 1);
    };

    const exitFullscreen = useCallback(() => setExpanded(false), []);
    useEscapeLayer({ active: expanded, level: 60, onEscape: exitFullscreen });
    useEffect(() => {
        if (expanded) fullscreenRef.current?.focus();
        else if (wasExpanded.current) toggleRef.current?.focus();
        wasExpanded.current = expanded;
    }, [expanded]);
    const onFullscreenKeyDown = (e: React.KeyboardEvent) => {
        // Tab inside the grid moves the selection (the editor's Tab), not the focus.
        if (e.key !== 'Tab' || !fullscreenRef.current || e.defaultPrevented) return;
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
            // In steps of 20 px, rounded down (`measuredStep`): every new size lays the page
            // out again, and the empty grid drawn to this box never runs past the real one.
            const h = measuredStep(el.clientHeight);
            const w = measuredStep(el.clientWidth);
            setGridBox(prev => (prev.h === h && prev.w === w ? prev : { h, w }));
        });
        observer.observe(el);
        return () => observer.disconnect();
    }, [!!model?.sheet, expanded]); // eslint-disable-line react-hooks/exhaustive-deps
    const stickyBudget = useMemo(() => ({
        rowsPx: Math.max(COL_HEADER_PX, gridBox.h * STICKY_HEIGHT_SHARE),
        colsPx: Math.max(64, gridBox.w * STICKY_WIDTH_SHARE),
    }), [gridBox]);
    const editable = !!editing;
    // The grid fills its box with empty rows and columns, less the column letters and the
    // row numbers (`fillBox`).
    const fillLastRow = window_?.last_row ?? 1;
    const fill = useMemo(() => fillBox(gridBox, fillLastRow, COL_HEADER_PX), [gridBox, fillLastRow]);
    const layout = useMemo(() => (window_ ? layoutWindow(window_, carries.current.get(window_.index) ?? null, model?.styles ?? [], stickyBudget, editable ? EDIT_PADDING : undefined, fill) : null), [window_, model, stickyBudget, editable, fill]);
    const lastRowIndex = layout && layout.rows.length ? layout.rows[layout.rows.length - 1].index : 1;
    const rowHeaderPx = rowHeaderWidthPx(lastRowIndex);
    const offsets = useMemo(() => (layout ? frozenOffsets(layout, COL_HEADER_PX, rowHeaderPx) : null), [layout, rowHeaderPx]);
    const styles = layout?.styles ?? [];

    const selectedCell = selected && layout ? layout.cells.get(key(selected.row, selected.col)) : undefined;
    const selectedRef = selected ? `${columnLetter(selected.col)}${selected.row}` : '';
    const entryAt = (row: number, col: number): DraftEntry | null => (editing && window_ ? editing.draft.entries[draftKey(window_.index, row, col)] ?? null : null);
    const selectedEntry = selected ? entryAt(selected.row, selected.col) : null;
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

    // ---- typing into a cell (only with `editing`) ------------------------------------------
    // One edit at a time: the drawn cell its input lies over (`row`, `col`), the cell it
    // writes to (`target`: a merge's top-left cell, also for a piece of a merge split at a
    // freeze edge) with what that cell holds in the file (`original`), its text, the text it
    // started with, and where it is typed (`cell`: the input over the cell; `bar`: the
    // formula bar). The target travels with the edit, so a commit after the page changed
    // (a reload after a save, another page asked for while typing) still lands on its own
    // cell. The ref holds the edit as typed now, so a blur after a commit commits nothing
    // twice.
    type EditTarget = { sheetIndex: number; sheetName: string; row: number; col: number };
    type CellEdit = { row: number; col: number; target: EditTarget; original: CellInput; text: string; initial: string; source: 'cell' | 'bar' };
    const [edit, setEditState] = useState<CellEdit | null>(null);
    const editRef = useRef<CellEdit | null>(null);
    const setEdit = (next: CellEdit | null) => { editRef.current = next; setEditState(next); };
    const barRef = useRef<HTMLTextAreaElement>(null);
    const cellInputRef = useRef<HTMLTextAreaElement>(null);
    // Where the caret goes after a line break was put into the text (Alt+Enter).
    const caretRef = useRef<number | null>(null);
    const focusGrid = () => gridRef.current?.focus({ preventScroll: true });
    const startEdit = (row: number, col: number, text: string | null, source: 'cell' | 'bar' = 'cell') => {
        if (!editing || !layout || !window_ || editRef.current) return;
        const target = editTarget(layout, row, col);
        // A piece of a merge whose top-left cell is not on this page: its value is not here.
        if (!target.own) return;
        const cell = layout.cells.get(key(target.row, target.col));
        const initial = barText(cell, entryAt(target.row, target.col), locale);
        setEdit({
            row, col, source, text: text ?? initial, initial, original: cellInputOf(cell),
            target: { sheetIndex: window_.index, sheetName: window_.name, row: target.row, col: target.col },
        });
    };
    const move = (dRow: number, dCol: number) => {
        if (!layout) return;
        const next = stepSelection(layout, selected, dRow, dCol);
        if (!next) return;
        scrollToSelection.current = true;
        setSelected(next);
    };
    /** Ends the edit: a changed text goes to the editor's draft; `false` when the editor
     *  refused it (the draft is full) and the edit stays open. */
    const commitEdit = (): boolean => {
        const ed = editRef.current;
        if (!ed || !editing) return true;
        if (ed.text !== ed.initial && !editing.onCommit(ed.target, ed.text, ed.original)) return false;
        setEdit(null);
        return true;
    };
    const focusEdit = () => (editRef.current?.source === 'bar' ? barRef.current : cellInputRef.current)?.focus({ preventScroll: true });
    const cancelEdit = useCallback(() => {
        if (!editRef.current) return;
        editRef.current = null;
        setEditState(null);
        gridRef.current?.focus({ preventScroll: true });
    }, []);
    // Escape cancels the edit, one layer above full screen; never a window listener.
    useEscapeLayer({ active: !!edit, level: 61, onEscape: cancelEdit });
    useEffect(() => {
        if (!edit) return;
        const input = edit.source === 'cell' ? cellInputRef.current : barRef.current;
        if (!input) return;
        if (caretRef.current !== null) {
            const at = caretRef.current;
            caretRef.current = null;
            input.setSelectionRange(at, at);
            return;
        }
        if (edit.source !== 'cell' || document.activeElement === input) return;
        input.focus({ preventScroll: true });
        const end = input.value.length;
        input.setSelectionRange(end, end);
    }, [edit]);
    // A new page, sheet or reload while a cell is typed into: the edit stays open when its
    // cell is still drawn and still writes the same cell (`editSurvives`); otherwise what was
    // typed is committed to its own cell (its target travels with it), never dropped. A
    // refused commit (the draft is full) keeps the text in the formula bar.
    useEffect(() => {
        const ed = editRef.current;
        if (!ed || !layout || !window_) return;
        if (editSurvives(layout, window_.index, ed)) return;
        if (!commitEdit()) setEdit({ ...ed, source: 'bar' });
    }, [window_, layout]); // eslint-disable-line react-hooks/exhaustive-deps
    /** The keys an edit shares, in the cell and in the formula bar (`editKeyCommand`): Enter
     *  and Tab commit and move, Alt+Enter puts a line break into the text, Ctrl/Cmd+S
     *  commits and saves. Everything else stays in the input. */
    const onEditKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        e.stopPropagation();
        const command = editKeyCommand({ key: e.key, ctrlKey: e.ctrlKey, metaKey: e.metaKey, altKey: e.altKey, shiftKey: e.shiftKey, isComposing: e.nativeEvent.isComposing, keyCode: e.nativeEvent.keyCode });
        if (command.kind === 'newline') {
            e.preventDefault();
            const el = e.currentTarget;
            const ed = editRef.current;
            if (!ed || ed.text.length >= CELL_TEXT_MAX) return;
            const from = el.selectionStart ?? ed.text.length;
            const to = el.selectionEnd ?? from;
            caretRef.current = from + 1;
            setEdit({ ...ed, text: `${ed.text.slice(0, from)}\n${ed.text.slice(to)}` });
            return;
        }
        if (command.kind !== 'commit') return;
        e.preventDefault();
        if (!commitEdit()) return;
        focusGrid();
        // The editor saves the draft as it is now, this commit included.
        if (command.save) editing?.onSave();
        else if (command.move) move(command.move[0], command.move[1]);
    };
    // A refused operation selects its first cell, on its sheet and page: once per request
    // (`nonce`), so a later layout (a resize, another page) does not move the selection back.
    const focusDone = useRef(0);
    useEffect(() => {
        const want = editing?.focus;
        if (!want || want.nonce === focusDone.current || !window_) return;
        if (want.sheetIndex !== window_.index) {
            if (sheet !== want.sheetIndex) selectSheet(want.sheetIndex);
            return;
        }
        if (!layout) return;
        const drawnKey = layout.leads.get(key(want.row, want.col)) ?? key(want.row, want.col);
        const [dr, dc] = drawnKey.split(',').map(Number);
        if (layout.rows.some(r => r.index === dr) && layout.cols.some(c => c.index === dc)) {
            focusDone.current = want.nonce;
            scrollToSelection.current = true;
            setSelected(anchorOf(layout, dr, dc));
        } else if (want.row < window_.first_row || want.row > window_.last_row) {
            goToRow(want.row);
        } else {
            // A hidden row or column: nothing to select there.
            focusDone.current = want.nonce;
        }
    }, [editing?.focus?.nonce, layout]); // eslint-disable-line react-hooks/exhaustive-deps

    const cellAt = (e: React.MouseEvent): { row: number; col: number } | null => {
        const td = (e.target as HTMLElement).closest('td[data-k]');
        if (!td) return null;
        const [row, col] = (td.getAttribute('data-k') || '').split(',').map(Number);
        return Number.isFinite(row) && Number.isFinite(col) ? { row, col } : null;
    };
    const onGridMouseDown = (e: React.MouseEvent) => {
        // A click inside the cell's own input is the input's.
        if ((e.target as HTMLElement).closest('input, textarea')) return;
        const at = cellAt(e);
        if (!at) return;
        if (editing && editRef.current) {
            // The open edit is committed before the selection moves: refused (the draft is
            // full), the selection stays on its cell and the typing goes on there.
            if (!commitEdit()) {
                e.preventDefault();
                focusEdit();
                return;
            }
        } else if (editing && selected && selected.row === at.row && selected.col === at.col) {
            // A click or tap on the cell already selected edits it: a double tap is
            // unreliable on a touch screen.
            e.preventDefault();
            startEdit(at.row, at.col, null);
            return;
        }
        setSelected(at);
    };
    const onGridDoubleClick = (e: React.MouseEvent) => {
        if (!editing || editRef.current || (e.target as HTMLElement).closest('input, textarea')) return;
        const at = cellAt(e);
        if (at) startEdit(at.row, at.col, null);
    };

    const onGridKeyDown = (e: React.KeyboardEvent) => {
        if (!layout) return;
        const command = gridKeyCommand({ key: e.key, ctrlKey: e.ctrlKey, metaKey: e.metaKey, altKey: e.altKey, shiftKey: e.shiftKey, isComposing: e.nativeEvent.isComposing, keyCode: e.nativeEvent.keyCode }, !!editing, !!selected);
        if (command.kind === 'none') return;
        e.preventDefault();
        switch (command.kind) {
            case 'undo': editing?.onUndo(); return;
            case 'redo': editing?.onRedo(); return;
            case 'save': editing?.onSave(); return;
            case 'move': move(command.move[0], command.move[1]); return;
            case 'edit': if (selected) startEdit(selected.row, selected.col, null); return;
            case 'type': if (selected) startEdit(selected.row, selected.col, command.text); return;
            case 'clear': {
                if (!selected || !editing || !window_) return;
                const target = editTarget(layout, selected.row, selected.col);
                if (!target.own) return;
                editing.onCommit({ sheetIndex: window_.index, sheetName: window_.name, row: target.row, col: target.col }, '',
                    cellInputOf(layout.cells.get(key(target.row, target.col))));
            }
        }
    };

    useEffect(() => {
        if (!selected || !scrollToSelection.current) return;
        scrollToSelection.current = false;
        const el = gridRef.current?.querySelector(`td[data-k="${selected.row},${selected.col}"]`);
        if (el && 'scrollIntoView' in el) (el as HTMLElement).scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }, [selected]);

    // The formula bar shows the cell an edit would write: a merge's top-left cell.
    const selectedTarget = selected && layout && editing ? editTarget(layout, selected.row, selected.col) : null;
    const shownBar = selectedTarget
        ? barText(layout?.cells.get(key(selectedTarget.row, selectedTarget.col)), entryAt(selectedTarget.row, selectedTarget.col), locale)
        : barText(selectedCell, selectedEntry, locale);
    // The rows with unsaved edits on the sheet on screen; every other row keeps its props, so
    // a keystroke re-renders the row it lands in. A merge's edit shows in every piece that
    // shows the merge's text (`textPieces`: a merge split at the frozen columns shows it
    // across the edge), with the pending mark on the first.
    const piecesByCell = useMemo(() => (layout ? textPieces(layout) : new Map<string, string[]>()), [layout]);
    const pendingRows = useMemo(() => {
        const rows = new Map<number, Map<number, PendingText>>();
        if (!editing || !window_ || !layout) return rows;
        for (const e of Object.values(editing.draft.entries)) {
            if (e.sheetIndex !== window_.index) continue;
            const cellKey = key(e.row, e.col);
            const cell = layout.cells.get(cellKey);
            const style = cell ? layout.styles[cell.style] : undefined;
            const text = inputText(e.input, locale);
            const align = draftAlign(e.input, style);
            (piecesByCell.get(cellKey) ?? [cellKey]).forEach((drawn, i) => {
                const [row, col] = drawn.split(',').map(Number);
                const map = rows.get(row) ?? new Map<number, PendingText>();
                map.set(col, { text, align, mark: i === 0 });
                rows.set(row, map);
            });
        }
        return rows;
    }, [editing?.draft, window_, layout, locale, piecesByCell]); // eslint-disable-line react-hooks/exhaustive-deps
    const editCell = edit && layout ? layout.cells.get(key(edit.target.row, edit.target.col)) : undefined;
    const editCss = edit ? cellCss(editCell, editCell ? layout?.styles[editCell.style] : undefined) : null;
    const editLines = edit ? edit.text.split('\n') : [];
    const cellEditor = edit && edit.source === 'cell' && editCss ? (
        // A text area, so a line break in the cell's text survives the edit (Alt+Enter puts
        // one in, as in Excel); Enter commits.
        <textarea
            ref={cellInputRef}
            rows={1}
            wrap="off"
            spellCheck={false}
            aria-label={t('cellEditor', { ref: `${columnLetter(edit.target.col)}${edit.target.row}` })}
            maxLength={CELL_TEXT_MAX}
            value={edit.text}
            onChange={(e) => { const ed = editRef.current; if (ed) setEdit({ ...ed, text: e.target.value }); }}
            onKeyDown={onEditKeyDown}
            onBlur={(e) => {
                // Into the formula bar the edit moves along; anywhere else it is committed.
                if (e.relatedTarget && e.relatedTarget === barRef.current) return;
                commitEdit();
            }}
            onMouseDown={(e) => e.stopPropagation()}
            style={{
                position: 'absolute', left: 0, top: 0, zIndex: 30, boxSizing: 'border-box',
                minHeight: '100%', height: `calc(${editLines.length * 1.3}em + 4px)`,
                minWidth: '100%', width: `calc(${Math.min(Math.max(...editLines.map(l => l.length)) + 2, 60)}ch + 8px)`,
                fontFamily: editCss.fontFamily, fontSize: editCss.fontSize, fontWeight: editCss.fontWeight as React.CSSProperties['fontWeight'],
                fontStyle: editCss.fontStyle as React.CSSProperties['fontStyle'], color: '#000000', lineHeight: 1.3,
                background: '#ffffff', border: `2px solid ${SELECT}`, padding: '0 2px', outline: 'none', margin: 0,
                resize: 'none', overflow: 'hidden', whiteSpace: 'pre',
            }}
        />
    ) : null;

    const links = window_ ? pageLinks(window_, pageRows) : { prev: null, next: null };
    // A calculation note says more than "no saved result": the warning then stays out.
    const calc = calcNotes(model, !!failure);
    const notes = warningCodes(model?.warnings).filter(code => !(code === 'chartsheet' && !window_) && !(code === 'no_cached_values' && calc.length > 0));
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

    const editButton = (dark: boolean) => onEdit && !editing && (
        <button
            type="button"
            onClick={() => { setExpanded(false); onEdit(); }}
            title={t('editTitle')}
            aria-label={t('editTitle')}
            className={cn(
                'touch-target justify-center flex items-center gap-1 text-xs px-2 py-1 rounded transition-colors shrink-0',
                dark ? 'bg-[#3e3e3e] hover:bg-[#4e4e4e] text-gray-100' : 'border border-gray-200 bg-white text-gray-700 hover:bg-gray-50',
            )}
        >
            <PenLine className="w-3.5 h-3.5" />
            <span className="max-md:hidden">{t('edit')}</span>
        </button>
    );

    // Save, Undo and Redo of the grid editor, before Download; the labels fold away below md.
    const editControls = editing && (<>
        {editing.dirty && (
            <span className="flex items-center gap-1 shrink-0 text-[11px] text-amber-300" title={t('unsaved')}>
                <span className="h-1.5 w-1.5 rounded-full bg-amber-400" aria-hidden />
                <span className="max-md:hidden">{t('unsaved')}</span>
                <span className="sr-only md:hidden">{t('unsaved')}</span>
            </span>
        )}
        <button
            type="button"
            onClick={() => editing.onUndo()}
            disabled={!editing.canUndo}
            title={tc('undoWithShortcut', { shortcut: shortcuts.undo })}
            aria-label={tc('undo')}
            className="touch-target flex items-center justify-center p-1 rounded text-gray-300 hover:bg-[#3e3e3e] hover:text-white disabled:opacity-40 disabled:hover:bg-transparent shrink-0"
        >
            <Undo2 className="w-3.5 h-3.5" />
        </button>
        <button
            type="button"
            onClick={() => editing.onRedo()}
            disabled={!editing.canRedo}
            title={tc('redoWithShortcut', { shortcut: shortcuts.redo })}
            aria-label={tc('redo')}
            className="touch-target flex items-center justify-center p-1 rounded text-gray-300 hover:bg-[#3e3e3e] hover:text-white disabled:opacity-40 disabled:hover:bg-transparent shrink-0"
        >
            <Redo2 className="w-3.5 h-3.5" />
        </button>
        <button
            type="button"
            // The cell being typed into is part of what is saved.
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => { if (commitEdit()) editing.onSave(); }}
            disabled={!editing.canSave && !(edit && edit.text !== edit.initial)}
            title={t('saveTitle', { shortcut: saveShortcut })}
            aria-label={t('save')}
            className="touch-target justify-center flex items-center gap-1 text-xs px-2 py-1 rounded bg-[#217346] text-white hover:bg-[#1b5e3a] disabled:opacity-40 disabled:hover:bg-[#217346] shrink-0"
        >
            {editing.saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
            <span className="max-md:hidden">{editing.saving ? t('saving') : t('save')}</span>
        </button>
    </>);

    const header = (
        <div className="flex items-center gap-2 px-3 py-2 max-lg:pl-12 bg-[#2d2d2d] border-b border-[#3e3e3e] shrink-0 text-white">
            <FileSpreadsheet className="w-4 h-4 text-green-400 shrink-0" aria-hidden />
            <span className="flex-1 min-w-0 text-sm font-medium text-gray-200 truncate" title={filePath}>{name}</span>
            {/* While editing on a phone the name needs the badge's room. */}
            <span className={cn('text-[10px] font-mono px-1.5 py-0.5 rounded bg-green-600/30 text-green-300 shrink-0', editing && 'max-md:hidden')}>{badge}</span>
            {addToChatButton(true)}
            {editButton(true)}
            {editControls}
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
            {editButton(false)}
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
                {editing?.banner}
                {/* Formula bar */}
                <div className="flex items-stretch h-7 border-b border-[#d4d4d4] bg-white text-[12px] text-[#1f1f1f] shrink-0" role="group" aria-label={t('formulaBar')}>
                    <div className="w-20 shrink-0 px-2 flex items-center border-r border-[#d4d4d4] font-mono truncate" aria-label={t('nameBox')} title={t('nameBox')}>{selectedRef}</div>
                    <div className="px-2 flex items-center italic font-serif text-[#6b6b6b] border-r border-[#d4d4d4] shrink-0" aria-hidden>fx</div>
                    {editing ? (
                        // The formula bar edits the selected cell, as in Excel. The text area is
                        // exactly one line high inside a box that holds the padding and the focus
                        // ring: a cell with line breaks shows its first line, and nothing of the
                        // second peeks out of the padding (the cell's own input shows them all).
                        <div className="flex-1 min-w-0 px-2 flex items-center bg-white focus-within:ring-1 focus-within:ring-inset focus-within:ring-[#217346]">
                            <textarea
                                ref={barRef}
                                rows={1}
                                wrap="off"
                                spellCheck={false}
                                aria-label={t('formulaInput')}
                                disabled={!selected}
                                maxLength={CELL_TEXT_MAX}
                                value={edit ? edit.text : shownBar}
                                onFocus={() => {
                                    if (!selected) return;
                                    if (editRef.current) setEdit({ ...editRef.current, source: 'bar' });
                                    else startEdit(selected.row, selected.col, null, 'bar');
                                }}
                                onChange={(e) => { const ed = editRef.current; if (ed) setEdit({ ...ed, text: e.target.value }); }}
                                onKeyDown={onEditKeyDown}
                                onBlur={() => { if (editRef.current?.source === 'bar') commitEdit(); }}
                                className="block w-full min-w-0 h-[18px] p-0 bg-white text-[12px] leading-[18px] text-[#1f1f1f] outline-none resize-none overflow-hidden whitespace-pre disabled:bg-white"
                            />
                        </div>
                    ) : (
                        <div className="flex-1 min-w-0 px-2 flex items-center select-text" title={shownBar}>
                            <span className="truncate">{shownBar}</span>
                        </div>
                    )}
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
                        onDoubleClick={onGridDoubleClick}
                        // `isolate`: the sticky headers' z-indexes stay inside the grid, so they
                        // never draw over what sits beside it (the Document Viewer's list).
                        // While editing, the selected cell's outline shows where the keyboard is;
                        // the grid's own ring would show only as a stray line under the sticky
                        // headers.
                        className={cn('vaf-xl-grid relative isolate flex-1 min-h-0 overflow-auto bg-white focus:outline-none overscroll-contain',
                            !editing && 'focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#217346]')}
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
                                        pending={pendingRows.get(r.index)}
                                        editCol={edit && edit.row === r.index && edit.source === 'cell' ? edit.col : -1}
                                        editor={edit && edit.row === r.index && edit.source === 'cell' ? cellEditor : undefined}
                                        pendingLabel={editing ? t('pendingMark') : undefined}
                                    />
                                ))}
                            </tbody>
                        </table>
                    </div>
                ) : (
                    <div className="flex flex-1 items-center justify-center p-6 text-sm text-gray-600 bg-white">{t('warn_chartsheet')}</div>
                )}
                {/* Paging and notes */}
                {(window_?.truncated || notes.length > 0 || calc.length > 0 || failure || loading) && (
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
                        {calc.map(note => (
                            <div key={note.key} className="flex items-center gap-1.5 flex-wrap" aria-live="polite">
                                {note.busy && <Loader2 className="w-3 h-3 animate-spin text-[#217346]" />}
                                <span>{note.reason ? t(note.key, { reason: t(note.reason) }) : t(note.key)}</span>
                                {note.retry && !loading && (
                                    <button type="button" onClick={retryCalculation} className="px-1.5 py-0.5 rounded border border-[#d4d4d4] bg-white text-[#444]">{t('retry')}</button>
                                )}
                            </div>
                        ))}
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
