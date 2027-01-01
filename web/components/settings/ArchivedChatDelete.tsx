// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useEffect, useRef, useState, type RefObject } from 'react';
import { useTranslations } from 'next-intl';
import { Lock, Trash2, Unlock } from 'lucide-react';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import DeleteChatChoice, { goesForGood, type DeleteChoice } from '../chat/DeleteChatChoice';
import type { Note } from './DeletedChats';

const NOTHING: DeleteChoice = { archive: false, forGood: false };

/**
 * Deleting an archived chat (DELETE /api/archive/chats/{id}): the memory lane reads the archive, so
 * the agent no longer searches the chat. Same shape and same arming delay as the other destructive
 * dialogs: a red button under the cursor gets pressed before the sentence above it is read. Escape
 * is the archive window's, which closes one layer after the other.
 */
export default function ArchivedChatDelete({ apiBase, chat, days, returnFocus, onDone, onClose }: {
    apiBase: string;
    chat: { id: string; name: string } | null;
    days: number;
    /** Where the focus goes when the button that opened the dialog is gone with the chat. */
    returnFocus: RefObject<HTMLElement | null>;
    onDone: (note: Note) => void;
    onClose: () => void;
}) {
    const t = useTranslations('deletedChats');
    const tPersona = useTranslations('settings.persona');
    const [choice, setChoice] = useState(NOTHING);
    const [armedIn, setArmedIn] = useState(0);
    const dialog = useRef<HTMLDivElement>(null);
    const cancel = useRef<HTMLButtonElement>(null);
    // Cancelled, the button is still there and gets the focus back: `returnFocus` would come first.
    const removed = useRef(false);
    useDialogFocus(dialog, chat !== null, { initialFocus: cancel, returnFocus: removed.current ? returnFocus : null });
    useEffect(() => {
        if (!chat) { setArmedIn(0); return; }
        setChoice(NOTHING);
        removed.current = false;
        setArmedIn(3);
        const timer = setInterval(() => setArmedIn(n => (n <= 1 ? 0 : n - 1)), 1000);
        return () => clearInterval(timer);
    }, [chat]);
    if (!chat) return null;

    const gone = goesForGood('archive', days, choice);
    const remove = async () => {
        let note: Note = { ok: false, text: t('removeFailed') };
        try {
            const forGood = choice.forGood ? '?for_good=true' : '';
            const res = await fetch(`${apiBase}/api/archive/chats/${encodeURIComponent(chat.id)}${forGood}`,
                { method: 'DELETE', credentials: 'include' });
            // Whether it can come back is VAF's answer; the days known here can be out of date.
            if (res.ok) note = { ok: true, text: (await res.json()).recoverable_until ? t('putAway', { name: chat.name }) : t('gone') };
        } catch { /* said already */ }
        removed.current = note.ok;
        onDone(note);
        onClose();
    };
    return (
        <div className="fixed inset-0 z-[120] flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
            onClick={onClose}>
            <div ref={dialog} role="dialog" aria-modal="true" aria-labelledby="archive-delete-title" tabIndex={-1}
                className="relative bg-white dark:bg-[#181818] rounded-2xl shadow-2xl w-full max-w-md border border-gray-200 dark:border-[#2a2a2a] p-6 focus:outline-none"
                onClick={(e) => e.stopPropagation()}>
                <div className="flex items-center gap-3 mb-3">
                    <div className="w-9 h-9 rounded-xl bg-red-500/10 flex items-center justify-center shrink-0">
                        <Trash2 className="w-5 h-5 text-red-500" />
                    </div>
                    <div id="archive-delete-title" className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6]">
                        {tPersona('archiveDeleteTitle')}
                    </div>
                </div>
                <DeleteChatChoice from="archive" title={chat.name} days={days} choice={choice} onChange={setChoice} />
                <div className="flex gap-2">
                    <button ref={cancel} type="button" onClick={onClose}
                        className="flex-1 px-4 py-2 rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-sm text-gray-700 dark:text-[#c8c8c8] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors">
                        {tPersona('archiveDeleteCancel')}
                    </button>
                    <button type="button" disabled={armedIn > 0} onClick={() => void remove()}
                        className="flex-1 px-4 py-2 rounded-lg bg-red-600 hover:bg-red-700 disabled:bg-red-600/40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors">
                        <span className="inline-flex items-center justify-center gap-2">
                            {armedIn > 0
                                ? (<><Lock className="w-4 h-4" />{armedIn}</>)
                                : (<><Unlock className="w-4 h-4 shrink-0" />{gone ? t('deleteForGood') : tPersona('archiveDelete')}</>)}
                        </span>
                    </button>
                </div>
            </div>
        </div>
    );
}
