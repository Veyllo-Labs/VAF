// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * Which account a chat socket belongs to, decided from the socket itself.
 *
 * The server's first frame on every connect is `auth_state` with `accountId`, the account its
 * ownership checks use (vaf/harness/web_server.py). A page remembers the account of its FIRST
 * connect. A later connect (a reconnect after a restart or a network drop) with the same
 * account goes on as before. With another account, or without an account after one that had
 * one, the page reloads before it applies any other frame: everything it shows and keeps
 * belongs to the first account, and a reload is the one way to drop all of it at once instead
 * of clearing state by hand, piece by piece. Both answers come from the same source (the
 * socket), so a reload cannot loop: after it, the new account is the first one.
 *
 * One more case: the page load's first socket closed before its `auth_state` arrived, so
 * there is no account to compare a later socket with, and the account may have changed in
 * between. Such a later socket reloads the page once; a flag in sessionStorage (it survives
 * the reload) keeps that from repeating, and every adopted account clears it. Once a page
 * has an account to compare with, the flag holds back no reload for a change of account. It
 * leaves one window: in the page load right after such a reload, if the first socket again
 * closes before its greeting, a later socket's account is taken without a comparison. When
 * the flag cannot be written (storage blocked), there is no reload for a missing baseline at
 * all (a reload without the flag could repeat forever); a reload for a KNOWN other account
 * never depends on it.
 *
 * The same first frame names the /ws protocol's version (`protocolVersion`,
 * vaf/harness/ws_protocol.py), and the page compares it with the version it was built for
 * (`WS_PROTOCOL_VERSION`, web/lib/wsProtocol.ts) before the account. A server NEWER than the
 * page is the one case a reload fixes (it fetches the bundle that matches the server), so the
 * page reloads once per server version: the mark in sessionStorage holds every version this
 * tab already reloaded for, so servers that alternate (2, 3, 2) cost one reload each, and
 * there is no reload without the mark. Every other difference (an older server, a server that
 * names no version, or a reload for that version already done) is reported in the console and
 * the page goes on: a reload cannot help there, and a loop would be worse than a stale tab.
 * That reload waits while the page holds work a reload would destroy (`holdsUnsavedWork`, the
 * list is `UnsavedWork`) and is asked again every `PROTOCOL_RELOAD_RETRY_MS`.
 */

export type ConnectVerdict = 'adopt' | 'same' | 'reload';

export type ConnectContext = {
    /** This is the first socket this page load opened. */
    firstSocket: boolean;
    /** This tab already reloaded once because a socket came without a baseline. */
    reloadedForMissingBaseline: boolean;
};

/** The sessionStorage key of that one reload. */
export const MISSING_BASELINE_RELOAD_KEY = 'vaf_socket_baseline_reload';

/** The sessionStorage key of the reloads for a newer server; its value lists those versions
 *  ("2,3"). */
export const PROTOCOL_RELOAD_KEY = 'vaf_ws_protocol_reload';

/** How often a protocol reload that waits for unsaved work asks again. */
export const PROTOCOL_RELOAD_RETRY_MS = 5000;

type MarkStorage = { setItem: (k: string, v: string) => void } | null | undefined;

/** One reload mark written; false when storage refuses it (then the page must not reload). */
function writeMark(storage: MarkStorage, key: string, value: string): boolean {
    try {
        if (!storage) return false;
        storage.setItem(key, value);
        return true;
    } catch {
        return false;
    }
}

/** Write the one-reload flag; false when storage refuses it (then the page must not reload). */
export function markMissingBaselineReload(storage: MarkStorage): boolean {
    return writeMark(storage, MISSING_BASELINE_RELOAD_KEY, '1');
}

/** The server versions the mark names (its text, "2,3"); anything else in it is ignored. */
export function reloadedVersions(mark: string | null | undefined): number[] {
    if (!mark) return [];
    return mark.split(',').map(part => Number(part.trim()))
        .filter(n => Number.isInteger(n));
}

/** Add server version `server` to the versions already reloaded for (`already`); false when
 *  storage refuses it. */
export function markProtocolReload(storage: MarkStorage, server: number,
                                   already: readonly number[] = []): boolean {
    const versions = already.includes(server) ? [...already] : [...already, server];
    return writeMark(storage, PROTOCOL_RELOAD_KEY, versions.join(','));
}

/** What a reload would destroy: work the page holds only in memory, or work still under way. */
export type UnsavedWork = {
    /** The open composer's text, attached images and marked editor ranges. */
    composerText: string;
    composerImages: number;
    composerSelections: number;
    /** Drafts kept for the chats the person left (`ComposerDrafts`). */
    keptDrafts: number;
    /** Open editors (the Document Editor of any chat, the Code Viewer) with unsaved changes. */
    dirtyEditors: number;
    /** Replies still streaming or awaited in any chat, a running workflow, a running sub-agent:
     *  a reload would erase what is being shown. */
    runningWork: number;
    /** A live voice call. */
    voiceCall: boolean;
    /** An artifact edit not yet confirmed by the server (its debounce, or its save). */
    artifactSaving: boolean;
    /** A first message waiting for its chat before it is sent. */
    pendingSend: boolean;
} & DocumentWork;

