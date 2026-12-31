// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/** What the server last answered about the notes and to-dos of the calendar window. */

export type PlannerKind = 'notes' | 'todos';

export interface PlannerState {
    /** The refusals that still stand: of a change, and of the list itself (`ofList`). */
    errors: Partial<Record<PlannerKind | `${PlannerKind}List`, { code: string; ofList: boolean }>>;
    /** The last answer to a change; a new object each time, so an effect sees every one.
     *  `clientId`: the `client_id` of the new entry it answers. */
    reply?: { ok: boolean; clientId?: string };
}

export const NO_PLANNER_ANSWER: PlannerState = { errors: {} };

/** The state after one planner frame. A list, arrived or refused, touches only the refusal of a
 *  list: the one a change left stands until a change of that kind works, which clears both. */
export function plannerAnswer(
    before: PlannerState,
    frame: { type: string; ok?: unknown; error?: unknown; code?: unknown; client_id?: unknown },
): PlannerState {
    const kind: PlannerKind = frame.type.includes('_note') ? 'notes' : 'todos';
    const ofList = frame.type.endsWith('_list');
    const ok = ofList ? !frame.error : frame.ok === true;
    const errors = { ...before.errors };
    const list = `${kind}List` as const;
    if (!ok) errors[ofList ? list : kind] = { code: typeof frame.code === 'string' ? frame.code : '', ofList };
    else {
        delete errors[list];
        if (!ofList) delete errors[kind];
    }
    if (ofList) return { errors, reply: before.reply };
    return { errors, reply: { ok, ...(typeof frame.client_id === 'string' ? { clientId: frame.client_id } : {}) } };
}
