// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useEffect, useId, useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { codedText } from '@/lib/apiRefusal';
import { DialogShell, PLAIN_BUTTON, Working } from '@/components/settings/AccountLeftovers';
import { AppsChoice, MAIN_BUTTON, pairedAppsOf, useAppsResult, type AppsAnswer } from '@/components/settings/AppsChoice';

/** What the reset answered: the temporary password of a password reset, and how many apps it
 *  disconnected (null: asked for, and it did not work). */
export interface ResetAnswer { temporary_password?: string; apps_disconnected?: number | null }

/**
 * An administrator resets an account's password or second factor. VAF cannot know whether somebody
 * only wants another password or a device was stolen, so with a paired Veyllo App the same dialog
 * asks what becomes of it. The choice lives here and nowhere else: the caller mounts the dialog per
 * reset, and "keep" is what stands there every time.
 */
export default function ResetAccountDialog({ user, what, onClose, onDone }: {
    user: { id: string; username: string };
    what: 'password' | 'twofa';
    onClose: () => void;
    onDone: (answer: ResetAnswer) => void;
}) {
    const t = useTranslations('modals.editUser');
    const tNames = useTranslations('accountNames');
    const tCommon = useTranslations('common');
    const appsResult = useAppsResult();
    const [apps, setApps] = useState<AppsAnswer>('keep');
    // How many are paired now; undefined until the answer is here, and nothing is reset before it.
    const [paired, setPaired] = useState<number | null | undefined>(undefined);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [done, setDone] = useState<number | null | undefined>(undefined);
    const dialogRef = useRef<HTMLDivElement>(null);
    const cancelRef = useRef<HTMLButtonElement>(null);
    const closeRef = useRef<HTMLButtonElement>(null);
    const text = useId();
    const title = `${t(what === 'password' ? 'resetPassword' : 'resetTwoFa')}${tCommon('labelSeparator')}${user.username}`;
    const failed = t(what === 'password' ? 'resetPasswordFailed' : 'resetTwoFaFailed');

    useDialogFocus(dialogRef, true, { initialFocus: cancelRef });
    useEscapeLayer({ active: true, level: 90, onEscape: busy ? null : onClose });

    useEffect(() => {
        let gone = false;
        void pairedAppsOf(user.id).then(count => { if (!gone) setPaired(count); });
        return () => { gone = true; };
    }, [user.id]);
    // The button that had the focus is gone with the question.
    useEffect(() => { if (done !== undefined) closeRef.current?.focus(); }, [done]);

    const run = async () => {
        setBusy(true);
        setError('');
        try {
            const res = await fetch(`/api/users/${user.id}/${what === 'password' ? 'reset-password' : 'reset-2fa'}`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ disconnect_apps: apps === 'disconnect' }),
            });
            const body = await res.json().catch(() => null);
            if (!res.ok || !body) {
                setError(codedText(tNames, body, failed));
                return;
            }
            onDone(body);
            // What became of the apps is said only here, so this window stays for it.
            if (apps === 'disconnect') setDone(typeof body.apps_disconnected === 'number' ? body.apps_disconnected : null);
            else onClose();
        } catch {
            setError(failed);
        } finally {
            setBusy(false);
        }
    };

    if (done !== undefined) {
        return (
            <DialogShell dialogRef={dialogRef} title={title}>
                <p role="status" className="text-sm text-gray-700">{t(what === 'password' ? 'passwordResetDone' : 'twoFaResetDone')}</p>
                <p role={done === null ? 'alert' : undefined} className={`text-sm ${done === null ? 'text-red-600' : 'text-gray-700'}`}>
                    {appsResult(done, false)}
                </p>
                <div className="flex justify-end">
                    <button ref={closeRef} type="button" onClick={onClose} className={PLAIN_BUTTON}>{tCommon('close')}</button>
                </div>
            </DialogShell>
        );
    }

    return (
        <DialogShell dialogRef={dialogRef} title={title} describedBy={`${text} ${text}-apps`}>
            <p id={text} className="text-sm text-gray-600">{t(what === 'password' ? 'confirmResetPassword' : 'confirmResetTwoFa')}</p>
            {paired === undefined && <Working text={tCommon('loading')} />}
            {paired !== 0 && paired !== undefined && (
                <AppsChoice id={`${text}-apps`} count={paired} value={apps} onChange={setApps} disabled={busy} />
            )}
            {error && <p role="alert" className="text-sm text-red-600 break-words">{error}</p>}
            <div className="flex flex-wrap justify-end gap-2 pt-1">
                <button ref={cancelRef} type="button" onClick={onClose} disabled={busy} className={PLAIN_BUTTON}>{tCommon('cancel')}</button>
                <button type="button" onClick={() => void run()} disabled={busy || paired === undefined} className={MAIN_BUTTON}>{tCommon('reset')}</button>
            </div>
        </DialogShell>
    );
}
