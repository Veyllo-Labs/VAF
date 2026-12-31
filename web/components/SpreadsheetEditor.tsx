'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * The grid editor: an Excel workbook edited cell by cell in the spreadsheet viewer's grid,
 * and saved through POST /api/file/save-xlsx, which applies the cell edits with
 * `vaf.edit_workbook` (vaf/core/workbook_edit.py). Everything the edits do not touch stays
 * in the file: formats, formulas, merges, sheet names; the formulas are calculated again.
 *
 * The grid, the formula bar, the keys, the tabs, paging and full screen are the viewer's
 * (`SpreadsheetViewer` with `editing`); this component owns the draft of cell edits, its
 * undo and redo (web/lib/editHistory.ts), the save with the file's revision, and the one
 * file notice (`EditorFileBanner`), wired as the other editors wire it.
 *
 * NAMED BOUNDARIES:
 * - The draft is a list of cell edits, never a whole workbook, so Overwrite and Keep mine
 *   as a copy apply the cells onto the file as it is now: the person's cells win, every
 *   other change in the file stays.
 * - Undo covers the changes since the last save: each save starts a new history.
 * - Unsaved cell edits are not shown to the agent (`onContentChange` is never called): it
 *   reads the saved file with read_file.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocale, useTranslations } from 'next-intl';
import { X } from 'lucide-react';
import EditorFileBanner from '@/components/EditorFileBanner';
import SpreadsheetViewer, { type SheetEditing } from '@/components/SpreadsheetViewer';
import { getApiBase } from '@/lib/utils';
import { EMPTY_FILE_INFO, saveEditorFile, type EditorFileInfo, type SaveConflict } from '@/lib/editorFile';
import { canRedo, canUndo, createEditHistory, recordStep, redoStep, undoStep, type EditHistory } from '@/lib/editHistory';
import type { WorkbookModel } from '@/lib/workbookGrid';
import {
    type CellInput,
    type SheetDraft,
    EMPTY_DRAFT,
    MAX_DRAFT_ROWS,
    draftAfterCommit,
    draftSize,
    draftToOperations,
    parseCellInput,
    recalcNotice,
    refusalMessage,
    refusedRowUnchanged,
    revisionAfterLoad,
    saveFailureKey,
    settleDraft,
} from '@/lib/workbookEdit';

export type SpreadsheetEditorProps = {
    filePath: string;
    title: string;
    onClose?: () => void;
    canClose?: boolean;
    // The file as the editor knows it, and what follows a save (see web/lib/editorFile.ts).
    initialFileInfo?: EditorFileInfo | null;
    onFileInfo?: (info: EditorFileInfo) => void;
    onRetarget?: (path: string, info: EditorFileInfo) => void;
    onOpenFile?: (path: string) => void;
    onDirtyChange?: (dirty: boolean) => void;
    initialDirty?: boolean;
    externalChange?: boolean;
    onExternalChangeHandled?: () => void;
    pendingFile?: string | null;
    onOpenPending?: () => void;
    onKeepDraft?: () => void;
    /** The draft of cell edits this chat kept (it survives a chat switch). */
    initialSheetDraft?: SheetDraft | null;
    onSheetDraftChange?: (draft: SheetDraft) => void;
    /** The page's one binary download lane. */
    onDownload: (path: string, name: string) => void;
    /** The chat this editor belongs to: the save puts an attachment's copy there. */
    sessionId?: string;
};

type EditState = { draft: SheetDraft; history: EditHistory<SheetDraft> };

