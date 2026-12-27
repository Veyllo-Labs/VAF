// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * How a chat is drawn when the person comes back to it.
 *
 * The server is the truth for a chat's view. `history_update` brings the stored transcript
 * (with the prompt of a running turn and the files of every answer), and the `live_replay`
 * right behind it brings what the running turn and its workers did while this browser was
 * looking at another chat (vaf/harness/live_view.py). What the browser kept of the chat is only
 * a first picture for the moment before that arrives: it never adds a row the server did not
 * send, except its own system log lines, and a kept "generating" flag never outvotes the
 * server's "not active" (one short window after a LOCAL send aside, the enqueue race).
 */

import type { ShapeObject } from '@/lib/wsProtocol';
import type { FileChip } from './workingShots';

/** The chat row the page builds from it. A subset of the page's Message type. */
export type HistoryMessage = {
    role: 'user' | 'assistant' | 'system' | 'tool' | 'workflow';
    content: string;
    timestamp: number;
    kind?: string;
    images?: { url: string; name: string }[];
    toolId?: string;
    toolName?: string;
    toolStatus?: 'running' | 'completed' | 'error' | 'unknown';
    round?: number;
    roundAnswer?: boolean;
    turnId?: string;
    downloadFiles?: FileChip[];
    _order: number;
};

/**
 * The files of a stored answer as chips, keeping the `purpose` and `toolId` fields of the file
 * event: the fields of the `history_file` shape (vaf/harness/ws_protocol.py). The value is still
 * checked here: the shape's value types are checked when the page is built, and nothing checks a
 * frame when it arrives.
 */
export function historyFiles(files: unknown): FileChip[] | undefined {
    if (!Array.isArray(files)) return undefined;
    const out: FileChip[] = [];
    for (const f of files) {
        if (!f || typeof f !== 'object') continue;
        const { path, name, purpose, toolId } = f as Record<string, unknown>;
        if (typeof path !== 'string' || !path) continue;
        out.push({
            path,
            name: typeof name === 'string' && name ? name : (path.split('/').pop() || 'file'),
            purpose: typeof purpose === 'string' ? purpose : undefined,
            toolId: typeof toolId === 'string' ? toolId : undefined,
        });
    }
    return out.length > 0 ? out : undefined;
}

/**
 * The field-by-field rebuild of one history message. This object is rebuilt field by field,
 * so a field not named here is silently dropped (the class that cost `diffs`, `activity` and
 * the images before): every field the server projects is named here, and nowhere else.
 */
export function historyMessage(m: ShapeObject<'history_message'>, idx: number, nowMs: number): HistoryMessage {
    return {
        role: m.role as HistoryMessage['role'],
        content: m.content as string,
        timestamp: m.timestamp ? new Date(m.timestamp).getTime() : nowMs,
        kind: m.kind,   // proactive bubble tag -> re-plays the avatar animation on reload/chat-switch
        // The backend has always sent these for a user message that carried an attachment.
        images: m.images,
        _order: idx,
        toolId: m.toolId,
        toolName: m.toolName,
        toolStatus: m.toolStatus as HistoryMessage['toolStatus'] | undefined,
        // A turn stored per generation round: the same placement and answer rule as while it
        // streamed.
        round: typeof m.round === 'number' ? m.round : undefined,
        roundAnswer: typeof m.roundAnswer === 'boolean' ? m.roundAnswer : undefined,
        // Which exchange produced the answer: a file announced later for the same turn (an
        // async coder) finds this bubble by it.
        turnId: typeof m.turnId === 'string' && m.turnId ? m.turnId : undefined,
        // The files the answer came with, stored on the server, so a chat switch or a reload
        // keeps them.
        downloadFiles: historyFiles(m.files),
    };
}

/** How long a LOCAL send lets the kept "generating" flag stand against the server. */
export const LOCAL_SEND_WINDOW_MS = 15000;

/**
 * Is the chat active, as far as the view is concerned? The server's `isActive` is the queue's
 * answer and the truth. The one honest gap is the enqueue race: the person just pressed send
 * and the server computed its answer before the chat frame reached the queue. So the kept flag
 * counts only within a short window after a local send (the page zeroes that time on every
 * chat switch), and never otherwise.
 */
