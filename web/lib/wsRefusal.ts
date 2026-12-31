// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import type { WsErrorCode } from '@/lib/wsProtocol';

/**
 * The words a person reads when the server refuses something over /ws.
 *
 * Every answer frame that carries an `error` text also carries a registered `code`
 * (vaf/harness/ws_protocol.py, ERROR_CODES). The code decides; the text is the server's
 * English, written for a log. So the page says the code's sentence in the interface
 * language, and adds the server's text only where it names the particular reason (which
 * field, which name, what to install, the scan findings, the exception). For a code the page
 * does not know, or no code at all (an older server, the result of a connection test), the
 * server's text is all there is, and it is shown as sent.
 */

/** The codes the server puts on the answer frames a page shows (web_server.py). A code that
 *  leaves the registry fails the build here. */
export const REFUSAL_CODES: readonly WsErrorCode[] = [
    'access_denied',
    'admin_required',
    'invalid_command',
    'not_found',
    'conflict',
    'busy',
    'old_copy_left',
    'unavailable',
    'blocked',
    'failed',
];

/** The codes whose server text carries the particular reason. For the others the text only
 *  repeats the code ("Admin permission required to edit tools." right after editing a tool). */
export const DETAIL_CODES: readonly WsErrorCode[] = [
    'invalid_command',
    'not_found',
    'conflict',
    'unavailable',
    'blocked',
    'failed',
];

/** A translator of the `wsRefusal` catalogue namespace. */
export type RefusalTranslator = (key: string, values?: Record<string, string>) => string;

function known(code: unknown): code is WsErrorCode {
    return typeof code === 'string' && (REFUSAL_CODES as readonly string[]).includes(code);
}

/** The sentence for one refusal: never empty, never the bare code token. */
export function refusalText(t: RefusalTranslator, code: unknown, text: unknown): string {
    const detail = typeof text === 'string' ? text.trim() : '';
    if (known(code)) {
        const lead = t(code);
        if (detail && DETAIL_CODES.includes(code)) return t('withDetail', { lead, detail });
        return lead;
    }
    return detail || t('failed');
}
