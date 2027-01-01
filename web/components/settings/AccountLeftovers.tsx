// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useRef, useState, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { useTranslations } from 'next-intl';
import { Loader2, Plug } from 'lucide-react';
import ConfirmDialog, { type ConfirmDialogProps } from '@/components/ui/ConfirmDialog';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useDialogFocus } from '@/hooks/useDialogFocus';

/** One thing a deletion left (vaf/auth/user_admin.py `left_part`): `part` is the kind the page
 *  words, `what` and `why` are the server's English detail, `shared` marks what somebody else
 *  uses as well, `entries` name old connections whose keyring does not answer. */
export interface LeftRow { what: string; why: string; part?: string; shared?: boolean; entries?: string[] }

/** A deleted account as GET /api/users/ended lists it. */
export interface EndedAccount {
    id: string; name: string; at: string; state: 'kept' | 'ending' | 'deleting';
    left: LeftRow[]; can_be_deleted: boolean; name_only: boolean;
}

export type Refusal = { code?: string; detail?: unknown; file?: string } | null;

const PARTS = ['sign_ins', 'connections', 'chats', 'rooms', 'browser', 'environments', 'memories',
    'projects', 'files'];

/** What the server refused, in the reader's language; its own sentence for a code not known here.
 *  `null` is no answer at all: the server may still be at it, so nothing is claimed. */
export function useRefusalText(): (err: Refusal) => string {
    const t = useTranslations('accountEnd');
    const tModals = useTranslations('modals');
    return (err) => {
        const file = err?.file || '';
        if (!err) return t('noAnswer');
        if (err.code === 'own_account') return t('errOwn');
        if (err.code === 'last_admin') return t('errLastAdmin');
        if (err.code === 'owners_data') return t('ownersData');
        if (err.code === 'not_there') return t('errNotThere');
        if (err.code === 'passwords_unreadable') return tModals('addUser.errPasswordsUnreadable', { file });
        if (err.code === 'ended_accounts_unreadable') return tModals('addUser.errRecordUnreadable', { file });
        return t('errOther', { detail: typeof err.detail === 'string' ? err.detail : '' });
    };
}

/** One call to the account routes: the body, or the refusal. A gateway's 502 or 504 is no answer:
 *  the deletion goes on in the server after the connection is gone. */
export async function askAccounts(path: string, init?: RequestInit): Promise<{ ok: any } | { refused: Refusal }> {
    try {
        const res = await fetch(`/api/users/${path}`, { credentials: 'include', ...init });
        if (res.status === 502 || res.status === 504) return { refused: null };
        const body = await res.json().catch(() => null);
        if (res.ok && body) return { ok: body };
        return { refused: res.ok ? null : body || { detail: String(res.status) } };
    } catch {
        return { refused: null };
    }
}

/** A question from inside the settings content, over the whole window: that content sits in boxes
 *  with a transform, and a fixed overlay in one of those covers only the box. */
export function Question(props: ConfirmDialogProps) {
    if (!props.open) return null;
    return createPortal(<ConfirmDialog zIndexClass="z-[95]" escapeLevel={95} destructive {...props} />, document.body);
}

/** The old connection entries whose passwords lie in a keyring that never answers again. Each can
 *  be removed here, after a second question (POST /api/users/ended/forget-connection). */
export function ConnectionEntries({ entries, onRemoved, explained = false }: {
    entries: string[]; /** The text above says already when to remove one. */ explained?: boolean; onRemoved: (accounts: EndedAccount[]) => void;
}) {
    const t = useTranslations('accountEnd');
    const tCommon = useTranslations('common');
    const refusalText = useRefusalText();
    const [asked, setAsked] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [gone, setGone] = useState<string[]>([]);
    const [error, setError] = useState('');

    const remove = async (entry: string) => {
        setAsked(null);
        setBusy(true);
        setError('');
        const answer = await askAccounts('ended/forget-connection', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ entry }),
        });
        setBusy(false);
        if ('refused' in answer) { setError(refusalText(answer.refused)); return; }
        setGone(done => [...done, entry]);
        onRemoved(answer.ok.accounts || []);
    };

    return (
        <div className="space-y-2">
            <p className="text-xs font-semibold text-gray-700">{t('entries')}</p>
            {!explained && <p className="text-xs text-gray-600">{t('entriesHint')}</p>}
            <ul className="space-y-1.5">
                {entries.map(entry => (
                    <li key={entry} className="flex items-center gap-2 px-3 py-2 rounded-lg border border-gray-200 bg-white">
                        <Plug className="w-4 h-4 text-gray-500 shrink-0" />
                        <span className="text-xs font-mono text-gray-800 flex-1 min-w-0 break-all">{entry}</span>
                        {gone.includes(entry) ? (
                            <span className="text-xs text-gray-500">{t('entryRemoved')}</span>
                        ) : (
                            <button type="button" disabled={busy} onClick={() => setAsked(entry)}
                                aria-label={`${t('removeEntry')}${tCommon('labelSeparator')}${entry}`}
                                className="text-xs font-medium text-red-600 hover:text-red-700 hover:underline disabled:opacity-50 shrink-0">
                                {t('removeEntry')}
                            </button>
                        )}
                    </li>
                ))}
            </ul>
            {error && <p role="alert" className="text-xs text-red-600 break-words">{error}</p>}
            <Question
                open={asked !== null}
                title={t('confirmEntryTitle')}
                body={<><p className="font-mono text-xs break-all">{asked}</p><p>{t('confirmEntryBody')}</p></>}
                confirmLabel={t('removeEntry')}
                cancelLabel={tCommon('cancel')}
                onConfirm={() => { if (asked) void remove(asked); }}
                onCancel={() => setAsked(null)}
            />
        </div>
    );
}

