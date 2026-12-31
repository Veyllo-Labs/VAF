// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * What the WhatsApp setup window offers for an answer that is not a QR code.
 *
 * "Reset" removes the WhatsApp login. Alone it is offered only where that login is gone
 * already. Where the login may still be good (a dropped connection) "Try again" comes first and
 * the reset is the second button, which names what it removes. After `link_process_survived` the
 * account IS linked, and a reset would take the fresh login away again.
 */

/** Which call was refused: the reset, the start, or the flow itself while it was polled. */
export type SetupStage = 'reset' | 'start' | 'flow';

export interface SetupProblem {
    /** Linked after all: amber, not red. */
    linked: boolean;
    /** "Try again" repeats from here; null when trying again cannot help. */
    retry: 'reset' | 'start' | null;
    /** The reset; next to a `retry` its button says that it removes the login. */
    reset: boolean;
    loggedOutHint: boolean;
    /** Whether the line with the log's name helps. */
    log: boolean;
}

// wa-bridge.js has removed the login already.
const LOGIN_GONE = ['logged_out', 'login_rejected'];
// Nothing this window can do would change the answer.
const CLOSE_ONLY = ['link_process_survived', 'account_ended', 'login_name_unusable', 'sign_in_again'];
// A network that dropped, a crash or a damaged login: nobody here knows which.
const CAUSE_UNKNOWN = ['connection_closed', 'bridge_error', 'link_process_ended', 'internal_error', 'failed'];
const WITHOUT_LOG = ['link_process_survived', 'account_ended', 'login_in_use', 'flow_busy', 'sign_in_again'];

/** The code of a refused call. The sign-in's own refusals (401, 403) come from in front of the
 *  routes and carry none: they are about the VAF sign-in, never about the WhatsApp login. */
export function refusalCode(status: number, body: unknown): unknown {
    const code = body && typeof body === 'object' ? (body as { code?: unknown }).code : undefined;
    return code ?? (status === 401 || status === 403 ? 'sign_in_again' : undefined);
}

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
    if (LOGIN_GONE.includes(c)) return { ...problem, reset: true };
    return { ...problem, retry: 'start', reset: !known || CAUSE_UNKNOWN.includes(c) };
}

/** After linking the window starts WhatsApp. While the switch is still off, which is the normal
 *  first time, the server refuses with one of these two; the last step says to turn it on. */
export function startRefusalIsExpected(code: unknown): boolean {
    return code === 'not_startable' || code === 'nobody_to_run';
}
