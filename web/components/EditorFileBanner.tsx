// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useTranslations } from 'next-intl';
import { AlertTriangle } from 'lucide-react';
import type { EditorFileInfo, SaveConflict } from '@/lib/editorFile';

/**
 * The one notice every editor shows about its file (web/lib/editorFile.ts): a save
 * that would lose content goes to a copy, the file changed on disk, the agent changed
 * it while the draft was open, the agent opened another file while this draft has unsaved
 * changes, it could not be loaded, or a save failed (the draft stays in the editor and the
 * notice offers to save again). A save that fails while one of the notices about the file
 * stands is said below that notice, whose own choices, or Save, are the answer. Last, the note
 * of the grid or the Word editor that a save went to a copy (`info.savedFrom`): the attached
 * workbook stays as it was, or the in-place save would have lost what the reasons name. Each states what happened and offers what the person can do;
 * the draft is never thrown away without a click.
 */
export default function EditorFileBanner({
    info,
    conflict,
    externalChange = false,
    loadFailed = false,
    saveError = null,
    onRetrySave,
    onReloadInstead,
    pendingFile = null,
    onOpenPending,
    onKeepDraft,
    onReload,
    onSaveAsCopy,
    onOverwrite,
    onOpenCopy,
    onDismiss,
    currentPath,
    onDismissSavedFrom,
    conflictNote,
    unsaved = false,
}: {
    info: EditorFileInfo | null;
    conflict: SaveConflict | null;
    externalChange?: boolean;
    loadFailed?: boolean;
    /** Why the last save failed; the draft is still in the editor below the notice. */
    saveError?: string | null;
    onRetrySave?: () => void;
    /** In place of saving again, where that cannot help: load the file anew. */
    onReloadInstead?: () => void;
    /** Another file the agent opened while this draft has unsaved changes. */
    pendingFile?: string | null;
    onOpenPending?: () => void;
    onKeepDraft?: () => void;
    onReload?: () => void;
    onSaveAsCopy?: () => void;
    onOverwrite?: () => void;
    onOpenCopy?: (path: string) => void;
    onDismiss?: () => void;
    /** The file the editor shows now: the copy a save went to (`info.savedFrom`). */
    currentPath?: string;
    onDismissSavedFrom?: () => void;
    /** A second line under the conflict, for an editor whose Overwrite works differently. */
    conflictNote?: string;
    /** The draft has changes that opening another file discards. */
    unsaved?: boolean;
}) {
    const t = useTranslations('editorFile');
    const btn = 'touch-target px-2 py-0.5 rounded border text-[11px] font-medium transition-colors';
    const quiet = `${btn} border-amber-300 bg-white text-amber-800 hover:bg-amber-100`;
    const loud = `${btn} border-amber-600 bg-amber-600 text-white hover:bg-amber-700`;
    const named = (codes: string[] = []) => codes.map(code => t.has(`loss_${code}`) ? t(`loss_${code}`) : code).join(t('separator'));
    const reasons = named(info?.loss);
    const fileName = (path: string) => path.split(/[\\/]/).pop() || path;

    // A notice about the file itself comes first; a save that failed meanwhile is said below it.
    const alsoUnsaved = saveError && (loadFailed || conflict || externalChange || pendingFile) ? saveError : null;
    let title = '';
    let body = '';
    const actions: Array<{ label: string; onClick: () => void; primary?: boolean }> = [];
    if (loadFailed) {
        title = t('loadFailedTitle');
        body = t('loadFailedBody');
        if (onReload) actions.push({ label: t('reload'), onClick: onReload });
    } else if (conflict?.code === 'copy_exists') {
        // Refused for what was deleted, the way back is Undo; a draft that was not opened from
        // this file has none. Opening the copy discards the draft, so it is never the loud choice.
        const file = fileName(currentPath || '');
        const copy = fileName(conflict.path);
        const lost = conflict.lost.length > 0;
        title = lost || conflict.otherFile ? t('saveFailedTitle') : t('copyExistsTitle');
        body = conflict.otherFile ? t('copyExistsOtherBody', { file, copy })
            : lost ? t('copyExistsLostBody', { file, reasons: named(conflict.lost), copy })
            : t('copyExistsBody', { copy });
        if (conflict.otherFile && onReload) actions.push({ label: t('reload'), onClick: onReload });
        if (onOpenCopy) actions.push({ label: t('openCopy'), onClick: () => onOpenCopy(conflict.path) });
    } else if (conflict) {
        title = t('conflictTitle');
        body = conflictNote ? `${t('conflictBody')}\n${conflictNote}` : t('conflictBody');
        if (onReload) actions.push({ label: t('reload'), onClick: onReload });
        if (onSaveAsCopy) actions.push({ label: t('saveAsCopy'), onClick: onSaveAsCopy, primary: true });
        if (onOverwrite) actions.push({ label: t('overwrite'), onClick: onOverwrite });
    } else if (externalChange) {
        title = t('externalTitle');
        body = t('externalBody');
        if (onReload) actions.push({ label: t('reload'), onClick: onReload });
        if (onDismiss) actions.push({ label: t('keepMine'), onClick: onDismiss, primary: true });
    } else if (pendingFile) {
        title = t('pendingTitle', { file: fileName(pendingFile) });
        body = t('pendingBody');
        if (onKeepDraft) actions.push({ label: t('keepMine'), onClick: onKeepDraft, primary: true });
        if (onOpenPending) actions.push({ label: t('openPending'), onClick: onOpenPending });
    } else if (saveError) {
        // After the file-state notices: a changed file or another file the agent opened
        // needs its own answer first, and the draft is on screen meanwhile either way.
        title = t('saveFailedTitle');
        body = saveError;
        if (onRetrySave) actions.push({ label: t('retrySave'), onClick: onRetrySave, primary: true });
        else if (onReloadInstead) actions.push({ label: t('reload'), onClick: onReloadInstead });
    } else if (info && info.loss.length > 0) {
        title = t('lossTitle');
        body = info.editCopy
            ? t('lossBodyCopyExists', { reasons, copy: fileName(info.editCopy) })
            : t('lossBody', { reasons });
        if (info.editCopy && onOpenCopy) {
            const copy = info.editCopy;
            actions.push({ label: t('openCopy'), onClick: () => onOpenCopy(copy), primary: !unsaved });
        }
    } else if (info?.savedFrom) {
        const file = fileName(info.savedFrom.path);
        const copy = fileName(currentPath || '');
        if (info.savedFrom.attachment) {
            // One line: the attachment stays as the agent was given it.
            title = t('copySavedAttachment', { file, copy });
        } else if (!info.savedFrom.lost || info.savedFrom.lost.length === 0) {
            // A copy the person asked for (Keep mine as a copy): nothing was going to be lost.
            title = t('copySavedPlain', { copy, file });
        } else {
            const lost = named(info.savedFrom.lost);
            title = t('copySavedTitle');
            body = t('copySavedBody', { file, reasons: lost, copy });
        }
        if (onDismissSavedFrom) actions.push({ label: t('dismiss'), onClick: onDismissSavedFrom });
    } else {
        return null;
    }
    return (
        <div role="status" className="flex items-start gap-2 border-b border-amber-200 bg-amber-50 px-3 py-2 text-amber-800">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
            <div className="min-w-0 flex-1">
                <p className="text-xs font-semibold">{title}</p>
                {body && <p className="text-[11px] leading-snug whitespace-pre-line">{body}</p>}
                {alsoUnsaved && (
                    <p className="mt-1 text-[11px] leading-snug break-words">
                        <span className="block font-semibold">{t('saveFailedTitle')}</span>
                        {alsoUnsaved}
                    </p>
                )}
                {actions.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1.5">
                        {actions.map(a => (
                            <button key={a.label} type="button" onClick={a.onClick} className={a.primary ? loud : quiet}>
                                {a.label}
                            </button>
                        ))}
                    </div>
                )}
            </div>
        </div>
    );
}
