// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { Trash2 } from 'lucide-react';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import AccountLeftovers, {
    askAccounts, DialogShell, PLAIN_BUTTON, useRefusalText, Working, type EndedAccount, type LeftRow,
} from '@/components/settings/AccountLeftovers';

interface Answer { data: 'kept' | 'deleted' | 'partly_deleted'; left: LeftRow[]; id?: string }

/**
 * Deleting an account: what becomes of its data is asked every time, and "keep" is what stands
 * there every time. The choice lives in this component's state and nowhere else, so the caller
 * mounts it per deletion (`key`) and nothing remembers the last one.
 *
 * `dataCanBeDeleted` is the server's word (GET /api/users): false for the account of the owner of
 * this computer, whose data VAF never deletes with an account. The route refuses it as well.
 */
export default function DeleteUserDialog({ user, onClose, onChanged }: {
    user: { id: string; username: string; data_can_be_deleted?: boolean };
    onClose: () => void;
    /** The account is gone, or nobody can say: the lists behind this dialog are read again. */
    onChanged: () => void;
}) {
    const t = useTranslations('accountEnd');
    const tCommon = useTranslations('common');
    const refusalText = useRefusalText();
    const [choice, setChoice] = useState<'keep' | 'delete'>('keep');
    const [busy, setBusy] = useState(false);
    const [answer, setAnswer] = useState<Answer | null>(null);
    const [error, setError] = useState('');
    const dialogRef = useRef<HTMLDivElement>(null);
    const cancelRef = useRef<HTMLButtonElement>(null);
    const name = user.username;
    const owners = user.data_can_be_deleted === false;

    // The safe answer holds the focus: Enter on a dialog nobody has touched deletes nothing.
    useDialogFocus(dialogRef, true, { initialFocus: cancelRef });
    // While it works the window stays: what it answers is said only here.
    useEscapeLayer({ active: true, level: 90, onEscape: busy ? null : onClose });

    const run = async () => {
        setBusy(true);
        setError('');
        const got = await askAccounts(`${encodeURIComponent(user.id)}?data=${choice}`
            // What cannot be undone names the account it means.
            + (choice === 'delete' ? `&name=${encodeURIComponent(name)}` : ''), { method: 'DELETE' });
        setBusy(false);
        if ('ok' in got) {
            setAnswer({ data: got.ok.data || 'kept', left: got.ok.left || [], id: got.ok.kept_id });
            onChanged();
            return;
        }
        setError(refusalText(got.refused));
        if (!got.refused) onChanged();
    };

    // An old connection was removed here, and the deletion that waited for it went on.
    const entryRemoved = (accounts: EndedAccount[]) => {
        onChanged();
        setAnswer(was => {
            const now = accounts.find(entry => entry.id === was?.id);
            if (!was || now) return was && { ...was, left: now?.left || [] };
            return { ...was, data: was.data === 'kept' ? 'kept' : 'deleted', left: was.left.filter(row => row.shared) };
        });
    };

    if (answer) {
        const open = answer.left.some(row => !row.shared);
        return (
            <DialogShell dialogRef={dialogRef} title={t('doneTitle', { name })}>
                <p role="status" className="text-sm text-gray-700">
                    {t({ kept: 'doneKept', deleted: 'doneDeleted', partly_deleted: 'donePartly' }[answer.data])}
                </p>
                <AccountLeftovers left={answer.left} onEntryRemoved={entryRemoved} />
                {open && <p className="text-sm text-gray-600">{t('leftAgain')}</p>}
                <div className="flex justify-end">
                    <button type="button" onClick={onClose} className={PLAIN_BUTTON}>{tCommon('close')}</button>
                </div>
            </DialogShell>
        );
    }

    const option = (value: 'keep' | 'delete', text: string, off = false) => (
        <label className={`flex gap-3 p-3 rounded-xl border transition-colors ${off ? 'opacity-60' : 'cursor-pointer'} ${
            choice === value ? 'border-gray-500 bg-gray-50' : 'border-gray-200 hover:bg-gray-50'}`}>
            <input type="radio" name="account-data" value={value} checked={choice === value}
                disabled={off || busy} onChange={() => setChoice(value)}
                className="mt-0.5 h-4 w-4 shrink-0 accent-gray-900 dark:accent-[#e6e6e6]" />
            <span className="min-w-0">
                <span className="block text-sm font-medium text-gray-900">{t(value)}</span>
                <span className="block text-xs text-gray-600 mt-0.5">{text}</span>
            </span>
        </label>
    );

    return (
        <DialogShell dialogRef={dialogRef} title={t('title', { name })}>
            <p className="text-sm text-gray-600">{t(owners ? 'introOwner' : 'intro', { name })}</p>
            <fieldset className="space-y-2">
                <legend className="text-sm font-medium text-gray-900 mb-2">{t('choice')}</legend>
                {option('keep', t(owners ? 'keepOwner' : 'keepDesc'))}
                {option('delete', t(owners ? 'ownersData' : 'deleteDesc'), owners)}
            </fieldset>
            {choice === 'delete' && (
                <div className="space-y-2 text-xs text-gray-600">
                    <p>{t('stays')}</p>
                    <p>{t('backups')}</p>
                </div>
            )}
            {busy && <Working text={t('working')} />}
            {error && <p role="alert" className="text-sm text-red-600 break-words">{error}</p>}
            <div className="flex flex-wrap justify-end gap-2 pt-1">
                <button ref={cancelRef} type="button" onClick={onClose} disabled={busy} className={PLAIN_BUTTON}>
                    {tCommon('cancel')}
                </button>
                <button type="button" onClick={() => void run()} disabled={busy}
                    className={`px-4 py-2 text-sm font-medium rounded-lg transition-colors flex items-center gap-2 disabled:opacity-50 ${
                        choice === 'delete' ? 'bg-red-600 hover:bg-red-700 text-white'
                            : 'bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5]'}`}>
                    <Trash2 size={16} /> {t(choice === 'delete' ? 'buttonDelete' : 'buttonKeep')}
                </button>
            </div>
        </DialogShell>
    );
}
