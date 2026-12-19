// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import type { ReactNode } from 'react';
import { cn } from '@/lib/utils';

// The tones of a line above the message box. Amber says why something did not or cannot go;
// quiet is passive information where nothing is wrong, in the neutral grey of the page's other
// passive rows.
export const COMPOSER_NOTICE_TONES = {
    amber: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-[#564529] dark:bg-[#292114] dark:text-amber-300',
    quiet: 'border-gray-200 bg-gray-50 text-gray-600 dark:border-[#3a3a3a] dark:bg-[#202020] dark:text-[#c8c8c8]',
} as const;

export type ComposerNoticeTone = keyof typeof COMPOSER_NOTICE_TONES;

/** One line above the message box, aligned with the box: the chat's width, the avatar's
 *  9-wide spacer, then the text in a `role="status"` box, so a screen reader announces it
 *  without moving focus. `marker` is the `data-*` attribute that names the line for tests and
 *  for the page's own checks. */
export function ComposerNotice({ widthClass, tone, marker, children }: {
    widthClass: string;
    tone: ComposerNoticeTone;
    marker: `data-${string}`;
    children: ReactNode;
}) {
    const markerProps = { [marker]: true };
    return (
        <div className={cn(widthClass, "mb-2 flex items-center gap-2")}>
            <div className="w-9 shrink-0" aria-hidden="true" />
            <div role="status" {...markerProps}
                className={cn("flex-1 min-w-0 text-xs px-3 py-2 rounded-xl border", COMPOSER_NOTICE_TONES[tone])}>
                {children}
            </div>
        </div>
    );
}
