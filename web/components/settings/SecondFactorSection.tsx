// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useCallback, useEffect, useState } from 'react';
import { useLocale, useTranslations } from 'next-intl';
import BackupCodes from '@/components/BackupCodes';
import Skeleton, { SkeletonBar } from '@/components/ui/Skeleton';
import { markOwnSignOut } from '@/lib/ownSignOut';
import { retryAfterSeconds, retryWhen } from '@/lib/retryAfter';

/**
 * The account's own second factor: how many backup codes are left (GET /api/auth/second-factor),
 * new ones (POST /api/auth/backup-codes, the code from the app only) and the move to another
 * authenticator app (POST /api/auth/second-factor/replace, the password and a code). The move ends
 * every session, this one too, and the next sign-in shows the QR code.
 */
export default function SecondFactorSection() {
    const t = useTranslations('backupCodes');
    const tAccount = useTranslations('account');
    const tAuth = useTranslations('auth');
    const tCommon = useTranslations('common');
    const locale = useLocale();
    const apiBase = typeof window !== 'undefined' ? (document.location.origin || '') : '';
    const [state, setState] = useState<{ set_up: boolean; backup_codes_left: number } | null>(null);
    const [loadFailed, setLoadFailed] = useState(false);
    const [noAccount, setNoAccount] = useState(false);
    const [busy, setBusy] = useState(false);
    const [renewCode, setRenewCode] = useState('');
    const [renewNote, setRenewNote] = useState('');
    const [codes, setCodes] = useState<string[]>([]);
    const [replacing, setReplacing] = useState(false);
    const [current, setCurrent] = useState('');
    const [replaceCode, setReplaceCode] = useState('');
    const [replaceNote, setReplaceNote] = useState('');

    const load = useCallback(async () => {
        setLoadFailed(false);
        try {
            const res = await fetch(`${apiBase}/api/auth/second-factor`, { credentials: 'include', cache: 'no-store' });
            // This computer without any account of its own: there is nothing to show.
            if (res.status === 404) { setNoAccount(true); return; }
            if (!res.ok) throw new Error(String(res.status));
            setState(await res.json());
        } catch {
            setLoadFailed(true);
        }
    }, [apiBase]);

    useEffect(() => { void load(); }, [load]);

    // A known refusal in the reader's language; anything else as sent. A hold names its wait.
    const refusal = (res: Response, data: { code?: string; detail?: string }) => {
        const when = retryWhen(retryAfterSeconds(res), locale);
        const known: Record<string, string> = {
            wrong_password: tAccount('errWrongPassword'),
            wrong_code: tAccount('errWrongCode'),
            code_spent: tAccount('errCodeSpent'),
            backup_code_spent: tAuth('backupCodeSpent'),
            throttled: tAccount('errThrottled', { when }),
            record_changed: tAccount('errRecordChanged'),
            record_changed_meanwhile: tAccount('actionFailed'),
            twofa_unreadable: tAccount('errTwofaUnreadable'),
            twofa_not_set_up: t('notSetUp'),
        };
        const held = res.status === 429 && !data.code ? tCommon('tooManyAttempts', { when }) : '';
        return known[String(data.code || '')] || held || String(data.detail || tAccount('actionFailed'));
    };

    const post = async (path: string, body: object, say: (text: string) => void) => {
        say('');
        setBusy(true);
        try {
            const res = await fetch(`${apiBase}${path}`, {
                method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            const data = await res.json().catch(() => ({}));
            if (res.ok) return data;
            say(refusal(res, data));
        } catch {
            say(tAccount('actionFailed'));
        } finally {
            setBusy(false);
        }
        return null;
    };

    const renew = async () => {
        const data = await post('/api/auth/backup-codes', { code: renewCode.trim() }, setRenewNote);
        if (!data) return;
        setRenewCode('');
        setCodes(Array.isArray(data.backup_codes) ? data.backup_codes.map(String) : []);
        void load();
    };

    const replace = async () => {
        const data = await post('/api/auth/second-factor/replace',
            { current_password: current, code: replaceCode.trim() }, setReplaceNote);
        if (!data) return;
        markOwnSignOut();
        window.location.replace(`${window.location.origin}/login`);
    };

    if (noAccount) return null;

    const field = 'w-full px-3 py-2 border border-gray-300 rounded-lg text-sm bg-white focus:outline-none focus:ring-2 focus:ring-gray-400';
    const label = 'block text-xs font-semibold text-gray-700 mb-1';
    const primary = 'px-4 py-2 max-md:min-h-[44px] max-md:w-full text-sm font-medium rounded-lg bg-gray-900 hover:bg-black text-white dark:bg-[#e6e6e6] dark:hover:bg-[#f5f5f5] dark:text-[#181818] transition-colors disabled:opacity-50';
    const secondary = 'px-4 py-2 max-md:min-h-[44px] max-md:w-full text-sm font-medium rounded-lg border border-gray-300 bg-white text-gray-800 hover:bg-gray-50 transition-colors disabled:opacity-50';
    const error = 'text-xs mt-2 text-red-600';

    let content;
    if (codes.length > 0) {
        content = (
            <div className="max-w-md">
                <BackupCodes codes={codes} onDone={() => setCodes([])} />
            </div>
        );
    } else if (state === null) {
        content = loadFailed ? (
            <div className="flex items-center gap-3 flex-wrap">
                <p className="text-xs text-red-600">{tAccount('actionFailed')}</p>
                <button type="button" onClick={() => { void load(); }} className={secondary}>{tAccount('retry')}</button>
            </div>
        ) : (
            <Skeleton className="h-[172px]">
                <SkeletonBar className="h-3.5 w-40 mb-3" />
                <SkeletonBar className="h-2.5 w-full mb-4" />
                <SkeletonBar className="h-9 w-72 max-w-full" />
            </Skeleton>
        );
    } else if (!state.set_up) {
        content = <p className="text-sm text-gray-700">{t('notSetUp')}</p>;
    } else {
        content = (
            <>
                <p className="text-sm font-medium text-gray-900 mb-3">{t('left', { count: state.backup_codes_left })}</p>
                <form className="max-w-md" onSubmit={e => { e.preventDefault(); void renew(); }}>
                    <p id="renew-hint" className="text-xs text-gray-600 mb-2">{t('renewHint')}</p>
                    <div className="flex gap-3 max-md:flex-col">
                        <input aria-label={tAccount('code')} aria-describedby="renew-hint" value={renewCode}
                            onChange={e => setRenewCode(e.target.value.replace(/\D/g, '').slice(0, 6))} inputMode="numeric"
                            autoComplete="one-time-code" placeholder="123456" className={`${field} font-mono md:!w-40`} />
                        <button type="submit" disabled={busy || renewCode.length < 6} className={primary}>{t('renew')}</button>
                    </div>
                    {renewNote && <p role="alert" className={error}>{renewNote}</p>}
                </form>
                <div className="mt-5 pt-5 border-t border-gray-200">
                    {!replacing ? (
                        <button type="button" onClick={() => setReplacing(true)} className={secondary}>{t('replace')}</button>
                    ) : (
                        <form className="flex flex-col gap-3 max-w-md" onSubmit={e => { e.preventDefault(); void replace(); }}>
                            <p className="text-xs text-gray-600">{t('replaceHint')}</p>
                            <div>
                                <label className={label} htmlFor="factor-current">{tAccount('current')}</label>
                                <input id="factor-current" type="password" value={current} onChange={e => setCurrent(e.target.value)}
                                    autoComplete="current-password" className={field} autoFocus />
                            </div>
                            <div>
                                <label className={label} htmlFor="factor-code">{tAccount('code')}</label>
                                <input id="factor-code" value={replaceCode} onChange={e => setReplaceCode(e.target.value)} inputMode="text"
                                    autoComplete="one-time-code" placeholder="123456" className={`${field} font-mono max-w-[13rem]`} />
                            </div>
                            <div className="flex gap-3 max-md:flex-col">
                                <button type="submit" disabled={busy || !current || !replaceCode.trim()} className={primary}>{t('replace')}</button>
                                <button type="button" disabled={busy} className={secondary}
                                    onClick={() => { setReplacing(false); setCurrent(''); setReplaceCode(''); setReplaceNote(''); }}>
                                    {tCommon('cancel')}
                                </button>
                            </div>
                            {replaceNote && <p role="alert" className={error}>{replaceNote}</p>}
                        </form>
                    )}
                </div>
            </>
        );
    }

    return (
        <div className="bg-gray-50/50 p-6 rounded-xl border border-gray-100 mt-6 max-md:p-4">
            <h3 className="text-sm font-bold text-gray-900 uppercase tracking-wide mb-3">{t('sectionTitle')}</h3>
            {content}
        </div>
    );
}
