'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
//
// The chat's message box: the text field, the grey suggestion behind it, and the send button.
// A letter renders these and nothing else; the page around them does not know the text
// (lib/composerStore.ts).

import { useEffect, useRef, type KeyboardEvent, type RefObject } from 'react';
import { Send } from 'lucide-react';
import { suggestionQuery, useComposerStore } from '@/lib/composerStore';

/** How long a pause in typing is before a suggestion is asked for. */
const SUGGEST_AFTER_MS = 300;

const LINE_PX = 20;
const MAX_LINES = 10;

interface ComposerFieldProps {
    inputRef: RefObject<HTMLTextAreaElement>;
    placeholder: string;
    disabled: boolean;
    /** Asks the server for a suggestion; null while there is nobody to ask. Keep it stable: a new
     *  function starts the pause again. */
    askSuggestion: ((query: string) => void) | null;
    /** After a person's own change, never after a text the page set. */
    onTextChange: (text: string) => void;
    onKeyDown: (e: KeyboardEvent<HTMLTextAreaElement>) => void;
}

export function ComposerField({ inputRef, placeholder, disabled, askSuggestion, onTextChange, onKeyDown }: ComposerFieldProps) {
    const text = useComposerStore(s => s.text);
    const suggestion = useComposerStore(s => s.suggestion);
    const ghostRef = useRef<HTMLDivElement>(null);

    // Asked in the pause and never waited for: an answer only fills the grey text, and only while
    // the text is still the one it was asked for.
    useEffect(() => {
        const query = suggestionQuery(text);
        if (!askSuggestion || query.length < 2) {
            useComposerStore.getState().clearSuggestion();
            return;
        }
        const timer = setTimeout(() => askSuggestion(query), SUGGEST_AFTER_MS);
        return () => clearTimeout(timer);
    }, [text, askSuggestion]);

    // Grows with its text: 1 line at least, 10 at most, then it scrolls. A box nobody wrote in keeps
    // the height of its row: measured here, a long placeholder would count as text.
    useEffect(() => {
        const el = inputRef.current;
        if (!el || (!text && !el.style.height)) return;
        el.style.height = 'auto';
        el.style.height = `${Math.min(el.scrollHeight, LINE_PX * MAX_LINES)}px`;
    }, [text, inputRef]);

    return (
        <div className="relative flex items-end flex-1 min-h-0">
            {/* inline-autocomplete ghost: mirrors the input as transparent text so the
                grey suggestion sits exactly at the cursor. Must wrap + scroll EXACTLY
                like the textarea (pre-wrap/break-words + synced scrollTop), or on
                multi-line input the suggestion drifts onto the wrong line. */}
            <div ref={ghostRef} className="absolute inset-0 py-4 px-1 pointer-events-none text-sm text-gray-400 whitespace-pre-wrap break-words overflow-hidden">
                <span className="text-transparent">{text}</span>
                {suggestion}
            </div>
            <textarea
                ref={inputRef}
                rows={1}
                value={text}
                onChange={(e) => {
                    useComposerStore.getState().setText(e.target.value);
                    onTextChange(e.target.value);
                }}
                onScroll={(e) => { if (ghostRef.current) ghostRef.current.scrollTop = e.currentTarget.scrollTop; }}
                onKeyDown={onKeyDown}
                placeholder={text ? '' : placeholder}
                className="w-full min-h-[2.5rem] max-md:min-h-[3.25rem] max-h-[12.5rem] py-4 px-1 bg-transparent border-none focus:ring-0 focus:outline-none text-sm relative z-10 resize-none overflow-y-auto"
                disabled={disabled}
            />
        </div>
    );
}

/** Mobile-only Send button (40px square, primary): desktop submits via Enter. */
export function ComposerSendButton({ label, disabled }: { label: string; disabled: boolean }) {
    const empty = useComposerStore(s => s.text.trim() === '');
    return (
        <button
            type="submit"
            disabled={disabled || empty}
            aria-label={label}
            className="shrink-0 mb-1.5 mr-2 h-10 w-10 hidden max-md:flex items-center justify-center rounded-xl bg-gray-900 text-white hover:bg-black disabled:bg-gray-200 disabled:text-gray-400 transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
        >
            <Send size={18} />
        </button>
    );
}
