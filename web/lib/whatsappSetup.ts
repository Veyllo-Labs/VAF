// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * What the WhatsApp setup window offers for an answer that is not a QR code.
 *
 * "Reset" removes the WhatsApp login. It is the way out when that login is the problem, and
 * the wrong button when it is not: after `link_process_survived` the account IS linked, and a
 * reset would take the fresh login away again.
 */

/** Which call was refused: the reset, the start, or the flow itself while it was polled. */
export type SetupStage = 'reset' | 'start' | 'flow';

export interface SetupProblem {
    /** Linked after all: amber, not red. */
    linked: boolean;
    /** "Try again" repeats from here; null when trying again cannot help. */
    retry: 'reset' | 'start' | null;
    /** "Reset and get a new QR code". */
    reset: boolean;
    loggedOutHint: boolean;
    /** Whether the line with the log's name helps. */
    log: boolean;
}

// The login itself is the problem, or may be.
const LOGIN_PROBLEMS = ['logged_out', 'login_rejected', 'connection_closed', 'bridge_error'];
// Nothing this window can do would change the answer.
const CLOSE_ONLY = ['link_process_survived', 'account_ended', 'login_name_unusable'];
// VAF broke off without knowing why, so a damaged login may be behind it.
const CAUSE_UNKNOWN = ['link_process_ended', 'internal_error', 'failed'];
const WITHOUT_LOG = ['link_process_survived', 'account_ended', 'login_in_use', 'flow_busy'];

/** `known`: the page has its own words for the code (or knows the cause, as for a network failure). */
export function setupProblem(code: unknown, stage: SetupStage, known: boolean): SetupProblem {
    const c = typeof code === 'string' ? code : '';
    const problem: SetupProblem = {
        linked: c === 'link_process_survived',
        retry: null,
        reset: false,
        loggedOutHint: c === 'logged_out',
        log: !WITHOUT_LOG.includes(c),
    };
    if (CLOSE_ONLY.includes(c)) return problem;
    if (stage === 'reset') return { ...problem, retry: 'reset' };
    if (LOGIN_PROBLEMS.includes(c)) return { ...problem, reset: true };
    return { ...problem, retry: 'start', reset: !known || CAUSE_UNKNOWN.includes(c) };
}

/** After linking the window starts WhatsApp. While the switch is still off, which is the normal
 *  first time, the server refuses with one of these two; the last step says to turn it on. */
export function startRefusalIsExpected(code: unknown): boolean {
    return code === 'not_startable' || code === 'nobody_to_run';
}
