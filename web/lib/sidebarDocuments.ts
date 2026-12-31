// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * The attachments of a chat as the page holds them, against what the server answers.
 *
 * A document is known by its `id` alone, never by its name or its place in the list: two files
 * can have one name, and an answer can be late. The page proposes the id of a new upload and the
 * server keeps it, so the first answer already finds its document.
 */
import type { DocumentViewerDocument } from '@/components/DocumentViewer';

/** One document in `sidebar_documents_set` or `sidebar_documents_restored`. */
export type AnsweredDocument = {
    id?: string;
    name: string;
    content?: string;
    data?: string;
    mimeType?: string;
    htmlContent?: string;
    path?: unknown;
    /** The chat already had it, so its `data` is not in the answer. */
    kept?: boolean;
};

/** What the server says about a document, without the file's bytes. */
function answered(entry: AnsweredDocument) {
    return {
        id: entry.id || crypto.randomUUID(),
        name: entry.name,
        content: entry.content ?? '',
        ...(entry.mimeType != null && { mimeType: entry.mimeType }),
        ...(typeof entry.htmlContent === 'string' && entry.htmlContent.length > 0 && { htmlContent: entry.htmlContent }),
        // The persisted file: an attached workbook is drawn from it.
        ...(typeof entry.path === 'string' && { path: entry.path }),
    };
}

/**
 * The documents after a `sidebar_documents_set`. `stored: false` for a frame with an `error`:
 * the chat does not have them, so nothing is removed, a document not yet stored keeps the file
 * as it was attached, and the next list carries it again.
 */
export function mergeDocuments(
    prev: DocumentViewerDocument[], contents: AnsweredDocument[], { stored = true } = {},
): DocumentViewerDocument[] {
    const held = new Map(prev.map(doc => [doc.id, doc]));
    const merged = contents.map((entry): DocumentViewerDocument => {
        const next = answered(entry);
        const own = held.get(next.id);
        held.delete(next.id);
        if (!stored && own && !own.saved) return { ...next, ...own, content: own.ownText ? own.content : next.content };
        // Without `data` the answer means one of two things: the chat had the document already,
        // and the file held here stays, or the server refused it, and the file goes.
        const data = entry.data ?? (entry.kept || own?.saved ? own?.data : undefined);
        return {
            ...next,
            // The bytes held here have their own type: the stored entry of an Office file is
            // answered with that of the PDF made of it.
            ...(entry.data == null && data != null && own?.mimeType != null && { mimeType: own.mimeType }),
            ...(data != null && { data }),
            // The server's text is written for the model (a heading, a code fence), so the
            // clean text the page loaded itself stays on screen.
            ...(own?.ownText && { ownText: true, content: own.content }),
            ...((stored || entry.kept || own?.saved) && { saved: true }),
        };
    });
    // Not in the answer and not stored yet: the answer is about an earlier list.
    return [...merged, ...[...held.values()].filter(doc => !stored || !doc.saved)];
}

/** The documents of a chat that is opened again (`sidebar_documents_restored`). */
export function restoreDocuments(contents: AnsweredDocument[]): DocumentViewerDocument[] {
    return contents.map(entry => ({ ...answered(entry), saved: true }));
}

/** The `documents` of `set_sidebar_documents`: `data` only for one the chat does not have. */
export function documentsToSend(documents: DocumentViewerDocument[]) {
    return documents.map(({ id, name, mimeType, data, saved }) => (
        saved ? { id, name, mimeType } : { id, name, mimeType, data }));
}
