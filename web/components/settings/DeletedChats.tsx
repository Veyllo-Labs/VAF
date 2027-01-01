// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { useLocale, useTranslations } from 'next-intl';
import { RotateCcw, Trash2 } from 'lucide-react';
import { Question } from './AccountLeftovers';
import ConfirmDialog from '@/components/ui/ConfirmDialog';
import Skeleton, { SkeletonRows } from '@/components/ui/Skeleton';
import { DEFAULT_KEEP_DAYS, isShorter, KEEP_DAYS_KEY, MAX_KEEP_DAYS, readKeepDays, shownKeepDays, typedKeepDays } from '@/lib/deletedChats';

interface DeletedChat {
    entry: string;
    name: string;
    deleted_at: string | null;
    until: string | null;
    message_count: number;
    readable: boolean;
}

export type Note = { ok: boolean; text: string };

const button = 'inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border transition-colors disabled:opacity-50';
const red = 'border-red-200 dark:border-red-900/50 text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-950/30';

/**
 * What an action came to. Mounted also while it is empty, because a screen reader announces a text
 * that appears in a region it knows. It takes the focus when the button that was pressed is gone:
 * the focus then lies on the page or on the dialog around this line, and on nothing in it.
 */
export const ResultNote = forwardRef<HTMLParagraphElement, { note: Note | null; className?: string }>(
    function ResultNote({ note, className = '' }, ref) {
        const own = useRef<HTMLParagraphElement>(null);
        useImperativeHandle(ref, () => own.current as HTMLParagraphElement);
        useEffect(() => {
            if (note && document.activeElement?.contains(own.current)) own.current?.focus();
        }, [note]);
        return (
            <p ref={own} role="status" tabIndex={-1}
                className={`text-sm break-words focus:outline-none ${note ? className : 'sr-only'} ${note?.ok === false ? 'text-red-600 dark:text-red-400' : 'text-gray-700 dark:text-[#c8c8c8]'}`}>
                {note?.text}
            </p>
        );
    });

/** Above the archive window (z-60), which closes on Escape through its own listener. */
const QUESTION = { zIndexClass: 'z-[120]', escapeLevel: 120 };

/** The two views of the archive window. */
export function ArchiveViews({ view, onChange }: {
    view: 'archive' | 'deleted';
    onChange: (view: 'archive' | 'deleted') => void;
}) {
    const t = useTranslations('deletedChats');
    const tPersona = useTranslations('settings.persona');
    return (
        <div role="group" aria-label={tPersona('archive')}
            className="shrink-0 px-6 max-md:px-4 py-3 flex gap-1 border-b border-gray-200 dark:border-[#2a2a2a]">
            {(['archive', 'deleted'] as const).map(name => (
                <button key={name} type="button" aria-pressed={view === name} onClick={() => onChange(name)}
                    className={`px-3 py-1.5 text-sm rounded-lg transition-colors ${view === name
                        ? 'bg-gray-900 text-white dark:bg-[#e6e6e6] dark:text-[#181818]'
                        : 'text-gray-600 dark:text-[#8a8a8a] hover:bg-gray-100 dark:hover:bg-[#242424]'}`}>
                    {name === 'archive' ? tPersona('archive') : t('view')}
                </button>
            ))}
        </div>
    );
}