export function entryActivity(serverActive: boolean, kept: { isGenerating?: boolean } | undefined,
                              lastLocalSendMs: number, nowMs: number): { active: boolean; hadLocalGenerating: boolean } {
    const recentLocalSend = lastLocalSendMs > 0 && (nowMs - lastLocalSendMs) < LOCAL_SEND_WINDOW_MS;
    const hadLocalGenerating = recentLocalSend && !!kept?.isGenerating;
    return { active: serverActive || hadLocalGenerating, hadLocalGenerating };
}

/**
 * Whether a `message_complete` only repeats the end of a turn that has ended already: it names
 * the chat's last ended turn and carries no text. The server's correction pass sends one when
 * it ran after the answer and only called a tool. Such an end does its bookkeeping (nothing of
 * the turn runs any more) but is no new reply: no sound, no reaction, no unread mark. An empty
 * end of a turn that has not ended yet (a draft, a failed turn) is a first end and stays one,
 * and so does an end that names no turn.
 */
export function repeatsTurnEnd(lastEnded: string | undefined, turnId: unknown, content: unknown): boolean {
    return typeof turnId === 'string' && turnId !== '' && turnId === lastEnded
        && !String(content ?? '').trim();
}

/** The frames that show a turn running, by the turn they name (`turnId`). */
const TURN_FRAMES: ReadonlySet<string> = new Set(['agent_message_update', 'tool_update']);
/** How many turns that left the queue are remembered: a late frame of one starts nothing. */
const MAX_LEFT = 64;

/** Messages that were dropped before they ran and are not told yet: the texts this tab sent,
 *  whether images went with one of them, and whether the server refused them (`refused`)
 *  instead of dropping them from the line. */
export type DroppedMessages = { texts: string[]; images: boolean; refused: boolean };

/**
 * What this tab knows about the turns of its chats, by turn id, so that the end of one turn is
 * never taken for the end of another. In memory only.
 *
 * - The messages this tab sent and has not seen end: `sent` with an id of its own
 *   (`client_id`), `answered` with the turn it became (`chat_queued`), or `refused` (an error
 *   that answers a `chat` names no message, so it is the oldest unanswered one's). A refused
 *   one never runs either, so its text is kept like a dropped one's.
 * - The turn seen running per chat (`frame`), whoever sent it. A chat `opened` again starts without one:
 *   its departure can have been missed meanwhile, and the replay that follows names the turn
 *   that runs now.
 * - `ended` (`message_complete`) and `left` (`turn_left_queue`) end a turn. A dropped one never
 *   ran: its text exists nowhere but here, because the server stores a message with its answer,
 *   so it is kept until the chat is on screen to take it back (`takeDropped`).
 * - The server tells a drop only to the connections that show the chat. A chat `opened` again is
 *   matched with its transcript: a message whose turn it does not name was dropped meanwhile,
 *   when nothing of the chat waits or runs. While something does, it is only in doubt (the
 *   server keeps a bounded number of waiting messages): it holds no loader, and the next time
 *   the chat is opened with nothing running tells.
 */
export class ChatTurns {
    private messages = new Map<string, { chatId: string; text: string; images: boolean; turnId?: string; inDoubt?: boolean }>();
    private running = new Map<string, string>();
    private over = new Map<string, string>();
    private gone = new Map<string, boolean>();
    private dropped = new Map<string, DroppedMessages>();

    sent(chatId: string, clientId: string, text: string, images = false): void {
        this.messages.set(clientId, { chatId, text, images });
    }

    answered(clientId: string, turnId: string): void {
        const message = this.messages.get(clientId);
        if (!message || !turnId) return;
        message.turnId = turnId;
        const dropped = this.gone.get(turnId);
        if (dropped !== undefined) this.finish(message.chatId, turnId, dropped);
    }

    /** The chat of the message the server did not take, or undefined when none is open. */
    refused(): string | undefined {
        for (const [clientId, message] of this.messages) {
            if (message.turnId) continue;
            this.messages.delete(clientId);
            this.keep(message.chatId, message, true);
            return message.chatId;
        }
        return undefined;
    }

