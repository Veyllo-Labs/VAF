// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * What an editor knows about the file it opened, and the one way it saves.
 *
 * The save routes write only while the file is at the revision the editor loaded
 * (vaf/core/file_revision.py): a change the agent, another tab or another program
 * made meanwhile is never overwritten silently - the answer is 409 and the draft
 * stays. An office file a save would lose content of is never overwritten either:
 * the server saves ONE copy, `<name> (bearbeitet)<ext>`, and says so, and the editor
 * works on in that copy. The three load routes say all of it in headers, because the
 * body is the file itself (or its HTML, or its model).
 */

import type { RecalcAnswer } from '@/lib/workbookEdit';

export type EditorFileInfo = {
    /** The revision a save must name; null for a file that does not exist yet. */
    revision: string | null;
    /** What saving would lose (reason codes, `editorFile.loss_*`); empty when nothing. */
    loss: string[];
    /** The edit copy a lossy file already has, if any. */
    editCopy: string | null;
    /** The save that brought the editor to this file from another: the file it was saved
     *  from, what the in-place save would have lost (`editorFile.loss_*`), and whether that
     *  file was a chat attachment (its copy lands in the chat). Set by the grid and the Word
     *  editor, never by a load; cleared when the person dismisses the notice. */
    savedFrom?: { path: string; lost: string[]; attachment?: boolean } | null;
    /** What the last grid save said about the workbook's formulas (web/lib/workbookEdit.ts
     *  `recalcNotice`), until dismissed. */
    recalc?: RecalcAnswer | null;
};

export type SaveConflict = {
    /** `conflict`: the file changed on disk. `copy_exists`: the edit copy is already there. */
    code: 'conflict' | 'copy_exists';
    path: string;
    currentRevision: string | null;
    /** `copy_exists`: what saving into the file itself would have lost, when a Word save says it. */
    lost: string[];
    /** `copy_exists`: the draft was not opened from this file, so nothing undone in it lets it
     *  be saved there. */
    otherFile?: boolean;
};

export type SaveOutcome =
    | {
        ok: true; path: string; revision: string | null; redirected: boolean;
        /** The save made the chat's copy of an attachment, which stays as it was. */
        attachmentCopy: boolean;
        /** What the in-place save would have lost, when it went to the copy instead. */
        lost: string[];
        /** The grid save's answer about the formulas, when the route sends one. */
        recalc: RecalcAnswer | null;
    }
    | {
        ok: false; conflict?: SaveConflict; error?: string;
        /** The HTTP status and the refusal's own code (`operation` with the index of the
         *  operation it refused and why: `refusal`, a code of the framework's
         *  `WorkbookOperationError.CODES`, with its `cell` and `function`; `too_large`,
         *  `save_in_progress`, ...), for the editor that words them itself. */
        status?: number;
        refusal?: { code?: string; index?: number; refusal?: string; cell?: string; function?: string };
    };

export const EMPTY_FILE_INFO: EditorFileInfo = { revision: null, loss: [], editCopy: null };

export function fileInfoFromResponse(res: Response): EditorFileInfo {
    let loss: string[] = [];
    try {
        const raw = res.headers.get('X-VAF-Loss');
        const parsed = raw ? JSON.parse(raw) : [];
        if (Array.isArray(parsed)) loss = parsed.map(String);
    } catch { /* no report reads as nothing to lose; the server still refuses the overwrite */ }
    const copy = res.headers.get('X-VAF-Edit-Copy');
    let editCopy: string | null = null;
    if (copy) {
        try { editCopy = decodeURIComponent(copy); } catch { editCopy = copy; }
    }
    return { revision: res.headers.get('X-VAF-Revision'), loss, editCopy };
}

/** The catalogue key for a file that did not load: `spreadsheet.forbidden` and `.notFound` by the
 *  status, `editorFile.loadFailedTitle` for everything else, also for no answer at all. */
export type FileLoadFailure = 'forbidden' | 'notFound' | 'loadFailedTitle';
export function fileLoadFailure(status?: number): FileLoadFailure {
    return status === 403 ? 'forbidden' : status === 404 ? 'notFound' : 'loadFailedTitle';
}

/** POST one save. `base_revision` is the revision the draft was edited from. */
export async function saveEditorFile(endpoint: string, body: Record<string, unknown>): Promise<SaveOutcome> {
    let res: Response;
    try {
        res = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
    } catch {
        // No answer. The browser's own text for that is English, so the editor says its sentence.
        return { ok: false };
    }
    const payload = await res.json().catch(() => ({}));
    if (res.status === 409 && payload?.detail && typeof payload.detail === 'object') {
        const d = payload.detail;
        return {
            ok: false,
            conflict: {
                code: d.code === 'copy_exists' ? 'copy_exists' : 'conflict',
                path: String(d.path || ''),
                currentRevision: d.current_revision ? String(d.current_revision) : null,
                lost: Array.isArray(d.lost) ? d.lost.map(String) : [],
                otherFile: d.other_file === true,
            },
        };
    }
    if (!res.ok) {
        // A refusal the route marks with a code (`refusal.code`: the workbook reader busy or
        // unable to start, a refused cell, ...) is worded by the editor that sent the save.
        const detail = typeof payload?.detail === 'string'
            ? payload.detail
            : typeof payload?.detail?.message === 'string' ? payload.detail.message : '';
        const d = payload?.detail && typeof payload.detail === 'object' ? payload.detail : null;
        const text = (v: unknown) => (typeof v === 'string' ? v : undefined);
        const refusal = d ? {
            code: text(d.code),
            index: typeof d.index === 'number' && Number.isInteger(d.index) ? d.index : undefined,
            refusal: text(d.refusal),
            cell: text(d.cell),
            function: text(d.function),
        } : undefined;
        return { ok: false, error: detail || undefined, status: res.status, refusal };
    }
    return {
        ok: true,
        path: String(payload.path || ''),
        // No revision named: null, as a load without one reads - never '' posing as one.
        revision: payload.revision ? String(payload.revision) : null,
        redirected: Boolean(payload.redirected),
        attachmentCopy: payload.attachment_copy === true,
        lost: Array.isArray(payload.lost) ? payload.lost.map(String) : [],
        recalc: payload.recalc && typeof payload.recalc === 'object' ? payload.recalc as RecalcAnswer : null,
    };
}
