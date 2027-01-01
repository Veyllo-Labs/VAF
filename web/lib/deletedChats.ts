// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/** The setting that says for how many days a deleted chat can be brought back. */
export const KEEP_DAYS_KEY = 'deleted_chats_keep_days';
export const DEFAULT_KEEP_DAYS = 30;
export const MAX_KEEP_DAYS = 365;

/** The setting as VAF reads it (`deleted_chats.keep_days`): null for anything that is no whole
 *  number from 0 up. VAF then keeps deleted chats and removes none. */
export function readKeepDays(value: unknown): number | null {
    if (value === undefined) return DEFAULT_KEEP_DAYS;
    const n = typeof value === 'string' && /^\d+$/.test(value.trim()) ? Number(value.trim()) : value;
    if (typeof n !== 'number' || !Number.isInteger(n) || n < 0) return null;
    return Math.min(n, MAX_KEEP_DAYS);
}

/** The same for a sentence to a person. */
export function shownKeepDays(value: unknown): number {
    return readKeepDays(value) ?? DEFAULT_KEEP_DAYS;
}

/** What was typed into the setting, null while it is no whole number from 0 to 365. */
export function typedKeepDays(text: string): number | null {
    return /^\d{1,3}$/.test(text) && Number(text) <= MAX_KEEP_DAYS ? Number(text) : null;
}

/** Whether saving `next` over `saved` can remove chats that are kept now. From a value VAF cannot
 *  read, which removes nothing, every number is shorter. */
export function isShorter(saved: unknown, next: unknown): boolean {
    const after = readKeepDays(next);
    if (after === null) return false;
    const before = readKeepDays(saved);
    return before === null || after < before;
}
