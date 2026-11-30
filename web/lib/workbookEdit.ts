// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * The grid editor's pure half: what a typed text means in a cell, the draft of cell edits,
 * and how the draft becomes the operations `vaf.edit_workbook` applies (vaf/core/
 * workbook_edit.py, `set_values`). No React; tested in node by
 * tests/test_spreadsheet_editor_web.py.
 *
 * Typing follows the reader's UI language for numbers and short dates, as Excel follows
 * the system's: `1.798,25` and `1.3.2026` in German, `1,798.25` and `3/1/2026` in English.
 * The two facts per language (the separators and the short date) are mirrored from
 * vaf/core/excel_numfmt.py `_LOCALES` (`decimal`, `group`, `builtins[14]`); a guard test
 * pins the mirror. Formulas are typed as the file stores them, in English with commas.
 *
 * NAMED BOUNDARY: the parser lives here, not in vaf/core, because the web grid is its one
 * consumer (the agent sends typed JSON, the CLI has no grid editor). A second consumer, a
 * TUI editor for example, moves it into vaf/core.
 */

import type { CellModel, CellStyle } from '@/lib/workbookGrid';
import { columnLetter } from '@/lib/workbookGrid';

// ---- what a cell holds --------------------------------------------------------------------

export type CellInput =
    | { kind: 'empty' }
    | { kind: 'formula'; text: string }
    | { kind: 'number'; value: number }
    | { kind: 'bool'; value: boolean }
    /** `YYYY-MM-DD`, or `YYYY-MM-DDTHH:MM` with optional `:SS`. */
    | { kind: 'date'; iso: string }
    | { kind: 'text'; value: string };

export interface LocaleInput {
    decimal: string;
    group: string;
    dateOrder: 'DMY' | 'MDY' | 'YMD';
    dateSep: string;
    /** The short date pads day and month to two digits (`dd.mm.yyyy`). */
    pad: boolean;
}

/** Mirror of excel_numfmt `_LOCALES`: `decimal`, `group`, and the order, separator and
 *  padding of `builtins[14]`. One entry per line; the guard test reads them. */
export const LOCALE_INPUT: Record<string, LocaleInput> = {
    en: { decimal: '.', group: ',', dateOrder: 'MDY', dateSep: '/', pad: false },
    de: { decimal: ',', group: '.', dateOrder: 'DMY', dateSep: '.', pad: true },
    ja: { decimal: '.', group: ',', dateOrder: 'YMD', dateSep: '/', pad: true },
    ko: { decimal: '.', group: ',', dateOrder: 'YMD', dateSep: '-', pad: true },
    th: { decimal: '.', group: ',', dateOrder: 'DMY', dateSep: '/', pad: false },
    tr: { decimal: ',', group: '.', dateOrder: 'DMY', dateSep: '.', pad: true },
    zh: { decimal: '.', group: ',', dateOrder: 'YMD', dateSep: '-', pad: false },
};

/** The locale's typing facts; an unknown one types as English, as `resolve_locale` does. */
export function localeInput(locale: string | undefined): LocaleInput {
    const base = String(locale || '').trim().replace('_', '-').toLowerCase().split('-')[0];
    return Object.prototype.hasOwnProperty.call(LOCALE_INPUT, base) ? LOCALE_INPUT[base] : LOCALE_INPUT.en;
}

/** Excel's numbers stay below 1E+308; `edit_workbook` refuses anything larger. */
const NUMBER_LIMIT = 1e308;
/** Excel's cell holds at most this many characters (also the in-cell input's maxLength). */
export const CELL_TEXT_MAX = 32767;

