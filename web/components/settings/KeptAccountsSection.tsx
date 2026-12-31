// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocale, useTranslations } from 'next-intl';
import AccountLeftovers, { askAccounts, Question, useRefusalText, Working, type EndedAccount, type LeftRow, type Refusal } from '@/components/settings/AccountLeftovers';

/**
 * The kept data of deleted accounts, in a card of its own below the users and only when there is any
 * (GET /api/users/ended): deleting it for good, and trying again what a deletion left. The name
 * and the time are all the page is told; nothing of the content. `version` changes when the
 * caller deleted an account, and the list is read again.
 */
export default function KeptAccountsSection({ version }: { version: number }) {
    const t = useTranslations('accountEnd');
    const tCommon = useTranslations('common');
    const locale = useLocale();
    const refusalText = useRefusalText();
    const [accounts, setAccounts] = useState<EndedAccount[]>([]);
    // `{ refused: null }` when nobody answered.
    const [loadError, setLoadError] = useState<{ refused: Refusal } | null>(null);
    const [asked, setAsked] = useState<EndedAccount | null>(null);
    const [busy, setBusy] = useState<string | null>(null);
    const [error, setError] = useState<{ id: string; text: string } | null>(null);
    // What the last deletion for good left when it was the last word: the row itself is gone then.
    const [done, setDone] = useState<{ name: string; left: LeftRow[] } | null>(null);

    // Only the latest read writes: a slow one from before a deletion must not bring a row back.
    const seq = useRef(0);
    const load = useCallback(async () => {
        const mine = ++seq.current;
        const got = await askAccounts('ended');
        if (mine !== seq.current) return;
        if ('ok' in got) setAccounts(got.ok.accounts || []);
        setLoadError('ok' in got ? null : got);
    }, []);
    useEffect(() => { void load(); }, [load, version]);

    const act = async (entry: EndedAccount, path: string, method: string) => {
        setAsked(null);
        setBusy(entry.id);
        setError(null);
        setDone(null);
        const got = await askAccounts(path, { method });
        if ('refused' in got) setError({ id: entry.id, text: got.refused ? refusalText(got.refused) : t('noAnswerList') });
        else if (got.ok.data === 'deleted') setDone({ name: entry.name, left: got.ok.left || [] });
        await load();                       // what is really stored, after a refusal too
        setBusy(null);
    };
    const removeAll = (entry: EndedAccount) => act(entry,
        `ended/${encodeURIComponent(entry.id)}?name=${encodeURIComponent(entry.name)}`, 'DELETE');

    const when = (at: string) => {
        const d = new Date(at);
        return Number.isNaN(d.getTime()) ? t('keptAtUnknown')
            : t('keptAt', { date: d.toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' }) });
    };

    if (accounts.length === 0 && !loadError && !done) return null;
    return (
        <div className="space-y-3 bg-gray-50/50 p-6 rounded-xl border border-gray-100">
            <div>
                <h4 className="text-sm font-semibold text-gray-900">{t('keptTitle')}</h4>
                <p className="text-xs text-gray-600 mt-0.5">{t('keptIntro')}</p>
            </div>
            {done && (
                <div className="space-y-2">
                    <p role="status" className="text-sm text-gray-700 break-words">{t('doneDeletedOf', { name: done.name })}</p>
                    <AccountLeftovers left={done.left} />
                </div>
            )}
            {loadError && (
                <div className="flex items-center gap-3">
                    <p role="alert" className="text-sm text-red-600 flex-1 min-w-0 break-words">
                        {loadError.refused?.code ? refusalText(loadError.refused) : t('loadFailed')}
                    </p>
                    <button type="button" onClick={() => void load()}
                        className="px-3 py-1.5 text-sm rounded-lg border border-gray-200 bg-white text-gray-700 hover:bg-gray-50 shrink-0">
                        {t('reload')}
                    </button>
                </div>
            )}
            <ul className="space-y-2">
                {accounts.map(entry => (
                    <li key={entry.id} className="p-4 rounded-lg border border-gray-200 bg-white space-y-2">
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                            <div className="flex-1 min-w-[10rem]">
                                <p className="text-sm font-medium text-gray-900 break-words">{entry.name}</p>
                                <p className="text-xs text-gray-500">{when(entry.at)}</p>
                            </div>
                            <div className="flex flex-wrap items-center gap-2">
                                {entry.state !== 'kept' && (
                                    <button type="button" disabled={busy !== null}
                                        onClick={() => void (entry.state === 'deleting' ? removeAll(entry)
                                            : act(entry, 'ended/retry', 'POST'))}
                                        className="px-3 py-1.5 text-xs font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 border border-gray-200 rounded-lg transition-colors disabled:opacity-50">
                                        {t('retry')}
                                    </button>
                                )}
                                {entry.can_be_deleted && entry.state !== 'deleting' && (
                                    <button type="button" disabled={busy !== null} onClick={() => setAsked(entry)}
                                        aria-label={`${t('deleteForGood')}${tCommon('labelSeparator')}${entry.name}`}
                                        className="px-3 py-1.5 text-xs font-medium text-red-600 hover:bg-red-50 border border-gray-200 rounded-lg transition-colors disabled:opacity-50">
                                        {t('deleteForGood')}
                                    </button>
                                )}
                            </div>
                        </div>
                        {busy === entry.id && <Working text={t('working')} />}
                        {error?.id === entry.id && <p role="alert" className="text-sm text-red-600 break-words">{error.text}</p>}
                        {entry.state !== 'kept' && (
                            <p className="text-sm text-gray-700">{t(entry.state === 'ending' ? 'stateEnding' : 'stateDeleting')}</p>
                        )}
                        {entry.name_only && <p className="text-xs text-gray-600">{t('nameOnly')}</p>}
                        {!entry.can_be_deleted && <p className="text-xs text-gray-600">{t('ownersKept')}</p>}
                        <AccountLeftovers left={entry.left} onEntryRemoved={() => void load()} />
                    </li>
                ))}
            </ul>
            <Question
                open={asked !== null}
                title={t('confirmTitle', { name: asked?.name || '' })}
                body={asked?.name_only ? <><p>{t('confirmNameOnly')}</p><p>{t('backups')}</p></>
                    : <><p>{t('confirmBody')}</p><p>{t('stays')}</p><p>{t('backups')}</p></>}
                confirmLabel={t('deleteForGood')}
                cancelLabel={tCommon('cancel')}
                onConfirm={() => { if (asked) void removeAll(asked); }}
                onCancel={() => setAsked(null)}
            />
        </div>
    );
}