    /** A frame arrived: does it show a turn of its chat running? */
    frame(type: unknown, chatId: unknown, turnId: unknown): void {
        if (typeof type !== 'string' || !TURN_FRAMES.has(type)) return;
        if (typeof chatId !== 'string' || !chatId || typeof turnId !== 'string' || !turnId) return;
        if (!this.gone.has(turnId)) this.running.set(chatId, turnId);
    }

    /** `message_complete`: one turn of a chat runs at a time, so nothing of it runs now. Not
     *  so for the late end of a turn that was over already (a replayed frame can arrive behind
     *  newer live ones) while another one is seen running: that one goes on. */
    ended(chatId: string, turnId: unknown): void {
        const turn = typeof turnId === 'string' ? turnId : '';
        const running = this.running.get(chatId);
        const late = !!turn && !!running && running !== turn
            && (this.gone.has(turn) || this.over.get(chatId) === turn);
        if (!late) {
            this.running.delete(chatId);
            this.over.set(chatId, turn);
        }
        if (turn) this.finish(chatId, turn, false);
    }

    /** `turn_left_queue`: whether that ended a message of this tab which no `message_complete`
     *  had ended (it was dropped, or its turn left without one). */
    left(chatId: string, turnId: string, dropped: boolean): boolean {
        this.gone.set(turnId, dropped);
        while (this.gone.size > MAX_LEFT) this.gone.delete(this.gone.keys().next().value as string);
        if (this.running.get(chatId) === turnId) this.running.delete(chatId);
        const mine = this.finish(chatId, turnId, dropped);
        if (dropped) this.keep(chatId);
        return mine;
    }

    opened(chatId: string, active: boolean, turnIds: ReadonlySet<string>): void {
        this.running.delete(chatId);
        for (const message of [...this.messages.values()]) {
            if (message.chatId !== chatId || !message.turnId) continue;
            const named = turnIds.has(message.turnId);
            if (active) message.inDoubt = !named;
            else this.finish(chatId, message.turnId, !named);
        }
    }

    /** Whether a message of this tab still waits or runs in the chat. */
    waits(chatId: string): boolean {
        for (const message of this.messages.values()) {
            if (message.chatId === chatId && !message.inDoubt) return true;
        }
        return false;
    }

    /** Whether a turn of the chat is seen running. */
    runs(chatId: string): boolean {
        return this.running.has(chatId);
    }

    /** Whether anything of the chat is known to wait or run. */
    busy(chatId: string): boolean {
        return this.runs(chatId) || this.waits(chatId);
    }

    /** The chat's dropped messages that were not told yet, oldest first, and told now. Only
     *  texts of this tab are in it: a drop of another client's message has none. */
    takeDropped(chatId: string): DroppedMessages | undefined {
        const dropped = this.dropped.get(chatId);
        this.dropped.delete(chatId);
        return dropped;
    }

    /** The socket closed: its answers and frames come no more. */
    clear(): void {
        this.messages.clear();
        this.running.clear();
        this.over.clear();
        this.dropped.clear();
    }

    private keep(chatId: string, message?: { text: string; images: boolean }, refused = false): void {
        const told = this.dropped.get(chatId) ?? { texts: [], images: false, refused };
        if (message) told.texts.push(message.text);
        told.images = told.images || !!message?.images;
        told.refused = told.refused && refused;
        this.dropped.set(chatId, told);
    }

    private finish(chatId: string, turnId: string, dropped: boolean): boolean {
        for (const [clientId, message] of this.messages) {
            if (message.turnId !== turnId) continue;
            this.messages.delete(clientId);
            if (dropped) this.keep(chatId, message);
            return true;
        }
        return false;
    }
}

/**
 * The composer's text once dropped messages went back into it, or null when it stays as it is.
 * They go back only into an empty box, never into something the person is writing. `restored`
 * is what the last such return put there: a box still holding exactly that takes the next one
 * of the same burst below it, with a blank line between them.
 */