function escapeRe(text: string): string {
    return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

const numberPatterns = new Map<string, RegExp>();

function numberPattern(loc: LocaleInput): RegExp {
    const k = loc.decimal + loc.group;
    let re = numberPatterns.get(k);
    if (!re) {
        const g = escapeRe(loc.group);
        const d = escapeRe(loc.decimal);
        re = new RegExp(`^[+-]?(\\d{1,3}(${g}\\d{3})+|\\d+)(${d}\\d+)?([eE][+-]?\\d+)?$`);
        numberPatterns.set(k, re);
    }
    return re;
}

const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_DATETIME = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/;

function realDate(y: number, m: number, d: number): boolean {
    if (!(y >= 1900 && y <= 9999 && m >= 1 && m <= 12 && d >= 1)) return false;
    const days = [31, (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    return d <= days[m - 1];
}

function pad2(n: number): string {
    return n < 10 ? `0${n}` : String(n);
}

/** The strict ISO forms `edit_workbook` reads as a date: a real date from 1900 on. */
function isoMoment(text: string): string | null {
    let m = ISO_DATE.exec(text);
    if (m) return realDate(+m[1], +m[2], +m[3]) ? text : null;
    m = ISO_DATETIME.exec(text);
    if (m && realDate(+m[1], +m[2], +m[3]) && +m[4] <= 23 && +m[5] <= 59 && (m[6] === undefined || +m[6] <= 59)) return text;
    return null;
}

/** The locale's short date (1-2 digit day and month, a 4-digit year), as ISO, or null. */
function shortDate(text: string, loc: LocaleInput): string | null {
    const parts = text.split(loc.dateSep);
    if (parts.length !== 3 || !parts.every(p => /^\d+$/.test(p))) return null;
    const pick = { DMY: [2, 1, 0], MDY: [2, 0, 1], YMD: [0, 1, 2] }[loc.dateOrder];
    const [ys, ms, ds] = pick.map(i => parts[i]);
    if (ys.length !== 4 || ms.length > 2 || ds.length > 2) return null;
    const [y, m, d] = [+ys, +ms, +ds];
    return realDate(y, m, d) ? `${ys}-${pad2(m)}-${pad2(d)}` : null;
}

/** What a typed text means in a cell, as Excel reads it in the reader's language. The text
 *  is trimmed at its ends, except what follows a leading `'`, which is kept as typed. */
export function parseCellInput(raw: string, locale?: string): CellInput {
    const loc = localeInput(locale);
    const source = typeof raw === 'string' ? raw : '';
    const lead = source.replace(/^\s+/, '');
    if (lead.startsWith("'")) return { kind: 'text', value: lead.slice(1) };
    const text = source.trim();
    if (text === '') return { kind: 'empty' };
    if (text.length > 1 && text.startsWith('=')) return { kind: 'formula', text };
    const upper = text.toUpperCase();
    if (upper === 'TRUE' || upper === 'FALSE') return { kind: 'bool', value: upper === 'TRUE' };
    if (numberPattern(loc).test(text)) {
        const plain = text.split(loc.group).join('').replace(loc.decimal, '.');
        const value = Number(plain);
        if (Number.isFinite(value) && Math.abs(value) < NUMBER_LIMIT) return { kind: 'number', value };
    }
    const iso = isoMoment(text) ?? shortDate(text, loc);
    if (iso !== null) return { kind: 'date', iso };
    return { kind: 'text', value: text };
}

/** A number as the formula bar shows it: 15 significant digits, no grouping, the locale's
 *  decimal separator, `E` for an exponent. */
export function numberText(value: number, locale?: string): string {
    const loc = localeInput(locale);
    const plain = Number(value.toPrecision(15)).toString().replace('e', 'E');
    return loc.decimal === '.' ? plain : plain.replace('.', loc.decimal);
}

/** Two inputs are the same value (a number's zero and negative zero alike). */
export function sameInput(a: CellInput, b: CellInput): boolean {
    if (a.kind !== b.kind) return false;
    switch (a.kind) {
        case 'empty': return true;
        case 'formula': return a.text === (b as typeof a).text;
        case 'date': return a.iso === (b as typeof a).iso;
        case 'number': return a.value === (b as typeof a).value || (a.value === 0 && (b as typeof a).value === 0);
        default: return a.value === (b as typeof a).value;
    }
}

/** What an edit starts with and what the formula bar shows for an input. Read back with
 *  `parseCellInput` in the same locale it is the same input (numbers at the 15 digits a
 *  cell keeps): a text that would read as anything else gets Excel's `'` prefix. */
export function inputText(input: CellInput, locale?: string): string {
    const loc = localeInput(locale);
    switch (input.kind) {
        case 'empty': return '';
        case 'formula': return input.text;
        case 'number': return numberText(input.value, locale);
        case 'bool': return input.value ? 'TRUE' : 'FALSE';
        case 'date': {
            const m = ISO_DATE.exec(input.iso);
            if (!m) return input.iso;
            const [y, mo, d] = [m[1], +m[2], +m[3]];
            const ms = loc.pad ? pad2(mo) : String(mo);
            const ds = loc.pad ? pad2(d) : String(d);
            const parts = { DMY: [ds, ms, y], MDY: [ms, ds, y], YMD: [y, ms, ds] }[loc.dateOrder];
            return parts.join(loc.dateSep);
        }
        case 'text': {
            const plain = input.value;
            return sameInput(parseCellInput(plain, locale), input) ? plain : `'${plain}`;
        }
    }
}

const MODEL_MOMENT = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?)?$/;

/** A cell of the model as an input: the formula, the number, the boolean, the date (a
 *  date-time at midnight as the date alone); an error, a duration and a time of day as the
 *  text the cell shows, which a save writes back as text only when the person edits it. */
export function cellInputOf(cell: CellModel | null | undefined): CellInput {
    if (!cell) return { kind: 'empty' };
    if (cell.formula) return { kind: 'formula', text: cell.formula };
    const v = cell.value;
    if (cell.kind === 'number' && typeof v === 'number' && Number.isFinite(v)) return { kind: 'number', value: v };
    if (cell.kind === 'bool' && typeof v === 'boolean') return { kind: 'bool', value: v };
    if (cell.kind === 'date' && typeof v === 'string') {
        const m = MODEL_MOMENT.exec(v);
        if (m && realDate(+m[1], +m[2], +m[3])) {
            const date = `${m[1]}-${m[2]}-${m[3]}`;
            if (m[4] === undefined || (m[4] === '00' && m[5] === '00' && m[6] === '00')) return { kind: 'date', iso: date };
            return { kind: 'date', iso: `${date}T${m[4]}:${m[5]}:${m[6]}` };
        }
    }
    if (cell.kind === 'text' && typeof v === 'string') return { kind: 'text', value: v };
    if (cell.kind === 'date' || cell.kind === 'error') {
        const shown = cell.display || (v == null ? '' : String(v));
        return shown ? { kind: 'text', value: shown } : { kind: 'empty' };
    }
    if (typeof v === 'string' && v !== '') return { kind: 'text', value: v };
    return { kind: 'empty' };
}

/** The formula bar's text for a cell: the draft's input first, else the cell's. */
export function barText(cell: CellModel | null | undefined, entry: DraftEntry | null | undefined, locale?: string): string {
    return inputText(entry ? entry.input : cellInputOf(cell), locale);
}

const STRICT_ISO = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?)?$/;

/** The JSON value `set_values` types back into exactly this input (vaf/core/workbook_edit.py
 *  `_store`): `""` empties the cell and keeps its style, `=...` is a formula, a number or
 *  boolean as given, a date as ISO, and a text with `'` when it would read as anything
 *  else (a leading `=` or `'`, the ISO date shape, nothing at all). */
export function toOperationValue(input: CellInput): string | number | boolean {
    switch (input.kind) {
        case 'empty': return '';
        case 'formula': return input.text;
        case 'number': return input.value;
        case 'bool': return input.value;
        case 'date': return input.iso;
        case 'text': {
            const v = input.value;
            return v === '' || v.startsWith('=') || v.startsWith("'") || STRICT_ISO.test(v) ? `'${v}` : v;
        }
    }
}

/** Where a pending value sits in its cell: the style's own alignment, otherwise Excel's
 *  General (numbers and dates right, booleans centred, the rest left). */
export function draftAlign(input: CellInput, style: CellStyle | null | undefined): 'left' | 'right' | 'center' | 'justify' {
    const own = style && typeof style.align_h === 'string' ? style.align_h : 'general';
    if (own === 'right') return 'right';
    if (own === 'center' || own === 'centerContinuous') return 'center';
    if (own === 'justify' || own === 'distributed') return 'justify';
    if (own === 'left' || own === 'fill') return 'left';
    if (input.kind === 'number' || input.kind === 'date') return 'right';
    if (input.kind === 'bool') return 'center';
    return 'left';
}

// ---- the draft ----------------------------------------------------------------------------

export interface DraftEntry {
    sheetIndex: number;
    sheetName: string;
    row: number;
    col: number;
    input: CellInput;
}

/** The cell edits not saved yet. Immutable: every change returns a new draft. */
export interface SheetDraft {
    entries: Record<string, DraftEntry>;
}

/** `edit_workbook` takes at most 200 operations; the draft makes one per edited row. */
export const MAX_DRAFT_ROWS = 200;

export const EMPTY_DRAFT: SheetDraft = { entries: {} };

export function draftKey(sheetIndex: number, row: number, col: number): string {
    return `${sheetIndex}:${row}:${col}`;
}

export function draftWith(draft: SheetDraft, entry: DraftEntry): SheetDraft {
    return { entries: { ...draft.entries, [draftKey(entry.sheetIndex, entry.row, entry.col)]: entry } };
}

export function draftWithout(draft: SheetDraft, k: string): SheetDraft {
    if (!Object.prototype.hasOwnProperty.call(draft.entries, k)) return draft;
    const entries = { ...draft.entries };
    delete entries[k];
    return { entries };
}

export function draftSize(draft: SheetDraft | null | undefined): number {
    return draft ? Object.keys(draft.entries).length : 0;
}

/** How many distinct rows (per sheet) the draft edits: one operation each. */
export function draftRows(draft: SheetDraft | null | undefined): number {
    if (!draft) return 0;
    const rows = new Set<string>();
    for (const e of Object.values(draft.entries)) rows.add(`${e.sheetIndex}:${e.row}`);
    return rows.size;
}

export type SetValuesOperation = { op: 'set_values'; sheet: string; start: string; values: Array<Array<string | number | boolean | null>> };

/** The draft after one committed cell, or null when nothing changes. `original` is what the
 *  cell holds in the file: typing it back takes the cell out of the draft. `full` is set when
 *  the commit would make the draft edit more than `MAX_DRAFT_ROWS` rows: it is refused, and
 *  the draft stays as it was. */
export function draftAfterCommit(draft: SheetDraft, cell: { sheetIndex: number; sheetName: string; row: number; col: number },
                                 input: CellInput, original: CellInput): { draft: SheetDraft; full: boolean } | null {
    const k = draftKey(cell.sheetIndex, cell.row, cell.col);
    const pending = draft.entries[k];
    if (sameInput(input, pending ? pending.input : original)) return null;
    const next = sameInput(input, original) ? draftWithout(draft, k) : draftWith(draft, { ...cell, input });
    if (draftRows(next) > MAX_DRAFT_ROWS) return { draft, full: true };
    return { draft: next, full: false };
}

/** The draft as `set_values` operations: one per sheet and row, from the row's lowest to
 *  its highest edited column, `null` (leave the cell) in between, ordered by sheet, then
 *  row; `cells[i]` names operation `i`'s range (`B4:D4`), to map a refused operation back
 *  to its cells. Never more than `MAX_DRAFT_ROWS` operations. */
export function draftToOperations(draft: SheetDraft): { operations: SetValuesOperation[]; cells: string[] } {
    const rows = new Map<string, DraftEntry[]>();
    for (const e of Object.values(draft.entries)) {
        const k = `${e.sheetIndex}:${e.row}`;
        const list = rows.get(k);
        if (list) list.push(e); else rows.set(k, [e]);
    }
    const ordered = [...rows.values()].sort((a, b) => (a[0].sheetIndex - b[0].sheetIndex) || (a[0].row - b[0].row)).slice(0, MAX_DRAFT_ROWS);
    const operations: SetValuesOperation[] = [];
    const cells: string[] = [];
    for (const list of ordered) {
        let lo = Infinity;
        let hi = -Infinity;
        for (const e of list) { lo = Math.min(lo, e.col); hi = Math.max(hi, e.col); }
        const values: Array<string | number | boolean | null> = new Array(hi - lo + 1).fill(null);
        for (const e of list) values[e.col - lo] = toOperationValue(e.input);
        const { row, sheetName } = list[0];
        operations.push({ op: 'set_values', sheet: sheetName, start: `${columnLetter(lo)}${row}`, values: [values] });
        cells.push(lo === hi ? `${columnLetter(lo)}${row}` : `${columnLetter(lo)}${row}:${columnLetter(hi)}${row}`);
    }
    return { operations, cells };
}

/** The draft after a save that carried `sent`: every entry the save wrote leaves it; an
 *  edit made while the save was out (another cell, or the same cell changed again) stays. */
export function settleDraft(current: SheetDraft, sent: SheetDraft): SheetDraft {
    const entries: Record<string, DraftEntry> = {};
    for (const [k, e] of Object.entries(current.entries)) {
        const was = sent.entries[k];
        if (was && sameInput(was.input, e.input)) continue;
        entries[k] = e;
    }
    return { entries };
}

/** Whether a refused row still holds what the refused save sent: the same cells of that
 *  sheet and row with the same input. A refusal stands only while it does; once the person
 *  changed the row (typing, Undo, Redo, also while the save was out), the refusal is about
 *  text that is no longer there and is not shown. */
export function refusedRowUnchanged(current: SheetDraft, sent: SheetDraft, sheetName: string, row: number): boolean {
    const rowOf = (draft: SheetDraft) => Object.entries(draft.entries).filter(([, e]) => e.sheetName === sheetName && e.row === row);
    const now = rowOf(current);
    const then = rowOf(sent);
    if (now.length !== then.length) return false;
    return then.every(([k, e]) => {
        const other = current.entries[k];
        return !!other && other.sheetName === sheetName && other.row === row && sameInput(other.input, e.input);
    });
}

/** The revision the editor keeps after a page loaded at `loaded`. A draft made against
 *  `known` keeps that revision while it is unsaved, and the file's change is reported, so
 *  the banner asks; a clean editor follows the file. A load that names no revision (a
 *  workbook over 20 MB) says nothing about the file: the known one stays, so only the
 *  first save of such a workbook meets the conflict banner. */
export function revisionAfterLoad(known: string | null | undefined, loaded: string | null | undefined, dirty: boolean): { revision: string | null; external: boolean } {
    const k = known ?? null;
    const l = loaded ?? null;
    if (l === null) return { revision: k, external: false };
    if (k === null || k === l) return { revision: l, external: false };
    if (dirty) return { revision: k, external: true };
    return { revision: l, external: false };
}

// ---- what a save answers ------------------------------------------------------------------

/** The catalogue key (`spreadsheet.*`) of every reason code `vaf.RECALC_REASON_CODES`
 *  holds. A guard test fails when the framework gains a code this table does not word. */
export const RECALC_REASON_KEYS: Record<string, string> = {
    unavailable: 'recalc_unavailable',
    no_container: 'recalc_no_container',
    no_soffice: 'recalc_no_soffice',
    off: 'recalc_off',
    skipped: 'recalc_skipped',
    busy: 'recalc_busy',
    no_time: 'recalc_no_time',
    timeout: 'recalc_timeout',
    not_started: 'recalc_not_started',
    no_result: 'recalc_no_result',
    too_large: 'recalc_too_large',
    unreadable_result: 'recalc_unreadable_result',
    unreadable_file: 'recalc_unreadable_file',
    too_complex: 'recalc_too_complex',
    refused_copy: 'recalc_refused_copy',
};

export interface RecalcAnswer {
    state: string;
    reason_code: string;
    formulas: number;
    calculated: number;
    not_calculated: number;
    pending: number;
    errors: Array<{ sheet: string; ref: string; code: string; written: boolean }>;
    errors_more: number;
}

/** One line of the notice after a save: a catalogue key and its values; `reasonKey` is
 *  the catalogue key of the `{reason}` its message names. */
export type NoticeLine = { key: string; values?: Record<string, string | number>; reasonKey?: string };

/** The lines that say the save happened; every notice opens with one of them. */
const SAVED_LINES = new Set(['recalcCalculated', 'recalcErrors', 'recalcErrorsMore', 'recalcNotCalculated', 'saved']);

/** What the grid says after a save about its formulas: calculated, the formulas that show
 *  an error with their cells, or why they were not calculated here and what to do. Every
 *  notice opens with the save itself ("Saved."), so a save of a workbook without formulas
 *  is confirmed too. The save stands in every case; this is a notice, never a failed save. */
export function recalcNotice(recalc: RecalcAnswer | null | undefined): { lines: NoticeLine[]; warn: boolean } {
    if (!recalc || typeof recalc !== 'object') return { lines: [], warn: false };
    const lines: NoticeLine[] = [];
    let warn = false;
    const count = (n: unknown) => (typeof n === 'number' && Number.isFinite(n) && n > 0 ? Math.floor(n) : 0);
    if (recalc.state === 'calculated') {
        const errors = Array.isArray(recalc.errors) ? recalc.errors : [];
        const more = count(recalc.errors_more);
        if (errors.length > 0) {
            warn = true;
            const named = errors.map(e => `${quoteSheet(String(e.sheet))}!${String(e.ref)} ${String(e.code)}`).join(', ');
            lines.push({ key: more ? 'recalcErrorsMore' : 'recalcErrors', values: { cells: named, more } });
        } else if (count(recalc.calculated)) {
            lines.push({ key: 'recalcCalculated', values: { count: count(recalc.calculated) } });
        }
    } else if (recalc.state !== 'no_formulas') {
        const formulas = recalc.state === 'failed' && count(recalc.pending) ? count(recalc.pending) : count(recalc.formulas);
        if (formulas) {
            warn = true;
            const reasonKey = RECALC_REASON_KEYS[recalc.reason_code] ?? 'recalc_unknown';
            lines.push({ key: 'recalcNotCalculated', values: { count: formulas }, reasonKey });
        }
    }
    if (count(recalc.not_calculated)) {
        warn = true;
        lines.push({ key: 'recalcSomeNotCalculated', values: { count: count(recalc.not_calculated) } });
    }
    if (!lines.length || !SAVED_LINES.has(lines[0].key)) lines.unshift({ key: 'saved' });
    return { lines, warn };
}

function quoteSheet(name: string): string {
    return /^[A-Za-z_][A-Za-z0-9_.]*$/.test(name) ? name : `'${name.replace(/'/g, "''")}'`;
}

/** A catalogue key: the namespace and the key in it. */
export type MessageKey = { ns: 'spreadsheet' | 'editorFile'; key: string };

/** The catalogue key for a refused save, by the code and status the route answers with;
 *  null keeps the server's own sentence. */
export function saveFailureKey(code: string | undefined, status: number | undefined): MessageKey | null {
    const sheet = (key: string): MessageKey => ({ ns: 'spreadsheet', key });
    if (status === 413) return sheet('saveTooLarge');
    if (status === 429 || code === 'save_in_progress') return sheet('saveInProgress');
    switch (code) {
        case 'reader_busy': return { ns: 'editorFile', key: 'readerBusySave' };
        case 'reader_unavailable': return { ns: 'editorFile', key: 'readerUnavailableSave' };
        case 'not_installed': return sheet('notInstalled');
        case 'invalid':
        case 'xls':
        case 'encrypted': return sheet('saveUnreadable');
        case 'too_large':
        case 'too_many_cells': return sheet('saveWorkbookTooLarge');
        case 'attachment_without_chat': return sheet('attachmentWithoutChat');
        default:
            if (status === 403) return sheet('forbidden');
            if (status === 404) return sheet('notFound');
            return null;
    }
}

/** The catalogue key (`spreadsheet.*`) that words a refused cell, by the refusal's code
 *  (`WorkbookOperationError.CODES`, sent by the save route): what was refused and what to
 *  change in the cell. A code this table does not know reads as the general one; a guard
 *  test fails when the framework gains a code without words here. */
export const REFUSAL_KEYS: Record<string, string> = {
    refused_function: 'refused_function',
    unencoded_function: 'refused_unencoded_function',
    another_workbook: 'refused_another_workbook',
    file_path: 'refused_file_path',
    dde_link: 'refused_dde_link',
    hyperlink_target: 'refused_hyperlink_target',
    semicolon: 'refused_semicolon',
    decimal_comma: 'refused_decimal_comma',
    foreign_function: 'refused_foreign_function',
    hidden_character: 'refused_hidden_character',
    at_operator: 'refused_at_operator',
    formula_too_long: 'refused_formula_too_long',
    formula_empty: 'refused_formula_empty',
    formula_too_complex: 'refused_formula_too_complex',
    formula_invalid: 'refused_formula_invalid',
    text_too_long: 'refused_text_too_long',
    control_character: 'refused_control_character',
    number_too_large: 'refused_number_too_large',
    value_type: 'refused_other',
    merged_cell: 'refused_merged_cell',
    other: 'refused_other',
};

/** A refused save's words: the catalogue key and its values (the cell, from the route or
 *  the operation's range, and the function a refused function names). */
export function refusalMessage(refusal: { code?: string; cell?: string; function?: string } | null | undefined,
                               range: string): { key: string; values: Record<string, string> } {
    const code = refusal && typeof refusal.code === 'string' ? refusal.code : 'other';
    const key = Object.prototype.hasOwnProperty.call(REFUSAL_KEYS, code) ? REFUSAL_KEYS[code] : 'refused_other';
    const cell = refusal && typeof refusal.cell === 'string' && /^[A-Z]{1,3}[1-9][0-9]{0,6}$/.test(refusal.cell) ? refusal.cell : range;
    const name = refusal && typeof refusal.function === 'string' && /^[A-Z0-9_.]{1,40}$/.test(refusal.function) ? refusal.function : '';
    return { key, values: { cell, name } };
}

// ---- the keys ----------------------------------------------------------------------------

export interface KeyInfo {
    key: string;
    ctrlKey: boolean;
    metaKey: boolean;
    altKey: boolean;
    shiftKey: boolean;
    isComposing?: boolean;
    /** The event's legacy `keyCode`: 229 marks a key an input method is handling. */
    keyCode?: number;
}

/** A key an input method (Chinese, Japanese, Korean) is handling: its own Enter confirms the
 *  conversion, never a commit. Safari ends the composition BEFORE the confirming Enter's
 *  keydown, which then has `isComposing` false and only `keyCode` 229 says what it is. */
export function composing(e: KeyInfo): boolean {
    return !!e.isComposing || e.keyCode === 229;
}

/** What a key does while a cell is typed into (in the cell or in the formula bar), as in
 *  Excel: Enter commits and moves down (Shift: up), Tab right (Shift: left), Alt+Enter puts
 *  a line break into the text, Ctrl/Cmd+S commits and saves. Every save that follows a
 *  commit asks for the save; whether there is something to save is the editor's to decide
 *  from its draft as it is now, never from flags of an earlier render. */
export type EditKeyCommand =
    | { kind: 'commit'; move: [number, number] | null; save: boolean }
    | { kind: 'newline' }
    | { kind: 'none' };

export function editKeyCommand(e: KeyInfo): EditKeyCommand {
    if (composing(e)) return { kind: 'none' };
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 's') return { kind: 'commit', move: null, save: true };
    if (e.key === 'Enter' && e.altKey) return { kind: 'newline' };
    if (e.key === 'Enter') return { kind: 'commit', move: [e.shiftKey ? -1 : 1, 0], save: false };
    if (e.key === 'Tab') return { kind: 'commit', move: [0, e.shiftKey ? -1 : 1], save: false };
    return { kind: 'none' };
}

