// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * How long a held sign-in has to wait, from the server's `Retry-After`, as a phrase in the
 * reader's language for a `{when}` placeholder: "in 15 minutes", "in 2 hours". A second
 * factor held after repeated wrong codes waits up to a day, and "1440 minutes" says nothing.
 * `Intl.RelativeTimeFormat` brings the plural and the word order of every locale, so the
 * catalogues carry one sentence each instead of a plural table. `agoPhrase` is the past
 * counterpart for a "last done" line: "5 minutes ago", "3 hours ago", then the date.
 */

/** Seconds from a response's `Retry-After` header; the window's default (15 minutes) when
 * it is missing or unreadable. */
export function retryAfterSeconds(res: Response): number {
    const value = Number(res.headers.get('Retry-After'));
    return Number.isFinite(value) && value > 0 ? value : 15 * 60;
}

/** "in 15 minutes" below an hour, "in 2 hours" above, in `locale`. */
export function retryWhen(seconds: number, locale: string): string {
    const rtf = new Intl.RelativeTimeFormat(locale, { numeric: 'always' });
    const phrase = seconds < 3600
        ? rtf.format(Math.max(1, Math.ceil(seconds / 60)), 'minute')
        : rtf.format(Math.ceil(seconds / 3600), 'hour');
    return closeUpJapanese(phrase, locale);
}

/** How long ago `epochSeconds` was, at `nowMs`, in `locale`: "now" below a minute, whole
 * minutes below an hour, whole hours below a day, otherwise the date. A time a skewed clock
 * puts in the future reads "now". */
export function agoPhrase(epochSeconds: number, nowMs: number, locale: string): string {
    const elapsed = Math.max(0, nowMs / 1000 - epochSeconds);
    let phrase: string;
    if (elapsed < 60) {
        phrase = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' }).format(0, 'second');
    } else if (elapsed < 3600) {
        phrase = new Intl.RelativeTimeFormat(locale, { numeric: 'always' }).format(-Math.floor(elapsed / 60), 'minute');
    } else if (elapsed < 86400) {
        phrase = new Intl.RelativeTimeFormat(locale, { numeric: 'always' }).format(-Math.floor(elapsed / 3600), 'hour');
    } else {
        phrase = new Date(epochSeconds * 1000).toLocaleDateString(locale);
    }
    return closeUpJapanese(phrase, locale);
}

// CLDR puts a space between the number and the counter in Japanese ("15 minutes later" and
// "5 minutes ago" both come out as digits, space, kanji); Japanese sets them together, as the
// catalogue's own style does. Korean keeps its space (it is correct there), Chinese has none.
function closeUpJapanese(phrase: string, locale: string): string {
    return locale.toLowerCase().startsWith('ja')
        ? phrase.replace(/(\d)\s+(?=[\u3040-\u30ff\u4e00-\u9fff])/g, '$1')
        : phrase;
}