/** "Bring back" on an opened archived chat. */
export function RestoreArchivedButton({ apiBase, chat, onDone }: {
    apiBase: string;
    chat: { id: string; name: string } | null;
    onDone: (chat: { id: string; name: string }) => void;
}) {
    const t = useTranslations('deletedChats');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const bringBack = async () => {
        if (!chat) return;
        setBusy(true);
        setError('');
        try {
            const res = await fetch(`${apiBase}/api/archive/chats/${encodeURIComponent(chat.id)}/restore`,
                { method: 'POST', credentials: 'include' });
            if (res.ok) onDone(chat);
            else setError(t('failed', { name: chat.name }));
        } catch {
            setError(t('failed', { name: chat.name }));
        }
        setBusy(false);
    };
    return (
        <>
            <button type="button" disabled={busy || !chat} onClick={() => void bringBack()}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-gray-700 dark:text-[#e6e6e6] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors disabled:opacity-50">
                <RotateCcw className="w-4 h-4" /> {t('bringBack')}
            </button>
            {error && <p role="alert" className="w-full text-sm text-red-600 dark:text-red-400 break-words">{error}</p>}
        </>
    );
}

/**
 * The person's own deleted chats, which can be brought back for as long as this installation
 * keeps them (GET /api/archive/deleted). `onRestored` tells the page that the chat list changed.
 */
export default function DeletedChats({ apiBase, onRestored }: {
    apiBase: string;
    onRestored: () => void;
}) {
    const t = useTranslations('deletedChats');
    const tCommon = useTranslations('common');
    const locale = useLocale();
    const [chats, setChats] = useState<DeletedChat[] | null>(null);
    const [keepDays, setKeepDays] = useState(DEFAULT_KEEP_DAYS);
    const [loadFailed, setLoadFailed] = useState(false);
    const [busy, setBusy] = useState(false);
    const [note, setNote] = useState<Note | null>(null);
    const [asked, setAsked] = useState<DeletedChat | 'all' | null>(null);
    const url = `${apiBase}/api/archive/deleted`;

    const load = useCallback(async () => {
        try {
            const res = await fetch(url, { credentials: 'include' });
            const body = res.ok ? await res.json() : null;
            if (!body || !Array.isArray(body.chats)) { setLoadFailed(true); return; }
            setChats(body.chats);
            setKeepDays(body.keep_days);
            setLoadFailed(false);
        } catch {
            setLoadFailed(true);
        }
    }, [url]);
    useEffect(() => { void load(); }, [load]);

    const nameOf = (chat: DeletedChat) => (chat.readable ? chat.name : t('unreadableName'));
    // The note comes last, when the list is the new one: it is read out then, and it can see
    // whether the pressed button still exists.
    const done = async (said: Note) => {
        await load();
        setBusy(false);
        setNote(said);
    };

    const bringBack = async (chat: DeletedChat) => {
        setBusy(true);
        setNote(null);
        let said: Note = { ok: false, text: t('failed', { name: chat.name }) };
        try {
            const res = await fetch(`${url}/${encodeURIComponent(chat.entry)}/restore`, { method: 'POST', credentials: 'include' });
            if (res.ok) {
                said = { ok: true, text: t('back', { name: chat.name }) };
                onRestored();
            } else if (res.status === 404) said = { ok: false, text: t('notThere', { name: chat.name }) };
        } catch { /* said already */ }
        await done(said);
    };

    const removeForGood = async (what: DeletedChat | 'all') => {
        setAsked(null);
        setBusy(true);
        setNote(null);
        let said: Note = { ok: false, text: t('removeFailed') };
        try {
            const res = await fetch(what === 'all' ? url : `${url}/${encodeURIComponent(what.entry)}`,
                { method: 'DELETE', credentials: 'include' });
            if (res.ok) said = { ok: true, text: t('gone') };
            // Brought back elsewhere, it is in the list and not gone.
            else if (res.status === 404 && what !== 'all') said = { ok: false, text: t('notThere', { name: nameOf(what) }) };
        } catch { /* said already */ }
        await done(said);
    };

    const day = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString(locale, { dateStyle: 'medium' }) : '');

    return (
        <div className="flex-1 overflow-y-auto p-6 max-md:p-4 min-h-0">
            <ResultNote note={note} className="mb-4" />
            <div className="max-w-3xl space-y-4">
                {loadFailed ? (
                    <div className="flex flex-wrap items-center gap-3">
                        <p role="alert" className="text-sm text-red-600 dark:text-red-400">{t('loadFailed')}</p>
                        <button type="button" onClick={() => void load()}
                            className={`${button} border-gray-200 dark:border-[#2a2a2a] text-gray-700 dark:text-[#e6e6e6] hover:bg-gray-50 dark:hover:bg-[#242424]`}>
                            {t('reload')}
                        </button>
                    </div>
                ) : chats === null ? (
                    <Skeleton><SkeletonRows count={4} widths={[['40%', '18%']]} rowClassName="h-16 px-4 justify-between" /></Skeleton>
                ) : keepDays === 0 ? (
                    <p className="text-sm text-gray-500 dark:text-[#8a8a8a]">{t('off')}</p>
                ) : chats.length === 0 ? (
                    <p className="text-sm text-gray-500 dark:text-[#8a8a8a]">{t('empty')}</p>
                ) : (
                    <>
                        <ul className="space-y-2">
                            {chats.map(chat => (
                                <li key={chat.entry}
                                    className="p-4 rounded-xl border border-gray-200 dark:border-[#2a2a2a] bg-white dark:bg-[#1f1f1f] flex flex-wrap items-center gap-x-4 gap-y-3">
                                    <div className="flex-1 min-w-[12rem]">
                                        <p className="text-sm text-gray-900 dark:text-[#e6e6e6] break-words">{nameOf(chat)}</p>
                                        <p className="text-xs text-gray-500 dark:text-[#8a8a8a] mt-0.5">
                                            {chat.readable ? t('row', { date: day(chat.deleted_at), until: day(chat.until) })
                                                : t('unreadable', { date: day(chat.deleted_at) })}
                                        </p>
                                    </div>
                                    <div className="flex flex-wrap items-center gap-2">
                                        {chat.readable && (
                                            <button type="button" disabled={busy} onClick={() => void bringBack(chat)}
                                                aria-label={`${t('bringBack')}${tCommon('labelSeparator')}${nameOf(chat)}`}
                                                className={`${button} border-gray-200 dark:border-[#2a2a2a] text-gray-700 dark:text-[#e6e6e6] hover:bg-gray-50 dark:hover:bg-[#242424]`}>
                                                <RotateCcw className="w-3.5 h-3.5" /> {t('bringBack')}
                                            </button>
                                        )}
                                        <button type="button" disabled={busy} onClick={() => setAsked(chat)}
                                            aria-label={`${t('deleteForGood')}${tCommon('labelSeparator')}${nameOf(chat)}`}
                                            className={`${button} ${red}`}>
                                            <Trash2 className="w-3.5 h-3.5" /> {t('deleteForGood')}
                                        </button>
                                    </div>
                                </li>
                            ))}
                        </ul>
                        {chats.length > 1 && (
                            <button type="button" disabled={busy} onClick={() => setAsked('all')} className={`${button} ${red}`}>
                                <Trash2 className="w-3.5 h-3.5" /> {t('deleteAll')}
                            </button>
                        )}
                    </>
                )}
            </div>
            <ConfirmDialog
                open={asked !== null}
                title={asked === 'all' ? t('confirmAllTitle', { count: chats?.length ?? 0 }) : t('confirmTitle', { name: asked ? nameOf(asked) : '' })}
                body={<><p>{asked === 'all' ? t('confirmAllBody') : t('confirmBody')}</p><p>{t('filesStay')}</p></>}
                confirmLabel={t('deleteForGood')}
                cancelLabel={tCommon('cancel')}
                destructive
                onConfirm={() => { if (asked) void removeForGood(asked); }}
                onCancel={() => setAsked(null)}
                {...QUESTION}
            />
        </div>
    );
}

