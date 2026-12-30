// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/** How long the server may stay away once an update has stopped it. */
export const SERVER_AWAY_LIMIT_MS = 10 * 60 * 1000;
/** How long an update may take in total, its downloads included. */
export const UPDATE_LIMIT_MS = 60 * 60 * 1000;

/**
 * Whether the update dialog stops waiting. The old version keeps answering while it downloads and
 * checks the new one, which can take long on a slow connection, so what counts is the time since
 * the last answer, and the whole wait has a limit of its own. All times in milliseconds.
 */
export function updateWaitIsOver(now: number, startedAt: number, lastAnswerAt: number): boolean {
    return now - lastAnswerAt > SERVER_AWAY_LIMIT_MS || now - startedAt > UPDATE_LIMIT_MS;
}

/** The sentence in `modals.updateRepair` for a reason code of the updater
 *  (`DOWNLOAD_ERROR_CODES` in vaf/core/update_check.py). */
const FAILURE_SENTENCES = new Map<string, string>([
    ['package_checksum', 'failedPackageChecksum'],
    ['package_unavailable', 'failedPackageUnavailable'],
    ['package_download', 'failedPackageDownload'],
]);

/** The key of the sentence for `code`, or null for a code this page does not know: the updater's
 *  own text is shown then. */
export function failureSentence(code: unknown): string | null {
    return FAILURE_SENTENCES.get(String(code ?? '')) ?? null;
}
