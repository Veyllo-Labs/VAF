// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * What the only administrator types when phone and backup codes are gone, with the account's name
 * in it. Not translated: it is a command. A name no shell reads the way it is written stays NAME
 * (`name_to_type` in vaf/cli/gate.py is the same rule).
 */
export function resetCommand(username?: string): string {
    const name = (username || '').trim();
    const typed = /^[\p{L}\p{M}\p{N}_.@][\p{L}\p{M}\p{N}_.@-]*$/u.test(name) ? name
        : /^[\p{L}\p{M}\p{N}_.@][\p{L}\p{M}\p{N}_.@ '(),+-]*$/u.test(name) ? `"${name}"` : 'NAME';
    return `vaf users reset-password ${typed}`;
}
