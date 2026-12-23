// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * What a refused API call shows: the server's own `detail` when it is a sentence, else the
 * caller's fallback in the person's language.
 *
 * The server's refusals are FastAPI's `{"detail": "..."}`. A 422 carries a LIST of
 * validation errors under the same key, which is no sentence for a person, so it gets the
 * fallback, as does a body that is no JSON at all. Server texts are shown as sent (they are
 * English): the convention the WhatsApp window already follows at every refusal it shows.
 *
 * The cloud sync route (`POST /api/cloud/accounts/{id}/sync`, vaf/api/cloud_routes.py) also
 * refuses inside a 200 answer, with `ok: false` in two shapes. With its own `error` the run
 * threw before it saved a sync time (files it handled before may already be uploaded): that
 * sentence is shown as a refusal and the accounts are not reloaded, so the "last sync" line
 * keeps the last good time. Without `error` some files failed after the run's time was saved:
 * the caller's partial sentence is shown and the accounts are reloaded, so the line shows that
 * time. `syncRefusal` reads both, for every window that runs a sync.
 */

/** null when the call succeeded (`ok`), otherwise the text to show. */
export function refusalText(ok: boolean, body: unknown, fallback: string): string | null {
    if (ok) return null;
    const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : undefined;
    return typeof detail === 'string' && detail.trim() ? detail : fallback;
}

/** What a sync answer shows (null when it fully succeeded) and whether the route saved a sync
 * time, so the caller reloads the accounts. */
export function syncRefusal(ok: boolean, body: unknown, failed: string, partial: string):
    { text: string | null; reload: boolean } {
    const answer = body as { ok?: unknown; error?: unknown } | null | undefined;
    const refused = ok && answer?.ok === false;
    if (refused && !answer?.error) return { text: partial, reload: true };
    const text = refusalText(ok && !refused, refused ? { detail: answer?.error } : body, failed);
    return { text, reload: text === null };
}
