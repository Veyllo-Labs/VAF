// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * What stands in the chat's message box, and the grey suggestion behind it.
 *
 * A store and not state of the page: the page draws the whole conversation, so a letter that
 * changed its state drew the conversation again. Only the box itself subscribes
 * (components/chat/ComposerField.tsx); the page's handlers read and write the text through the
 * two functions below, which also work while the box is not on screen (dictation, a chat switch).
 *
 * The store outlives the page, so the text is bound to the page it was typed in: `openComposer`
 * begins with an empty box and its closer empties it for good. What a page still writes while it
 * ends (its socket gives an unsent message back) goes nowhere, whatever order its cleanups run
 * in, and never waits for whoever opens the next page in this tab.
 */

import { create } from 'zustand';

interface ComposerState {
    text: string;
    suggestion: string;
    /** The page that held the text has ended, and no other has begun. */
    closed: boolean;
    /** Set the text. A suggestion belongs to the text it was asked for, so a change drops it. */
    setText: (next: string | ((prev: string) => string)) => void;
    /** An answer to `suggestionQuery`. Dropped when the text has changed since it was asked. */
    offerSuggestion: (query: string | undefined, suggestion: string) => void;
    clearSuggestion: () => void;
}

/** The end of the text a suggestion is asked for: whole words, at most this many characters. A
 *  suggestion follows from the last words alone, and a pasted log would otherwise travel to the
 *  server and back after every pause. */
const QUERY_CHARS = 200;

export function suggestionQuery(text: string): string {
    if (text.length <= QUERY_CHARS) return text;
    const end = text.slice(-QUERY_CHARS);
    const space = end.search(/\s/);
    return space < 0 ? '' : end.slice(space);
}

export const useComposerStore = create<ComposerState>((set) => ({
    text: '',
    suggestion: '',
    closed: false,
    setText: (next) => set((s) => {
        if (s.closed) return s;
        const text = typeof next === 'function' ? next(s.text) : next;
        return text === s.text ? s : { text, suggestion: '' };
    }),
    offerSuggestion: (query, suggestion) => set((s) => (
        suggestion !== s.suggestion && query !== undefined && query === suggestionQuery(s.text)
            ? { suggestion } : s)),
    clearSuggestion: () => set((s) => (s.suggestion ? { suggestion: '' } : s)),
}));

/** The page's one effect for its box: an empty box when it begins; returns what ends it. */
export function openComposer(): () => void {
    useComposerStore.setState({ text: '', suggestion: '', closed: false });
    return () => useComposerStore.setState({ text: '', suggestion: '', closed: true });
}

/** The text right now, for a handler. A component that shows it uses the store. */
export const composerText = (): string => useComposerStore.getState().text;

export const setComposerText = (next: string | ((prev: string) => string)): void =>
    useComposerStore.getState().setText(next);
