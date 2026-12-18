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
 * That reload waits while the page holds work a reload would destroy (`protocolReloadHold`, the
 * list is `UnsavedWork`) and is asked again every `PROTOCOL_RELOAD_RETRY_MS`. What the person
 * holds (`holdsPersonWork`) keeps it waiting; what the page only tracks for the server's work
 * (`holdsRunningWork`) keeps it waiting for at most `PROTOCOL_RELOAD_CEILING_MS` in a row.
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

/** How long running work (`holdsRunningWork`) may hold a protocol reload without a pause; past
 *  it the page reloads anyway. Those sources are flags the page keeps for work the SERVER does,
 *  each ended by an event from the server. A server restart, which is exactly when the protocol
 *  changes, can take that event with it, and the flag would then hold the reload forever. */
export const PROTOCOL_RELOAD_CEILING_MS = 10 * 60 * 1000;

/** How long an artifact edit counts as unsaved without its echo: the edit is sent 500 ms after
 *  the last keystroke and the server answers with `artifact_update` within a round trip. An
 *  echo that never comes (a failed save is only logged, the chat was switched, the server
 *  normalised the code) must not hold a reload for longer. */
export const ARTIFACT_CONFIRM_WINDOW_MS = 30_000;

/** An artifact edit made at `lastEdit` and not confirmed yet still counts at `now`. A clock that
 *  went back counts it as old. */
export function artifactUnconfirmed(dirty: boolean, lastEdit: number, now: number): boolean {
    const age = now - lastEdit;
    return dirty && age >= 0 && age < ARTIFACT_CONFIRM_WINDOW_MS;
}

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
    /** A dictation being recorded: its audio exists only in the page until it is sent. */
    recording: boolean;
    /** Dictations recorded and being converted for the send (WAV conversion, file read): their
     *  audio is in the page alone until it is sent or lost. */
    convertingDictation: number;
    /** Dictations sent and waiting for their text (`stt_result`). */
    awaitingTranscript: number;
    /** An artifact edit not yet confirmed by the server (its debounce, or its save), within
     *  `ARTIFACT_CONFIRM_WINDOW_MS` of the edit. */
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

// `role="dialog"` alone is enough here. The overlays that only carry it (Settings, the setup
// wizards, the editors, the automation form) deliberately do NOT claim `aria-modal="true"`: it
// tells assistive technology that focus is held inside the dialog, and these overlays neither
// move nor trap focus, nor does web/ have a shared focus-trap primitive yet. Add the attribute
// together with that focus management, not before.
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

/** Work the person holds and would see lost: typed text, attached images, kept drafts, unsaved
 *  editors, an open dialog, a focused field with text, a marked inline edit, a recording, a call.
 *  It ends only by the person's own action, so it holds a reload without a bound. */
export function holdsPersonWork(work: UnsavedWork): boolean {
    return work.composerText.trim() !== '' || work.composerImages > 0
        || work.composerSelections > 0 || work.keptDrafts > 0 || work.dirtyEditors > 0
        || work.voiceCall || work.recording
        || work.openDialog || work.focusedFieldText.trim() !== '' || work.markedUnsaved;
}

/** Work under way: a reply, a workflow, a sub-agent, an unconfirmed artifact edit, a queued
 *  first message, a dictation being converted or waiting for its text. Each ends by itself or
 *  with an event from the server, so it holds a reload for at most `PROTOCOL_RELOAD_CEILING_MS`
 *  in a row (`protocolReloadHold`). */
export function holdsRunningWork(work: UnsavedWork): boolean {
    return work.runningWork > 0 || work.artifactSaving || work.pendingSend
        || work.convertingDictation > 0 || work.awaitingTranscript > 0;
}

export function holdsUnsavedWork(work: UnsavedWork): boolean {
    return holdsPersonWork(work) || holdsRunningWork(work);
}

/** A protocol reload's wait, asked again: `runningSince` is when running work began to hold it
 *  without a pause (null while none holds), carried from one ask to the next. */
export type ReloadHold = { waits: boolean; runningSince: number | null };

/**
 * Does a protocol reload still wait at `now`? Person work always holds it. Running work holds
 * it until it has held for `PROTOCOL_RELOAD_CEILING_MS` without a pause, counted from
 * `runningSince` (the previous ask's answer); an ask that finds none resets the count. A clock
 * that went back starts the count again rather than holding longer.
 */
export function protocolReloadHold(work: UnsavedWork, runningSince: number | null, now: number): ReloadHold {
    const running = holdsRunningWork(work);
    const since = running ? (runningSince === null || runningSince > now ? now : runningSince) : null;
    if (holdsPersonWork(work)) return { waits: true, runningSince: since };
    return { waits: since !== null && now - since < PROTOCOL_RELOAD_CEILING_MS, runningSince: since };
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
