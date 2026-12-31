// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * The page of an attachment the browser holds no file for.
 *
 * A chat keeps the text of its attachments and the path of each file, never the bytes. After a
 * reload, or on another device, the page is loaded from that path when its card comes near the
 * screen: a PDF as it is, an Office file as the PDF the server makes of it.
 */

/** What is read here of a document of the viewer. */
type Attachment = { id: string; path?: unknown; data?: string; htmlContent?: string };

/** The largest file that is shown: the limit of an upload. */
export const PAGE_MAX_BYTES = 100 * 1024 * 1024;

/** The address of a document's page, or null when there is none to load: it holds its file, the
 *  server said why it has no page (`htmlContent`), or nothing was saved, and then `path` is a
 *  sentence. The suffix is the path's, because the server saves what the file is: a PDF attached
 *  under a Word name is a `.pdf` there. A workbook has its own viewer (`spreadsheetPath`). */
export function pageSource(doc: Omit<Attachment, 'id'>): string | null {
    const path = typeof doc.path === 'string' ? doc.path : '';
    if (doc.data != null || doc.htmlContent || !/^(\/|[A-Za-z]:[\\/])/.test(path)) return null;
    const route = /\.pdf$/i.test(path) ? '/api/file'
        : /\.(docx|pptx|odt|ods|odp)$/i.test(path) ? '/api/file/as-pdf' : null;
    return route && `${route}?${new URLSearchParams({ path })}`;
}

/** Why a page is not there. Asking again gives the same answer: `gone` (deleted, not a PDF, too
 *  large) and `denied` (it is in a folder whose files the server does not hand out). Asking again
 *  can help: `later` (the server or its converter is busy) and `unavailable` (the converter gave
 *  no PDF, which Update and Repair may change). */
export type PageFailure = 'gone' | 'denied' | 'later' | 'unavailable';

/** The PDF at an address of `pageSource`, or why there is none. */
export async function loadPage(url: string, signal?: AbortSignal): Promise<Blob | PageFailure> {
    try {
        const res = await fetch(url, { credentials: 'include', cache: 'no-store', signal });
        if (res.status === 403) return 'denied';
        if (res.status === 503) {
            const { detail } = await res.json();
            return detail?.code === 'preview_unavailable' ? 'unavailable' : 'later';
        }
        if (!res.ok) return [400, 404, 413, 422].includes(res.status) ? 'gone' : 'later';
        if (Number(res.headers.get('Content-Length')) > PAGE_MAX_BYTES) {
            void res.body?.cancel();
            return 'gone';
        }
        const blob = await res.blob();
        const isPdf = (await blob.slice(0, 1024).text()).includes('%PDF-');
        return isPdf && blob.size <= PAGE_MAX_BYTES ? blob.slice(0, blob.size, 'application/pdf') : 'gone';
    } catch {
        return 'later';
    }
}

/** A page that failed, by its document. It counts for that path only: a new file for the same
 *  document gets a fresh try. */
export type PageFailures = ReadonlyMap<string, { path: string; why: PageFailure }>;

export function pageFailure(doc: Attachment, failures: PageFailures): PageFailure | null {
    const failure = failures.get(doc.id);
    return failure && failure.path === doc.path && pageSource(doc) ? failure.why : null;
}

/** The one page to load now, or null. One at a time, because one person may have only a few
 *  conversions waiting on the server and a page must not refuse itself; from the top, so that
 *  what is read stays in place while cards grow. `loading` (its id) is finished first, also
 *  when it was scrolled away: the server is converting it anyway. */
export function nextPage(
    documents: Attachment[], near: ReadonlySet<string>, failures: PageFailures, loading: string | null,
): { id: string; path: string; url: string } | null {
    const open = documents.filter(doc => pageSource(doc) && !pageFailure(doc, failures));
    const doc = open.find(d => d.id === loading) ?? open.find(d => near.has(d.id));
    return doc ? { id: doc.id, path: doc.path as string, url: pageSource(doc)! } : null;
}
