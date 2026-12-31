// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/** What the server last answered about the notes and to-dos of the calendar window. */

export type PlannerKind = 'notes' | 'todos';

export interface PlannerState {
    /** The refusal that still stands for each list. `ofList`: the list itself could not be read. */
    errors: Partial<Record<PlannerKind, { code: string; ofList: boolean }>>;
    /** The last answer to a change; a new object each time, so an effect sees every one. */
    reply?: { type: string; ok: boolean };
}

export const NO_PLANNER_ANSWER: PlannerState = { errors: {} };

/** The state after one planner frame. A list that arrives clears only the refusal of a list: the
 *  one a change left stands until a change of that kind works. */
export function plannerAnswer(
    before: PlannerState,
    frame: { type: string; ok?: unknown; error?: unknown; code?: unknown },
): PlannerState {
    const kind: PlannerKind = frame.type.includes('_note') ? 'notes' : 'todos';
    const ofList = frame.type.endsWith('_list');
    const ok = ofList ? !frame.error : frame.ok === true;
    const errors = { ...before.errors };
    if (!ok) errors[kind] = { code: typeof frame.code === 'string' ? frame.code : '', ofList };
    else if (!ofList || errors[kind]?.ofList) delete errors[kind];
    return { errors, reply: ofList ? before.reply : { type: frame.type, ok } };
}
