// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * Whether this browser just signed itself out, so the sign-in page does not tell the person who
 * clicked "Sign out" that the session ended.
 *
 * The server ends the session and closes its sockets at once; every open tab then notices by
 * itself and leaves for the sign-in page. It cannot know why the session ended, so the tab that
 * signs out leaves a mark with the time, which all tabs of the browser can read. It counts for a
 * minute only: a session that ends elsewhere later is still named.
 */

const KEY = 'vaf_own_sign_out';
const COUNTS_FOR_MS = 60_000;

/** Called before the request: a tab can lose its socket before the answer arrives here. */
export function markOwnSignOut(): void {
    try { localStorage.setItem(KEY, String(Date.now())); } catch { /* storage is off: the notice shows */ }
}

/** The sign-out failed, or somebody signed in again. */
export function clearOwnSignOut(): void {
    try { localStorage.removeItem(KEY); } catch { /* storage is off: there is no mark */ }
}

/** Where a page goes whose session no longer stands. */
export function signInAddress(): string {
    let marked = NaN;
    try { marked = parseInt(localStorage.getItem(KEY) || '', 10); } catch { /* storage is off */ }
    const age = Date.now() - marked;
    return age >= 0 && age <= COUNTS_FOR_MS ? '/login' : '/login?reason=ended';
}