/** What the document itself shows of open work (`documentWork`). */
export type DocumentWork = {
    /** A rendered dialog (`role="dialog"`, `role="alertdialog"`, `aria-modal="true"`, an open
     *  `<dialog>`): settings, a wizard, an editor, a form the person may be typing into. */
    openDialog: boolean;
    /** The text of the focused editable field (input, textarea, contenteditable), "" when none. */
    focusedFieldText: string;
    /** An element marked `data-unsaved="true"`: an inline edit no dialog shows (a held draft). */
    markedUnsaved: boolean;
};

type ElementLike = {
    tagName?: string;
    type?: string;
    value?: unknown;
    isContentEditable?: boolean;
    textContent?: string | null;
    getClientRects?: () => { length: number };
};
type DocumentLike = {
    querySelectorAll: (selector: string) => ArrayLike<ElementLike>;
    activeElement: ElementLike | null;
};

const DIALOG_SELECTOR = '[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open]';
// Input types a person types text into; a checkbox or a button holds nothing to lose.
const TEXT_INPUT_TYPES = new Set(['', 'text', 'search', 'email', 'url', 'tel', 'password', 'number']);

/** Read the open dialogs, the focused field and the marked inline edits off a document. A
 *  dialog that is not rendered (`display: none`) does not count. */
export function documentWork(doc: DocumentLike | null | undefined): DocumentWork {
    if (!doc) return { openDialog: false, focusedFieldText: '', markedUnsaved: false };
    const dialogs = Array.from(doc.querySelectorAll(DIALOG_SELECTOR));
    const openDialog = dialogs.some(el => !el.getClientRects || el.getClientRects().length > 0);
    const markedUnsaved = doc.querySelectorAll('[data-unsaved="true"]').length > 0;
    let focusedFieldText = '';
    const active = doc.activeElement;
    const tag = String(active?.tagName || '').toUpperCase();
    if (active && tag === 'TEXTAREA') {
        focusedFieldText = String(active.value ?? '');
    } else if (active && tag === 'INPUT' && TEXT_INPUT_TYPES.has(String(active.type || '').toLowerCase())) {
        focusedFieldText = String(active.value ?? '');
    } else if (active && active.isContentEditable) {
        focusedFieldText = String(active.textContent ?? '');
    }
    return { openDialog, focusedFieldText, markedUnsaved };
}

export function holdsUnsavedWork(work: UnsavedWork): boolean {
    return work.composerText.trim() !== '' || work.composerImages > 0
        || work.composerSelections > 0 || work.keptDrafts > 0 || work.dirtyEditors > 0
        || work.runningWork > 0 || work.voiceCall || work.artifactSaving || work.pendingSend
        || work.openDialog || work.focusedFieldText.trim() !== '' || work.markedUnsaved;
}

export type ProtocolVerdict = 'same' | 'reload' | 'differs';

/**
 * The server's protocol version against the page's. `reloadedFor`: the server versions this
 * tab already reloaded for (`reloadedVersions` of the mark).
 * - `same`: equal.
 * - `reload`: the server's is an integer greater than the page's and this tab has not reloaded
 *   for it yet (a tab with older code than its server: a reload fetches the matching bundle).
 * - `differs`: anything else (an older server, no or a malformed version, or the one reload
 *   for that version already done): a reload cannot help.
 */
export function protocolVerdict(server: unknown, client: number, reloadedFor: readonly number[]): ProtocolVerdict {
    if (server === client) return 'same';
    if (typeof server === 'number' && Number.isInteger(server) && server > client
        && !reloadedFor.includes(server)) {
        return 'reload';
    }
    return 'differs';
}

/** `first`: the account of this page load's first `auth_state`, `undefined` before one came. */
export function connectAccount(first: string | null | undefined, incoming: unknown,
                               ctx: ConnectContext = { firstSocket: true, reloadedForMissingBaseline: false }): ConnectVerdict {
    const id = typeof incoming === 'string' && incoming ? incoming : null;
    if (first === undefined) {
        return (ctx.firstSocket || ctx.reloadedForMissingBaseline) ? 'adopt' : 'reload';
    }
    return id === first ? 'same' : 'reload';
}

let protocolWarned = false;

/**
 * Report a protocol difference the page goes on with, once per page load and only in the
 * console: nothing visible changes. Returns whether it reported.
 */
export function warnProtocolOnce(server: unknown, client: number,
                                 log: (message: string) => void = (m) => console.warn(m)): boolean {
    if (protocolWarned) return false;
    protocolWarned = true;
    log(`VAF: the server speaks WebSocket protocol ${String(server)}, this page was built for ${client}. `
        + 'Reload the page after an update if something does not work.');
    return true;
}
