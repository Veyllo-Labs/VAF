// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useTranslations } from 'next-intl';

export type AppsAnswer = 'keep' | 'disconnect';

export const MAIN_BUTTON = 'px-4 py-2 text-sm font-medium rounded-lg transition-colors bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5] disabled:opacity-50';

/** Whether the account's paired Veyllo Apps stay connected after a new password or second factor.
 *  `count` null: the device list could not be read just now. `names` only for the account's own
 *  view; an administrator sees the number. */
export function AppsChoice({ count, names, value, onChange, disabled }: {
    count: number | null; names?: string[];
    value: AppsAnswer; onChange: (value: AppsAnswer) => void; disabled?: boolean;
}) {
    const t = useTranslations('appsAfterReset');
    const option = (one: AppsAnswer, text: string) => (
        <label className={`flex gap-3 p-3 rounded-xl border transition-colors cursor-pointer ${
            value === one ? 'border-gray-500 bg-gray-50' : 'border-gray-200 hover:bg-gray-50'}`}>
            <input type="radio" name="apps-after-reset" value={one} checked={value === one}
                disabled={disabled} onChange={() => onChange(one)}
                className="mt-0.5 h-4 w-4 shrink-0 accent-gray-900 dark:accent-[#e6e6e6]" />
            <span className="min-w-0">
                <span className="block text-sm font-medium text-gray-900">{t(one)}</span>
                <span className="block text-xs text-gray-600 mt-0.5">{text}</span>
            </span>
        </label>
    );
    return (
        <fieldset className="space-y-2">
            <legend className="text-sm font-medium text-gray-900 mb-2">{t('question')}</legend>
            <p className="text-sm text-gray-600 [overflow-wrap:anywhere]">
                {count === null ? t('unknown') : t(names ? 'pairedOwn' : 'paired', { count })}
                {names && names.length > 0 && ` ${names.join(', ')}`}
            </p>
            {option('keep', t('keepDesc'))}
            {option('disconnect', t('disconnectDesc'))}
        </fieldset>
    );
}

/** The sentence after "disconnect": how many, or that it did not work and where to do it. */
export function useAppsResult(): (count: number | null, own: boolean) => string {
    const t = useTranslations('appsAfterReset');
    return (count, own) => (count === null ? t(own ? 'failedOwn' : 'failed') : t('disconnected', { count }));
}
