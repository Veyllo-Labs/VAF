// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { codedText } from '@/lib/apiRefusal';
import { DialogShell, PLAIN_BUTTON } from '@/components/settings/AccountLeftovers';
import { AppsChoice, MAIN_BUTTON, useAppsResult, type AppsAnswer } from '@/components/settings/AppsChoice';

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
    user: { id: string; username: string; /** GET /api/users; null: the list could not be read. */ paired_apps?: number | null };
    what: 'password' | 'twofa';
    onClose: () => void;
    onDone: (answer: ResetAnswer) => void;
}) {
    const t = useTranslations('modals.editUser');
    const tNames = useTranslations('accountNames');
    const tCommon = useTranslations('common');
    const appsResult = useAppsResult();
    const [apps, setApps] = useState<AppsAnswer>('keep');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [done, setDone] = useState<number | null | undefined>(undefined);
    const dialogRef = useRef<HTMLDivElement>(null);
    const cancelRef = useRef<HTMLButtonElement>(null);
    const title = `${t(what === 'password' ? 'resetPassword' : 'resetTwoFa')}${tCommon('labelSeparator')}${user.username}`;
    const failed = t(what === 'password' ? 'resetPasswordFailed' : 'resetTwoFaFailed');

    useDialogFocus(dialogRef, true, { initialFocus: cancelRef });
    useEscapeLayer({ active: true, level: 90, onEscape: busy ? null : onClose });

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
                    <button type="button" onClick={onClose} className={PLAIN_BUTTON}>{tCommon('close')}</button>
                </div>
            </DialogShell>
        );
    }

    return (
        <DialogShell dialogRef={dialogRef} title={title}>
            <p className="text-sm text-gray-600">{t(what === 'password' ? 'confirmResetPassword' : 'confirmResetTwoFa')}</p>
            {user.paired_apps !== 0 && user.paired_apps !== undefined && (
                <AppsChoice count={user.paired_apps} value={apps} onChange={setApps} disabled={busy} />
            )}
            {error && <p role="alert" className="text-sm text-red-600 break-words">{error}</p>}
            <div className="flex flex-wrap justify-end gap-2 pt-1">
                <button ref={cancelRef} type="button" onClick={onClose} disabled={busy} className={PLAIN_BUTTON}>{tCommon('cancel')}</button>
                <button type="button" onClick={() => void run()} disabled={busy} className={MAIN_BUTTON}>{tCommon('reset')}</button>
            </div>
        </DialogShell>
    );
}
