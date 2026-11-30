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
     *  file was a chat attachment (its copy lands in the chat). Set by the grid editor, never
     *  by a load; cleared when the person dismisses the notice. */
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
        ok: false; conflict?: SaveConflict; error?: string; code?: ReaderFailure;
        /** The HTTP status and the refusal's own code (`operation` with the index of the
         *  operation it refused and why: `refusal`, a code of the framework's
         *  `WorkbookOperationError.CODES`, with its `cell` and `function`; `too_large`,
         *  `save_in_progress`, ...), for the editor that words them itself. */
        status?: number;
        refusal?: { code?: string; index?: number; refusal?: string; cell?: string; function?: string };
    };

/** A 503 the server marks as being about its document reader, not about the file:
 *  `reader_busy` (a passing state) or `reader_unavailable` (the reader cannot start here). */
export type ReaderFailure = 'reader_busy' | 'reader_unavailable';

/** The reader failure a route's error detail names, if any. Every other error (a 503 for a
 *  missing extra included) keeps the server's own sentence. */
export function readerFailure(detail: unknown): ReaderFailure | undefined {
    const code = detail && typeof detail === 'object' ? (detail as { code?: unknown }).code : undefined;
    return code === 'reader_busy' || code === 'reader_unavailable' ? code : undefined;
}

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

/** POST one save. `base_revision` is the revision the draft was edited from. */
export async function saveEditorFile(endpoint: string, body: Record<string, unknown>): Promise<SaveOutcome> {
    let res: Response;
    try {
        res = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
    } catch (e) {
        return { ok: false, error: e instanceof Error ? e.message : String(e) };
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
            },
        };
    }
    if (!res.ok) {
        // A reader failure (busy, cannot start) is marked by its code: nothing was written,
        // not even to a copy, and the editor says so in the person's language.
        const code = readerFailure(payload?.detail);
        const detail = typeof payload?.detail === 'string'
            ? payload.detail
            : typeof payload?.detail?.message === 'string' ? payload.detail.message : res.statusText;
        const d = payload?.detail && typeof payload.detail === 'object' ? payload.detail : null;
        const text = (v: unknown) => (typeof v === 'string' ? v : undefined);
        const refusal = d ? {
            code: text(d.code),
            index: typeof d.index === 'number' && Number.isInteger(d.index) ? d.index : undefined,
            refusal: text(d.refusal),
            cell: text(d.cell),
            function: text(d.function),
        } : undefined;
        return { ok: false, error: detail || 'Save failed', code, status: res.status, refusal };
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