export default function SpreadsheetEditor({
    filePath, title, onClose, canClose = true, initialFileInfo = null, onFileInfo, onRetarget,
    onOpenFile, onDirtyChange, externalChange = false, onExternalChangeHandled, pendingFile = null,
    onOpenPending, onKeepDraft, initialSheetDraft = null, onSheetDraftChange, onDownload, sessionId,
}: SpreadsheetEditorProps) {
    const t = useTranslations('spreadsheet');
    const tf = useTranslations('editorFile');
    const tv = useTranslations('fileViewer');
    const locale = useLocale();

    // The draft and its history change together. The ref is the state as it is now, so a
    // commit and a save in the same event (Enter then Ctrl+S, the Save button while a cell
    // is typed into) see one another.
    const [state, setState] = useState<EditState>(() => ({ draft: initialSheetDraft ?? EMPTY_DRAFT, history: createEditHistory<SheetDraft>() }));
    const stateRef = useRef(state);
    const onSheetDraftChangeRef = useRef(onSheetDraftChange);
    onSheetDraftChangeRef.current = onSheetDraftChange;
    const apply = useCallback((next: EditState) => {
        stateRef.current = next;
        setState(next);
        onSheetDraftChangeRef.current?.(next.draft);
    }, []);

    const [fileInfo, setFileInfoState] = useState<EditorFileInfo | null>(initialFileInfo);
    const fileInfoRef = useRef(fileInfo);
    const onFileInfoRef = useRef(onFileInfo);
    onFileInfoRef.current = onFileInfo;
    const setFileInfo = useCallback((info: EditorFileInfo) => {
        fileInfoRef.current = info;
        setFileInfoState(info);
        onFileInfoRef.current?.(info);
    }, []);
    const [conflict, setConflict] = useState<SaveConflict | null>(null);
    const [saveError, setSaveError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const savingRef = useRef(false);
    const [reloadKey, setReloadKey] = useState(0);
    const [externalLocal, setExternalLocal] = useState(false);
    const [loadFailed, setLoadFailed] = useState(false);
    const loadedOnce = useRef(false);
    const [draftFull, setDraftFull] = useState(false);
    // A refused cell is not retried as it is; any other failure offers Save again.
    const [retryable, setRetryable] = useState(true);
    // A save that went to a copy this host cannot follow (no `onRetarget`).
    const [savedElsewhere, setSavedElsewhere] = useState<string | null>(null);
    const [focus, setFocus] = useState<SheetEditing['focus']>(null);
    // The row a refusal on screen is about, with the draft the refused save sent: once the
    // person changes that row, the refusal is about text that is no longer there and goes.
    const refusedRef = useRef<{ sent: SheetDraft; sheet: string; row: number } | null>(null);
    const dropStaleRefusal = useCallback((draft: SheetDraft) => {
        const refused = refusedRef.current;
        if (!refused || refusedRowUnchanged(draft, refused.sent, refused.sheet, refused.row)) return;
        refusedRef.current = null;
        setSaveError(null);
        setRetryable(true);
    }, []);

    const dirty = draftSize(state.draft) > 0;
    const dirtyRef = useRef<boolean | null>(null);
    useEffect(() => {
        if (dirtyRef.current === dirty) return;
        dirtyRef.current = dirty;
        onDirtyChange?.(dirty);
    }, [dirty, onDirtyChange]);

    const onCommit = useCallback((cell: { sheetIndex: number; sheetName: string; row: number; col: number }, text: string, original: CellInput): boolean => {
        const now = stateRef.current;
        const next = draftAfterCommit(now.draft, cell, parseCellInput(text, locale), original);
        if (!next) return true;
        if (next.full) {
            // At most MAX_DRAFT_ROWS rows between two saves: the input stays open with its text.
            setDraftFull(true);
            return false;
        }
        setDraftFull(false);
        apply({ draft: next.draft, history: recordStep(now.history, now.draft) });
        dropStaleRefusal(next.draft);
        return true;
    }, [apply, dropStaleRefusal, locale]);

    const stepHistory = useCallback((direction: 'undo' | 'redo') => {
        const now = stateRef.current;
        const step = direction === 'undo' ? undoStep(now.history, now.draft) : redoStep(now.history, now.draft);
        if (!step) return;
        apply({ draft: step.value, history: step.history });
        dropStaleRefusal(step.value);
    }, [apply, dropStaleRefusal]);

    const onLoaded = useCallback((_model: WorkbookModel, revision: string | null) => {
        loadedOnce.current = true;
        setLoadFailed(false);
        const info = fileInfoRef.current;
        const known = info ? info.revision : null;
        const next = revisionAfterLoad(known, revision, draftSize(stateRef.current.draft) > 0);
        if (!info || next.revision !== known) setFileInfo({ ...(info ?? EMPTY_FILE_INFO), revision: next.revision });
        if (next.external) setExternalLocal(true);
    }, [setFileInfo]);
    const onLoadFailed = useCallback(() => { if (!loadedOnce.current) setLoadFailed(true); }, []);

    /** Save the draft, naming the revision it was edited from (see web/lib/editorFile.ts).
     *  `overwrite` names the CURRENT revision instead (the person chose to); `asCopy` writes
     *  the edit copy. */
    const save = useCallback(async (opts: { overwrite?: boolean; asCopy?: boolean } = {}) => {
        if (savingRef.current || loadFailed) return;
        const sent = stateRef.current.draft;
        if (draftSize(sent) === 0) return;
        const { operations, cells } = draftToOperations(sent);
        savingRef.current = true;
        setSaving(true);
        setSaveError(null);
        refusedRef.current = null;
        setSavedElsewhere(null);
        const info = fileInfoRef.current;
        try {
            const outcome = await saveEditorFile(`${getApiBase()}/api/file/save-xlsx`, {
                path: filePath,
                operations,
                base_revision: opts.overwrite ? (conflict?.currentRevision ?? null) : (info?.revision ?? null),
                as_copy: Boolean(opts.asCopy),
                session_id: sessionId ?? null,
            });
            if (!outcome.ok) {
                if (outcome.conflict) { setConflict(outcome.conflict); return; }
                const refusal = outcome.refusal;
                if (refusal?.code === 'operation' && typeof refusal.index === 'number' && cells[refusal.index]) {
                    // A refused cell is worded here, in the reader's language, from the
                    // refusal's code: what was refused and what to change in the cell. The
                    // route's English sentence is the agent's and is never shown. Saving
                    // again changes nothing until the cell does, so no Save again.
                    const range = cells[refusal.index];
                    const op = operations[refusal.index];
                    const row = Number(/\d+$/.exec(op.start)?.[0]);
                    // The row changed while the save was out: the refusal is about text that
                    // is no longer there, and the next save sends the new one.
                    if (!refusedRowUnchanged(stateRef.current.draft, sent, op.sheet, row)) {
                        setRetryable(true);
                        return;
                    }
                    refusedRef.current = { sent, sheet: op.sheet, row };
                    const message = refusalMessage({ code: refusal.refusal, cell: refusal.cell, function: refusal.function }, range);
                    setSaveError(t(message.key, message.values));
                    setRetryable(false);
                    const at = /^([A-Z]+)(\d+)/.exec(message.values.cell);
                    const entry = at && Object.values(sent.entries).find(e => e.sheetName === op.sheet && e.row === row);
                    if (entry && at) {
                        const col = at[1].split('').reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0);
                        setFocus(prev => ({ sheetIndex: entry.sheetIndex, row: entry.row, col, nonce: (prev?.nonce ?? 0) + 1 }));
                    }
                    return;
                }
                const failure = saveFailureKey(outcome.refusal?.code, outcome.status);
                const words = failure ? (failure.ns === 'editorFile' ? tf(failure.key) : t(failure.key)) : null;
                setSaveError(words ?? (outcome.error || tv('saveError')));
                setRetryable(true);
                return;
            }
            setConflict(null);
            setExternalLocal(false);
            onExternalChangeHandled?.();
            const elsewhere = outcome.redirected && !!outcome.path && outcome.path !== filePath;
            if (elsewhere && !onRetarget) {
                // The edits are in the copy and this host cannot follow it: the draft stays
                // unsaved HERE, against the original's revision, and the notice names the copy
                // (the other editors do the same).
                setSavedElsewhere(outcome.path);
                return;
            }
            // What this save carried is written; an edit made while it was out stays, and the
            // history starts again (undo covers the changes since the last save).
            const rest = settleDraft(stateRef.current.draft, sent);
            apply({ draft: rest, history: createEditHistory<SheetDraft>() });
            if (elsewhere && onRetarget) {
                onRetarget(outcome.path, {
                    revision: outcome.revision, loss: [], editCopy: null, recalc: outcome.recalc,
                    // What the in-place save would have lost, only when it lost something;
                    // a copy the person asked for (Keep mine as a copy) names no loss.
                    savedFrom: { path: filePath, lost: outcome.lost, attachment: outcome.attachmentCopy },
                });
                return;
            }
            setFileInfo({ ...(info ?? EMPTY_FILE_INFO), revision: outcome.revision, recalc: outcome.recalc });
            // The page loads again: the server's display, with the values calculated.
            setReloadKey(n => n + 1);
        } finally {
            savingRef.current = false;
            setSaving(false);
        }
    }, [apply, conflict, filePath, loadFailed, onExternalChangeHandled, onRetarget, sessionId, setFileInfo, t, tf, tv]);

    const reload = useCallback(() => {
        apply({ draft: EMPTY_DRAFT, history: createEditHistory<SheetDraft>() });
        setConflict(null);
        setSaveError(null);
        refusedRef.current = null;
        setExternalLocal(false);
        setDraftFull(false);
        // The file as it is now is what the next save names.
        setFileInfo({ ...(fileInfoRef.current ?? EMPTY_FILE_INFO), revision: null });
        onExternalChangeHandled?.();
        setReloadKey(n => n + 1);
    }, [apply, onExternalChangeHandled, setFileInfo]);

    const notice = useMemo(() => recalcNotice(fileInfo?.recalc), [fileInfo?.recalc]);
    // The reason is part of its message (`{reason}`), so each language joins the sentences
    // its own way.
    const noticeText = (line: { key: string; values?: Record<string, string | number>; reasonKey?: string }) =>
        t(line.key, { ...(line.values ?? {}), ...(line.reasonKey ? { reason: t(line.reasonKey) } : {}) });

    const banner = (
        <>
            <EditorFileBanner
                info={fileInfo}
                conflict={conflict}
                externalChange={externalChange || externalLocal}
                loadFailed={loadFailed}
                saveError={saveError}
                onRetrySave={retryable ? () => void save() : undefined}
                pendingFile={pendingFile}
                onOpenPending={onOpenPending}
                onKeepDraft={onKeepDraft}
                onReload={reload}
                onSaveAsCopy={() => void save({ asCopy: true })}
                onOverwrite={() => void save({ overwrite: true })}
                onOpenCopy={onOpenFile}
                onDismiss={() => { setExternalLocal(false); onExternalChangeHandled?.(); }}
                currentPath={filePath}
                // Overwrite and Keep mine as a copy put the changed cells onto the file as it is
                // now; the other editors replace the whole file.
                conflictNote={t('conflictCellsNote')}
                onDismissSavedFrom={() => fileInfoRef.current && setFileInfo({ ...fileInfoRef.current, savedFrom: null })}
            />
            {savedElsewhere && (
                <div role="status" className="shrink-0 border-b border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-800">
                    {tf('copySavedPlain', { copy: savedElsewhere.split(/[\\/]/).pop() || savedElsewhere, file: filePath.split(/[\\/]/).pop() || filePath })}
                </div>
            )}
            {draftFull && (
                <div role="status" className="shrink-0 border-b border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-800">
                    {t('draftFull', { rows: MAX_DRAFT_ROWS })}
                </div>
            )}
            {notice.lines.length > 0 && (
                <div role="status" className={`flex shrink-0 items-start gap-2 border-b px-3 py-1.5 text-[11px] ${notice.warn ? 'border-amber-200 bg-amber-50 text-amber-800' : 'border-green-200 bg-green-50 text-green-800'}`}>
                    <div className="min-w-0 flex-1 space-y-0.5">
                        {notice.lines.map(line => <p key={line.key} className="break-words">{noticeText(line)}</p>)}
                    </div>
                    {/* The button sits on the first line in a box of the line's height; its tap
                        area (44 px on a touch screen) is laid over the row, centred on that
                        box, not into it, so the one-line notice keeps its height. */}
                    <span className="relative block h-4 w-4 shrink-0 self-start">
                        <button
                            type="button"
                            onClick={() => fileInfoRef.current && setFileInfo({ ...fileInfoRef.current, recalc: null })}
                            title={tf('dismiss')}
                            aria-label={tf('dismiss')}
                            className="touch-target absolute left-1/2 top-1/2 z-10 flex -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded p-0.5 hover:bg-black/5"
                        >
                            <X className="h-3 w-3" />
                        </button>
                    </span>
                </div>
            )}
        </>
    );

    const editing: SheetEditing = {
        draft: state.draft,
        dirty,
        saving,
        canSave: dirty && !saving && !loadFailed,
        canUndo: canUndo(state.history),
        canRedo: canRedo(state.history),
        onSave: () => void save(),
        onUndo: () => stepHistory('undo'),
        onRedo: () => stepHistory('redo'),
        onCommit,
        onLoaded,
        onLoadFailed,
        banner,
        focus,
    };

    return (
        <SpreadsheetViewer
            variant="dock"
            filePath={filePath}
            title={title}
            onDownload={onDownload}
            onClose={canClose ? onClose : undefined}
            reloadKey={reloadKey}
            editing={editing}
        />
    );
}
