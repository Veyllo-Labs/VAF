// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * Whether the text in a bot-token field is really the setup window's own instructions.
 *
 * A Telegram bot token is about 46 characters of digits, letters, `:`, `_` and `-`, with no
 * space in it. A reader who copies the verification step's line ("Send this code to your bot
 * in Telegram: ...") into the token field instead gets a refusal that names the step to go
 * back to, rather than a bot that never starts.
 *
 * The instructions are shown in the interface language, so the caller passes the phrases the
 * reader sees; the English phrases the server refuses (vaf/api/telegram_routes.py) are always
 * checked as well, because the server's own text stays English.
 */

/** Longer than any token a bot service hands out, shorter than any instruction line. */
export const MAX_TOKEN_LENGTH = 60;

const SERVER_PHRASES = ['waiting for verification', 'send the code', 'to your bot'];

// A phrase is matched without the punctuation that ends it on screen: the ellipsis of a
// waiting line, the colon before the code, and their full-width forms.
const TRAILING = /[\s…:.!：。！]+$/;
// A phrase with no letter in it (empty, or punctuation left over) would match every token.
const LETTER = /\p{L}/u;

export function normalizePhrase(phrase: string): string {
    return phrase.trim().replace(TRAILING, '').toLowerCase();
}

export function looksLikePastedInstructions(text: string, phrases: readonly string[]): boolean {
    if (text.length > MAX_TOKEN_LENGTH) return true;
    const folded = text.toLowerCase();
    for (const phrase of [...SERVER_PHRASES, ...phrases]) {
        const needle = normalizePhrase(phrase);
        if (LETTER.test(needle) && folded.includes(needle)) return true;
    }
    return false;
}
