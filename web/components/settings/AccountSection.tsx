// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useOwnChangeRefusal } from '@/lib/ownChangeRefusal';
import { MIN_PASSWORD_LEN } from '@/lib/passwordPolicy';
import { createPortal } from 'react-dom';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { DialogShell, PLAIN_BUTTON } from '@/components/settings/AccountLeftovers';
import { AppsChoice, MAIN_BUTTON, useAppsResult, type AppsAnswer } from '@/components/settings/AppsChoice';

/**
 * The caller changes their OWN password (POST /api/auth/change-password, vaf/auth/user_admin.py
 * change_own_password): the current password, and the 2FA code (or a backup code) when 2FA is set up, so a session
 * left open on someone else's screen is not enough. The fields are emptied after a change, and
 * nothing on the page keeps a password any longer than the typing does. A forgotten password is
 * not handled here: an admin resets an account, and the admin's own in a terminal.
 * With a paired Veyllo App the change first asks whether it stays connected: VAF cannot know
 * whether somebody only wants another password or a device was stolen.
 */
export default function AccountSection({ onAppsGone }: { /** Paired apps were removed. */ onAppsGone?: () => void }) {
    const t = useTranslations('account');
    const refusal = useOwnChangeRefusal(t('failed'), { record_changed_meanwhile: t('errChangedMeanwhile') });
    const apiBase = typeof window !== 'undefined' ? (document.location.origin || '') : '';
    const [current, setCurrent] = useState('');
    const [next, setNext] = useState('');
    const [repeat, setRepeat] = useState('');
    const [code, setCode] = useState('');
    const [busy, setBusy] = useState(false);
    const [note, setNote] = useState<{ ok: boolean; text: string; problem?: string } | null>(null);
    const [asking, setAsking] = useState<{ names: string[]; count: number | null } | null>(null);
    const appsResult = useAppsResult();

    // The account's own paired apps, by name; an answer that is none counts as "not known".
    const pairedApps = async (): Promise<{ names: string[]; count: number | null }> => {
        try {
            const res = await fetch(`${apiBase}/api/app-link/devices`, { credentials: 'include', cache: 'no-store' });
            const data = await res.json();
            if (!res.ok || data.unreadable || !Array.isArray(data.devices)) return { names: [], count: null };
            return { names: data.devices.map((d: { model?: string }) => d.model || '').filter(Boolean), count: data.devices.length };
        } catch {
            return { names: [], count: null };
        }
    };

    const check = async () => {
        setNote(null);
        if (next.length < MIN_PASSWORD_LEN) {
            setNote({ ok: false, text: t('tooShort', { n: MIN_PASSWORD_LEN }) });
            return;
        }
        if (next !== repeat) {
            setNote({ ok: false, text: t('mismatch') });
            return;
        }
        setBusy(true);
        const apps = await pairedApps();
        setBusy(false);
        if (apps.count === 0) await change(false);
        else setAsking(apps);
    };

    const change = async (disconnect: boolean) => {
        setAsking(null);
        setBusy(true);
        try {
            const res = await fetch(`${apiBase}/api/auth/change-password`, {
                method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ current_password: current, new_password: next, code: code.trim(), disconnect_apps: disconnect }),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                setNote({ ok: false, text: refusal(res, data) });
                return;
            }
            setCurrent('');
            setNext('');
            setRepeat('');
            setCode('');
            const gone = typeof data.apps_disconnected === 'number' ? data.apps_disconnected : null;
            if (!disconnect) setNote({ ok: true, text: t('changed') });
            else if (gone === null) setNote({ ok: true, text: t('changed'), problem: appsResult(null, true) });
            else setNote({ ok: true, text: `${t('changed')} ${appsResult(gone, true)}` });
            if (gone) onAppsGone?.();
        } catch {
            setNote({ ok: false, text: t('failed') });
        } finally {
            setBusy(false);
        }
    };

    const field = 'w-full px-3 py-2 border border-gray-300 rounded-lg text-sm bg-white focus:outline-none focus:ring-2 focus:ring-gray-400';
    const label = 'block text-xs font-semibold text-gray-700 mb-1';
    return (
        <div className="bg-gray-50/50 p-6 rounded-xl border border-gray-100">
            <h3 className="text-sm font-bold text-gray-900 uppercase tracking-wide mb-2">{t('passwordTitle')}</h3>
            <p className="text-xs text-gray-600 mb-4">{t('passwordIntro')}</p>
            <form className="flex flex-col gap-3 max-w-md" onSubmit={e => { e.preventDefault(); void check(); }}>
                <div>
                    <label className={label} htmlFor="acct-current">{t('current')}</label>
                    <input id="acct-current" type="password" value={current} onChange={e => setCurrent(e.target.value)}
                        autoComplete="current-password" className={field} />
                </div>
                <div>
                    <label className={label} htmlFor="acct-new">{t('new')}</label>
                    <input id="acct-new" type="password" value={next} onChange={e => setNext(e.target.value)}
                        autoComplete="new-password" className={field} />
                </div>
                <div>
                    <label className={label} htmlFor="acct-repeat">{t('repeat')}</label>
                    <input id="acct-repeat" type="password" value={repeat} onChange={e => setRepeat(e.target.value)}
                        autoComplete="new-password" className={field} />
                </div>
                <div>
                    <label className={label} htmlFor="acct-code">{t('code')}</label>
                    <input id="acct-code" value={code} onChange={e => setCode(e.target.value)} inputMode="text"
                        autoComplete="one-time-code" placeholder="123456" className={`${field} font-mono max-w-[13rem] max-md:max-w-none`} />
                    <p className="text-xs text-gray-500 mt-1">{t('codeHint')}</p>
                </div>
                <div>
                    <button type="submit" disabled={busy || !current || !next || !repeat}
                        className="px-4 py-2 text-sm font-medium rounded-lg bg-gray-900 hover:bg-black text-white dark:bg-[#e6e6e6] dark:hover:bg-[#f5f5f5] dark:text-[#181818] transition-colors disabled:opacity-50">
                        {t('submit')}
                    </button>
                </div>
            </form>
            {note && (
                <p className={`text-xs mt-3 ${note.ok ? 'text-gray-600' : 'text-red-600'}`}>{note.text}</p>
            )}
            {note?.problem && <p role="alert" className="text-xs mt-1 text-red-600">{note.problem}</p>}
            {/* Over the whole window: the settings content sits in boxes with a transform. */}
            {asking && createPortal(
                <KeepAppsDialog {...asking} onCancel={() => setAsking(null)} onAnswer={d => void change(d)} />, document.body)}
            <p className="text-xs text-gray-500 mt-4">{t('forgotten')}</p>
        </div>
    );
}

function KeepAppsDialog({ names, count, onCancel, onAnswer }: {
    names: string[]; count: number | null; onCancel: () => void; onAnswer: (disconnect: boolean) => void;
}) {
    const t = useTranslations('account');
    const tCommon = useTranslations('common');
    const [apps, setApps] = useState<AppsAnswer>('keep');
    const dialogRef = useRef<HTMLDivElement>(null);
    const cancelRef = useRef<HTMLButtonElement>(null);
    useDialogFocus(dialogRef, true, { initialFocus: cancelRef });
    useEscapeLayer({ active: true, level: 90, onEscape: onCancel });
    return (
        <DialogShell dialogRef={dialogRef} title={t('passwordTitle')}>
            <AppsChoice count={count} names={names} value={apps} onChange={setApps} />
            <div className="flex flex-wrap justify-end gap-2 pt-1">
                <button ref={cancelRef} type="button" onClick={onCancel} className={PLAIN_BUTTON}>{tCommon('cancel')}</button>
                <button type="button" onClick={() => onAnswer(apps === 'disconnect')} className={MAIN_BUTTON}>{t('submit')}</button>
            </div>
        </DialogShell>
    );
}