export function restoreDropped(box: string, restored: string | null, texts: string[]): string | null {
    if (texts.length === 0) return null;
    if (!box.trim()) return texts.join('\n\n');
    return restored !== null && box === restored ? [box, ...texts].join('\n\n') : null;
}

/** Whether the message box still begins with text a dropped message left there: a dictation then
 *  only joins it and is never sent on its own, or the old message would go out with it. */
export function holdsRestored(box: string, restored: string | null): boolean {
    return !!restored && box.startsWith(restored);
}

/**
 * The chats this socket asked for (`load_session`) and has no answer for, oldest first. The
 * server answers one connection's frames in order, and a refusal names no chat, so the oldest
 * open request is the refused one: a late refusal of chat X is never shown in chat Y.
 */
export class LoadAsks {
    private open: string[] = [];

    asked(chatId: string): void {
        this.open.push(chatId);
    }

    /** The chat's history arrived. Whatever was asked before it got no answer. */
    answered(chatId: unknown): void {
        const at = this.open.findIndex(id => id === chatId);
        if (at >= 0) this.open.splice(0, at + 1);
    }

    /** A load was refused: its chat, or null when none is open. */
    refused(): string | null {
        return this.open.shift() ?? null;
    }

    /** Whether another request is still on its way: the next answer decides then. */
    get waiting(): boolean {
        return this.open.length > 0;
    }

    /** A new socket: the requests of the old one are answered no more. */
    reset(): void {
        this.open = [];
    }
}

/** The line above the message box when a chat could not be opened: a key of the `main`
 *  catalogue. `chatOpenMoved` stands in the chat the page shows instead. */
export type ChatOpenNoticeKey = 'chatOpenDenied' | 'chatOpenGone' | 'chatOpenFailed' | 'chatOpenMoved';

/** What a refused load says, by the refusal's `code`. */
export function chatOpenNoticeKey(code: unknown): ChatOpenNoticeKey {
    if (code === 'access_denied') return 'chatOpenDenied';
    return code === 'not_found' ? 'chatOpenGone' : 'chatOpenFailed';
}

/** An artifact edit waiting for its save: the chat it was made in, and what it saves. */
export type PendingArtifactSave = { chatId: string | null; file: string; code: string };

/** The word the artifact editor shows: the page passes its catalogue word to the window. */
export type ArtifactSaveState = 'idle' | 'synced' | 'editing' | 'saving' | 'saved' | 'not_saved';

export type ArtifactSaveOutcome = {
    /** The chat the edit was made in; null when it was made with no chat open. */
    sessionId: string | null;
    /** Send `artifact_edit` now: the edit names a chat and the socket is open. */
    send: boolean;
    /** "Saving" while the sent save waits for its echo; "Not saved" when it cannot be sent. */
    state: 'saving' | 'not_saved';
    /** The open chat is the edit's chat: the word goes into the window, else into that chat's
     *  kept view. */
    inOpenChat: boolean;
};

/**
 * Where a pending artifact save goes, and what its chat says about it. It goes to the chat the
 * edit was made in, never to the chat open when the save leaves: a switch in between would
 * write this code into that other chat. The server accepts `artifact_edit` for any chat the
 * connection owns. A save that cannot leave (no chat, no open socket) is dropped and its chat
 * says "Not saved"; the edit stays in the editor. Null when nothing waits.
 */
export function artifactSaveTarget(pending: PendingArtifactSave | null, openChat: string | null,
                                   socketOpen: boolean): ArtifactSaveOutcome | null {
    if (!pending) return null;
    const send = !!pending.chatId && socketOpen;
    return {
        sessionId: pending.chatId,
        send,
        state: send ? 'saving' : 'not_saved',
        inOpenChat: openChat === pending.chatId,
    };
}

/**
 * The chat an `error` frame answering `artifact_edit` is about: the one it names
 * (`sessionId`), else the open chat (a server that names none). A page saves for chats it has
 * left, so a refusal of chat A must not mark chat B because B happens to be open.
 */
export function artifactRefusalChat(named: unknown, openChat: string | null):
    { sessionId: string | null; inOpenChat: boolean } {
    const sessionId = typeof named === 'string' && named ? named : openChat;
    return { sessionId, inOpenChat: sessionId === openChat };
}