/** What a key does on the grid while no cell is typed into. Tab is not taken: it leaves
 *  the grid, so a keyboard reaches the paging line and the sheet tabs. */
export type GridKeyCommand =
    | { kind: 'undo' } | { kind: 'redo' } | { kind: 'save' }
    | { kind: 'move'; move: [number, number] }
    | { kind: 'edit' } | { kind: 'type'; text: string } | { kind: 'clear' }
    | { kind: 'none' };

export function gridKeyCommand(e: KeyInfo, editing: boolean, selected: boolean): GridKeyCommand {
    const arrows: Record<string, [number, number]> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
    if (composing(e)) return { kind: 'none' };
    if (editing) {
        const mod = (e.ctrlKey || e.metaKey) && !e.altKey;
        const k = e.key.toLowerCase();
        if (mod && k === 'z') return e.shiftKey ? { kind: 'redo' } : { kind: 'undo' };
        if (mod && k === 'y' && !e.shiftKey) return { kind: 'redo' };
        if (mod && k === 's') return { kind: 'save' };
        if (selected) {
            if (e.key === 'Enter') return { kind: 'move', move: [e.shiftKey ? -1 : 1, 0] };
            if (e.key === 'F2') return { kind: 'edit' };
            if (e.key === 'Delete' || e.key === 'Backspace') return { kind: 'clear' };
            // A printable key starts an edit with just that character, as in Excel. An input
            // method starts one with F2, a double click or the formula bar.
            if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) return { kind: 'type', text: e.key };
        }
    }
    const step = arrows[e.key];
    return step ? { kind: 'move', move: step } : { kind: 'none' };
}
