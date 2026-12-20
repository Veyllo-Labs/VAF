// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useEffect, useRef, type RefObject } from 'react';
import { registerDialog } from '@/lib/dialogFocus';

type Target = RefObject<HTMLElement | null> | HTMLElement | null | undefined;

export type UseDialogFocusOptions = {
    /** Where focus goes on open when nothing inside holds it yet (default: the container). */
    initialFocus?: Target;
    /** Where focus goes on close when the element that opened the dialog left the DOM. */
    returnFocus?: Target;
};

function read(target: Target): HTMLElement | null {
    if (!target) return null;
    // An element has no `current`; a ref object always has one, null or not.
    if ('current' in target) return target.current ?? null;
    return target;
}

/**
 * Hold keyboard focus in the element behind `ref` while `active` (web/lib/dialogFocus.ts):
 * the element that carries `role="dialog"`, `aria-modal="true"` and `tabIndex={-1}`.
 *
 * Call it before any early return. The registration follows the element itself, checked
 * after every render, so a dialog whose element appears a render after `active` turned true
 * (a loading state first) is still registered. The options are read when they are needed,
 * through a ref: callers pass inline objects, and the chat page renders on every token.
 */
export function useDialogFocus(
    ref: RefObject<HTMLElement | null>,
    active: boolean,
    options?: UseDialogFocusOptions,
): void {
    const latest = useRef(options);
    latest.current = options;
    const held = useRef<{ el: HTMLElement; release: () => void } | null>(null);

    // No dependency list on purpose: comparing one element per render is the whole cost.
    useEffect(() => {
        const el = active ? ref.current : null;
        if (held.current?.el === el) return;
        held.current?.release();
        held.current = null;
        if (!el) return;
        held.current = {
            el,
            release: registerDialog(el, {
                initialFocus: () => read(latest.current?.initialFocus),
                returnFocus: () => read(latest.current?.returnFocus),
            }),
        };
    });

    useEffect(() => () => {
        held.current?.release();
        held.current = null;
    }, []);
}
