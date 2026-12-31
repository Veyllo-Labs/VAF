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

/** What the page keeps of a chat's attachments. `unsent`: the list was changed while no message
 *  could go out, so the chat still has the one before; it holds the ids removed meanwhile. A
 *  removal leaves no other trace: every document that is left is `saved`. */
export type DocumentPanel = { isOpen: boolean; documents: DocumentViewerDocument[]; unsent?: string[] };

/** The panel with another list. `sent`: the server was told it. */
export function changedPanel(prev: DocumentPanel, documents: DocumentViewerDocument[], sent: boolean): DocumentPanel {
    const left = new Set(documents.map(doc => doc.id));
    return {
        isOpen: prev.isOpen,
        documents,
        ...(!sent && { unsent: [...(prev.unsent ?? []), ...prev.documents.map(doc => doc.id).filter(id => !left.has(id))] }),
    };
}

/** The panel after a `sidebar_documents_set`. Not every one answers a list of this page: a report
 *  or the agent adds a document too. One that still has what was removed here is about the list
 *  before, so that document stays away and the change is still to be sent. */
export function answeredPanel(
    prev: DocumentPanel, contents: AnsweredDocument[], options: { stored?: boolean } = {},
): DocumentPanel {
    const removed = new Set(prev.unsent);
    const current = contents.filter(entry => !entry.id || !removed.has(entry.id));
    return {
        isOpen: current.length > 0 || prev.isOpen,
        documents: mergeDocuments(prev.documents, current, options),
        // A list that was not stored is answered as well: sent again at once it would fail again.
        ...(options.stored !== false && current.length < contents.length && { unsent: prev.unsent }),
    };
}

/** The panel of a chat that is opened again (`sidebar_documents_restored`): what the page holds
 *  is newer, also when that is a list emptied while no message could go out. */
export function restoredPanel(prev: DocumentPanel, contents: AnsweredDocument[]): DocumentPanel {
    if (prev.documents.length > 0 || prev.unsent) return prev;
    return { isOpen: true, documents: contents.map(entry => ({ ...answered(entry), saved: true })) };
}

/** The documents with the PDF loaded for one of them (`attachmentPage.ts`). It belongs to the
 *  document of that `id` and `path` that has no file yet: one removed meanwhile stays away, and
 *  one that was attached or opened again keeps its own. */
export function withPage(
    documents: DocumentViewerDocument[], id: string, path: string, data: string,
): DocumentViewerDocument[] {
    return documents.map(doc => (doc.id === id && doc.path === path && doc.data == null
        ? { ...doc, data, mimeType: 'application/pdf' } : doc));
}

/** Whether the server has to be told the list. `synced`: it was, since this chat was opened. */
export function mustSend({ documents, unsent }: DocumentPanel, synced: boolean): boolean {
    return !!unsent || (!synced && !documents.every(doc => doc.saved));
}

/** The `documents` of `set_sidebar_documents`: `data` only for one the chat does not have. */
export function documentsToSend(documents: DocumentViewerDocument[]) {
    return documents.map(({ id, name, mimeType, data, saved }) => (
        saved ? { id, name, mimeType } : { id, name, mimeType, data }));
}

/** The id of a file opened from the disk: a digest of its path, then a random part. The first
 *  tells that it is the same file, also after a reload; the second makes the document a new
 *  one, because the file can hold something else by now. */
export async function openedFileId(path: string): Promise<string> {
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(path)));
    const hex = Array.from(digest.slice(0, 16), byte => byte.toString(16).padStart(2, '0')).join('');
    return `${OPENED}${hex}-${crypto.randomUUID().slice(0, 8)}`;
}

const OPENED = 'file-';

/** The documents with one opened from the disk (its id from `openedFileId`): it takes the place
 *  of the same file opened before, never that of another document with the same name. */
export function withOpenedFile(
    documents: DocumentViewerDocument[], opened: DocumentViewerDocument,
): DocumentViewerDocument[] {
    const file = opened.id.slice(0, OPENED.length + 33);
    return [...documents.filter(doc => !doc.id.startsWith(file)), opened];
}
