// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import { useCallback, useLayoutEffect, useRef } from 'react';

/**
 * A handler that stays the same function for the life of the component and always runs the newest
 * version of `fn`. For what a memo holds and only calls later (a click): the memo is not rebuilt
 * because a function of the page around it is a new one on every render. Not for a function that
 * is called while rendering, whose result the memo would miss.
 */
export function useLatestCallback<A extends unknown[], R>(fn: (...args: A) => R): (...args: A) => R {
    const latest = useRef(fn);
    useLayoutEffect(() => { latest.current = fn; });
    return useCallback((...args: A) => latest.current(...args), []);
}