/** How long deleted chats are kept, for administrators, beside the backups. */
export function KeepDeletedChatsSetting({ apiBase, value, saved, onChange }: {
    apiBase: string;
    value: unknown;
    /** What VAF goes by now: this stays the setting while the field holds no valid number. */
    saved: unknown;
    onChange: (key: string, value: unknown) => void;
}) {
    const t = useTranslations('deletedChats');
    const [typed, setTyped] = useState<string | null>(null);
    const days = readKeepDays(value);
    const invalid = typed !== null && typedKeepDays(typed) === null && days !== null;
    return (
        <div>
            <label className="flex flex-col gap-1.5">
                <span className="text-sm font-medium text-gray-700">{t('settingLabel')}</span>
                <input
                    type="number" min={0} max={MAX_KEEP_DAYS} step={1} inputMode="numeric"
                    value={typed ?? (days === null ? '' : String(days))}
                    placeholder={String(DEFAULT_KEEP_DAYS)}
                    onChange={(e) => {
                        setTyped(e.target.value);
                        onChange(KEEP_DAYS_KEY, typedKeepDays(e.target.value) ?? saved);
                    }}
                    onBlur={() => { if (!invalid) setTyped(null); }}
                    aria-invalid={invalid}
                    className="w-32 h-10 px-4 bg-white border border-gray-200 rounded-lg text-sm text-gray-700 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500"
                />
            </label>
            <p className="text-xs text-gray-500 mt-1.5">{t('settingDesc')}</p>
            <p role="status" className="text-xs text-amber-700 mt-1.5 empty:hidden">
                {days === null ? t('settingUnreadable') : invalid ? t('settingInvalid', { days: shownKeepDays(saved) }) : null}
            </p>
            <UnreadableChats apiBase={apiBase} />
        </div>
    );
}

