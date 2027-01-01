// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useEffect, useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { Loader2 } from 'lucide-react';
import { pairedAppsOf } from '@/components/settings/AppsChoice';

/**
 * An administrator ends every session of an account: its devices, this computer, its tokens for
 * programs, and its open chats (POST /api/users/<id>/sign-out). The user editor mounts it per
 * account, so a question that is still being prepared goes away with the editor it belongs to.
 * `user` is the stored account: what is typed into the editor is not its name yet.
 */
export default function SignOutEverywhere({ user }: { user: { id: string; username: string } }) {
    const t = useTranslations('modals.editUser');
    const tCommon = useTranslations('common');
    const [busy, setBusy] = useState(false);
    const [ended, setEnded] = useState<number | null>(null);
    const here = useRef(true);
    useEffect(() => {
        here.current = true;
        return () => { here.current = false; };
    }, []);

    const run = async () => {
        const { username } = user;
        setBusy(true);
        try {
            // A paired Veyllo App signs in with its own key and stays: whoever signs a lost device
            // out has to know that.
            const apps = await pairedAppsOf(user.id);
            if (!here.current || !confirm([t('confirmSignOutEverywhere', { username }),
                ...(apps === 0 ? [] : [t('signOutKeepsApps')])].join('\n\n'))) return;
            const res = await fetch(`/api/users/${user.id}/sign-out`, { method: 'POST', credentials: 'include' });
            const data = await res.json().catch(() => ({}));
            if (res.ok) setEnded(Number(data.ended) || 0);
            else alert([username, t('signOutFailed'), data.detail].filter(Boolean).join(tCommon('labelSeparator')));
        } catch {
            alert([username, t('signOutFailed')].join(tCommon('labelSeparator')));
        } finally {
            setBusy(false);
        }
    };

    if (ended !== null) return <span className="ml-2 text-xs text-green-600">{t('signedOutEverywhere', { count: ended })}</span>;
    return (
        <button onClick={() => void run()} disabled={busy} aria-busy={busy}
            className="ml-2 inline-flex items-center gap-1.5 text-xs font-medium text-blue-600 hover:text-blue-700 hover:underline disabled:opacity-50 disabled:no-underline">
            {busy && <Loader2 className="w-3 h-3 shrink-0 animate-spin" />}{t('signOutEverywhere')}
        </button>
    );
}
