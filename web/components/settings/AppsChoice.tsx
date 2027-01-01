// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useId, useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { DialogShell, PLAIN_BUTTON } from '@/components/settings/AccountLeftovers';

export type AppsAnswer = 'keep' | 'disconnect';

export const MAIN_BUTTON = 'px-4 py-2 text-sm font-medium rounded-lg transition-colors bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5] disabled:opacity-50';

/** What is known about an account's paired apps. `count` null: the list could not be read just now,
 *  which is not "none". */
export interface PairedApps { names: string[]; count: number | null }

const readAgain = async (url: string) => {
    const res = await fetch(url, { credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(10_000) });
    if (!res.ok) throw new Error(String(res.status));
    return res.json();
};

/** The signed-in account's own paired apps, by name. */
export async function ownPairedApps(apiBase: string): Promise<PairedApps> {
    try {
        const data = await readAgain(`${apiBase}/api/app-link/devices`);
        if (data.unreadable || !Array.isArray(data.devices)) return { names: [], count: null };
        return { names: data.devices.map((d: { model?: string }) => d.model || '').filter(Boolean), count: data.devices.length };
    } catch {
        return { names: [], count: null };
    }
}

/** How many another account has, for an administrator, read when it is needed: the user list in the
 *  page can be older than the last pairing. */
export async function pairedAppsOf(userId: string): Promise<number | null> {
    try {
        const data = await readAgain(`/api/users/${userId}`);
        return typeof data.paired_apps === 'number' ? data.paired_apps : null;
    } catch {
        return null;
    }
}

/** Whether the account's paired Veyllo Apps stay connected after a new password or second factor.
 *  `count` null: the device list could not be read just now. `names` only for the account's own
 *  view; an administrator sees the number. */
export function AppsChoice({ id, count, names, value, onChange, disabled }: {
    id?: string; count: number | null; names?: string[];
    value: AppsAnswer; onChange: (value: AppsAnswer) => void; disabled?: boolean;
}) {
    const t = useTranslations('appsAfterReset');
    const many = { count: count ?? 0 };      // not known reads like several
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
        <fieldset id={id} className="space-y-2">
            <legend className="text-sm font-medium text-gray-900 mb-2">{t('question', many)}</legend>
            <p className="text-sm text-gray-600 [overflow-wrap:anywhere]">
                {count === null ? t('unknown') : t(names ? 'pairedOwn' : 'paired', { count })}
                {names && names.length > 0 && ` ${names.join(', ')}`}
            </p>
            {option('keep', t('keepDesc', many))}
            {option('disconnect', t('disconnectDesc', many))}
        </fieldset>
    );
}

/** The question on its own, before a change the account makes to its own sign-in. `first` is what is
 *  chosen when it opens. */
export function KeepAppsDialog({ title, submit, first, names, count, onCancel, onAnswer }: PairedApps & {
    title: string; submit: string; first: AppsAnswer; onCancel: () => void; onAnswer: (disconnect: boolean) => void;
}) {
    const tCommon = useTranslations('common');
    const [apps, setApps] = useState<AppsAnswer>(first);
    const dialogRef = useRef<HTMLDivElement>(null);
    const cancelRef = useRef<HTMLButtonElement>(null);
    const question = useId();
    useDialogFocus(dialogRef, true, { initialFocus: cancelRef });
    useEscapeLayer({ active: true, level: 90, onEscape: onCancel });
    return (
        <DialogShell dialogRef={dialogRef} title={title} describedBy={question}>
            <AppsChoice id={question} count={count} names={names} value={apps} onChange={setApps} />
            <div className="flex flex-wrap justify-end gap-2 pt-1">
                <button ref={cancelRef} type="button" onClick={onCancel} className={PLAIN_BUTTON}>{tCommon('cancel')}</button>
                <button type="button" onClick={() => onAnswer(apps === 'disconnect')} className={MAIN_BUTTON}>{submit}</button>
            </div>
        </DialogShell>
    );
}

/** The sentence after "disconnect": how many, or that it did not work and where to do it. */
export function useAppsResult(): (count: number | null, own: boolean) => string {
    const t = useTranslations('appsAfterReset');
    return (count, own) => (count === null ? t(own ? 'failedOwn' : 'failed') : t('disconnected', { count }));
}