/** What a deletion left: the kinds in the reader's words, the server's own lines on demand. */
export default function AccountLeftovers({ left, onEntryRemoved }: {
    left: LeftRow[]; onEntryRemoved?: (accounts: EndedAccount[]) => void;
}) {
    const t = useTranslations('accountEnd');
    const kinds = (rows: LeftRow[]) => [...new Set(rows.map(row =>
        t(`parts.${PARTS.includes(row.part || '') ? row.part : 'other'}`)))].join(', ');
    const open = left.filter(row => !row.shared);
    const shared = left.filter(row => row.shared);
    const entries = [...new Set(left.flatMap(row => row.entries || []))];
    if (left.length === 0) return null;
    return (
        <div className="space-y-2 text-sm text-gray-600">
            {open.length > 0 && <p>{t('left', { parts: kinds(open) })}</p>}
            {shared.length > 0 && <p>{t('leftShared', { parts: kinds(shared) })}</p>}
            <details className="text-xs text-gray-500">
                <summary className="cursor-pointer select-none hover:text-gray-700">{t('details')}</summary>
                <ul className="mt-1.5 space-y-1 font-mono break-words">
                    {left.map((row, i) => <li key={i}>{row.what}: {row.why}</li>)}
                </ul>
            </details>
            {entries.length > 0 && onEntryRemoved && <ConnectionEntries entries={entries} onRemoved={onEntryRemoved} />}
        </div>
    );
}

/** A name that cannot be used yet, because an old connection's keyring does not answer: why, and
 *  the way out on the page itself. */
export function SilentKeyringDialog({ refusal, onClose, onRemoved }: {
    refusal: { entry?: string; entries?: string[] } | null; onClose: () => void; onRemoved: () => void;
}) {
    const t = useTranslations('accountEnd');
    const tModals = useTranslations('modals');
    const tCommon = useTranslations('common');
    const dialogRef = useRef<HTMLDivElement>(null);
    const open = refusal !== null;
    useDialogFocus(dialogRef, open);
    useEscapeLayer({ active: open, level: 90, onEscape: onClose });
    if (!refusal) return null;
    const entries = refusal.entries?.length ? refusal.entries : refusal.entry ? [refusal.entry] : [];
    return (
        <DialogShell dialogRef={dialogRef} title={t('silentTitle')}>
            <p className="text-sm text-gray-600">{tModals('addUser.errKeyringSilent', { entry: entries.join(', ') })}</p>
            {entries.length > 0 && <ConnectionEntries entries={entries} onRemoved={onRemoved} explained />}
            <div className="flex justify-end">
                <button type="button" onClick={onClose} className={PLAIN_BUTTON}>{tCommon('close')}</button>
            </div>
        </DialogShell>
    );
}

export const PLAIN_BUTTON = 'px-4 py-2 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 border border-gray-200 '
    + 'rounded-lg transition-colors disabled:opacity-50';

/** The card both account dialogs stand in: above the user editor (z 80), below its questions. */
export function DialogShell({ dialogRef, title, describedBy, children }: {
    dialogRef: RefObject<HTMLDivElement>; title: string; /** The id of what is read with the title. */ describedBy?: string;
    children: ReactNode;
}) {
    return (
        <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
            <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
            <div ref={dialogRef} role="dialog" aria-modal="true" aria-label={title} aria-describedby={describedBy} tabIndex={-1}
                className="relative bg-white w-full max-w-lg max-h-[90dvh] overflow-y-auto rounded-2xl shadow-2xl border border-gray-200 p-6 space-y-4 break-words animate-in fade-in zoom-in-95 duration-200 focus:outline-none">
                <h3 className="text-lg font-semibold text-gray-900 break-words">{title}</h3>
                {children}
            </div>
        </div>
    );
}

/** The line a running deletion shows. */
export function Working({ text }: { text: string }) {
    return (
        <p role="status" className="flex items-center gap-2 text-sm text-gray-600">
            <Loader2 className="w-4 h-4 animate-spin shrink-0" />{text}
        </p>
    );
}
