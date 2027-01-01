// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import type { ReactNode } from 'react';
import { useTranslations } from 'next-intl';

/** What the person chose in a delete dialog. A copy and "for good" exclude each other. */
export interface DeleteChoice {
    archive: boolean;
    forGood: boolean;
}

/** Whether this deletion leaves nothing to bring back: the text and the button say so. */
export function goesForGood(from: 'list' | 'archive' | 'hidden', days: number, choice: DeleteChoice): boolean {
    return from !== 'hidden' && !choice.archive && (days === 0 || choice.forGood);
}

/**
 * What a delete dialog says and asks: where the chat goes, for how long it can come back, and the
 * boxes that change it. One component for the chat list and for the archive, so both say the same.
 * The sentence always describes what the boxes say now.
 *
 * `from` 'hidden' is a background run: the list only hides it, and VAF removes it by age.
 */
export default function DeleteChatChoice({ from, title, days, choice, onChange, children }: {
    from: 'list' | 'archive' | 'hidden';
    title: string;
    days: number;
    choice: DeleteChoice;
    onChange: (choice: DeleteChoice) => void;
    /** Shown between the sentence and the boxes (the attached documents). */
    children?: ReactNode;
}) {
    const t = useTranslations('deletedChats');
    const gone = goesForGood(from, days, choice);
    const text = from === 'hidden' ? t('bodyHidden', { title })
        : from === 'archive' ? (gone ? t('archiveBodyGone', { title }) : t('archiveBodyDays', { title, days }))
        : choice.archive ? t('bodyArchive', { title })
        : gone ? t('bodyGone', { title }) : t('bodyDays', { title, days });
    const box = (checked: boolean, label: string, change: (on: boolean) => void) => (
        <label className="flex items-start gap-2 cursor-pointer">
            <input
                type="checkbox"
                checked={checked}
                onChange={(e) => change(e.target.checked)}
                className="mt-0.5 accent-gray-900 dark:accent-[#d9d9d9]"
            />
            <span className="text-xs text-gray-600 dark:text-[#8a8a8a]">{label}</span>
        </label>
    );
    return (
        <>
            <div aria-live="polite" className="text-sm text-gray-600 dark:text-[#8a8a8a] mb-3 space-y-2 break-words">
                <p>{text}</p>
                {gone && <p>{t('filesStay')}</p>}
            </div>
            {children}
            {from !== 'hidden' && (
                <div className="space-y-2 mb-4">
                    {from === 'list' && box(choice.archive, t('keepCopy'),
                        (archive) => onChange({ archive, forGood: archive ? false : choice.forGood }))}
                    {days > 0 && box(choice.forGood, t('forGoodBox'),
                        (forGood) => onChange({ archive: forGood ? false : choice.archive, forGood }))}
                </div>
            )}
        </>
    );
}