/** The deleted chats nobody can read and nobody has in a list: their number and one button. */
function UnreadableChats({ apiBase }: { apiBase: string }) {
    const t = useTranslations('deletedChats');
    const tCommon = useTranslations('common');
    const [count, setCount] = useState(0);
    const [asked, setAsked] = useState(false);
    const [busy, setBusy] = useState(false);
    const [note, setNote] = useState<Note | null>(null);
    const url = `${apiBase}/api/archive/unreadable`;
    const load = useCallback(async () => {
        try {
            const res = await fetch(url, { credentials: 'include' });
            const body = res.ok ? await res.json() : null;
            if (typeof body?.count === 'number') setCount(body.count);
        } catch { /* nothing is shown */ }
    }, [url]);
    useEffect(() => { void load(); }, [load]);
    const remove = async () => {
        setAsked(false);
        setBusy(true);
        setNote(null);
        let ok = false;
        try {
            ok = (await fetch(url, { method: 'DELETE', credentials: 'include' })).ok;
        } catch { /* ok stays false */ }
        await load();
        setBusy(false);
        setNote({ ok, text: t(ok ? 'gone' : 'removeFailed') });
    };
    return (
        <>
            {count > 0 && (
                <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2">
                    <p className="flex-1 min-w-[12rem] text-xs text-gray-500">{t('lost', { count })}</p>
                    <button type="button" disabled={busy} onClick={() => setAsked(true)} className={`${button} ${red}`}>
                        <Trash2 className="w-3.5 h-3.5" /> {t('lostRemove')}
                    </button>
                </div>
            )}
            <ResultNote note={note} className="mt-2" />
            <Question
                open={asked}
                title={t('lostTitle', { count })}
                body={t('lostBody', { count })}
                confirmLabel={t('deleteForGood')}
                cancelLabel={tCommon('cancel')}
                onConfirm={() => void remove()}
                onCancel={() => setAsked(false)}
            />
        </>
    );
}

/**
 * The question before a shorter time is saved: `ask(saved, next, save)` saves at once when no chat
 * goes, otherwise first says how many, which the server counts for the whole installation. Once the
 * settings are not `open` any more, a question under way saves nothing.
 */
export function useShorterTimeQuestion(apiBase: string, settingsOpen: boolean) {
    const t = useTranslations('deletedChats');
    const tCommon = useTranslations('common');
    // count null: it could not be asked for, and the question then comes without a number.
    const [open, setOpen] = useState<{ count: number | null; days: number } | null>(null);
    const save = useRef<() => void>(() => {});
    const asking = useRef(false);
    const opening = useRef(0);
    useEffect(() => () => { opening.current += 1; setOpen(null); }, [settingsOpen]);

    const ask = async (saved: unknown, next: unknown, go: () => void) => {
        if (!isShorter(saved, next)) { go(); return; }
        if (asking.current) return;
        asking.current = true;
        const asked = opening.current;
        const days = shownKeepDays(next);
        let count: number | null = null;
        try {
            const res = await fetch(`${apiBase}/api/archive/deleted/preview?days=${days}`, { credentials: 'include' });
            const body = res.ok ? await res.json() : null;
            if (typeof body?.count === 'number') count = body.count;
        } catch { /* asked without a number */ }
        asking.current = false;
        if (opening.current !== asked) return;
        if (count === 0) { go(); return; }
        save.current = go;
        setOpen({ count, days });
    };

    const question = (
        <ConfirmDialog
            open={open !== null}
            title={t('shorterTitle', { days: open?.days ?? 0 })}
            body={open?.count == null ? t('shorterUnknown') : t('shorterBody', { count: open.count })}
            confirmLabel={t('deleteForGood')}
            cancelLabel={tCommon('cancel')}
            destructive
            onConfirm={() => { setOpen(null); save.current(); }}
            onCancel={() => setOpen(null)}
            {...QUESTION}
        />
    );
    return { ask, question };
}