/**
 * Drop, in place, every kept per-chat entry whose chat is not in the server's `listed` rows,
 * except the open chat's (`keep`). A deleted chat's flag would otherwise stay forever: no
 * event of that chat can come to end it.
 */
export function dropUnlisted(kept: Record<string, unknown>, listed: ReadonlyArray<{ id: string }>,
                             keep: string | null | undefined): void {
    const ids = new Set(listed.map(row => row.id));
    for (const id of Object.keys(kept)) {
        if (id !== keep && !ids.has(id)) delete kept[id];
    }
}

/** How close to the local send a kept prompt has to be to count as the one just sent. */
export const LOCAL_PROMPT_SLACK_MS = 2000;

/**
 * Which kept row of an active chat may stand next to the server's transcript: the browser's
 * own system log lines, which the server never sends, and the person's own prompt sent in
 * this tab moments ago when the server's answer was computed before that chat frame reached
 * it (the enqueue race; the server sends the prompt in every later answer). A kept tool card,
 * assistant bubble or older prompt is not re-added: the server sends the running turn's
 * prompt and the replay its cards and its streamed text, so a kept copy could only be stale.
 */
export function keepCachedOrphan(msg: { role: string; content?: unknown; timestamp?: number },
                                 serverMsgs: { role: string; content?: unknown }[] = [],
                                 lastLocalSendMs = 0,
                                 keptMsgs: { role: string; content?: unknown }[] = [msg]): boolean {
    if (msg.role === 'system') return true;
    if (msg.role !== 'user' || !(lastLocalSendMs > 0)) return false;
    if ((msg.timestamp ?? 0) < lastLocalSendMs - LOCAL_PROMPT_SLACK_MS) return false;
    // By occurrence, not by text: the same words sent twice are two prompts. The server has the
    // first N of them (it stores in order), so the kept one counts only when it is past those
    // N; an earlier one the server has stored is not an orphan.
    const same = (m: { role: string; content?: unknown }) => m.role === 'user' && m.content === msg.content;
    const equals = keptMsgs.filter(same);
    const position = equals.indexOf(msg);
    const stored = serverMsgs.filter(same).length;
    return position < 0 ? equals.length > stored : position >= stored;
}

/** What a replay asks of the page around the events themselves. */
export type ReplayPlan = {
    /** It carries the server's picture of a worker: the kept window is replaced by it. */
    workerEvents: boolean;
    /** The worker's last word was idle or error: its window stays closed. */
    finishedWorker: boolean;
    /** A workflow finished while the chat was not on screen: its panel stays closed. */
    workflowDone: boolean;
};

export const WORKER_EVENT = /^(subagent_|browser_)|_state$/;

/** Tools that open the specialist's window (the page's own test in its tool_update branch). */
const WORKER_TOOL = /(?:^|[^a-z])(librarian|research|document|coding|browser)_agent(?:$|[^a-z])/;

export function planReplay(events: { type?: unknown; presence?: unknown; subType?: unknown; name?: unknown }[]): ReplayPlan {
    const types = events.map(e => String(e?.type ?? ''));
    // The worker's last word, in the order things happened: a worker's own presence, or the
    // start of a specialist tool after it (a new worker that is running now).
    let last: string | undefined;
    for (const e of events) {
        if (e?.type === 'subagent_update' && e.presence) last = String(e.presence).trim().toLowerCase();
        else if (e?.type === 'tool_update' && e.subType === 'start'
                 && WORKER_TOOL.test(String(e.name ?? '').toLowerCase())) last = 'online';
    }
    return {
        workerEvents: types.some(t => WORKER_EVENT.test(t)),
        finishedWorker: last === 'idle' || last === 'error',
        workflowDone: types.includes('workflow_done'),
    };
}

/**
 * Whether the replay's finished workflow closes the workflow store's panel now: only when the
 * store holds a workflow of THIS chat (it is one store for every chat, and another chat's
 * running workflow must keep its panel and controls).
 */
export function closesOwnWorkflow(plan: ReplayPlan, storeWorkflowSessionId: string | null | undefined,
                                  chatId: string): boolean {
    return plan.workflowDone && !!storeWorkflowSessionId && storeWorkflowSessionId === chatId;
}

