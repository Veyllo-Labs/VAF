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
 * English), except where the answer carries a `code`: `codedText` below words those in the
 * person's language, as every WhatsApp window does.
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

/** A translator of a catalogue namespace that holds one sentence per answer code. */
export interface CodeTranslator {
    (key: string, values?: Record<string, string | number>): string;
    has(key: string): boolean;
    raw(key: string): unknown;
}

/** The values a sentence needs, taken from the answer; null when one is missing. */
function valuesFor(sentence: string, params: unknown): Record<string, string | number> | null {
    const given = (params && typeof params === 'object' ? params : {}) as Record<string, unknown>;
    const values: Record<string, string | number> = {};
    for (const [, name] of sentence.matchAll(/\{(\w+)\}/g)) {
        const value = Object.prototype.hasOwnProperty.call(given, name) ? given[name] : undefined;
        if (typeof value !== 'string' && typeof value !== 'number') return null;
        values[name] = value;
    }
    return values;
}

/** Whether the catalogue has a sentence for this code: the catalogue itself is the list. */
export function knowsCode(t: CodeTranslator, code: unknown): code is string {
    return typeof code === 'string' && /^[a-z_]+$/.test(code) && t.has(code) && typeof t.raw(code) === 'string';
}

/**
 * What a coded answer (`{"detail" | "error", "code", "params"}`) shows, in the person's
 * language: the catalogue's sentence for the code. A code the page does not know, an answer of
 * an older server without one, or one that lacks a value the sentence needs shows the server's
 * sentence, and an answer without any sentence the fallback; never a key. Where `params.reason`
 * says more exactly what is wrong and the catalogue has `<code>_<reason>`, that one is shown.
 */
export function codedText(t: CodeTranslator, body: unknown, fallback: string): string {
    const answer = (body && typeof body === 'object' ? body : {}) as Record<string, unknown>;
    const params = answer.params as { accounts?: unknown; reason?: unknown } | null | undefined;
    const exact = `${answer.code}_${params?.reason}`;
    if (answer.code === 'accounts_not_started') {
        const lines = accountLines(t, params?.accounts, fallback);
        if (lines.length) return lines.join('\n');
    } else if (knowsCode(t, answer.code)) {
        const key = knowsCode(t, exact) ? exact : answer.code;
        const values = valuesFor(String(t.raw(key)), params);
        if (values) return t(key, values);
    }
    for (const text of [answer.detail, answer.error, answer.message]) {
        if (typeof text === 'string' && text.trim()) return text;
    }
    return fallback;
}

/** One line per account a start left out, each reason worded by its own code. */
export function accountLines(t: CodeTranslator, accounts: unknown, fallback: string): string[] {
    if (!Array.isArray(accounts)) return [];
    return accounts
        .filter(a => a && typeof a === 'object' && typeof a.name === 'string')
        .map(a => t('accounts_not_started', { name: a.name, reason: codedText(t, a, fallback) }));
}
