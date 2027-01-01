// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useTranslations } from 'next-intl';
import BackupCodes from '@/components/BackupCodes';
import Skeleton, { SkeletonBar } from '@/components/ui/Skeleton';
import { useOwnChangeRefusal } from '@/lib/ownChangeRefusal';
import { clearOwnSignOut, markOwnSignOut, stayHere, stayNoLonger } from '@/lib/ownSignOut';
import { resetCommand } from '@/lib/resetCommand';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { DialogShell, Working } from '@/components/settings/AccountLeftovers';
import { KeepAppsDialog, MAIN_BUTTON, ownPairedApps, type PairedApps } from '@/components/settings/AppsChoice';

/**
 * The account's own second factor: how many backup codes are left (GET /api/auth/second-factor),
 * new ones (POST /api/auth/backup-codes, the code from the app only) and the move to another
 * authenticator app (POST /api/auth/second-factor/replace, the password and a code). The move ends
 * every session, this one too, and the next sign-in shows the QR code. With a paired Veyllo App it
 * asks first whether that goes as well; "Disconnect" is chosen here, unlike after a new password,
 * because a new authenticator app is mostly set up when a device is lost or replaced. `username` names the account in the saved file and in the command of the terminal.
 */
export default function SecondFactorSection({ username }: { username?: string }) {
    const t = useTranslations('backupCodes');
    const tAccount = useTranslations('account');
    const tCommon = useTranslations('common');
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
    const [asking, setAsking] = useState<PairedApps | null>(null);
    const [moving, setMoving] = useState(false);
    // The apps were to go and it did not work: whether any was known to be paired.
    const [appsLeft, setAppsLeft] = useState<'known' | 'unsure' | null>(null);
    const here = useRef(true);
    // Without this section nothing is left here to read, so the page is not held any longer.
    useEffect(() => {
        here.current = true;
        return () => { here.current = false; stayNoLonger(); };
    }, []);
    const refusal = useOwnChangeRefusal(tAccount('actionFailed'), {
        record_changed_meanwhile: tAccount('actionFailed'), twofa_not_set_up: t('notSetUp'),
    });
    // The keyboard stays where the person was: back on the button the form came from.
    const replaceButton = useRef<HTMLButtonElement>(null);
    const renewField = useRef<HTMLInputElement>(null);
    const [saved, setSaved] = useState(false);
    const [cancelled, setCancelled] = useState(false);
    useEffect(() => { if (cancelled && !replacing) replaceButton.current?.focus(); }, [cancelled, replacing]);
    useEffect(() => { if (saved && codes.length === 0) renewField.current?.focus(); }, [saved, codes]);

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
        setSaved(false);
        setCodes(Array.isArray(data.backup_codes) ? data.backup_codes.map(String) : []);
        void load();
    };

    const askAboutApps = async () => {
        setReplaceNote('');
        setBusy(true);
        const apps = await ownPairedApps(apiBase);
        setBusy(false);
        if (apps.count === 0) await replace(true, 0);
        else setAsking(apps);
    };

    const replace = async (disconnect: boolean, paired: number | null) => {
        setAsking(null);
        setMoving(true);
        // Before the request: the server closes the sockets, and a tab can notice before the answer
        // arrives here. A refusal or a failure takes the mark back.
        markOwnSignOut();
        stayHere();
        const data = await post('/api/auth/second-factor/replace',
            { current_password: current, code: replaceCode.trim(), disconnect_apps: disconnect }, setReplaceNote);
        if (!data) { setMoving(false); clearOwnSignOut(); stayNoLonger(); return; }
        // Said here, because the sign-in page that comes next knows nothing about it.
        if (here.current && disconnect && typeof data.apps_disconnected !== 'number') {
            setMoving(false);
            setAppsLeft(paired ? 'known' : 'unsure');
            return;
        }
        window.location.replace(`${window.location.origin}/login`);
    };

    if (noAccount) return null;

    // The sentence around the command, which is shown as code.
    const command = resetCommand(username);
    const withoutCodes = t('lostWithoutCodes', { command }).split(command);

    const field = 'w-full px-3 py-2 border border-gray-300 rounded-lg text-sm bg-white focus:outline-none focus:ring-2 focus:ring-gray-400';
    const label = 'block text-xs font-semibold text-gray-700 mb-1';
    const primary = 'px-4 py-2 max-md:min-h-[44px] max-md:w-full text-sm font-medium rounded-lg bg-gray-900 hover:bg-black text-white dark:bg-[#e6e6e6] dark:hover:bg-[#f5f5f5] dark:text-[#181818] transition-colors disabled:opacity-50';
    const secondary = 'px-4 py-2 max-md:min-h-[44px] max-md:w-full text-sm font-medium rounded-lg border border-gray-300 bg-white text-gray-800 hover:bg-gray-50 transition-colors disabled:opacity-50';
    const error = 'text-xs mt-2 text-red-600';

    let content;
    if (codes.length > 0) {
        content = (
            <div className="max-w-md">
                <BackupCodes codes={codes} username={username} inSettings onDone={() => { setSaved(true); setCodes([]); }} />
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
                <p className="text-sm font-medium text-gray-900 mb-1">{t('left', { count: state.backup_codes_left })}</p>
                <p className="text-xs text-gray-600 mb-4 max-w-md">
                    {state.backup_codes_left > 0 ? t('lostWithCodes') : (
                        <>{withoutCodes[0]}<code className="inline-block max-w-full font-mono text-gray-700 break-words">{command}</code>{withoutCodes[1]}</>
                    )}
                </p>
                <form className="max-w-md" onSubmit={e => { e.preventDefault(); void renew(); }}>
                    <p id="renew-hint" className="text-xs text-gray-600 mb-2">{t('renewHint')}</p>
                    <div className="flex gap-3 max-md:flex-col">
                        <input ref={renewField} aria-label={tAccount('code')} aria-describedby="renew-hint" value={renewCode}
                            onChange={e => setRenewCode(e.target.value.replace(/\D/g, '').slice(0, 6))} inputMode="numeric"
                            autoComplete="one-time-code" placeholder="123456" className={`${field} font-mono md:!w-40`} />
                        <button type="submit" disabled={busy || renewCode.length < 6} className={primary}>{t('renew')}</button>
                    </div>
                    {renewNote && <p role="alert" className={error}>{renewNote}</p>}
                </form>
                <div className="mt-5 pt-5 border-t border-gray-200">
                    {!replacing ? (
                        <button type="button" ref={replaceButton} onClick={() => { setCancelled(false); setReplacing(true); }} className={secondary}>{t('replace')}</button>
                    ) : (
                        <form className="flex flex-col gap-3 max-w-md" onSubmit={e => { e.preventDefault(); void askAboutApps(); }}>
                            <p className="text-xs text-gray-600">{t('replaceHint')}</p>
                            <div>
                                <label className={label} htmlFor="factor-current">{tAccount('current')}</label>
                                <input id="factor-current" type="password" value={current} onChange={e => setCurrent(e.target.value)}
                                    autoComplete="current-password" className={field} autoFocus />
                            </div>
                            <div>
                                <label className={label} htmlFor="factor-code">{tAccount('code')}</label>
                                <input id="factor-code" value={replaceCode} onChange={e => setReplaceCode(e.target.value)} inputMode="text"
                                    autoComplete="one-time-code" placeholder="123456" className={`${field} font-mono max-w-[13rem] max-md:max-w-none`} />
                            </div>
                            <div className="flex gap-3 max-md:flex-col">
                                <button type="submit" disabled={busy || !current || !replaceCode.trim()} className={primary}>{t('replace')}</button>
                                <button type="button" disabled={busy} className={secondary}
                                    onClick={() => { setReplacing(false); setCancelled(true); setCurrent(''); setReplaceCode(''); setReplaceNote(''); }}>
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
            {/* Over the whole window: the settings content sits in boxes with a transform. */}
            {asking && createPortal(
                <KeepAppsDialog {...asking} title={t('replace')} submit={t('replace')} first="disconnect"
                    onCancel={() => setAsking(null)} onAnswer={d => void replace(d, asking.count)} />, document.body)}
            {moving && createPortal(<Moving />, document.body)}
            {appsLeft && createPortal(<AppsLeft known={appsLeft === 'known'} />, document.body)}
        </div>
    );
}

/** While the change runs. It covers the settings: closed meanwhile, they would take along what is
 *  said about the Veyllo Apps afterwards. */
function Moving() {
    const t = useTranslations('backupCodes');
    const tCommon = useTranslations('common');
    const dialogRef = useRef<HTMLDivElement>(null);
    useDialogFocus(dialogRef, true);
    useEscapeLayer({ active: true, level: 90, onEscape: null });
    return <DialogShell dialogRef={dialogRef} title={t('replace')}><Working text={tCommon('saving')} /></DialogShell>;
}

/** The new authenticator app is set up and the session ended, but the Veyllo Apps are still
 *  connected, or nobody knows. Nothing but the way to the sign-in leads out. */
function AppsLeft({ known }: { known: boolean }) {
    const t = useTranslations('backupCodes');
    const tApps = useTranslations('appsAfterReset');
    const tAuth = useTranslations('auth');
    const dialogRef = useRef<HTMLDivElement>(null);
    const buttonRef = useRef<HTMLButtonElement>(null);
    const text = useId();
    useDialogFocus(dialogRef, true, { initialFocus: buttonRef });
    useEscapeLayer({ active: true, level: 90, onEscape: null });
    return (
        <DialogShell dialogRef={dialogRef} title={t('replace')} describedBy={text}>
            <p id={text} className="text-sm text-gray-700 space-y-2">
                <span className="block">{t('replaceDone')}</span>
                <span role="alert" className="block text-red-600">{tApps(known ? 'failedSignedOut' : 'unsureSignedOut')}</span>
            </p>
            <div className="flex justify-end">
                <button ref={buttonRef} type="button" className={MAIN_BUTTON}
                    onClick={() => window.location.replace(`${window.location.origin}/login`)}>{tAuth('signIn')}</button>
            </div>
        </DialogShell>
    );
}