type Timers = { set: (fn: () => void, ms: number) => unknown; clear: (handle: unknown) => void };

/**
 * A running chat's transcript, held until its live_replay arrives, so both are drawn in one
 * go: drawn alone, the transcript would replace the kept picture without the running reply
 * for a frame (the blink). A replay that does not come within `ms` still lets it through.
 */
export class LiveHistoryHold<M> {
    private held: { sessionId: string; messages: M[]; handle: unknown } | null = null;

    constructor(private readonly ms: number,
                private readonly timers: Timers = {
                    set: (fn, ms) => setTimeout(fn, ms),
                    clear: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
                }) {}

    hold(sessionId: string, messages: M[], onTimeout: () => void): void {
        if (this.held) this.timers.clear(this.held.handle);
        this.held = { sessionId, messages, handle: this.timers.set(onTimeout, this.ms) };
    }

    /** The held transcript of this chat (any chat when none is named), released. */
    take(sessionId?: string): M[] | undefined {
        const held = this.held;
        if (!held || (sessionId && held.sessionId !== sessionId)) return undefined;
        this.timers.clear(held.handle);
        this.held = null;
        return held.messages;
    }
}

/** What the person had typed (and attached) in a chat, kept while they look at another. */
export type ComposerDraft<S = unknown> = {
    text: string;
    images: { id: string; url: string; name: string }[];
    selections: S[];
};

export const MAX_COMPOSER_DRAFTS = 20;

/**
 * The composer per chat, in memory only (never browser storage: it can hold anything the
 * person typed). At most `MAX_COMPOSER_DRAFTS` chats; the chat left longest ago goes first.
 * An empty draft is not kept.
 */
export class ComposerDrafts<S = unknown> {
    private drafts = new Map<string, ComposerDraft<S>>();

    constructor(private readonly max: number = MAX_COMPOSER_DRAFTS) {}

    save(chatId: string | null | undefined, draft: ComposerDraft<S>): void {
        if (!chatId) return;
        this.drafts.delete(chatId);
        if (!draft.text && draft.images.length === 0 && draft.selections.length === 0) return;
        this.drafts.set(chatId, draft);
        while (this.drafts.size > this.max) {
            const oldest = this.drafts.keys().next().value as string;
            this.drafts.delete(oldest);
        }
    }

    /** The chat's draft, removed from the store (it is in the composer again), or an empty one. */
    take(chatId: string | null | undefined): ComposerDraft<S> {
        const empty: ComposerDraft<S> = { text: '', images: [], selections: [] };
        if (!chatId) return empty;
        const draft = this.drafts.get(chatId);
        this.drafts.delete(chatId);
        return draft ?? empty;
    }

    get size(): number {
        return this.drafts.size;
    }
}

/** What the person is looking at: a chat, and a room shown over it (or none). */
export type OpenView = { chatId: string | null; roomId: string | null };

export function sameView(a: OpenView | null | undefined, b: OpenView | null | undefined): boolean {
    return !!a && !!b && a.chatId === b.chatId && a.roomId === b.roomId;
}

/**
 * Where a dictated text goes when its transcript arrives, judged against the view it was
 * spoken in. A room can hold other accounts, and the transcript can arrive many seconds
 * after the recording ended, so only an unchanged view sends it on its own.
 * - `send`: same chat and same room; into the box, and sent after the pause.
 * - `box`: same chat, but a room was opened or closed meanwhile (or the origin is not
 *   known); into the box the person now sees, never sent without their press.
 * - `draft`: another chat is open; into the kept draft of the chat it was spoken in.
 * - `drop`: another chat is open and the dictation began where no chat existed yet;
 *   there is no place of its own to keep it.
 */
export function dictationLanding(origin: OpenView | null | undefined, here: OpenView): 'send' | 'box' | 'draft' | 'drop' {
    if (!origin) return 'box';
    if (origin.chatId !== here.chatId) return origin.chatId ? 'draft' : 'drop';
    return origin.roomId === here.roomId ? 'send' : 'box';
}
