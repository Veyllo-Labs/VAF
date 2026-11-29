'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useState, useRef, Fragment, Suspense } from 'react';
import { createPortal } from 'react-dom';
import { useRouter, useSearchParams } from 'next/navigation';
import { useFormatter, useTranslations } from 'next-intl';
import { toWav16k } from '@/lib/wav';
import {
    Send, Menu, Plus, MessageSquare, Brain, Bot, ChevronLeft, User, Trash2, Edit2, Paperclip,
    Activity, GitBranch, Workflow, CheckCircle2, ShieldAlert, ShieldCheck, Loader2,
    Settings, Mic, MicOff, Check, ChevronRight, Zap, Volume2, Square, Wrench, FileText, Calendar, ScrollText, AlarmClock, Terminal, Inbox,
    Folder, FolderOpen, FolderPlus, Download, Upload, RefreshCw, ArrowLeft, Info, Search, X, Users, UserMinus,
    Lock, Unlock, Globe, Code2, MousePointer2, Microscope, PenLine, BookOpen,
    Copy, RotateCcw, Smartphone, FileSpreadsheet,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { cn, getApiBase, getWsBase } from '@/lib/utils';
import Skeleton, { SkeletonBar, SkeletonRows } from '@/components/ui/Skeleton';
import { useEscapeLayer } from '@/hooks/useEscapeLayer';
import { useIsMobile } from '@/hooks/useIsMobile';
import { copyText } from '@/lib/clipboard';
import { downloadText } from '@/lib/download';
import { type NativeDocxDocument, flattenNativeDocxText, replaceTextInNativeDocx } from '@/lib/docxNative';
import type { EditorFileInfo } from '@/lib/editorFile';
import { cacheChat, purgeLegacySessionCache } from '@/lib/sessionCache';
import { connectAccount, markMissingBaselineReload, MISSING_BASELINE_RELOAD_KEY } from '@/lib/socketAccount';
import { historyMessage, entryActivity, keepCachedOrphan, ComposerDrafts, LiveHistoryHold, planReplay, closesOwnWorkflow } from '@/components/chat/liveView';
import { anchoredScrollTop, anchorKey, pickAnchor, resolveAnchor, type ChatAnchor, type ChatAnchorRow } from '@/components/chat/chatAnchor';
import SettingsModal, { type SettingsModalProps } from '@/components/SettingsModal';
import { AgentAvatar, SPECIALIST_SKIN, SUBAGENT_ACCENT, type AvatarMode, type SubAgentKind } from '@/components/AgentAvatar';
import { VoiceEnrollmentCall } from '@/components/VoiceEnrollmentCall';
import { VoiceCallLayer } from '@/components/VoiceCallLayer';
import { VoiceCallBar } from '@/components/VoiceCallBar';
import { useVoiceCallStore } from '@/lib/voiceCallStore';
import { TurnActionsTimeline, type TimelineAction } from '@/components/TurnActionsTimeline';
import AutomationCalendarModal from '@/components/AutomationCalendarModal';
import InboxWindow from '@/components/inbox/InboxWindow';
import { TurnDrafts, UnplacedDrafts, isWaitingDraft, type HeldSendRow } from '@/components/outbox/HeldSendCard';
import { useChatDrafts } from '@/components/outbox/useChatDrafts';
import {
    APP_ROOM_ID, APP_ROOM_TITLE, ROOM_SEND_IDLE, beginSend, clearAfterSend, confirmAfterGiveUp, deliveryOf, emptyKey,
    afterAnswer, afterRefusal, boxAfterRefusal, goToTakenLine, liveWrites, nextExpiryIn, refusalNotice, hintHandle, isAppRoom, lateEffect, lateLine, lineTextKey, newLineId, placeholderKey, refusalKey, roomOpenCommand, roomStillListed, sendWithTimeout,
    showUnreadDot, toKey, type RoomSend, type RoomWrite,
} from '@/components/chat/appRoom';
import { draftRefOf, isDraftTurnEnd, DRAFT_WAKE_PREFIX, CONFIRM_WAKE_PREFIX } from '@/components/outbox/draftRefs';
import AskChoices from '@/components/chat/AskChoices';
import { asksOf, withoutOptions } from '@/components/chat/askContract';
import { bodyAndSay, placeRoundUpdate, removeRoundBubble } from '@/components/chat/turnRounds';
import { splitTurnFiles, stepShots, stepToolIds, type FileChip } from '@/components/chat/workingShots';
import { ShotStrip } from '@/components/chat/ShotStrip';
import type { SettingsChatJump } from '@/components/SettingsModal';
import CreateAutomationPopup, { type CreateAutomationPayload, type EditAutomationTask } from '@/components/CreateAutomationPopup';
import NotificationsModal, { type NotificationItem } from '@/components/NotificationsModal';
import AnnouncementModal from '@/components/AnnouncementModal';
import { formatVersion } from '@/lib/version';
import { decideAnnouncement, acknowledgedVersion, latestEntry, type AnnouncementKind } from '@/lib/changelog';
import SubAgentWindow from '@/components/SubAgentWindow';
import DocumentEditor from '@/components/DocumentEditor';
import DocumentViewer, { CHIP_BG_CLASSES, type InsertedSelectionRange } from '@/components/DocumentViewer';
import CodeViewer, { isCodeFile, isTextFile } from '@/components/CodeViewer';
import HtmlViewer, { isHtmlFile } from '@/components/HtmlViewer';
import SpreadsheetViewer, { isSpreadsheetFile } from '@/components/SpreadsheetViewer';
import ImageViewer, { isImageFile, type ImageMark } from '@/components/ImageViewer';
import { ToolMessage } from '@/components/ToolMessage';
import VAFWorkflowRuntime from '@/components/workflows/VAFWorkflowRuntime';
import CopyOnRightClick from '@/components/CopyOnRightClick';
import BrowserLiveTile from '@/components/BrowserLiveTile';
import type { VAFWorkflow } from '@/components/workflows/stores/workflowStore';
import { useWorkflowStore, forgetWorkflowState } from '@/components/workflows/stores/workflowStore';
import { WorkflowChatElement } from '@/components/workflows/WorkflowChatElement';
import { Markdown } from '@/components/Markdown';

// Types
type Message = {
    role: 'user' | 'assistant' | 'system' | 'tool' | 'workflow';
    content: string; // For tools: this is the result
    timestamp: number;
    /** System-activity / wake-up kind (e.g. "timer") — rendered in the left-side wake area, not a normal bubble. */
    kind?: string;
    /** Attachments shown on user messages (name + mimeType only; data not stored) */
    files?: { name: string; mimeType: string }[];
    /** Inline images attached to user message — stored as data URIs for display */
    images?: { url: string; name: string }[];
    /** Document Viewer was open when this message was sent; list of document names (for indicator under bubble) */
    sidebarDocs?: string[];
    // Extra fields for tools
    toolId?: string;
    toolName?: string;
    toolStatus?: 'running' | 'completed' | 'error' | 'unknown';
    toolArgs?: any;
    toolStartTime?: number;
    toolEndTime?: number;
    // Extra fields for workflows
    workflowId?: string;
    workflowName?: string;
    initialSteps?: number;
    /** Files created by a coding agent - shown as blue download chips inside this bubble.
     *  `purpose`/`toolId` come from `file_created`: a check picture shows in its step
     *  (components/chat/workingShots.ts), not as a chip. */
    downloadFiles?: FileChip[];
    /**
     * Which exchange produced this message (backend `turnId`). File events carry
     * the same id, which is how a created file finds the answer it belongs to.
     * Restored from history for answers stored with their turn id; absent on older
     * answers and on proactive messages, which belong to no turn.
     */
    turnId?: string;
    /**
     * Which generation round of its turn this bubble shows (`agent_message_update.round`,
     * `history_update`): each round of a turn is its own bubble, placed by this number
     * (components/chat/turnRounds.ts). Absent on lanes that stream one bubble per turn.
     */
    round?: number;
    /** The round passed the final-answer path: its text belongs to the answer below the rail. */
    roundAnswer?: boolean;
    /** Code Viewer was open when sent — shown as chip; content is NOT stored here */
    codeViewerFile?: { name: string; path: string; ext: string; lineCount: number };
};

/**
 * Which message a created file belongs to.
 *
 * With a `turnId` this is an ADDRESS, not a guess: the last assistant message of
 * that exchange, or `undefined` while that exchange has produced no message yet
 * (the chip then waits in `createdFiles` until it has). Files are announced from
 * inside a tool call, so "not yet" is the normal case, and the old rule - the
 * newest assistant message that happens to exist - resolved to the PREVIOUS
 * turn's answer for the whole tool phase.
 *
 * Without a `turnId` the old rule is kept deliberately: messages from before this
 * change, and anything emitted outside a turn, have no address, and showing such
 * a file on the newest answer beats not showing it at all.
 */
/** How long a running chat's transcript waits for its live_replay (see liveHistoryRef). */
const LIVE_HISTORY_HOLD_MS = 1500;
/** How long a chat that came back at its bottom follows its own growth (bottomPinUntilRef). */
const BOTTOM_PIN_MS = 1500;

const chipTargetIndex = (msgs: Message[], turnId?: string): number | undefined => {
    for (let i = msgs.length - 1; i >= 0; i--) {
        if (msgs[i].role !== 'assistant') continue;
        if (!turnId || msgs[i].turnId === turnId) return i;
    }
    return undefined;
};

/**
 * Add chips to message `idx`, skipping paths already shown for the SAME turn -
 * the same file used to be attached twice, once by each writer, and a turn can
 * own several assistant messages, so "already on this message" is not enough.
 * The scope is the turn and not the whole chat on purpose: a file written again
 * in a later exchange (the agent updating one report) is a new result and has
 * to appear on that answer too.
 */
const withChips = (msgs: Message[], idx: number,
                   chips: FileChip[]): Message[] => {
    const turnId = msgs[idx]?.turnId;
    const scope = msgs.filter((m, i) => i === idx || (!!turnId && m.turnId === turnId));
    const shown = new Set(scope.flatMap(m => (m.downloadFiles || []).map(f => f.path)));
    // purpose and toolId travel with the chip: they decide whether it is drawn as an
    // attachment or as a check picture inside its step.
    const toAdd = chips.filter(c => !shown.has(c.path))
        .map(c => ({ path: c.path, name: c.name, purpose: c.purpose, toolId: c.toolId }));
    if (toAdd.length === 0) return msgs;
    const out = [...msgs];
    out[idx] = { ...out[idx], downloadFiles: [...(out[idx].downloadFiles || []), ...toAdd] };
    return out;
};

type Session = {
    id: string;
    title: string;
    messageCount?: number;
    /** Thinking-mode run shown in chat list with brain icon */
    source?: 'thinking';
    /** 'room' rows are agent rooms, 'app_room' the Veyllo App room; neither is a
     *  conversation - see isRoom() and isAppRoom() below. */
    kind?: 'chat' | 'room' | 'app_room';
    /** The Veyllo App room's state (vaf/core/app_link/room.py `state`). */
    appRoom?: AppRoomState;
    roomId?: string;
    roomKind?: string;
    role?: string;
    unread?: number;
    members?: number;
    closed?: boolean;
    /** The row is a DOOR, not a room: this account was invited and has not
     *  answered. Clicking it opens the accept/decline card, never a transcript. */
    invited?: boolean;
    invitedBy?: string;
    invitationId?: string;
    /** Unix seconds. */
    expiresAt?: number;
};

/**
 * A room shares the sidebar with conversations and shares nothing else.
 *
 * It must never reach load_session or delete_session: the backend refuses both, and
 * the reason it refuses is that saving a room as a session would rewrite an entire
 * message list that has N writers. The three places that pick a session on their own
 * (first load, after a delete, after the list changes) all filter through here.
 */
const isRoom = (s: Session) => s.kind === 'room';
// The Veyllo App room (pinned first while a Veyllo App is paired; its id names no session
// either, so it stays out of every self-pick, like a room): its rules are plain functions in
// web/components/chat/appRoom.ts, which a node test runs.
type AppRoomState = {
    devices?: number; connected?: boolean; canWrite?: boolean;
    /** Why a line to the app's agent cannot be written: channel_off, no_device,
     *  not_connected_yet, needs_newer_app; empty when it can. */
    reason?: string;
    agentName?: string;
    /** The one word after "@" that always reaches the VAF agent. */
    handle?: string;
    /** The two sessions behind the room, for the drafts waiting in them. */
    sessions?: string[];
};
/** A chat's name as a person should read it. Nothing server-side writes `.json`
 *  into a name any more, but old records carry it, and three places stripped it
 *  by hand - two of them calling .replace() straight on a title the payload
 *  types as possibly absent. */
const chatLabel = (title?: string | null) => (title || '').replace('.json', '');
const conversationsOnly = (list: Session[]) => list.filter(s => !isRoom(s) && !isAppRoom(s));

type RoomMessage = {
    id: string; peer: string; label: string; role: string;
    kind: string; text: string; ts?: number; lamport?: number;
    to?: { peer?: string; role?: string; room?: boolean };
    /** The message this one answers or reacts to. A reaction is drawn under it. */
    reply_to?: string;
    /** Files in the room's shared folder this message points at. A reference,
     *  never the bytes - the folder holds those, and the chip opens it. */
    files?: Array<{ path: string; size?: number }>;
    /** The Veyllo App room: the addressee's name, and how far a line to the app's agent
     *  got (delivered, waiting, not_delivered). */
    toLabel?: string;
    /** The Veyllo App room: the id the page chose for one of the person's own lines. */
    msg?: string;
    state?: string;
    /** Why a line was not delivered, and the device a line went to. */
    reason?: string;
    device?: string;
    /** How a task ended, or `turn_failed`: the view words it (appRoom.ts `lineTextKey`). */
    code?: string;
    seconds?: number;
    /** A question whose turn runs or waits; the runner stores it with the answer. */
    pending?: boolean;
    /** A line to the app's agent the person already sent again. */
    resent?: boolean;
    /** What a reader may conclude about who wrote this: "unsigned" (nobody claimed,
     *  the ordinary case), "valid", "foreign_key", "invalid" or "unreadable". The
     *  verdict, never the signature - the browser has no use for key material. */
    verdict?: string;
};

type RoomView = {
    id: string; roomId: string; title: string; roomKind?: string;
    /** Set for the Veyllo App room (roomKind 'veyllo_app'). */
    appRoom?: AppRoomState;
    role?: string; closed?: boolean; members?: number; me?: string;
    canManage?: boolean;
    /** Whether the viewer may bring another ACCOUNT in - the room's rule (host or
     *  leader), answered by the server so the panel never offers a tab the room
     *  would refuse. */
    canInvite?: boolean;
    /** Opened to other accounts: every member reads everything said here. */
    shared?: boolean;
    /** Set when the viewer is INVITED and not in: the payload then carries no
     *  messages, and the view draws the door instead of the transcript. */
    invited?: { by: string; expiresAt: number; invitationId: string };
    /** Every invitation this room handed out - accounts and agents in one list -
     *  and what became of each. Refreshed by the 3s poll like everything else. */
    invitations?: Array<{ id: string; kind: string; display: string; status: string;
        invitedBy: string; mintedAt: number; expiresAt: number;
        decidedAt?: number | null; acceptedAs?: string }>;
    /** Who is composing, and only actually composing: 'turn' = our agent's room
     *  turn is running right now, 'keys' = a human is pressing keys in their
     *  input box. Merely READING paints nobody as typing any more - that signal
     *  arrives as readPositions instead. The 3s poll refreshes and expires this. */
    typing?: Array<{ peer: string; label: string; kind?: string }>;
    /** Read receipts: each other member's read position as facts. The view stacks
     *  a reader's face under the last message whose lamport their cursor covers.
     *  Remote wire peers keep their position on their own machine and never
     *  appear here - the documented protocol boundary. */
    readPositions?: Array<{ peer: string; label: string; readTo: number; readAt?: number }>;
    /** The viewer's own AGENT in this room, drawn with the living agent avatar
     *  instead of initials. A foreign agent never gets it: an agent that is not
     *  ours is a full agent of its own, never a second face of ours. */
    agentPeer?: string;
    /** The task board, derived server-side from directives and report chains
     *  (Room.tasks). Open work first; refreshed by the 3s room poll. */
    votes?: Array<{ id: string; question: string; options: string[]; askedBy: string;
        tally: Record<string, number>; voted: number; waitingFor: string[];
        closed: boolean; mine: string; ballots: Array<{ label: string; choice: string }>;
        /** When the room stops waiting, as an epoch second. The countdown runs off
         *  this rather than off a seconds-left the server recomputes each poll, so
         *  it ticks smoothly and cannot drift from the deadline the room acts on. */
        deadline?: number;
        /** Everybody the room was waiting for has answered - it ends now, without
         *  waiting out a clock everybody has already beaten. */
        everyoneVoted?: boolean }>;
    mission?: string;
    tasks?: Array<{ id: string; title: string; status: string; requester: string;
        progress?: { done?: number; total?: number; step?: string } | null;
        assignee: string; reports: number; ts?: number;
        /** Nothing reported about it for hours. NOT finished - nobody said that - but
         *  not work in progress either. A board that counts these as running fills up
         *  with entries nobody is doing. */
        quiet?: boolean;
        /** Seconds since the last report, so a surface can say how long. */
        silentFor?: number }>;
    /** How far the viewer's agent may act on this room (observe/assist/autonomous).
     *  The user's standing decision; set from the member panel. */
    agentMode?: string;
    /** The sub-agents the viewer's agent is running right now (the chat's
     *  TasksLine list, hard-scoped to the viewer). Foreign members' workers run
     *  on their machines and are invisible here by design. */
    agentWorkers?: Array<{ type: string; status: string; task: string; started?: string;
        done?: number | null; total?: number | null }>;
    /** Unix seconds, from the manifest. */
    createdAt?: number;
    topic?: string;
    members_list?: Array<{
        peer: string; label: string; role: string;
        /** What this role may emit, read off the table that enforces it. */
        can?: string[];
        /** Unix seconds of the last check-in. Zero when none was ever recorded, which
         *  is the normal state for a room nobody keeps a socket on. */
        lease?: number;
        /** The room's own host handles: no remove button is offered for them. */
        protected?: boolean;
        /** Self-description from the join. Shown as self-description, never read as
         *  permission - a card that named a role would change nothing. */
        card?: { kind?: string; skills?: string; model?: string };
        /** Lease lapsed. Stale, never gone: a sleeping laptop is not a departure. */
        stale?: boolean;
        /** "human", "agent", or "unknown". DERIVED by the room from the account each
         *  handle was built from - never a claim the member wrote about itself. A guest
         *  that arrived on an invitation named no account and stays unknown rather than
         *  being guessed at. */
        kind?: string;
        /** The other half of this household, when the room can prove one. */
        partner?: string;
        partnerLabel?: string;
    }>;
};

type SessionEditorDocumentState = {
    isOpen: boolean;
    filePath: string;
    title: string;
    content?: string;
    docxModel?: NativeDocxDocument | null;
    /** The file as the editor loaded it (revision, loss report, edit copy): web/lib/editorFile.ts. */
    fileInfo?: EditorFileInfo | null;
    /** The draft has unsaved changes: an agent rewrite of the file then keeps it and says so. */
    dirty?: boolean;
    externalChange?: boolean;
    /** Bumped to load the file afresh (the agent rewrote it and nothing was unsaved). */
    loadNonce?: number;
    /** Another file the agent opened while the draft had unsaved changes: offered, not forced. */
    pendingFile?: { path: string; title: string } | null;
};

/** Replace plain-text range [start, end] in HTML with newText; returns new HTML. */
function replaceTextInHtml(html: string, start: number, end: number, newText: string): string {
    const wrap = `<div id="__replaceRoot">${html}</div>`;
    const doc = new DOMParser().parseFromString(wrap, 'text/html');
    const root = doc.getElementById('__replaceRoot');
    if (!root) return html;
    const textNodes: { node: Text; nodeStart: number; nodeEnd: number }[] = [];
    let offset = 0;
    const walk = (node: Node) => {
        if (node.nodeType === Node.TEXT_NODE) {
            const len = (node.textContent || '').length;
            textNodes.push({ node: node as Text, nodeStart: offset, nodeEnd: offset + len });
            offset += len;
        } else {
            node.childNodes.forEach(walk);
        }
    };
    root.childNodes.forEach(walk);
    let first = true;
    for (const { node, nodeStart, nodeEnd } of textNodes) {
        const overlapStart = Math.max(0, start - nodeStart);
        const overlapEnd = Math.min(nodeEnd - nodeStart, end - nodeStart);
        if (overlapStart >= overlapEnd) continue;
        const overlapLen = overlapEnd - overlapStart;
        const replaceWith = first ? newText : '';
        first = false;
        node.replaceData(overlapStart, overlapLen, replaceWith);
    }
    return root.innerHTML;
}

/**
 * Convert audio Blob (webm/opus) to WAV format for better Whisper compatibility.
 * Uses Web Audio API to decode and re-encode as 16-bit PCM WAV.
 */

/** Same calendar day (local date)? */
function isSameDay(ts1: number, ts2: number): boolean {
    const d1 = new Date(ts1);
    const d2 = new Date(ts2);
    return d1.getFullYear() === d2.getFullYear() && d1.getMonth() === d2.getMonth() && d1.getDate() === d2.getDate();
}

function formatDayLabel(ts: number): string {
    return new Date(ts).toLocaleDateString('en-US', { day: 'numeric', month: 'long', year: 'numeric' });
}

/** Short message time (Messenger-style): today shows only time, yesterday/older shows date.
 * Uses user's time_format from Settings (24h or 12h) when provided. */
function formatMessageTime(ts: number, timeFormat?: '24h' | '12h'): string {
    const d = new Date(ts);
    const now = new Date();
    const today = now.getDate() === d.getDate() && now.getMonth() === d.getMonth() && now.getFullYear() === d.getFullYear();
    const yesterday = new Date(now);
    yesterday.setDate(yesterday.getDate() - 1);
    const isYesterday = yesterday.getDate() === d.getDate() && yesterday.getMonth() === d.getMonth() && yesterday.getFullYear() === d.getFullYear();
    const hour12 = timeFormat === '24h' ? false : timeFormat === '12h' ? true : undefined;
    const timeOpts: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit' };
    if (hour12 !== undefined) timeOpts.hour12 = hour12;
    const time = d.toLocaleTimeString('en-US', timeOpts);
    if (today) return time;
    if (isYesterday) return `Yesterday ${time}`;
    if (d.getFullYear() === now.getFullYear()) return `${d.toLocaleDateString('en-US', { weekday: 'short' })} ${time}`;
    return d.toLocaleDateString('en-US', { day: 'numeric', month: 'short' }) + ' ' + time;
}

/** File name for a saved reply. Derived from the reply's own time, not from the
 * chat title: a title is free text a person wrote, so it carries spaces, slashes
 * and names that do not belong in a file name on someone else's disk. */
function replyFileName(ts: number): string {
    const d = new Date(ts);
    const p = (n: number) => String(n).padStart(2, '0');
    return `vaf-reply-${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}.md`;
}

/** The rename field, in one place. It stood twice byte-identically, in the room
 *  row and in the chat row, and the header is the third caller. Enter commits,
 *  Escape discards, leaving the field commits, and a click inside must not reach
 *  the row underneath. Module level on purpose: declared inside the page body it
 *  would be a new component type on every render, remount, and drop the caret
 *  mid-word. */
function RenameInput({ value, onChange, onCommit, onCancel, className }: {
    value: string;
    onChange: (v: string) => void;
    onCommit: () => void;
    onCancel: () => void;
    className?: string;
}) {
    return (
        <input
            autoFocus
            className={cn("w-full text-xs border-b border-gray-500 focus:outline-none bg-transparent", className)}
            value={value}
            onChange={e => onChange(e.target.value)}
            onKeyDown={e => {
                if (e.key === 'Enter') onCommit();
                if (e.key === 'Escape') onCancel();
            }}
            onBlur={onCommit}
            onClick={e => e.stopPropagation()}
        />
    );
}

/** Day separator in chat: date at top (end) and bottom (continuation). */
function DaySeparator({ endDate, startDate }: { endDate: number; startDate: number }) {
    const t = useTranslations('main');
    return (
        <div className="flex flex-col items-stretch py-4">
            <div className="text-right text-xs text-gray-400 pr-1" title={t('chatEndedOnThisDay')}>{formatDayLabel(endDate)}</div>
            <div className="border-t border-gray-200 my-1" aria-hidden />
            <div className="text-right text-xs text-gray-400 pr-1" title={t('continuedOnThisDay')}>{formatDayLabel(startDate)}</div>
        </div>
    );
}

/** Strip backend "--- FILE: name ---\n...\n----------------" blocks from message content for display. Returns cleaned text and parsed file names (for chips when msg.files is missing after reload). */
function stripAttachmentBlocks(content: string): { text: string; fileNames: string[] } {
    if (!content || !content.includes('--- FILE:')) return { text: content, fileNames: [] };
    const fileNames: string[] = [];
    const re = /\n\n--- FILE: ([^\n]+) ---\n[\s\S]*?\n----------------\n?/g;
    let match: RegExpExecArray | null;
    while ((match = re.exec(content)) !== null) fileNames.push(match[1].trim());
    const text = content.replace(re, '').trim();
    return { text, fileNames };
}

/** Strip OpenAI tool_calls JSON blocks from message content for display */
function stripToolCallsJSON(content: string): string {
    if (!content) return content;

    // Match JSON blocks: {"tool_calls": [...]} or malformed {"tool_calls": } or {"tool_calls":}
    // Handles empty, empty array, and populated array variants
    const toolCallsPattern = /\{"tool_calls":\s*(?:\[[\s\S]*?\]\s*)?\}/g;

    return content.replace(toolCallsPattern, '').trim();
}

/** Extract file paths from text (Windows and Unix paths with common extensions) */
function extractFilePaths(text: string): { path: string; start: number; end: number }[] {
    const results: { path: string; start: number; end: number }[] = [];
    // Match Windows paths (C:\...) and Unix paths (/...) with common file extensions
    const pathRegex = /(?:[A-Za-z]:\\[^\s<>"'`\n]+\.(?:html?|pdf|docx?|txt|md|json|csv|xlsx?|png|jpg|jpeg|gif|svg|mp[34]|wav))|(?:\/[^\s<>"'`\n]+\.(?:html?|pdf|docx?|txt|md|json|csv|xlsx?|png|jpg|jpeg|gif|svg|mp[34]|wav))/gi;
    let match;
    while ((match = pathRegex.exec(text)) !== null) {
        results.push({ path: match[0], start: match.index, end: match.index + match[0].length });
    }
    return results;
}

// Helper to parse and merge thinking blocks
// Returns: { thought, answer, isThinkingComplete }
const parseThinkBlocks = (content: string): { thought: string | null; answer: string; isThinkingComplete: boolean } => {
    if (!content) return { thought: null, answer: "", isThinkingComplete: true };

    // Clean Rich markup tags and "resposta" prefix
    let clean = content.replace(/[\[][\/]?\w+\s*\w+[\]]/g, '').replace(/^resposta\s*/i, '');

    // Normalize different thinking tag formats to <think>
    clean = clean.replace(/<thinking>/gi, '<think>').replace(/<\/thinking>/gi, '</think>');

    // Merge consecutive thinking blocks, and collapse doubled/nested tags. Weak local models
    // (e.g. Gemma) sometimes emit <think><think>... or repeated close tags; normalizing here keeps the
    // Thinking panel clean and stops a literal tag leaking into the answer. No-op for well-formed output.
    let merged = clean
        .replace(/<\/think>\s*<think>/gi, ' ')                // adjacent close->open: one block
        .replace(/<think>(?:\s*<think>)+/gi, '<think>')       // collapse doubled open tags
        .replace(/<\/think>(?:\s*<\/think>)+/gi, '</think>'); // collapse doubled close tags

    const openTag = "<think>";
    const closeTag = "</think>";
    const openIndex = merged.indexOf(openTag);

    // Method 1: Explicit <think> tags — ONLY when the reasoning LEADS the message.
    // If real answer text precedes the first <think>, the tag is something the agent
    // *mentioned* in its answer (e.g. explaining the tag format) — not a reasoning block.
    // In that case we must NOT pull it into the Thinking panel; leave it in the answer.
    const leadsMessage = openIndex !== -1 && merged.substring(0, openIndex).trim() === "";
    if (openIndex !== -1 && leadsMessage) {
        // Normally use the FIRST close after the open, so a later <think>...</think> the agent
        // mentions inside its answer is not swallowed into the Thinking panel. But weak models
        // sometimes quote a </think> mid-reasoning (e.g. quoting an earlier reply): then a STRAY
        // </think> (no matching open) remains in the answer region -> use the LAST </think> instead.
        let closeIndex = merged.indexOf(closeTag, openIndex + openTag.length);
        if (closeIndex !== -1) {
            const after = merged.substring(closeIndex + closeTag.length);
            const opens = (after.match(/<think>/gi) || []).length;
            const closes = (after.match(/<\/think>/gi) || []).length;
            if (closes > opens) closeIndex = merged.lastIndexOf(closeTag);  // stray close -> real close is the last
        }
        if (closeIndex !== -1) {
            // Complete leading thinking block
            const thought = merged.substring(openIndex + openTag.length, closeIndex).trim();
            const answer = (merged.substring(0, openIndex) + merged.substring(closeIndex + closeTag.length)).trim();
            // Safeguard: content inside think tags may be a user-facing answer (API models sometimes misuse tags)
            const looksLikeUserAnswer = /\b(was ich über dich weiß|hier die Übersicht|Das sind die Infos|Name:\s*[A-Z]|Standort:)/i.test(thought);
            if (answer.length < 50 && looksLikeUserAnswer) {
                return { thought: null, answer: thought, isThinkingComplete: true };
            }
            return { thought, answer, isThinkingComplete: true };
        } else {
            // Incomplete thinking - leading open tag, close not streamed yet
            const thought = merged.substring(openIndex + openTag.length).trim();
            const answer = merged.substring(0, openIndex).trim();
            return { thought, answer, isThinkingComplete: false };
        }
    }

    // Method 2: Heuristic detection of thinking patterns (VQ-1 style, no tags)
    // Look for reasoning paragraphs at the start that end with a clear transition.
    // NOTE: Do NOT include "Okay," / "Okay I" - they often start the actual answer in DE/EN (e.g. "Okay, hier die Übersicht")
    const thinkingIndicators = [
        'First, I', 'I called', 'I need to', 'I should', 'I will',
        'Now, I', 'Now I', 'Let me', 'The user',
        'I\'ll check', 'I\'ll use', 'I\'ll need'
    ];

    // Check if content starts with thinking pattern
    const startsWithThinking = thinkingIndicators.some(ind =>
        merged.trimStart().toLowerCase().startsWith(ind.toLowerCase())
    );

    if (startsWithThinking) {
        // Find where actual answer starts (usually after double newline + formatted content)
        // Look for: **Header**, bullet lists, or German response start
        const answerPatterns = [
            /\n\n\*\*[A-ZÄÖÜ]/,           // **Bold Header**
            /\n\n[A-ZÄÖÜ][a-zäöüß]+\s+ist\s/, // "Google ist..."
            /\n\n- [A-ZÄÖÜ]/,              // Bullet list
            /\n\n\d+\.\s+/,                // Numbered list
            /\n\nHallo[,!]/i,              // German greeting
            /\n\nDie\s+/,                  // German article start
            /\n\nDas\s+/,
            /\n\nDer\s+/,
        ];

        let splitIndex = -1;
        for (const pattern of answerPatterns) {
            const match = merged.match(pattern);
            if (match && match.index !== undefined) {
                if (splitIndex === -1 || match.index < splitIndex) {
                    splitIndex = match.index;
                }
            }
        }

        if (splitIndex > 50) { // Ensure we have meaningful thinking content
            const thought = merged.substring(0, splitIndex).trim();
            const answer = merged.substring(splitIndex).trim();
            return { thought, answer, isThinkingComplete: true };
        }
    }

    return { thought: null, answer: merged, isThinkingComplete: true };
};

// Wraps parseThinkBlocks and additionally extracts an <Action>...</Action> block.
// Returns: { thought, answer, action, isThinkingComplete }
const parseContent = (content: string): { thought: string | null; answer: string; action: string | null; isThinkingComplete: boolean; isActionComplete: boolean } => {
    const base = parseThinkBlocks(content);
    let answer = base.answer;
    let isThinkingComplete = base.isThinkingComplete;
    let isActionComplete = true;
    const thoughts: string[] = base.thought ? [base.thought] : [];
    const actions: string[] = [];

    // Pull EVERY complete <think>...</think> block out of the answer (the model may emit a
    // second one after it already started answering). Prose around them stays as the answer —
    // raw tags must NEVER appear in the answer bubble. Non-greedy => no swallowing.
    answer = answer.replace(/<think>([\s\S]*?)<\/think>/gi, (_m, inner) => {
        const t = String(inner).trim(); if (t) thoughts.push(t); return '';
    });
    // Pull EVERY complete <Action>...</Action> block, wherever it appears.
    answer = answer.replace(/<action>([\s\S]*?)<\/action>/gi, (_m, inner) => {
        const a = String(inner).trim(); if (a) actions.push(a); return '';
    });
    // Trailing unterminated tag (still streaming): take the remainder as that block.
    const tOpen = answer.search(/<think>/i);
    if (tOpen !== -1) {
        const t = answer.substring(tOpen).replace(/<think>/i, '').trim();
        if (t) thoughts.push(t);
        answer = answer.substring(0, tOpen);
        isThinkingComplete = false;
    }
    const aOpen = answer.search(/<action>/i);
    if (aOpen !== -1) {
        const a = answer.substring(aOpen).replace(/<action>/i, '').trim();
        if (a) actions.push(a);
        answer = answer.substring(0, aOpen);
        isActionComplete = false;
    }

    return {
        thought: thoughts.length ? thoughts.join('\n\n') : null,
        answer: answer.trim(),
        action: actions.length ? actions.join('\n\n') : null,
        isThinkingComplete,
        isActionComplete,
    };
};

/** Detect thinking-mode system prompt so we can hide it in the Web UI when viewing a thinking session. */
function isThinkingModePrompt(content: string): boolean {
    if (!content || typeof content !== 'string') return false;
    const c = content.trim();
    if (c.length < 200) return false;
    return (
        (c.includes('You are the main agent in **Thinking Mode**') || c.includes('You are the main agent in Thinking Mode')) &&
        (c.includes('act on their behalf') || c.includes('That concludes this pass'))
    );
}

// Sub-agent custom-view kind, derived from the tool name the moment the main agent CALLS the sub-agent —
// so the matching custom window opens immediately (in a loading state) instead of waiting for streamed data.
// Single source of truth for both detection and the immediate open.
const SUBAGENT_KIND_BY_TOOL: Array<[RegExp, SubAgentKind]> = [
    [/coding_agent/i, 'coder'],
    [/research_agent/i, 'research'],
    [/document_agent/i, 'document'],
    [/librarian_agent/i, 'librarian'],
    [/browser_agent/i, 'browser'],
];
function subAgentKindFromName(toolName: string): SubAgentKind | null {
    const n = String(toolName || '');
    for (const [re, kind] of SUBAGENT_KIND_BY_TOOL) if (re.test(n)) return kind;
    return null;
}

// A browser start the window is still waiting on (status 'starting', set by the globe).
// Every path on which its answer can no longer reach the window drops it - the socket
// closing, a chat switch, New Chat (the reply is addressed to the chat that was left) -
// or the window would spin forever.
function dropPendingBrowserStart<T extends { interactive: { status: string } | null }>(s: T): T {
    return s.interactive?.status === 'starting' ? { ...s, interactive: null } : s;
}

// The last of those paths: a start whose answer never comes (the server's handler died,
// the frame was lost) is dropped after this long. Longer than the server's own bounded
// waits on one start: a fresh per-user browser waits up to 30 s for DevTools plus 8 s for
// the stream, a start on the shared browser up to 30 s for DevTools plus 40 s for the
// verified profile wipe (VAF_BROWSER_CDP_WAIT_S, VAF_BROWSER_VNC_WAIT_S,
// verified_profile_wipe). The rare start that takes longer still (a per-user browser that
// fails its health check, then the shared one) loses only the spinner: the drop clears a
// status that is still 'starting' and nothing else, so a reply that lands later still
// opens the stream.
const BROWSER_START_TIMEOUT_MS = 90000;

// The hotbar's catalogue. The KINDS are not listed a second time here - they are
// taken from SUBAGENT_KIND_BY_TOOL above, so a sub-agent can never exist for the
// window and be missing from the hotbar (or the other way round). What this adds
// is the two things the registry has no opinion on: which tool call the pick
// stands for, and the trade symbol its avatar wears.
const SUBAGENT_TOOL_BY_KIND: Record<SubAgentKind, string> = {
    coder: 'coding_agent',
    research: 'research_agent',
    document: 'document_agent',
    librarian: 'librarian_agent',
    browser: 'browser_agent',
};
const SUBAGENT_TRADE_ICON: Record<SubAgentKind, LucideIcon> = {
    coder: Code2,          // </>
    research: Microscope,
    document: PenLine,
    librarian: BookOpen,
    browser: Globe,
};
const SUBAGENT_KINDS: SubAgentKind[] = SUBAGENT_KIND_BY_TOOL.map(([, kind]) => kind);
// The browser is NOT offered here: it already has a permanent seat in the rail
// (the globe), so listing it would let someone "add" a thing that is never
// absent and then wonder why removing it changes nothing.
const HOTBAR_KINDS: SubAgentKind[] = SUBAGENT_KINDS.filter(k => k !== 'browser');
// The hotbar's explanation card shows itself on the first visit and leaves again
// after this long; the countdown bar under it takes its duration from the SAME
// value (inline animation-duration), so the bar cannot promise a different
// moment than the timer keeps. Dismissing it by hand, or letting it run out,
// marks it seen; closing the whole palette early does not - a card nobody had
// the time to read is not a card that was read.
const HOTBAR_HELP_AUTO_MS = 10000;
const HOTBAR_HELP_SEEN_KEY = 'vaf_hotbar_help_seen';
// The rail's rhythm, in one place: the explainer drawing spaces its icons at
// 1.67x the globe's width, which is 33px for the real 20px globe. The rail runs
// left to right in the chat header, so this is a CELL WIDTH rather than an
// offset: every seat is one cell with its glyph centred, which makes centre to
// centre exactly 33 for every pair whatever the glyph's own size is, and retires
// the two hand-nudged offsets the icons needed while they shared a right edge.
const RAIL_STEP = 33;

// Parse [WORKFLOW_ASYNC:taskId:workflowId] Workflow 'Name' ... from assistant text for card display
// Hard cap on the in-memory `messages` array. During Live-Mode the agent streams
// System/Step/Router/Tool log entries continuously; without a cap `messages` grows
// unbounded over a multi-hour session and leaks the JS heap (RAM climbs to several GB).
// The chat only ever renders the last MSG_TURNS user-turns, and the full history lives
// in backend session storage, so trimming the tail is invisible to the user.
const MAX_LIVE_MESSAGES = 1500;
// Minimum time the running-tool avatar animation stays on screen, so fast tools (e.g. memory search)
// don't flash by before the animation is readable.
const TOOL_ANIM_MIN_MS = 1000;

const WORKFLOW_ASYNC_REGEX = /\[WORKFLOW_ASYNC:([^:]+):([^\]]+)\]\s*Workflow\s+'([^']+)'[^\n]*(?:\n\n)?([\s\S]*)/;
function parseWorkflowAsync(answer: string): { taskId: string; workflowId: string; name: string; rest: string } | null {
    const m = (answer || '').trim().match(WORKFLOW_ASYNC_REGEX);
    if (!m) return null;
    return { taskId: m[1], workflowId: m[2], name: m[3], rest: m[4].trim() };
}

/** Renders markdown in chat bubbles (headings, lists, bold, links, code). A link to a sandbox, host or Windows path goes to the file lane through the wrapper (web/components/Markdown.tsx); images follow the rule of web/lib/markdownImages.ts (only this server's file lane loads). User messages (dark): single line breaks are preserved as sent. */
const ChatMarkdown = ({ children, dark = false }: { children: string; dark?: boolean }) => {
    const text = dark ? children.replace(/\n/g, "  \n") : children;
    const linkClass = dark
        ? 'text-indigo-200 underline break-all hover:text-white'
        : 'text-gray-700 underline break-all hover:text-gray-900';
    return (
        <Markdown
            components={{
                a: ({ href, children: linkChildren }) => (
                    <a href={href} target="_blank" rel="noopener noreferrer" className={linkClass}>
                        {linkChildren}
                    </a>
                ),
                p: ({ children: pChildren }) => <p className="mb-2 last:mb-0">{pChildren}</p>,
                strong: ({ children: sChildren }) => <strong className="font-semibold">{sChildren}</strong>,
                ul: ({ children: ulChildren }) => <ul className="list-disc list-inside mb-2 space-y-0.5">{ulChildren}</ul>,
                ol: ({ children: olChildren }) => <ol className="list-decimal list-inside mb-2 space-y-0.5">{olChildren}</ol>,
                li: ({ children: liChildren }) => <li className="ml-0">{liChildren}</li>,
                h1: ({ children: c }) => <h1 className="text-lg font-bold mt-3 mb-1 first:mt-0">{c}</h1>,
                h2: ({ children: c }) => <h2 className="text-base font-bold mt-3 mb-1 first:mt-0">{c}</h2>,
                h3: ({ children: c }) => <h3 className="text-sm font-bold mt-2 mb-1 first:mt-0">{c}</h3>,
                h4: ({ children: c }) => <h4 className="text-sm font-semibold mt-2 mb-0.5 first:mt-0">{c}</h4>,
                h5: ({ children: c }) => <h5 className="text-sm font-semibold mt-1 mb-0.5 first:mt-0">{c}</h5>,
                h6: ({ children: c }) => <h6 className="text-sm font-medium mt-1 first:mt-0">{c}</h6>,
                code: ({ className, children: codeChildren }) => {
                    const isBlock = className?.includes('language-');
                    if (isBlock) {
                        const preClass = dark ? 'bg-gray-700 text-gray-200 rounded p-2 text-xs overflow-x-auto my-2' : 'bg-gray-100 text-gray-800 rounded p-2 text-xs overflow-x-auto my-2';
                        return <pre className={preClass}><code>{codeChildren}</code></pre>;
                    }
                    const codeClass = dark ? 'bg-gray-700 text-gray-200 px-1 rounded text-xs' : 'bg-gray-100 text-gray-800 px-1 rounded text-xs';
                    return <code className={codeClass}>{codeChildren}</code>;
                },
            }}
        >
            {text}
        </Markdown>
    );
};

// Component: Thinking Accordion
// Open while incomplete, auto-close when complete.
// Measured think durations live in a module-level cache keyed per assistant message, so the value
// survives the inline→timeline remount of the first thinking block (else it would lose its time).
const thinkDurationCache = new Map<string | number, number>();
const ThinkingDetails = ({ thought, isComplete = true, durationKey }: { thought: string; isComplete?: boolean; durationKey?: string | number }) => {
    const tMain = useTranslations('main');
    const format = useFormatter();
    const [isOpen, setIsOpen] = useState(!isComplete);
    const openedAtRef = useRef<number>(Date.now());
    const closeTimeoutRef = useRef<NodeJS.Timeout | null>(null);
    const scrollRef = useRef<HTMLDivElement | null>(null);
    const MIN_OPEN_MS = 800;
    const CLOSE_DELAY_MS = 400;
    // Measured think duration: captured once when streaming finishes (only when we saw it live,
    // so history-loaded turns, mounted already complete, show no bogus time).
    const startRef = useRef<number>(Date.now());
    const wasLiveRef = useRef<boolean>(!isComplete);
    const [durationSec, setDurationSec] = useState<number | null>(
        () => (durationKey != null ? thinkDurationCache.get(durationKey) ?? null : null)
    );

    // Auto-update when isComplete changes
    useEffect(() => {
        if (!isComplete) {
            if (closeTimeoutRef.current) {
                clearTimeout(closeTimeoutRef.current);
                closeTimeoutRef.current = null;
            }
            openedAtRef.current = Date.now();
            wasLiveRef.current = true;
            setIsOpen(true);
            return;
        }

        // streaming just finished: record how long the thinking ran (and cache it so the value
        // survives the remount when this block moves from inline into the grouped timeline)
        setDurationSec(prev => {
            if (prev !== null) return prev;
            if (wasLiveRef.current) {
                const sec = (Date.now() - startRef.current) / 1000;
                if (durationKey != null) thinkDurationCache.set(durationKey, sec);
                return sec;
            }
            return durationKey != null ? thinkDurationCache.get(durationKey) ?? null : null;
        });

        const elapsed = Date.now() - openedAtRef.current;
        const delay = Math.max(MIN_OPEN_MS - elapsed, 0) + CLOSE_DELAY_MS;
        if (closeTimeoutRef.current) {
            clearTimeout(closeTimeoutRef.current);
        }
        closeTimeoutRef.current = setTimeout(() => {
            setIsOpen(false);
            closeTimeoutRef.current = null;
        }, delay);
        return () => {
            if (closeTimeoutRef.current) {
                clearTimeout(closeTimeoutRef.current);
                closeTimeoutRef.current = null;
            }
        };
    }, [isComplete]);

    useEffect(() => {
        if (!isOpen || !scrollRef.current) return;
        scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }, [thought, isOpen]);

    if (!thought) return null;

    return (
        <div className={cn(
            "relative w-full max-w-[95%] overflow-hidden rounded-[13px] border bg-gradient-to-b from-[#fcfcfd] to-[#f8fafc] dark:from-[#1e1e1e] dark:to-[#1e1e1e] transition-colors",
            !isComplete ? "border-[#ede9fe] dark:border-[#2f2f2f]" : "border-gray-200"
        )}>
            {!isComplete && <span className="chat-shimmer-overlay" aria-hidden />}
            <button
                type="button"
                onClick={() => {
                    if (closeTimeoutRef.current) {
                        clearTimeout(closeTimeoutRef.current);
                        closeTimeoutRef.current = null;
                    }
                    const next = !isOpen;
                    if (next) {
                        openedAtRef.current = Date.now();
                    }
                    setIsOpen(next);
                }}
                className="relative flex w-full items-center gap-2 px-3 py-2 text-[12px] font-semibold text-[#3b3f4a] dark:text-gray-300 transition-colors hover:bg-black/[0.03] dark:hover:bg-white/[0.04]"
            >
                {!isComplete ? (
                    <>
                        <span>{tMain('thinkingLive')}</span>
                        <span className="chat-think-dots" style={{ color: '#7c3aed' }} aria-hidden><span /><span /><span /></span>
                    </>
                ) : (
                    <>
                        <span>{tMain('thinkingDone')}</span>
                        {durationSec !== null && (
                            <span className="rounded-full bg-violet-100 px-2 py-0.5 text-[11px] font-semibold text-violet-600">{tMain('durationSeconds', { seconds: format.number(durationSec, { minimumFractionDigits: 1, maximumFractionDigits: 1, useGrouping: false }) })}</span>
                        )}
                    </>
                )}
                <ChevronRight size={13} className={cn("ml-auto text-gray-400 transition-transform duration-300", isOpen && "rotate-90")} />
            </button>
            <div
                ref={scrollRef}
                className={cn(
                    "overflow-y-auto font-mono text-[12.5px] leading-relaxed text-slate-500 transition-all duration-300 ease-out",
                    isOpen ? "max-h-[400px] px-3.5 pb-3 pt-0 opacity-100" : "max-h-0 px-0 py-0 opacity-0"
                )}
            >
                {thought}
            </div>
        </div>
    );
};

// Component: Action Accordion, same collapse behaviour as ThinkingDetails, amber accent.
// Open while streaming, auto-collapses when the stream completes.
const ActionDetails = ({ action, isComplete = true }: { action: string; isComplete?: boolean }) => {
    const tMain = useTranslations('main');
    const [isOpen, setIsOpen] = useState(!isComplete);
    const openedAtRef = useRef<number>(Date.now());
    const closeTimeoutRef = useRef<NodeJS.Timeout | null>(null);
    const MIN_OPEN_MS = 800;
    const CLOSE_DELAY_MS = 400;

    useEffect(() => {
        if (!isComplete) {
            if (closeTimeoutRef.current) {
                clearTimeout(closeTimeoutRef.current);
                closeTimeoutRef.current = null;
            }
            openedAtRef.current = Date.now();
            setIsOpen(true);
            return;
        }
        const elapsed = Date.now() - openedAtRef.current;
        const delay = Math.max(MIN_OPEN_MS - elapsed, 0) + CLOSE_DELAY_MS;
        if (closeTimeoutRef.current) clearTimeout(closeTimeoutRef.current);
        closeTimeoutRef.current = setTimeout(() => {
            setIsOpen(false);
            closeTimeoutRef.current = null;
        }, delay);
        return () => {
            if (closeTimeoutRef.current) {
                clearTimeout(closeTimeoutRef.current);
                closeTimeoutRef.current = null;
            }
        };
    }, [isComplete]);

    if (!action) return null;

    return (
        <div className="mb-3 rounded-xl border border-amber-200 bg-amber-50/40 overflow-hidden w-full max-w-[95%] shadow-sm">
            <button
                type="button"
                onClick={() => {
                    if (closeTimeoutRef.current) {
                        clearTimeout(closeTimeoutRef.current);
                        closeTimeoutRef.current = null;
                    }
                    const next = !isOpen;
                    if (next) openedAtRef.current = Date.now();
                    setIsOpen(next);
                }}
                className="w-full px-4 py-2.5 flex items-center justify-between text-[11px] uppercase tracking-wide font-semibold text-amber-600 hover:bg-amber-100/50 transition-colors"
            >
                <span className="flex items-center gap-2">
                    {!isComplete ? (
                        <Loader2 size={14} className="animate-spin text-amber-600" />
                    ) : (
                        <Zap size={14} />
                    )}
                    {!isComplete ? tMain('actionLive') : tMain('actionDone')}
                </span>
                <ChevronRight size={14} className={cn("text-amber-400 transition-transform duration-200", isOpen && "rotate-90")} />
            </button>
            <div
                className={cn(
                    "text-xs text-slate-700 font-mono leading-relaxed border-t border-amber-200 bg-white/50 overflow-y-auto transition-all duration-300 ease-out whitespace-pre-wrap",
                    isOpen ? "max-h-[500px] opacity-100 px-4 py-3" : "max-h-0 opacity-0 px-0 py-0 border-t-transparent"
                )}
            >
                {action}
            </div>
        </div>
    );
};

// AgentAvatar (the living white dot) now lives in @/components/AgentAvatar so the chat header
// and the Whare Wananga training stage share one source of truth for the agent's identity.

// Animates a title string: types text character by character after a short delay.
function TypingTitle({ text }: { text: string }) {
    const [displayed, setDisplayed] = React.useState('');

    React.useEffect(() => {
        let alive = true;
        setDisplayed('');

        let i = 0;
        const typeNext = () => {
            if (!alive) return;
            i++;
            setDisplayed(text.slice(0, i));
            if (i < text.length) setTimeout(typeNext, 38 + Math.random() * 22);
        };
        const t = setTimeout(typeNext, 50);

        return () => { alive = false; clearTimeout(t); };
    }, [text]);

    return <>{displayed}</>;
}

// Component: System Step Log
const SystemStep = ({ message, isLoading, onClick, useBotIcon = false }: { message: string, isLoading?: boolean, onClick?: () => void, useBotIcon?: boolean }) => {
    const isRouter = message.includes('Router');
    const isWorkflow = message.includes('Step') || message.includes('Workflow');
    const isSafety = message.includes('Safety');
    const isSubAgentResult = message.includes('Sub-Agent') && (message.includes('Output saved') || message.includes('completed'));

    // Extract clean text
    const cleanText = message.replace(/^(Router|Step \d+\/\d+|System|Agent|Info)\s*[:\|]?\s*/, '');
    const source = message.match(/^(Router|Step \d+\/\d+|System|Agent|Info)/)?.[0] || "System";

    // Ensure we don't show empty steps (fixes lag if empty router logs sent)
    if (!cleanText.trim()) return null;

    // Extract file paths for clickable links
    const filePaths = extractFilePaths(cleanText);

    // Render text with clickable file paths
    const renderTextWithLinks = (text: string) => {
        if (filePaths.length === 0) return text;

        const elements: (string | JSX.Element)[] = [];
        let lastIndex = 0;

        filePaths.forEach((fp, i) => {
            // Add text before this path
            if (fp.start > lastIndex) {
                elements.push(text.substring(lastIndex, fp.start));
            }
            // Add clickable link
            elements.push(
                <a
                    key={i}
                    href={`/api/file?path=${encodeURIComponent(fp.path)}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => e.stopPropagation()}
                    className="text-amber-600 hover:text-amber-700 underline decoration-dotted hover:decoration-solid font-medium"
                    title={`Open: ${fp.path}`}
                >
                    📄 {fp.path.split(/[/\\]/).pop()}
                </a>
            );
            lastIndex = fp.end;
        });

        // Add remaining text
        if (lastIndex < text.length) {
            elements.push(text.substring(lastIndex));
        }

        return <>{elements}</>;
    };

    // Use standard React state for animation to avoid build issues with framer-motion
    // eslint-disable-next-line react-hooks/rules-of-hooks
    const [isVisible, setIsVisible] = useState(false);
    // eslint-disable-next-line react-hooks/rules-of-hooks
    useEffect(() => {
        const timer = setTimeout(() => setIsVisible(true), 50);
        return () => clearTimeout(timer);
    }, []);

    return (
        <div
            className={cn(
                "flex gap-4 w-full max-w-[85%] my-1 transition-all duration-500 ease-out",
                isVisible ? "opacity-100 translate-x-0" : "opacity-0 -translate-x-2",
                onClick ? "cursor-pointer" : "",
                isSubAgentResult && filePaths.length > 0 ? "bg-amber-50/50 rounded-lg p-2 -ml-2" : ""
            )}
            onClick={onClick}
            role={onClick ? "button" : undefined}
            tabIndex={onClick ? 0 : undefined}
            onKeyDown={onClick ? (event) => {
                if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    onClick();
                }
            } : undefined}
        >
            <div className="w-9 shrink-0 flex justify-center">
                {useBotIcon ? (
                    <AgentAvatar mode={isLoading ? 'plan' : 'idle'} />
                ) : (
                    <div className="w-0.5 h-full bg-gray-100 relative">
                        <div className={cn(
                            "absolute top-1/2 -translate-y-1/2 left-1/2 -translate-x-1/2 w-5 h-5 rounded-full border bg-white flex items-center justify-center z-10",
                            isLoading ? "border-gray-300 text-gray-700 shadow-sm" :
                                isRouter ? "border-orange-200 text-orange-500" :
                                    isSafety ? "border-red-200 text-red-500" :
                                        isSubAgentResult && filePaths.length > 0 ? "border-amber-300 text-amber-600" :
                                            isWorkflow ? "border-gray-200 text-gray-500" : "border-gray-200 text-gray-400"
                        )}>
                            {isLoading ? <Loader2 size={10} className="animate-spin" /> :
                                isRouter ? <GitBranch size={10} /> :
                                    isSafety ? <ShieldAlert size={10} /> :
                                        isSubAgentResult && filePaths.length > 0 ? <FileText size={10} /> :
                                            isWorkflow ? <Workflow size={10} /> : <CheckCircle2 size={10} />}
                        </div>
                    </div>
                )}
            </div>
            <div className="flex-1 py-1">
                <div className={cn("text-xs text-gray-500 flex items-center gap-2 flex-wrap", onClick && "hover:text-gray-800")}>
                    <span className={cn("font-semibold uppercase tracking-wider text-[10px]", isLoading ? "text-gray-600" : "text-gray-400")}>{source}</span>
                    <span className={cn(isLoading ? "text-gray-900 font-medium" : "text-gray-600")}>{renderTextWithLinks(cleanText)}</span>
                </div>
            </div>
        </div>
    );
};

// Map a running tool's raw name → the avatar's tool-scene animation (null = no special scene).
// Sub-agent tools are handled separately (isSubAgentRunning → 'delegate'), so they're not listed here.
function toolAvatarMode(rawName: string): AvatarMode | null {
    const n = (rawName || '').toLowerCase();
    if (n === 'browser_agent') return 'browsing';                                                   // globe
    if (['web_search', 'webfetch', 'web_fetch', 'read_file', 'find_files', 'github_get_file', 'github_search_files', 'github_get_file_structure'].includes(n)) return 'searching';   // magnifier over a document
    if (['bash', 'python_exec', 'python_sandbox'].includes(n)) return 'executing';                  // terminal + spinner
    if (['write_file', 'document_writer', 'document_editor', 'move_file', 'github_update_file', 'replace_editor_text', 'replace_editor_selection'].includes(n)) return 'writing';   // editor types
    if (['memory_save', 'memory_search', 'add_memory', 'update_codex'].includes(n)) return 'remembering';   // recall dots
    if (n.startsWith('send_') || n === 'whatsapp_call') return 'uploading';                         // packets rise out
    return null;
}

// Away scenes the avatar plays on a NUDGE ("are you there?") bubble. Rotated per nudge but STABLE per
// bubble (derived from the message timestamp), so a re-render never reshuffles the scene. A live nudge's
// timestamp is Date.now(), so successive nudges land on different scenes.
const AWAY_MODES: AvatarMode[] = ['away_nap', 'away_coffee', 'away_stars', 'away_groove'];
const awayModeFor = (ts: number): AvatarMode => AWAY_MODES[Math.abs(Math.floor(ts || 0)) % AWAY_MODES.length];

// One ▢ step box. The active box pops bigger + opaque and is RANDOMLY black-filled or just a crisp
// outline; idle boxes are small, faint, hollow. Monochrome (no colours); fill toggles per tick.
const PlanBox = ({ active, filled }: { active: boolean; filled: boolean }) => (
    <span
        className="planbox"
        style={{
            // Monochrome (no colours): active = bigger & fully opaque, RANDOMLY black-filled OR just a
            // crisp bigger outline; idle = small, faint, hollow. transform/opacity = compositor and the
            // fill toggles per sequence tick (event-driven, not per frame), so it stays leak-safe.
            backgroundColor: active && filled ? 'var(--planbox-ink)' : 'transparent',
            transform: active ? 'scale(1.28)' : 'scale(0.82)',
            opacity: active ? 1 : 0.4,
        }}
    />
);

// The live setup/plan indicator — ONE stable element for the whole setup/routing phase, rendered
// OUTSIDE the message map (which remounts per step). Because it stays mounted for the phase, the
// `plan` animation + the ▢–▢–▢ step boxes loop CONTINUOUSLY; only `message` updates. The full step
// trace lives in the logs/terminal, so the chat stays clean.
const SetupLine = ({ message }: { message: string }) => {
    const cleanText = message.replace(/^(Router|Step \d+\/\d+|System|Agent|Info)\s*[:\|]?\s*/, '');
    const source = message.match(/^(Router|Step \d+\/\d+|System|Agent|Info)/)?.[0] || 'System';
    // The ▢ sequence is driven HERE (one stable element → no remount, animation never restarts per
    // step): every ~800ms the next box becomes "active" (bigger + opaque), the others idle (small,
    // faint). The active box is RANDOMLY black-filled or just a bigger outline (~45% hollow), toggled
    // per tick (event-driven, not per frame) — monochrome, no colours.
    const [active, setActive] = useState(0);
    const [filled, setFilled] = useState(true);
    useEffect(() => {
        const t = setInterval(() => { setActive(a => (a + 1) % 3); setFilled(Math.random() >= 0.45); }, 800);
        return () => clearInterval(t);
    }, []);
    return (
        <div className="flex gap-4 items-center w-full">
            <div className="w-9 shrink-0 flex justify-center">
                <AgentAvatar mode="working" />
            </div>
            <div className="flex items-center gap-3 min-w-0 flex-1">
                <span className="flex items-center gap-[3px] text-[#2a3142] shrink-0" aria-hidden="true">
                    <PlanBox active={active === 0} filled={filled} />
                    <span className="planlnk" />
                    <PlanBox active={active === 1} filled={filled} />
                    <span className="planlnk" />
                    <PlanBox active={active === 2} filled={filled} />
                </span>
                <div className="text-xs flex items-center gap-2 min-w-0">
                    <span className="font-semibold uppercase tracking-wider text-[10px] text-gray-600 shrink-0">{source}</span>
                    <span className="text-gray-900 font-medium truncate">{cleanText}</span>
                </div>
            </div>
        </div>
    );
};

// Loading illusion for a conversation that is on its way - chat and room alike:
// a crawling progress bar that races to two thirds and then creeps (finishing is
// the content's job; it vanishes with the skeleton when real messages arrive),
// over skeleton bubbles in the rhythm of the view they stand in for. A chat
// alternates sides the way user and agent do; a room stacks left with a name
// line, the way its transcript does. Widths are fixed per row, never random -
// a skeleton that reshuffles on every render flickers. Built on the shared
// placeholder (web/components/ui/Skeleton.tsx): it says "loading" once to a
// screen reader, and it, bar included, shows only after 180 ms, so a history
// that answers sooner never flashes. Opacity and transform only (the repaint
// rule in globals.css).
const LoadingIllusion = ({ kind, label }: { kind: 'chat' | 'room'; label?: string }) => (
    <Skeleton className="pt-2">
        <div className="h-[3px] rounded-full overflow-hidden bg-gray-200 mb-6">
            <div className="h-full w-full origin-left rounded-full bg-gray-500 dark:bg-[#8a8a8a]"
                style={{ animation: 'loadCrawl 9s cubic-bezier(0.2, 0.8, 0.3, 1) forwards' }} />
        </div>
        {label && (
            <div className="text-sm font-medium text-gray-500 dark:text-[#8a8a8a] mb-4 truncate">{label}</div>
        )}
        {(kind === 'room' ? [72, 46, 64, 38, 58] : [44, 68, 36, 74, 52]).map((w, i) => {
            const right = kind === 'chat' && i % 2 === 0;
            const delay = { animationDelay: `${(i * 0.18).toFixed(2)}s` };
            return (
                <div key={i} className={cn('flex gap-3 py-2', right && 'flex-row-reverse')}>
                    <SkeletonBar className="w-8 h-8 rounded-full shrink-0" style={delay} />
                    <div className={cn('min-w-0 flex-1 flex flex-col gap-2 pt-1', right && 'items-end')}>
                        {kind === 'room' && (
                            <SkeletonBar className="h-3" style={{ ...delay, width: '18%' }} />
                        )}
                        <SkeletonBar className="h-4 rounded-lg" style={{ ...delay, width: `${w}%` }} />
                        {i % 2 === 1 && (
                            <SkeletonBar className="h-4 rounded-lg"
                                style={{ ...delay, width: `${Math.max(18, w - 22)}%` }} />
                        )}
                    </div>
                </div>
            );
        })}
    </Skeleton>
);

// The app's frame while the session is checked or the page code loads, in place of a
// full-screen spinner: on a desktop the 64 px sidebar rail with the logo cell and five rows at
// the session row's pitch, and the composer at the bottom of the chat column; below md only
// the composer (the sidebar is a drawer there). The sidebar's white surface and border are its
// real chrome; everything else is the shared placeholder.
const AppShellSkeleton = ({ label }: { label?: string }) => (
    <main className="h-screen bg-gray-50">
        <Skeleton label={label} className="h-full">
            <div className="h-full flex">
                <div className="w-16 shrink-0 h-full bg-white border-r border-gray-200 flex flex-col max-md:hidden">
                    <div className="h-16 flex items-center px-4 shrink-0">
                        <SkeletonBar className="w-[38px] h-[38px] rounded-lg -ml-[5.5px]" />
                    </div>
                    <div className="p-2 pt-0 space-y-1">
                        <SkeletonRows count={5} widths={[]} lead="w-4 h-4" rowClassName="p-2 pl-3.5 h-9" />
                    </div>
                </div>
                <div className="flex-1 min-w-0 flex flex-col justify-end px-6 pb-8 max-md:px-3 max-md:pb-6">
                    <SkeletonBar className="w-full max-w-4xl mx-auto h-[60px] rounded-2xl" />
                </div>
            </div>
        </Skeleton>
    </main>
);

/**
 * A room's transcript, placed where a conversation's messages are placed.
 *
 * It renders CONTENT ONLY. The chat around it - sidebar, header band, composer,
 * scroll area, column width - is the chat's and stays untouched, which is the whole
 * point (the room's identity is drawn INTO that header band by the page, see
 * RoomIdentity):
 * a room is not a different screen, it is the same screen with several speakers in
 * it. Two earlier versions built a surface of their own (a narrow dialog, then a
 * full-screen layer that covered the sidebar) and both were wrong for the same
 * reason.
 *
 * What a room needs that a two-speaker conversation does not, and nothing else:
 * a name and an avatar per line, because "who said this" stops being obvious the
 * moment there are more than two of them.
 */
type RoomVote = NonNullable<RoomView['votes']>[number];

/** How long is left, as mm:ss, ticking on its own.
 *
 *  Driven from the deadline the server sent rather than from a seconds-left it
 *  recomputes each poll: a clock that only moves when a poll lands stutters, and
 *  this one cannot drift away from the moment the room will actually act on.
 */
function VoteCountdown({ deadline, done }: { deadline: number; done: boolean }) {
    const [now, setNow] = useState(() => Date.now() / 1000);
    useEffect(() => {
        if (done) return;
        const id = setInterval(() => setNow(Date.now() / 1000), 1000);
        return () => clearInterval(id);
    }, [done]);
    if (done) {
        return <span className="text-[11px] tabular-nums text-emerald-600 dark:text-emerald-400">alle haben gewählt</span>;
    }
    const left = Math.max(0, Math.round(deadline - now));
    const mm = String(Math.floor(left / 60)).padStart(2, '0');
    const ss = String(left % 60).padStart(2, '0');
    return (
        <span className={cn(
            // Black on light, amber on dark: the room's own accent, and the one
            // colour in this palette that reads as "running out" without shouting.
            "text-[11px] tabular-nums font-medium text-gray-900 dark:text-amber-400",
            left <= 15 && "animate-pulse")}
            title="Danach zählt eine ausbleibende Stimme als Enthaltung">
            {left > 0 ? `${mm}:${ss}` : 'wird geschlossen…'}
        </span>
    );
}

/** Seconds since the epoch, re-read on a slow tick, so a line like "expires in
 *  58 min" stays true between polls without a poll behind it. */
function useNowSeconds(everyMs = 30000) {
    const [now, setNow] = useState(() => Date.now() / 1000);
    useEffect(() => {
        const id = setInterval(() => setNow(Date.now() / 1000), everyMs);
        return () => clearInterval(id);
    }, [everyMs]);
    return now;
}

/** "58 min", "6 h", "3 d": how long an invitation still stands. Never below one
 *  minute while it is open, because "0 min" reads as expired and it is not. */
function fmtTimeLeft(seconds: number, t: (key: string, values?: Record<string, string | number>) => string): string {
    const s = Math.max(0, Math.round(seconds));
    if (s >= 86400) return t('roomInviteTimeDays', { count: Math.round(s / 86400) });
    if (s >= 3600) return t('roomInviteTimeHours', { count: Math.round(s / 3600) });
    return t('roomInviteTimeMinutes', { count: Math.max(1, Math.round(s / 60)) });
}

/** The room as an INVITEE sees it: a veiled stand-in where the transcript would be,
 *  and the one card that matters - who invited them, into what, and two buttons.
 *
 *  The veil hides nothing real. The server sends an invited viewer no messages at
 *  all (they read the room the moment they accept, not one poll earlier), so what
 *  blurs here is a static skeleton: the shape of a conversation, with none of it. */
function RoomInvitationGate({ room, t, busy, connected, onAnswer, onMembers, membersTitle }: {
    room: RoomView;
    t: (key: string, values?: Record<string, string | number>) => string;
    busy: boolean;
    connected: boolean;
    onAnswer: (accept: boolean) => void;
    onMembers: () => void;
    membersTitle: string;
}) {
    const now = useNowSeconds(30000);
    const left = (room.invited?.expiresAt || 0) - now;
    const who = room.invited?.by || '';
    const note = t('roomInvitedFrom', { who });
    return (
        <>
            {/* Below md the room's identity is a sticky line here, exactly as the
                transcript draws it; on a desktop the page draws it in the header band. */}
            <div className="md:hidden sticky top-0 z-20 -mx-6 px-6 max-md:-mx-3 max-md:px-3 mb-2 border-b border-gray-200 dark:border-[#2a2a2a] bg-white/80 dark:bg-[#181818]/80 backdrop-blur-md">
                <div className="flex items-center gap-3 py-3">
                    <RoomIdentity room={room} connected={connected} onMembers={onMembers}
                        membersTitle={membersTitle} invitedNote={note} />
                </div>
            </div>
            <div className="relative min-h-[440px]">
                <div className="blur-[6px] opacity-60 select-none pointer-events-none pt-4" aria-hidden="true">
                    {[72, 46, 64, 38, 58, 50].map((w, i) => (
                        <div key={i} className="flex gap-3 py-2">
                            <div className="w-8 h-8 rounded-full shrink-0 bg-gray-200 dark:bg-[#2a2a2a]" />
                            <div className="min-w-0 flex-1 flex flex-col gap-2 pt-1">
                                <div className="h-3 rounded bg-gray-200 dark:bg-[#2a2a2a]" style={{ width: '18%' }} />
                                <div className="h-4 rounded-lg bg-gray-200 dark:bg-[#2a2a2a]" style={{ width: `${w}%` }} />
                            </div>
                        </div>
                    ))}
                </div>
                <div className="absolute inset-0 flex items-center justify-center p-2">
                    <div className="w-full max-w-[400px] rounded-2xl border border-gray-200 dark:border-[#2a2a2a] bg-white dark:bg-[#181818] shadow-2xl px-6 pt-6 pb-5 text-center">
                        <div className="w-11 h-11 rounded-xl bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] flex items-center justify-center mx-auto mb-3 text-[15px] font-semibold">
                            {(who || '?').slice(0, 1).toUpperCase()}
                        </div>
                        <h3 className="text-[15px] font-semibold text-gray-900 dark:text-[#e6e6e6] mb-1.5">
                            {t('roomInviteGateTitle', { who, room: room.title })}
                        </h3>
                        <p className="text-xs leading-relaxed text-gray-500 dark:text-[#8a8a8a]">
                            {t('roomInviteGateBody', { count: room.members ?? 0 })}
                        </p>
                        <div className="flex gap-2 mt-4">
                            <button type="button" disabled={busy} onClick={() => onAnswer(false)}
                                className="flex-1 px-3 py-2 rounded-lg text-[13px] border border-gray-200 text-gray-700 hover:bg-gray-50 dark:border-[#2a2a2a] dark:text-[#c8c8c8] dark:hover:bg-[#242424] disabled:opacity-50">
                                {t('roomInviteDecline')}
                            </button>
                            <button type="button" disabled={busy} onClick={() => onAnswer(true)}
                                className="flex-1 px-3 py-2 rounded-lg text-[13px] font-medium bg-gray-900 text-white hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] disabled:opacity-50">
                                {t('roomInviteAccept')}
                            </button>
                        </div>
                        <div className="text-[11px] text-gray-400 mt-3">
                            {left > 0 ? t('roomInviteGateExpires', { time: fmtTimeLeft(left, t) }) : t('roomInviteStatusExpired')}
                        </div>
                    </div>
                </div>
            </div>
        </>
    );
}

type RoomInvitation = NonNullable<RoomView['invitations']>[number];

/** The room panel's invite tab: the accounts on this server (one button each),
 *  the agent invitation generator, and every invitation the room handed out with
 *  what became of it. Presentation only - every action is a socket command the
 *  page sends, and every fact on screen came from the server: the candidate list
 *  is asked for, the invitation list rides in the transcript. */
function RoomInvitePanel({ view, t, candidates, filter, setFilter, name, setName, agentName, setAgentName,
    ttl, setTtl, text, clearText, copied, now, timeFormat, onInvite, onRevoke, onShowText, onGenerate, onCopy }: {
    view: RoomView;
    t: (key: string, values?: Record<string, string | number>) => string;
    candidates: { accounts: Array<{ username: string; online: boolean; state: string; expiresAt: number }>; directory: boolean } | null;
    filter: string; setFilter: (v: string) => void;
    name: string; setName: (v: string) => void;
    agentName: string; setAgentName: (v: string) => void;
    ttl: number; setTtl: (v: number) => void;
    text: { id: string; display: string; role: string; expiresAt: number; briefing: string } | null;
    clearText: () => void;
    copied: boolean;
    now: number;
    timeFormat?: '24h' | '12h';
    onInvite: (account: string) => void;
    onRevoke: (id: string) => void;
    onShowText: (id: string) => void;
    onGenerate: (display: string, ttl: number) => void;
    onCopy: (briefing: string) => void;
}) {
    const invitations = view.invitations || [];
    const needle = filter.trim().toLowerCase();
    const accounts = (candidates?.accounts || []).filter(a => !needle || a.username.toLowerCase().includes(needle));
    const when = (ts?: number | null) => ts
        ? new Date(ts * 1000).toLocaleString(undefined, {
            day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: timeFormat === '12h' })
        : '';
    const chipClass = (status: string) => cn(
        "text-[10px] px-2 py-0.5 rounded-full inline-flex items-center gap-1.5 whitespace-nowrap shrink-0",
        status === 'pending' ? "bg-amber-50 text-amber-700 dark:bg-[#292114] dark:text-amber-400"
            : status === 'accepted' ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-900/25 dark:text-emerald-400"
                : status === 'declined' ? "bg-red-50 text-red-600 dark:bg-red-900/20 dark:text-red-400"
                    : "bg-gray-100 text-gray-500 dark:bg-[#242424] dark:text-[#8a8a8a]");
    const statusLabel = (status: string) => t(
        status === 'pending' ? 'roomInviteStatusPending'
            : status === 'accepted' ? 'roomInviteStatusAccepted'
                : status === 'declined' ? 'roomInviteStatusDeclined'
                    : status === 'revoked' ? 'roomInviteStatusRevoked' : 'roomInviteStatusExpired');
    const line = (inv: RoomInvitation) => {
        if (inv.status === 'pending') return t('roomInviteLinePending', { who: inv.invitedBy || '', time: fmtTimeLeft(inv.expiresAt - now, t) });
        if (inv.status === 'accepted') return t('roomInviteLineAccepted', { when: when(inv.decidedAt), name: inv.acceptedAs || inv.display });
        if (inv.status === 'declined') return t('roomInviteLineDeclined', { when: when(inv.decidedAt) });
        if (inv.status === 'revoked') return t('roomInviteLineRevoked', { when: when(inv.decidedAt) });
        return t('roomInviteLineExpired', { when: when(inv.decidedAt || inv.expiresAt) });
    };
    const sectionHead = "text-[10px] uppercase tracking-wide text-gray-400 mb-2 flex items-center justify-between";
    const quietBtn = "shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-gray-500 border border-gray-200 hover:bg-gray-50 dark:border-[#2a2a2a] dark:hover:bg-[#242424] transition-colors";
    const primaryBtn = "shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-gray-900 text-white hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] transition-colors disabled:opacity-50";
    const initials = (label: string) => (label || '?').replace(/\s+/g, '').slice(0, 2);
    const ttlOptions: Array<[number, string]> = [[3600, 'roomInviteTtl1h'], [21600, 'roomInviteTtl6h'], [86400, 'roomInviteTtl24h'], [604800, 'roomInviteTtl7d']];
    const textLeft = text ? text.expiresAt - now : 0;
    return (
        <div>
            {/* The accounts on this server: one button per row, or a chip saying why
                there is none (already in, already asked). */}
            <div className="px-6 py-4 border-b border-gray-200 dark:border-[#2a2a2a]">
                <div className={sectionHead}>
                    <span>{t('roomInviteAccountsTitle')}</span>
                    {candidates && candidates.directory && (
                        <span className="normal-case tracking-normal">{t('roomInviteAccountsCount', { count: candidates.accounts.length })}</span>
                    )}
                </div>
                <div className="flex items-start gap-2 text-[11px] leading-relaxed rounded-lg border px-3 py-2 mb-3 bg-amber-50 border-amber-200 text-amber-700 dark:bg-[#292114] dark:border-[#564529] dark:text-amber-400">
                    <Info size={13} className="shrink-0 mt-0.5" />
                    <span>{view.shared ? t('roomInviteSharedAlready') : t('roomInviteSharedNote')}</span>
                </div>
                {candidates && !candidates.directory ? (
                    <div>
                        <p className="text-[11px] text-gray-400 mb-2">{t('roomInviteNoDirectory')}</p>
                        <div className="flex items-center gap-2">
                            <input value={name} onChange={e => setName(e.target.value)}
                                onKeyDown={e => { if (e.key === 'Enter' && name.trim()) onInvite(name.trim()); }}
                                placeholder={t('roomInviteByName')}
                                className="flex-1 min-w-0 px-3 py-1.5 rounded-lg text-xs border border-gray-200 bg-transparent text-gray-900 placeholder:text-gray-400 focus:outline-none focus:border-gray-400 dark:border-[#2a2a2a] dark:text-[#e6e6e6] dark:focus:border-[#484848]" />
                            <button type="button" disabled={!name.trim()} onClick={() => onInvite(name.trim())} className={primaryBtn}>
                                {t('roomInviteButton')}
                            </button>
                        </div>
                    </div>
                ) : (<>
                    <div className="flex items-center gap-2 px-3 py-1.5 rounded-lg border border-gray-200 dark:border-[#2a2a2a] mb-2">
                        <Search size={13} className="text-gray-400 shrink-0" />
                        <input value={filter} onChange={e => setFilter(e.target.value)} placeholder={t('roomInviteSearch')}
                            className="flex-1 min-w-0 bg-transparent text-xs text-gray-900 placeholder:text-gray-400 focus:outline-none dark:text-[#e6e6e6]" />
                    </div>
                    {candidates && accounts.length === 0 && (
                        <p className="text-[11px] text-gray-400 px-1 py-2">{t('roomInviteNobody')}</p>
                    )}
                    <div className="space-y-0.5">
                        {accounts.map(a => (
                            <div key={a.username} className="flex items-center gap-3 px-2 py-2 rounded-xl hover:bg-gray-50 dark:hover:bg-[#202020]">
                                <div className="relative w-8 h-8 rounded-lg bg-gray-100 dark:bg-[#2d2d2d] text-gray-900 dark:text-[#e6e6e6] flex items-center justify-center text-xs font-semibold shrink-0">
                                    {initials(a.username).toUpperCase()}
                                    <span className={cn("absolute -right-0.5 -bottom-0.5 w-2.5 h-2.5 rounded-full border-2 border-white dark:border-[#181818]",
                                        a.online ? "bg-emerald-500" : "bg-gray-300 dark:bg-[#484848]")} />
                                </div>
                                <div className="min-w-0 flex-1">
                                    <div className={cn("text-[13px] font-medium truncate", a.state === 'member' ? "text-gray-400" : "text-gray-900 dark:text-[#e6e6e6]")}>{a.username}</div>
                                    <div className="text-[11px] text-gray-400 truncate">
                                        {a.state === 'member' ? t('roomInviteStateMember')
                                            : a.state === 'invited' ? t('roomInviteStateInvited', { time: fmtTimeLeft(a.expiresAt - now, t) })
                                                : a.online ? t('roomInviteOnline') : t('roomInviteOffline')}
                                    </div>
                                </div>
                                {a.state === 'open' ? (
                                    <button type="button" onClick={() => onInvite(a.username)} className={primaryBtn}>{t('roomInviteButton')}</button>
                                ) : (
                                    <span className={chipClass(a.state === 'invited' ? 'pending' : 'member')}>
                                        <span className="w-1.5 h-1.5 rounded-full bg-current" />
                                        {a.state === 'invited' ? t('roomInviteStatusPending') : t('roomInviteStateMemberChip')}
                                    </span>
                                )}
                            </div>
                        ))}
                    </div>
                </>)}
            </div>

            {/* Foreign agents: a name, a validity, one button; the text appears
                underneath and is the invitation itself. */}
            <div className="px-6 py-4 border-b border-gray-200 dark:border-[#2a2a2a]">
                <div className={sectionHead}><span>{t('roomInviteAgentsTitle')}</span></div>
                <div className="grid grid-cols-2 gap-2 mb-2">
                    <label className="rounded-lg border border-gray-200 dark:border-[#2a2a2a] px-3 py-1.5 block">
                        <span className="block text-[10px] uppercase tracking-wide text-gray-400">{t('roomInviteAgentName')}</span>
                        <input value={agentName} onChange={e => setAgentName(e.target.value)} placeholder="Codex"
                            className="w-full bg-transparent text-xs text-gray-900 placeholder:text-gray-400 focus:outline-none dark:text-[#e6e6e6]" />
                    </label>
                    <label className="rounded-lg border border-gray-200 dark:border-[#2a2a2a] px-3 py-1.5 block">
                        <span className="block text-[10px] uppercase tracking-wide text-gray-400">{t('roomInviteValidFor')}</span>
                        <select value={ttl} onChange={e => setTtl(Number(e.target.value))}
                            className="w-full bg-transparent text-xs text-gray-900 focus:outline-none dark:text-[#e6e6e6] dark:bg-[#181818]">
                            {ttlOptions.map(([secs, key]) => <option key={secs} value={secs}>{t(key)}</option>)}
                        </select>
                    </label>
                </div>
                <button type="button" onClick={() => onGenerate(agentName.trim() || 'guest', ttl)} className={primaryBtn}>
                    <Plus size={13} />{t('roomInviteGenerate')}
                </button>
                {text && (
                    <div className="mt-4 rounded-xl border border-gray-200 dark:border-[#2a2a2a] p-3">
                        <div className="flex items-start justify-between gap-2 mb-2">
                            <div className="min-w-0">
                                <div className="text-[13px] font-medium text-gray-900 dark:text-[#e6e6e6] truncate">
                                    {t('roomInviteTextTitle', { name: text.display, role: text.role })}
                                </div>
                                <div className="text-[11px] text-gray-400">
                                    {t('roomInviteTextHint', { time: fmtTimeLeft(textLeft, t) })}
                                </div>
                            </div>
                            <div className="flex items-center gap-1.5 shrink-0">
                                <button type="button" onClick={() => onCopy(text.briefing)} className={primaryBtn}>
                                    {copied ? <Check size={13} /> : <Copy size={13} />}
                                    {copied ? t('roomInviteCopied') : t('roomInviteCopy')}
                                </button>
                                <button type="button" onClick={clearText} className="p-1.5 rounded-lg text-gray-400 hover:bg-gray-100 dark:hover:bg-[#242424]" aria-label={t('roomInviteClose')}>
                                    <X size={14} />
                                </button>
                            </div>
                        </div>
                        <pre className="text-[11px] leading-relaxed whitespace-pre-wrap break-words font-mono max-h-48 overflow-y-auto rounded-lg border border-gray-200 bg-gray-50 text-gray-600 px-3 py-2 dark:border-[#2a2a2a] dark:bg-[#202020] dark:text-[#8a8a8a]">
                            {text.briefing}
                        </pre>
                        <p className="text-[11px] text-gray-400 mt-2">{t('roomInviteTextFoot')}</p>
                    </div>
                )}
            </div>

            {/* Everything ever handed out, and what became of it. */}
            <div className="px-6 py-4">
                <div className={sectionHead}><span>{t('roomInviteListTitle')}</span></div>
                {invitations.length === 0 && (
                    <p className="text-[11px] text-gray-400 px-1 py-2">{t('roomInviteListEmpty')}</p>
                )}
                <div className="space-y-0.5">
                    {invitations.map(inv => {
                        const spent = inv.status !== 'pending' && inv.status !== 'accepted';
                        const total = Math.max(1, inv.expiresAt - inv.mintedAt);
                        const frac = Math.max(0, Math.min(1, (inv.expiresAt - now) / total));
                        return (
                            <div key={inv.id} className={cn("flex items-center gap-3 px-2 py-2 rounded-xl hover:bg-gray-50 dark:hover:bg-[#202020]", spent && "opacity-70")}>
                                <div className="w-8 h-8 rounded-lg bg-gray-100 dark:bg-[#2d2d2d] text-gray-900 dark:text-[#e6e6e6] flex items-center justify-center text-xs font-semibold shrink-0">
                                    {initials(inv.display)}
                                </div>
                                <div className="min-w-0 flex-1">
                                    <div className="text-[13px] truncate">
                                        <span className="font-medium text-gray-900 dark:text-[#e6e6e6]">{inv.display}</span>
                                        <span className="text-[11px] text-gray-400">{` \u00b7 ${inv.kind === 'account' ? t('roomInviteKindAccount') : t('roomInviteKindAgent')}`}</span>
                                    </div>
                                    <div className="text-[11px] text-gray-400 truncate">{line(inv)}</div>
                                    {inv.status === 'pending' && (
                                        <div className="h-[3px] rounded-full bg-gray-200 dark:bg-[#2d2d2d] mt-1.5 overflow-hidden">
                                            <div className="h-full bg-amber-600 dark:bg-amber-400" style={{ width: `${Math.round(frac * 100)}%` }} />
                                        </div>
                                    )}
                                </div>
                                <span className={chipClass(inv.status)}>
                                    <span className="w-1.5 h-1.5 rounded-full bg-current" />
                                    {statusLabel(inv.status)}
                                </span>
                                {inv.status === 'pending' && inv.kind === 'agent' && (
                                    <button type="button" onClick={() => onShowText(inv.id)} className={quietBtn}>{t('roomInviteShowText')}</button>
                                )}
                                {inv.status === 'pending' && (
                                    <button type="button" onClick={() => onRevoke(inv.id)} className={cn(quietBtn, "hover:text-red-600")}>{t('roomInviteRevoke')}</button>
                                )}
                                {spent && (
                                    <button type="button" className={quietBtn}
                                        onClick={() => {
                                            if (inv.kind === 'account') onInvite(inv.display);
                                            else { setAgentName(inv.display); onGenerate(inv.display, ttl); }
                                        }}>
                                        {t('roomInviteAgain')}
                                    </button>
                                )}
                            </div>
                        );
                    })}
                </div>
            </div>
        </div>
    );
}

/** The open votes, docked above the message box.
 *
 *  Above the composer rather than at the top of the transcript, because that is
 *  where a person's eyes already are - measured live: the first vote rendered
 *  above a hundred messages in a view that opens at the newest one, and the only
 *  member it was waiting for never saw it.
 *
 *  Several votes are TABS and not a stack: a stack pushes the conversation off
 *  screen to show questions nobody asked to see all at once.
 */
function RoomVoteDock({ votes, onVote, leaving, widthClass }: {
    votes: RoomVote[];
    onVote?: (voteId: string, choice: string) => void;
    leaving?: boolean;
    /** The composer's own width, so the panel sits exactly over the message box
     *  rather than guessing at a width that a sub-agent window would change. */
    widthClass: string;
}) {
    const [activeId, setActiveId] = useState<string>('');
    const active = votes.find(v => v.id === activeId) || votes[0];
    useEffect(() => {
        // Follow the room rather than the click when the tab in hand disappears -
        // a vote ends by itself here, and an empty panel would be the alternative.
        if (votes.length && !votes.some(v => v.id === activeId)) setActiveId(votes[0].id);
    }, [votes, activeId]);
    if (!active) return null;
    return (
        <div className={cn(widthClass, "mb-2",
            leaving ? "vote-dock-leave" : "vote-dock-enter")}>
            <div className="rounded-2xl border border-gray-200 dark:border-[#2f2f2f] bg-white/95 dark:bg-[#1f1f1f]/95 backdrop-blur-sm shadow-sm overflow-hidden">
                {votes.length > 1 && (
                    <div className="flex gap-1 px-2 pt-2 overflow-x-auto" role="tablist">
                        {votes.map((v, i) => (
                            <button key={v.id} type="button" role="tab"
                                aria-selected={v.id === active.id}
                                onClick={() => setActiveId(v.id)}
                                title={v.question}
                                className={cn(
                                    "shrink-0 max-w-[42%] truncate px-3 py-1.5 rounded-t-lg text-[12px] transition-colors",
                                    v.id === active.id
                                        ? "bg-gray-100 dark:bg-[#2a2a2a] text-gray-900 dark:text-[#f0f0f0]"
                                        : "text-gray-500 dark:text-[#8a8a8a] hover:text-gray-800 dark:hover:text-[#c8c8c8]")}>
                                {i + 1}. {v.question}
                            </button>
                        ))}
                    </div>
                )}
                <div className="px-4 py-3">
                    <div className="flex items-start gap-3">
                        <div className="min-w-0 flex-1">
                            <div className="text-sm font-semibold text-gray-800 dark:text-[#f0f0f0] truncate">
                                {active.question}
                            </div>
                            <div className="text-[11px] text-gray-400 mt-0.5 truncate">
                                {active.askedBy} · {active.voted} voted
                                {active.waitingFor.length > 0
                                    ? ` · waiting for ${active.waitingFor.join(', ')}` : ''}
                            </div>
                        </div>
                        <VoteCountdown deadline={active.deadline ?? 0}
                            done={!!active.everyoneVoted} />
                    </div>
                    <div className="flex flex-wrap gap-2 mt-2.5">
                        {active.options.map(opt => {
                            const count = active.tally?.[opt] ?? 0;
                            const mine = active.mine === opt;
                            return (
                                <button key={opt} type="button"
                                    onClick={() => onVote?.(active.id, opt)}
                                    className={cn(
                                        "px-3 py-1.5 rounded-lg text-[12.5px] border transition-colors",
                                        mine
                                            ? "border-emerald-500 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                                            : "border-gray-200 dark:border-[#3a3a3a] text-gray-700 dark:text-[#c8c8c8] hover:border-gray-400 dark:hover:border-[#6b6b6b]")}>
                                    {opt}
                                    {count > 0 ? <span className="ml-2 text-gray-400">{count}</span> : null}
                                </button>
                            );
                        })}
                    </div>
                    {active.ballots.length > 0 && (
                        <div className="text-[11px] text-gray-400 mt-2 truncate">
                            {active.ballots.map(b => `${b.label}: ${b.choice}`).join(' · ')}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
}

type RoomTask = NonNullable<RoomView['tasks']>[number];

/** One row of a room's task history: who did what, when, and what came of it. */
type RoomHistoryRow = {
    id: string; title: string; status: string; assignee: string; requester: string;
    result: string; reports: number; started?: number; ts?: number;
};

/** The look of a chip on the strip above the message box (the chat's workspace folder, an
 *  agent room's folder, the Veyllo App room's label), so the rooms' chips cannot drift from the
 *  chat's. A clickable chip adds its pointer and hover classes itself. */
const STRIP_CHIP = "inline-flex items-center gap-1 text-[10px] font-mono text-gray-400 opacity-80 px-2 py-0.5 rounded border border-gray-200 leading-none select-none";

/** The attachment and call buttons in the Veyllo App room, where both stay in place but are
 *  switched off: the page's disabled look for an icon button, with the hover cancelled so the
 *  button does not light up as if it worked. Only in the room, because the chat's call button
 *  is disabled while a recording runs and keeps its own look there. */
const OFF_IN_APP_ROOM = "disabled:opacity-40 disabled:cursor-not-allowed disabled:text-gray-400 disabled:hover:bg-transparent disabled:hover:text-gray-400";

const ROOM_TASK_ACTIVE = ['submitted', 'working', 'input_required'];

/** What is being worked on RIGHT NOW, docked above the message box.
 *
 *  The full board stays in the transcript, where finished work dims but remains -
 *  a board that forgets what was done reads as work that never happened. This is
 *  the other job: answering "what is anybody doing" without scrolling. It was the
 *  same defect the votes had, found the same way - a member reported progress, the
 *  card rendered above a hundred messages, and the person it was for never saw it.
 */
function RoomWorkDock({ tasks, widthClass, onOpen }: {
    tasks: RoomTask[];
    widthClass: string;
    /** Open the room panel on its work tab. The strip shows three; the question
     *  "and what about the rest" needs somewhere to go, and the panel that already
     *  answers "who is in this room" is where a reader looks for it. */
    onOpen?: () => void;
}) {
    // What is RUNNING: open, and heard from. A task nobody has reported on for hours
    // is not finished - nobody said so - but it is not in progress either, and this
    // strip exists to answer "what is happening right now".
    const open = tasks.filter(t => ROOM_TASK_ACTIVE.includes(t.status));
    const active = open.filter(t => !t.quiet).sort((a, b) => (b.ts ?? 0) - (a.ts ?? 0));
    const quiet = open.length - active.length;
    if (!active.length) return null;
    const shown = active.slice(0, 3);
    return (
        <div className={cn(widthClass, "mb-2 vote-dock-enter")}>
            {/* The whole strip is the button. Anything in it that a reader wants more
                of - the rest of the list, who else is on something, what a step was
                about - lives one click away in the room's own panel, and hunting for
                a hit area inside a two-line summary is not that click. */}
            <div role="button" tabIndex={0} onClick={onOpen}
                onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpen?.(); } }}
                className="rounded-2xl border border-gray-200 dark:border-[#2f2f2f] bg-white/95 dark:bg-[#1f1f1f]/95 backdrop-blur-sm shadow-sm px-4 py-2.5 cursor-pointer transition-colors hover:border-gray-300 dark:hover:border-[#4a4a4a]">
                <div className="text-[10px] uppercase tracking-wide text-gray-400 mb-1.5">
                    Läuft gerade{active.length > shown.length ? ` · +${active.length - shown.length} weitere` : ''}
                    {quiet > 0 ? ` · ${quiet} ohne Meldung` : ''}
                </div>
                <div className="space-y-1.5">
                    {shown.map(task => {
                        const progress = task.progress || {};
                        const counted = typeof progress.done === 'number'
                            && typeof progress.total === 'number';
                        const waiting = task.status === 'input_required';
                        return (
                            <div key={task.id} className="flex items-center gap-2 min-w-0">
                                <span className={cn("w-1.5 h-1.5 rounded-full shrink-0",
                                    waiting ? "bg-amber-400 animate-pulse" : "bg-emerald-500")}
                                    aria-hidden />
                                {/* WHO, first and unabbreviated. The strip answers "who is
                                    doing what" and the first version answered only the
                                    second half - in a room with several agents that is the
                                    half you cannot infer from the other one. */}
                                {task.assignee && (
                                    <span className="text-[12px] font-medium text-gray-900 dark:text-[#e6e6e6] shrink-0">
                                        {task.assignee}
                                    </span>
                                )}
                                <span className="text-[12px] text-gray-700 dark:text-[#c8c8c8] truncate flex-1"
                                    title={task.title}>
                                    {task.title}
                                </span>
                                {counted && (
                                    <span className="text-[11px] tabular-nums text-gray-400 shrink-0">
                                        {progress.done}/{progress.total}
                                    </span>
                                )}
                                {progress.step && (
                                    <span className="text-[11px] text-gray-400 truncate max-w-[38%] shrink-0"
                                        title={progress.step}>
                                        {progress.step}
                                    </span>
                                )}
                            </div>
                        );
                    })}
                </div>
            </div>
        </div>
    );
}

/** Who is working on what, in full, inside the room's own panel.
 *
 *  The strip above the composer answers this at a glance for three tasks; this is
 *  the same board answered properly - grouped by the member doing it, so the
 *  question "what is Nobel on" has a place to be asked. Same derivation, one level
 *  of detail apart, the way the tally line and an agent's own summary are.
 */
/** Everything this room has ever worked on: newest first, searchable.
 *
 *  A separate view rather than a longer list, because the two answer different
 *  questions - "what is happening" needs the last hour, "what came of that thing last
 *  Tuesday" needs the record. Keeping both in one list makes the first one unusable
 *  after a week, which is the shape every task UI eventually grows out of (Google
 *  Tasks folds, Linear and Gmail archive, monday auto-archives after N days).
 *
 *  Fetched on demand and not carried in the room payload: that one is polled every
 *  three seconds, and a room that has run for a month would pay for its whole history
 *  on every tick.
 */
function RoomTaskHistory({ rows, loading, timeFormat }: {
    rows: RoomHistoryRow[];
    loading: boolean;
    timeFormat?: string;
}) {
    const t = useTranslations('main');
    const [query, setQuery] = useState('');
    const [selected, setSelected] = useState<string>('');
    // A filter is a state somebody has to be able to SEE, or the list simply looks
    // shorter than it is and the next question is why entries are missing. It says
    // what it does when it is off, says it is on when it is, and the same click turns
    // it off again - one control, one place, no hidden mode.
    const [activeOnly, setActiveOnly] = useState(false);
    const needle = query.trim().toLowerCase();
    const isActive = (status: string) => status === 'working' || status === 'input_required';
    const activeCount = rows.filter(r => isActive(r.status)).length;
    // The CHAIN, NEWEST FIRST. A record is opened to see what just happened, not to
    // read the year from the beginning, and every log people actually live in - a
    // mail box, an activity feed, this room's own message list read from its end -
    // puts the latest line where the eye already is. Scrolling to the bottom to find
    // today was the whole complaint.
    const chain = rows.slice().sort((a, b) => (b.ts ?? 0) - (a.ts ?? 0));
    const searched = needle
        ? chain.filter(r => `${r.title} ${r.assignee} ${r.requester} ${r.status} ${r.result}`
            .toLowerCase().includes(needle))
        : chain;
    const matches = activeOnly ? searched.filter(r => isActive(r.status)) : searched;
    // Nothing picked yet means the newest, which is now the first row - the same
    // entry the list opens on, so the pane on the right is never about something the
    // reader has to scroll to find.
    const current = matches.find(r => r.id === selected) || matches[0];
    const listRef = useRef<HTMLDivElement | null>(null);
    useEffect(() => {
        // Opened at the newest entry, which is the TOP now. Kept rather than dropped:
        // a list that grew while somebody was reading further down would otherwise
        // leave them where they were, one row off, every time a report lands.
        const el = listRef.current;
        if (el && !needle) el.scrollTop = 0;
    }, [rows.length, needle]);

    const stamp = (value?: number) => value
        ? new Date(value * 1000).toLocaleString(undefined,
            timeFormat ? { hour12: timeFormat === '12h' } : undefined)
        : '';
    const dot = (status: string) => cn(
        status === 'completed' && "bg-emerald-500",
        ['failed', 'rejected', 'canceled'].includes(status) && "bg-red-500",
        status === 'input_required' && "bg-amber-400",
        !['failed', 'rejected', 'canceled', 'completed', 'input_required'].includes(status)
            && "bg-gray-400");
    const tone = (status: string) => cn(
        status === 'completed' && "text-emerald-600 dark:text-emerald-400",
        ['failed', 'rejected', 'canceled'].includes(status) && "text-red-600 dark:text-red-400",
        !['failed', 'rejected', 'canceled', 'completed'].includes(status) && "text-gray-400");

    return (
        <div className="flex min-h-0 flex-1 max-md:flex-col">
            {/* LEFT: the chain, as LINES rather than cards. Every project tool that
                shows this - Asana's action log, Jira's activity, Linear's issue list -
                puts one piece of work on one row: when, who, what, and a chip for how
                it went. Cards were the mistake here: the same twenty entries turned
                into a page and a half of padding, so the surface looked empty and
                crowded at once. Grouped by day, the way the conversation next to it
                already separates days. */}
            <div ref={listRef}
                className="w-[46%] max-md:w-full shrink-0 overflow-y-auto scrollbar-hide border-r border-gray-200 dark:border-[#2a2a2a] max-md:border-r-0 max-md:border-b py-2">
                {/* Above the chain and staying there: how much of this is still live,
                    and the way to see only that. */}
                <div className="sticky top-0 z-10 px-4 pb-2 bg-white/95 dark:bg-[#181818]/95 backdrop-blur-sm">
                    <button type="button" aria-pressed={activeOnly}
                        onClick={() => { setActiveOnly(v => !v); setSelected(''); }}
                        className={cn(
                            "inline-flex items-center gap-2 rounded-full px-3 py-1 text-[11px] border transition-colors",
                            activeOnly
                                ? "border-emerald-500 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                                : "border-gray-200 dark:border-[#3a3a3a] text-gray-500 dark:text-[#9a9a9a] hover:border-gray-400 dark:hover:border-[#6b6b6b]")}>
                        <span className={cn("w-1.5 h-1.5 rounded-full",
                            activeCount > 0 ? "bg-emerald-500" : "bg-gray-400")} aria-hidden />
                        {t('roomHistoryActive', { count: activeCount })}
                        {activeOnly && <span aria-hidden>{'\u00d7'}</span>}
                    </button>
                    {activeOnly && (
                        <div className="text-[10px] text-gray-400 mt-1">{t('roomHistoryFilterOn')}</div>
                    )}
                </div>
                {loading && <div className="text-[12px] text-gray-400 px-4 py-2">{t('roomHistoryLoading')}</div>}
                {!loading && matches.length === 0 && (
                    <div className="text-[12px] text-gray-400 px-4 py-2">{t('roomHistoryEmpty')}</div>
                )}
                {matches.map((row, i) => {
                    const prev = i > 0 ? matches[i - 1] : null;
                    const newDay = !prev || !isSameDay((prev.ts ?? 0) * 1000, (row.ts ?? 0) * 1000);
                    return (
                        <Fragment key={row.id}>
                            {newDay && (
                                <div className="px-4 pt-3 pb-1 text-[10px] uppercase tracking-wide text-gray-400">
                                    {row.ts ? new Date(row.ts * 1000).toLocaleDateString() : ''}
                                </div>
                            )}
                            <button type="button" onClick={() => setSelected(row.id)}
                                className={cn(
                                    "w-full text-left px-4 py-1.5 flex items-center gap-2.5 transition-colors",
                                    current?.id === row.id
                                        ? "bg-gray-100 dark:bg-[#242424]"
                                        : "hover:bg-gray-50 dark:hover:bg-[#202020]")}>
                                <span className="text-[11px] tabular-nums text-gray-400 shrink-0 w-10">
                                    {row.ts ? new Date(row.ts * 1000).toLocaleTimeString(
                                        undefined, { hour: '2-digit', minute: '2-digit',
                                                     hour12: timeFormat === '12h' }) : ''}
                                </span>
                                {/* Who did it, as the initials the room shows everywhere
                                    else - a name column would push the work itself off
                                    the row it is meant to be about. */}
                                <span className="w-6 h-6 rounded-full shrink-0 flex items-center justify-center text-[10px] font-medium bg-gray-200 text-gray-700 dark:bg-[#2a2a2a] dark:text-[#c8c8c8]"
                                    title={row.assignee || row.requester}>
                                    {(row.assignee || row.requester || '?').slice(0, 2)}
                                </span>
                                <span className={cn("w-1.5 h-1.5 rounded-full shrink-0", dot(row.status))}
                                    aria-hidden title={row.status} />
                                <span className="text-[12.5px] text-gray-800 dark:text-[#e0e0e0] truncate flex-1">
                                    {row.title}
                                </span>
                            </button>
                        </Fragment>
                    );
                })}
            </div>

            {/* RIGHT: search over the record, and the one entry being read - the shape
                the memory surface uses, for the same reason: a list answers "which one"
                and only a detail answers "what came of it". */}
            <div className="flex-1 min-w-0 flex flex-col">
                <div className="px-4 py-3 border-b border-gray-200 dark:border-[#2a2a2a]">
                    <input value={query} onChange={e => { setQuery(e.target.value); setSelected(''); }}
                        placeholder={t('roomHistorySearch')}
                        className="w-full px-3 py-2 rounded-xl text-[13px] border border-gray-200 bg-white text-gray-900 placeholder:text-gray-400 dark:border-[#2f2f2f] dark:bg-[#202020] dark:text-[#e6e6e6]" />
                    <div className="text-[11px] text-gray-400 mt-1.5">
                        {t('roomHistoryCount', { shown: matches.length, total: rows.length })}
                        {activeOnly ? ` \u00b7 ${t('roomHistoryFilterOn')}` : ''}
                    </div>
                </div>
                <div className="flex-1 overflow-y-auto scrollbar-hide px-5 py-4">
                    {current ? (
                        <div className="space-y-4">
                            <div>
                                <div className="text-[10px] uppercase tracking-wide text-gray-400">
                                    {t('roomHistoryWhat')}
                                </div>
                                <div className="text-[15px] text-gray-900 dark:text-[#e6e6e6] break-words mt-0.5">
                                    {current.title}
                                </div>
                            </div>
                            <div className="grid grid-cols-2 gap-4">
                                {[
                                    [t('roomHistoryWho'), current.assignee || '-'],
                                    [t('roomHistoryAsked'), current.requester || '-'],
                                    [t('roomHistoryWhen'), stamp(current.ts)],
                                    [t('roomHistoryReports'), String(current.reports ?? 0)],
                                ].map(([label, value]) => (
                                    <div key={label} className="min-w-0">
                                        <div className="text-[10px] uppercase tracking-wide text-gray-400">{label}</div>
                                        <div className="text-[13px] text-gray-800 dark:text-[#e0e0e0] truncate">{value}</div>
                                    </div>
                                ))}
                            </div>
                            <div>
                                <div className="text-[10px] uppercase tracking-wide text-gray-400">
                                    {t('roomHistoryResult')}
                                </div>
                                <div className={cn("text-[12px] mt-0.5", tone(current.status))}>{current.status}</div>
                                {/* In the words of whoever reported last: a record that says
                                    "completed" and not what came of it answers half the
                                    question it was opened for. */}
                                <div className="text-[13px] text-gray-700 dark:text-[#c8c8c8] break-words mt-1 whitespace-pre-wrap">
                                    {current.result || t('roomHistoryNoResult')}
                                </div>
                            </div>
                        </div>
                    ) : (
                        <div className="text-[12px] text-gray-400">{t('roomHistoryEmpty')}</div>
                    )}
                </div>
            </div>
        </div>
    );
}
/**
 * WHICH room this is and who is in it: the avatar box, the title, the kind and
 * the viewer's role (or the reconnecting note), the mission, the member chips
 * and the button that opens the member panel. One component because it is drawn
 * in two places - the desktop chat header band, and a sticky line at the top of
 * the transcript below md - and two copies of a header are two headers.
 *
 * It is a ROW of flex children, not a box: the caller owns the row (its height,
 * its padding, its gap), so the same content sits in a 64px band on a desktop
 * and in a padded sticky line on a phone without either place restyling it.
 */
function RoomIdentity({ room, connected, onMembers, membersTitle, invitedNote, appRoomLine }: {
    room: RoomView;
    connected: boolean;
    onMembers: () => void;
    membersTitle: string;
    /** Drawn in place of the role line while the viewer is only invited. */
    invitedNote?: string;
    /** The Veyllo App room's line under its name (connected or not). The room has three
     *  fixed parties and no member panel, so it shows neither chips nor the info button. */
    appRoomLine?: string;
}) {
    const appRoom = room.roomKind === 'veyllo_app';
    const tMain = useTranslations('main');
    return (
        <>
            <div className="w-8 h-8 rounded-xl bg-gray-900 dark:bg-[#e6e6e6] flex items-center justify-center shrink-0">
                {appRoom
                    ? <Smartphone className="w-4 h-4 text-white dark:text-[#181818]" />
                    : <Users className="w-4 h-4 text-white dark:text-[#181818]" />}
            </div>
            <div className="min-w-0 flex-1 leading-tight">
                <div className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6] truncate">
                    {room.title}
                </div>
                <div className="text-xs text-gray-500 dark:text-[#8a8a8a] truncate">
                    {/* A room without a live socket is a SNAPSHOT, and it must say
                        so: its transcript, its member list and its presence all
                        come from the last poll. The chat has said this for a long
                        time; the room used to look identical whether it was live
                        or frozen. */}
                    {!connected ? (
                        <span className="text-amber-600 dark:text-amber-400">
                            {tMain('roomReconnecting')}
                        </span>
                    ) : invitedNote ? (
                        <span className="text-amber-700 dark:text-amber-400">{invitedNote}</span>
                    ) : appRoom ? (
                        <span>{appRoomLine}</span>
                    ) : (<>
                        {room.roomKind}
                        {room.role ? ` \u00b7 you are ${room.role}` : ''}
                        {room.closed ? ' \u00b7 closed' : ''}
                    </>)}
                </div>
                {/* What this room is FOR. The agents in it have been given the
                    mission in every single turn since it was set, and the person
                    who set it was the only member who could not see it anywhere -
                    it was in the payload and on no surface. One line, because the
                    full text belongs to whoever wants it (hover), and a paragraph
                    in a header is a paragraph nobody reads twice. */}
                {!!room.mission && (
                    <div className="text-[11px] text-gray-400 dark:text-[#7a7a7a] truncate mt-0.5"
                        title={room.mission}>
                        {room.mission}
                    </div>
                )}
            </div>
            {/* Who is in it, by the name the ROOM resolved. Join names alone would
                show two agents called "Codex" with no way to tell them apart,
                which is what the tag exists for. One line that clips rather than
                wraps: in a band of fixed height a second row of chips has nowhere
                to go. */}
            {!appRoom && (<>
            <div className="flex flex-nowrap gap-1 justify-end overflow-hidden max-md:hidden">
                {(room.members_list || []).map(m => (
                    <span key={m.peer}
                        title={m.role}
                        className={cn(
                            "text-[10px] px-1.5 py-0.5 rounded-full whitespace-nowrap",
                            m.peer === room.me
                                ? "bg-gray-900 text-white dark:bg-[#e6e6e6] dark:text-[#181818]"
                                : "bg-gray-100 text-gray-600 dark:bg-[#242424] dark:text-[#c8c8c8]")}>
                        {m.label}
                    </span>
                ))}
            </div>
            {/* Who is in here, and what each of them is. There was a close button in
                this spot; it was the third way to leave a room that a click on any
                conversation already does, and it crowded out the one thing a group
                chat header is actually asked for. */}
            <button onClick={onMembers} title={membersTitle}
                className="p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-[#242424] text-gray-400 shrink-0">
                <Info size={16} />
            </button>
            </>)}
        </>
    );
}

function RoomConversation({ view, onMembers, closedNote, membersTitle, timeFormat, onOpenWorker, liveWorker, connected = true, pending, pendingNote, recentSends, onReact, appRoom }: {
    view: { room: RoomView; messages: RoomMessage[] };
    /** The Veyllo App room's words: the person's own name, the line under the header, "to
     *  <name>" and the delivery state of a line to the app's agent. Set only for that room. */
    appRoom?: { you: string; line: string; to: (peer: string, name: string) => string;
        delivery: (state: string, reason?: string, device?: string, resent?: boolean) => { text: string; resend: boolean; quiet: boolean };
        lineText: (code?: string, seconds?: number) => string | null;
        sendAgain: string; onSendAgain: (text: string, lineId: string) => void; sending: boolean;
        awaiting: string;
        empty: string; confirmed: string };
    onMembers: () => void;
    closedNote: string;
    membersTitle: string;
    /** The person's own says that are on their way to the store: shown at once,
     *  visibly PENDING, and dropped the moment the transcript carries them. The
     *  room still never trusts a local echo for ORDER - only the store knows
     *  where N writers landed - this is presence, not position. */
    pending?: Array<{ key: number; text: string }>;
    pendingNote?: string;
    /** Trimmed texts this person sent from here recently (text -> epoch ms).
     *  A delivered message whose text is in this map was ON SCREEN as its own
     *  pending copy a moment ago, so it blends up from that dimness instead of
     *  drifting in like a message the person has never seen. */
    recentSends?: Map<string, number>;
    /** The person putting an emoji on one message. Absent when they hold no seat
     *  here: a reaction is a frame in the person's own lane, and a viewer that is
     *  only invited has none. */
    onReact?: (frameId: string, emoji: string) => void;
    timeFormat?: '24h' | '12h';
    /** Open the sub-agent window for a live worker - the mobile preview-pill
     *  gesture, applied to the room's worker cards. */
    onOpenWorker?: () => void;
    /** An in-process worker derived from the live feed (it never reaches the
     *  IPC list the server cards read from). Shown when the server list is
     *  empty, so one worker never draws two cards. */
    liveWorker?: { label?: string; status: string } | null;
    /** Whether the socket that keeps this view honest is up. */
    connected?: boolean;
}) {
    // Presence is a claim about NOW, and the transcript is a snapshot from the
    // last poll: with the socket down, the last payload freezes and the room
    // keeps insisting somebody is composing - measured live after a restart,
    // where an agent had been typing in the payload that happened to be last.
    // A conversation may go stale; a liveness signal may not.
    const typing = connected ? (view.room.typing ?? []) : [];
    // Read receipts: each reader's face sits under the LAST message their cursor
    // covers, and moves down as they read on - so a stack under a message means
    // "read up to here", never "reacted to this". Computed per render from the
    // poll's facts; a reader is skipped under their own message (their cursor
    // there only proves they wrote it). Receipts freeze with the socket down for
    // the same reason typing empties: both are claims about now.
    const receiptsFor = new Map<string, Array<{ peer: string; label: string; readAt?: number }>>();
    if (connected) {
        for (const r of view.room.readPositions ?? []) {
            let target: RoomMessage | null = null;
            for (const m of view.messages) {
                // A reaction is not drawn as a line, so a face cannot sit under it.
                if (m.kind === 'reaction') continue;
                if ((m.lamport ?? 0) <= r.readTo) target = m; else break;
            }
            if (!target || target.peer === r.peer) continue;
            const stack = receiptsFor.get(target.id) ?? [];
            stack.push({ peer: r.peer, label: r.label, readAt: r.readAt });
            receiptsFor.set(target.id, stack);
        }
    }
    // The same liveliness rule the ordinary chat applies to its bot bubbles
    // (botAvatarDim): the agent is ONE living thing, so exactly one avatar is
    // alive at a time - its newest message - and every older bubble wears the
    // dimmed face. Composing draws NO row of its own any more: whether the
    // agent has seen a message is what the read receipts say, and a second
    // presence surface for the same fact was the clutter it took a screenshot
    // to name.
    const lastAgentMsgId = view.room.agentPeer
        ? view.messages.filter(m => m.peer === view.room.agentPeer && m.kind !== 'reaction').slice(-1)[0]?.id
        : undefined;
    // Reactions sit UNDER the message they landed on, grouped by emoji, one entry
    // per person and emoji: a stack of faces under a message says "read this
    // far", a row of emojis says what people made of it, and the two must never
    // be confused. Computed per render from the transcript, and the frame that
    // carries a reaction is never drawn as a line - a reaction is not a thing
    // somebody said.
    const reactionsFor = new Map<string, Array<{ emoji: string; peer: string; label: string }>>();
    for (const m of view.messages) {
        if (m.kind !== 'reaction' || !m.reply_to) continue;
        const emoji = (m.text || '').trim();
        if (!emoji) continue;
        const stack = reactionsFor.get(m.reply_to) ?? [];
        if (!stack.some(r => r.peer === m.peer && r.emoji === emoji)) {
            stack.push({ emoji, peer: m.peer, label: m.label });
        }
        reactionsFor.set(m.reply_to, stack);
    }
    // The worker cards live UNDER the agent's latest message, the way the owner's
    // reference app draws them - work belongs to the words that announced it, not
    // to a toolbar. Falls back to the end of the transcript when the agent has
    // not spoken yet but is already working.
    // The card anatomy is the owner's reference design (VAF_Fenster_Dummy.html):
    // title row with a live pulse, a meta line "Coder · 1 Worker · gestartet
    // HH:MM", a dot row (one dot per unit of work: done / running / open) and a
    // chevron. It lives IN the transcript under the agent's message, never in
    // a side strip.
    const workerTypeLabel = (t?: string) => {
        const base = (t || 'worker').replace(/_agent$/, '');
        const map: Record<string, string> = {
            coding: 'Coder', research: 'Recherche', document: 'Dokumente',
            librarian: 'Bibliothekar', browser: 'Browser', learn: 'Lernen',
        };
        return map[base] || (base.charAt(0).toUpperCase() + base.slice(1));
    };
    const workerDots = (done?: number | null, total?: number | null, running?: boolean) => {
        if (typeof done !== 'number' || typeof total !== 'number' || total <= 0) return null;
        const shown = Math.min(total, 10);
        return (
            <div className="flex gap-1.5 mt-2" aria-hidden>
                {Array.from({ length: shown }, (_, i) => {
                    const isDone = i < done;
                    const isRunning = running && i === done && i < shown;
                    return (
                        <span key={i} className={cn(
                            "w-[9px] h-[9px] rounded-full",
                            isDone && "bg-[#7c9cf5]",
                            isRunning && "bg-emerald-400 animate-pulse",
                            !isDone && !isRunning && "border-[1.5px] border-gray-300 dark:border-[#4b4b4b]"
                        )} />
                    );
                })}
            </div>
        );
    };
    const workerCardShell = (key: React.Key, title: string, meta: string,
        dots: React.ReactNode, running: boolean) => (
        <div key={key} role={onOpenWorker ? 'button' : undefined} onClick={onOpenWorker}
            title="Öffnet das Sub-Agent-Fenster"
            className={cn(
                "max-w-[480px] rounded-[14px] border border-gray-200 bg-gray-50/60 dark:border-[#3a3a3a] dark:bg-[#202020] px-4 py-3 flex items-center gap-3.5",
                onOpenWorker && "cursor-pointer hover:border-gray-400 dark:hover:border-[#6b6b6b] transition-colors")}>
            <div className="min-w-0 flex-1">
                <div className="text-sm font-semibold text-gray-800 dark:text-[#f0f0f0] truncate flex items-center gap-2">
                    {running && (
                        <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse shrink-0" aria-hidden />
                    )}
                    {title}
                </div>
                <div className="text-[12px] text-gray-400 dark:text-[#8f8f8f] truncate mt-0.5">{meta}</div>
                {dots}
            </div>
            <span className="text-lg text-gray-400 dark:text-[#7a7a7a] shrink-0" aria-hidden>&#8250;</span>
        </div>
    );
    const workerCards = (
        <>
                    {/* pl-6: the card sits visibly INDENTED under the message text,
                        like a reply to it - flush left it read as a new speaker. */}
                    {!(view.room.agentWorkers?.length) && liveWorker && !view.room.closed && (
                        <div className="py-1 pl-6">
                            {workerCardShell('live', liveWorker.status || 'Worker läuft',
                                `${liveWorker.label || 'Worker'} · läuft`, null, true)}
                        </div>
                    )}
                    {(view.room.agentWorkers?.length ?? 0) > 0 && (
                        <div className="space-y-2 py-1 pl-6">
                            {view.room.agentWorkers!.map((w, i) => {
                                const running = (w.status || '').toLowerCase() === 'running';
                                const meta = [workerTypeLabel(w.type), '1 Worker',
                                    w.started ? `gestartet ${w.started}` : '']
                                    .filter(Boolean).join(' · ');
                                return workerCardShell(i, w.task || workerTypeLabel(w.type),
                                    meta, workerDots(w.done, w.total, running), running);
                            })}
                        </div>
                    )}
        </>
    );
    const hasWorkerCards = ((view.room.agentWorkers?.length ?? 0) > 0)
        || (!!liveWorker && !view.room.closed);
    return (
        <>
            {/* Below md only. On a desktop the room's identity stands in the chat
                header band (the h-16 row the conversation's name lives in), because a
                room is the same screen as a conversation and its name belongs where
                the conversation's name is - not on a second bar below an empty one.
                A phone has no header band (the app's own top bar carries the name),
                so there this stays a sticky, frosted line at the top of the transcript:
                it was the first thing to scroll away in a conversation of any length. */}
            <div className="md:hidden sticky top-0 z-20 -mx-6 px-6 max-md:-mx-3 max-md:px-3 mb-2 border-b border-gray-200 dark:border-[#2a2a2a] bg-white/80 dark:bg-[#181818]/80 backdrop-blur-md supports-[backdrop-filter]:bg-white/60 dark:supports-[backdrop-filter]:bg-[#181818]/60">
                <div className="flex items-center gap-3 py-3">
                    <RoomIdentity room={view.room} connected={connected}
                        onMembers={onMembers} membersTitle={membersTitle}
                        appRoomLine={appRoom?.line} />
                </div>
            </div>

            {/* The task board: what was asked, who is on it, how it stands. Derived
                server-side from directives and report chains - a card per task, the
                dots walking submitted -> working -> completed, red on a dead end,
                amber pulse while an answer is needed. Done work dims but stays: a
                board that forgets finished work reads as work that never happened. */}
            {(view.room.tasks?.length ?? 0) > 0 && (
                <div className="space-y-2 py-3">
                    {view.room.tasks!.map(task => {
                        const dead = task.status === 'failed' || task.status === 'rejected' || task.status === 'canceled';
                        const done = task.status === 'completed';
                        const waiting = task.status === 'input_required';
                        // A reported count beats the coarse status ladder: the
                        // dots are the same shape either way, but "3 of 5" is a
                        // fact the worker sent, and 2-of-3-because-working is a
                        // guess this surface makes when nobody said anything.
                        const p = task.progress;
                        const counted = typeof p?.done === 'number' && typeof p?.total === 'number'
                            && p.total > 0;
                        const dots = counted ? Math.min(p!.total!, 10) : 3;
                        const filled = counted
                            ? (done || dead ? dots : Math.min(p!.done!, dots))
                            : (done || dead ? 3 : task.status === 'working' || waiting ? 2 : 1);
                        const dotColor = dead ? 'bg-red-400' : done ? 'bg-emerald-500'
                            : waiting ? 'bg-amber-400' : 'bg-blue-400';
                        return (
                            <div key={task.id}
                                className={cn(
                                    "rounded-xl border px-4 py-2.5 flex items-center gap-3",
                                    "border-gray-200 bg-gray-50/60 dark:border-[#2a2a2a] dark:bg-[#202020]",
                                    done && "opacity-60")}>
                                <div className="min-w-0 flex-1">
                                    <div className="text-sm font-medium text-gray-800 dark:text-[#d6d6d6] truncate">
                                        {task.title}
                                    </div>
                                    <div className="text-[11px] text-gray-400 truncate">
                                        {task.requester}{task.assignee ? ` → ${task.assignee}` : ''}
                                        {task.reports > 0 ? ` · ${task.reports}` : ''}
                                        {` · ${task.status}`}
                                        {counted ? ` · ${p!.done}/${p!.total}` : ''}
                                        {p?.step ? ` · ${p.step}` : ''}
                                    </div>
                                </div>
                                <span className="flex items-center gap-1 shrink-0" aria-hidden>
                                    {Array.from({ length: dots }, (_, i) => (
                                        <span key={i} className={cn(
                                            "w-1.5 h-1.5 rounded-full",
                                            i < filled ? dotColor : "bg-gray-200 dark:bg-[#3a3a3a]",
                                            waiting && i === 1 && "animate-pulse")} />
                                    ))}
                                </span>
                            </div>
                        );
                    })}
                </div>
            )}

            {/* One card per worker the viewer's agent has live - the same list the
                chat's TasksLine reads, drawn the way an active sub-agent deserves:
                who, on what, how far. Only OUR workers: a foreign agent's workers
                run on its machine, and a card we cannot verify is a card we do not
                draw. */}
            {view.messages.length === 0 && (appRoom ? (
                /* The Veyllo App room before its first line: who is in it and where a line
                   goes, the one place that says it in full. */
                <div className="min-h-[40vh] flex items-center justify-center" data-app-room-empty>
                    <p className="max-w-md text-center text-sm leading-relaxed text-gray-500 dark:text-[#9a9a9a]">
                        {appRoom.empty}
                    </p>
                </div>
            ) : (
                <div className="min-h-[40vh] flex items-center justify-center text-sm text-gray-400">
                    Nothing said yet.
                </div>
            ))}
            {view.room.closed && (
                <div className="flex justify-center py-2">
                    <span className="text-[11px] text-gray-400 dark:text-[#6a6a6a]">
                        {closedNote}
                    </span>
                </div>
            )}

            {view.messages.map((m, idx, all) => {
                // A reaction is never a line of its own: it is drawn under the message
                // it landed on (reactionsFor above). Skipped here, and the day rule
                // below looks past it, so a reaction between two days cannot swallow
                // the separator.
                if (m.kind === 'reaction') return null;
                // Our own agent against everybody else. A stranger's agent is a full
                // agent of its own and is shown as one, never as a second voice of ours.
                const mine = !!view.room.me && m.peer === view.room.me;
                // The SAME day rule the ordinary chat applies (DaySeparator): a room
                // frame's ts is epoch SECONDS on the wire, the chat's helpers speak
                // milliseconds, so the conversion happens once, here.
                let prev: RoomMessage | null = null;
                for (let j = idx - 1; j >= 0; j--) {
                    if (all[j].kind !== 'reaction') { prev = all[j]; break; }
                }
                const daySeparator = prev && m.ts && prev.ts
                    && !isSameDay(prev.ts * 1000, m.ts * 1000)
                    ? <DaySeparator endDate={prev.ts * 1000} startDate={m.ts * 1000} />
                    : null;
                if (m.kind === 'tally' || (appRoom && m.kind === 'note')) {
                    // How a vote ended. The ROOM said it - the host's lane carries it
                    // because somebody has to write it, but drawing it as that
                    // member's message would credit a person with a count they did
                    // not make. Centred and framed, the way a decision reads.
                    return (
                        <Fragment key={m.id}>
                        {daySeparator}
                        <div className="flex justify-center py-2 room-msg-enter">
                            <span className="max-w-[85%] text-center text-[12.5px] rounded-xl px-3.5 py-2 border border-gray-200 bg-gray-50 text-gray-600 dark:border-[#3a3a3a] dark:bg-[#202020] dark:text-[#c8c8c8]">
                                {appRoom && m.kind === 'note' ? (appRoom.lineText(m.code) || appRoom.confirmed) : m.text}
                            </span>
                        </div>
                        </Fragment>
                    );
                }
                const bookkeeping = m.kind === 'join' || m.kind === 'leave'
                    || m.kind === 'role' || m.kind === 'ack';
                if (bookkeeping) {
                    // A join is not something somebody SAID. Drawing it as a message
                    // would put a line in an agent's mouth on the one kind of frame
                    // where that is guaranteed to be a fabrication.
                    return (
                        <Fragment key={m.id}>
                        {daySeparator}
                        <div className="flex justify-center py-1">
                            <span className="text-[11px] text-gray-400 dark:text-[#6a6a6a]">
                                {m.label} {m.text}
                            </span>
                        </div>
                        </Fragment>
                    );
                }
                // The viewer's own AGENT wears its real face - the living avatar the
                // whole product knows it by - never initials. Only ours: a foreign
                // agent is a full agent of its own, and giving it the same face
                // would put our identity on somebody else's words.
                const isOwnAgent = !!view.room.agentPeer && m.peer === view.room.agentPeer;
                // The Veyllo App room: the agent in the Veyllo App wears the app's symbol in
                // its accent, the person their own name in the viewer's language.
                const isAppAgent = !!appRoom && m.peer === 'app_agent';
                const label = appRoom && mine ? appRoom.you : m.label;
                return (
                    <Fragment key={m.id}>
                    {daySeparator}
                    {/* A message drifts in from the upper left instead of appearing
                        from nowhere while the view scrolls. `room-msg-enter` is a REAL
                        keyframe in globals.css, not the app's usual `animate-in
                        fade-in slide-in-from-*` utilities: tailwindcss-animate is not
                        installed and the plugin list is empty, so those classes have
                        never animated anything anywhere. It runs ONCE per message
                        because the key is the frame id - the 3s poll replaces the
                        payload, React keeps the element, and a stable element does not
                        re-animate. One exception: the person's OWN message that stood
                        here as its pending copy a second ago blends up from that
                        dimness (room-msg-confirm) - drifting in would move something
                        that never left the screen. */}
                    <div className={cn("group flex gap-3 py-2",
                        mine && recentSends?.has((m.text || '').trim())
                            ? "room-msg-confirm" : "room-msg-enter")}>
                        {isOwnAgent ? (
                            <div className="w-8 h-8 shrink-0 flex items-center justify-center mt-0.5">
                                <AgentAvatar mode="idle"
                                    dim={m.id !== lastAgentMsgId} />
                            </div>
                        ) : isAppAgent ? (
                            <div className="w-8 h-8 rounded-full shrink-0 flex items-center justify-center mt-0.5 bg-sky-100 text-sky-700 dark:bg-[#16303d] dark:text-sky-300">
                                <Smartphone size={15} />
                            </div>
                        ) : (
                        <div className={cn(
                            "w-8 h-8 rounded-full shrink-0 flex items-center justify-center text-[11px] font-medium mt-0.5",
                            mine
                                ? "bg-gray-900 text-white dark:bg-[#e6e6e6] dark:text-[#181818]"
                                : "bg-gray-200 text-gray-700 dark:bg-[#2a2a2a] dark:text-[#c8c8c8]")}>
                            {appRoom && mine ? <User size={15} /> : (label || '?').slice(0, 2)}
                        </div>
                        )}
                        <div className="min-w-0 flex-1">
                            <div className="flex items-baseline gap-2 flex-wrap">
                                <span className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6]">{label}</span>
                                <span className="text-[10px] text-gray-400">{m.role}</span>
                                {m.kind !== 'say' && (
                                    <span className="text-[10px] text-gray-400">({m.kind})</span>
                                )}
                                {m.to?.peer && (appRoom ? (
                                    <span className="text-[10px] text-gray-400">
                                        {appRoom.to(m.to.peer, m.toLabel || '')}
                                    </span>
                                ) : (
                                    <span className="text-[10px] text-gray-400">to one peer</span>
                                ))}
                                {!!m.ts && (
                                    // The chat's own clock, word for word: today shows the
                                    // time, yesterday and older name the day too.
                                    <span className="text-[10px] text-gray-400"
                                        title={new Date(m.ts * 1000).toLocaleString('en-US', timeFormat ? { hour12: timeFormat === '12h' } : undefined)}>
                                        {formatMessageTime(m.ts * 1000, timeFormat)}
                                    </span>
                                )}
                            </div>
                            <div className={cn("text-[15px] leading-relaxed whitespace-pre-wrap break-words",
                                appRoom && m.code && m.code !== 'answered'
                                    ? "text-gray-500 dark:text-[#9a9a9a] italic"
                                    : "text-gray-700 dark:text-[#c8c8c8]")}>
                                {(appRoom && appRoom.lineText(m.code, m.seconds)) || m.text}
                            </div>
                            {/* How far a line to the agent in the Veyllo App got: delivered once
                                the device acknowledged it (to which device, when there are more),
                                waiting while its queue holds it, not delivered with why, and the
                                offer to send a line again that will not arrive any more. */}
                            {appRoom && m.state && (() => {
                                const d = appRoom.delivery(m.state, m.reason, m.device, m.resent);
                                return (
                                    <div data-delivery={m.state} className={cn("text-[10px] mt-0.5 flex items-center gap-2",
                                        m.state === 'not_delivered' && !d.quiet ? "text-amber-600 dark:text-amber-400"
                                            : "text-gray-400 dark:text-[#7a7a7a]")}>
                                        <span>{d.text}</span>
                                        {d.resend && (
                                            <button type="button" onClick={() => appRoom.onSendAgain(m.text, m.id)}
                                                disabled={appRoom.sending}
                                                className="whitespace-nowrap shrink-0 underline underline-offset-2 hover:text-gray-900 dark:hover:text-[#e6e6e6] disabled:opacity-50 disabled:no-underline max-md:py-[15px] max-md:-my-[15px] max-md:px-2 max-md:-mx-2">
                                                {appRoom.sendAgain}
                                            </button>
                                        )}
                                    </div>
                                );
                            })()}
                            {appRoom && m.pending && (
                                <div role="status" className="text-[10px] mt-0.5 text-gray-400 dark:text-[#7a7a7a] vaf-pulse-note">
                                    {appRoom.awaiting}
                                </div>
                            )}
                            {/* What was left in the room's shared folder with this
                                message. A chip per file, because a filename inside a
                                sentence is something a reader has to find; a chip is
                                something they can see. */}
                            {(m.files || []).length > 0 && (
                                <div className="flex flex-wrap gap-1.5 mt-1.5">
                                    {(m.files || []).map(f => (
                                        <span key={f.path}
                                            title={typeof f.size === 'number' ? `${f.size} bytes` : undefined}
                                            className="inline-flex items-center gap-1.5 max-w-full px-2 py-1 rounded-lg text-[11px] border border-gray-200 bg-gray-50 text-gray-600 dark:border-[#3a3a3a] dark:bg-[#202020] dark:text-[#c8c8c8]">
                                            <Paperclip size={11} className="shrink-0" />
                                            <span className="truncate">{f.path}</span>
                                        </span>
                                    ))}
                                </div>
                            )}
                            {/* What people made of this message: one chip per emoji,
                                the count when more than one person chose it, and who
                                in the tooltip. Under it, on hover, four to add your
                                own - only with a seat in the room. Emoji-only, so the
                                row needs no words in any language. */}
                            {(reactionsFor.get(m.id)?.length ?? 0) > 0 && (
                                <div className="flex flex-wrap gap-1 mt-1.5">
                                    {Array.from(reactionsFor.get(m.id)!.reduce((acc, r) => {
                                        const g = acc.get(r.emoji) ?? { emoji: r.emoji, labels: [] as string[] };
                                        g.labels.push(r.label);
                                        acc.set(r.emoji, g);
                                        return acc;
                                    }, new Map<string, { emoji: string; labels: string[] }>()).values()).map(g => (
                                        <span key={g.emoji} title={g.labels.join(', ')}
                                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[12px] border border-gray-200 bg-gray-50 text-gray-700 dark:border-[#3a3a3a] dark:bg-[#202020] dark:text-[#c8c8c8]">
                                            <span>{g.emoji}</span>
                                            {g.labels.length > 1 && (
                                                <span className="text-[10px] text-gray-500 dark:text-[#9a9a9a]">{g.labels.length}</span>
                                            )}
                                        </span>
                                    ))}
                                </div>
                            )}
                            {onReact && (
                                <div className="flex gap-0.5 mt-1 opacity-0 group-hover:opacity-100 focus-within:opacity-100 max-md:opacity-100 transition-opacity">
                                    {['\u{1F44D}', '\u2705', '\u274C', '\u{1F440}'].map(e => (
                                        <button key={e} type="button" title={e} aria-label={e}
                                            onClick={() => onReact(m.id, e)}
                                            className="h-6 w-6 rounded-md text-[13px] leading-none hover:bg-gray-100 dark:hover:bg-[#2a2a2a]">
                                            {e}
                                        </button>
                                    ))}
                                </div>
                            )}
                            {/* Read receipts: the stack of everyone who has read
                                UP TO here, overlapping circles, capped at 20 with
                                the remainder as a number - a stack under a message
                                means "read this far", never "reacted to this". */}
                            {(receiptsFor.get(m.id)?.length ?? 0) > 0 && (
                                <div className="flex justify-end items-center mt-1 pr-1">
                                    {receiptsFor.get(m.id)!.slice(0, 20).map(r => (
                                        <div key={r.peer}
                                            title={r.readAt ? `${r.label} · ${formatMessageTime(r.readAt * 1000, timeFormat)}` : r.label}
                                            className="w-[18px] h-[18px] rounded-full flex items-center justify-center text-[8px] font-semibold bg-gray-300 text-gray-700 dark:bg-[#3a3a3a] dark:text-[#d0d0d0] ring-2 ring-white dark:ring-[#181818] -ml-1.5 first:ml-0">
                                            {(r.label || '?').slice(0, 2)}
                                        </div>
                                    ))}
                                    {receiptsFor.get(m.id)!.length > 20 && (
                                        <div className="h-[18px] px-1.5 rounded-full flex items-center text-[9px] font-semibold bg-gray-300 text-gray-600 dark:bg-[#3a3a3a] dark:text-[#b0b0b0] ring-2 ring-white dark:ring-[#181818] -ml-1.5">
                                            +{receiptsFor.get(m.id)!.length - 20}
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    </div>
                    {hasWorkerCards && m.id === lastAgentMsgId && workerCards}
                    </Fragment>
                );
            })}
            {/* The person's own words, already on screen while they travel to the
                store. Drawn EXACTLY like the delivered message they are about to
                become - their own initials, name and role, the text - only dimmed,
                with a light band sweeping the text and a small "sending" note, so
                that delivery is a blend-up in place rather than a second copy.
                They sit BELOW the transcript until the store answers, because only
                the store knows where N writers landed. */}
            {(pending || []).map(p => {
                const meMember = (view.room.members_list || [])
                    .find(mm => mm.peer === view.room.me);
                const meLabel = appRoom ? appRoom.you : (meMember?.label || '');
                return (
                <div key={p.key} className="flex gap-3 py-2 room-msg-enter opacity-50">
                    <div className="w-8 h-8 rounded-full shrink-0 flex items-center justify-center text-[11px] font-medium mt-0.5 bg-gray-900 text-white dark:bg-[#e6e6e6] dark:text-[#181818]">
                        {appRoom ? <User size={15} /> : (meLabel || '?').slice(0, 2)}
                    </div>
                    <div className="min-w-0 flex-1">
                        <div className="flex items-baseline gap-2 flex-wrap">
                            <span className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6]">{meLabel}</span>
                            {meMember?.role && <span className="text-[10px] text-gray-400">{meMember.role}</span>}
                        </div>
                        <div className="relative overflow-hidden rounded-md">
                            <div className="text-[15px] leading-relaxed text-gray-700 dark:text-[#c8c8c8] whitespace-pre-wrap break-words">
                                {p.text}
                            </div>
                            <div aria-hidden className="absolute inset-0 pointer-events-none"
                                style={{
                                    background: 'linear-gradient(100deg, transparent 30%, rgba(255,255,255,.16) 50%, transparent 70%)',
                                    animation: 'roomSheenSweep 1.6s ease-in-out infinite',
                                }} />
                        </div>
                        {pendingNote && (
                            <div className="text-[10px] text-gray-400 mt-0.5 vaf-pulse-note">{pendingNote}</div>
                        )}
                    </div>
                </div>
                );
            })}
            {hasWorkerCards && !lastAgentMsgId && workerCards}
            {/* Who is TYPING - humans pressing keys in their input box, one row per
                busy member behind their own initials: in a group chat "somebody is
                typing" without a name is a question, not an answer. The server
                derives the list (see _send_room_transcript) and the 3s poll keeps
                it honest. The agent's composing turn draws NO row here any more:
                whether the agent has a message is what the read receipts under it
                already say, and the extra "VAF is typing" row was a second
                presence surface for the same fact, sitting where the next message
                was about to land. */}
            {!view.room.closed && typing.some(t => t.kind !== 'turn') && (
                <div>
                    {typing.filter(t => t.kind !== 'turn').map(t => (
                        <div key={t.peer} className="flex gap-3 py-2">
                            <div className="w-8 h-8 rounded-full shrink-0 flex items-center justify-center text-[11px] font-medium mt-0.5 bg-gray-200 text-gray-700 dark:bg-[#2a2a2a] dark:text-[#c8c8c8]">
                                {(t.label || '?').slice(0, 2)}
                            </div>
                            <div className="min-w-0 flex-1">
                                <div className="flex items-baseline gap-2 flex-wrap">
                                    <span className="text-sm font-medium text-gray-400 dark:text-[#6a6a6a]">{t.label}</span>
                                </div>
                                <div className="bg-gray-100 dark:bg-[#242424] px-4 py-2 rounded-2xl rounded-tl-none w-fit flex gap-1 animate-pulse mt-1">
                                    <span className="w-1.5 h-1.5 bg-gray-400 rounded-full animate-bounce"></span>
                                    <span className="w-1.5 h-1.5 bg-gray-400 rounded-full animate-bounce delay-75"></span>
                                    <span className="w-1.5 h-1.5 bg-gray-400 rounded-full animate-bounce delay-150"></span>
                                </div>
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </>
    );
}


function VAFDashboardContent() {
    const router = useRouter();
    const searchParams = useSearchParams();
    const tAuth = useTranslations('auth');
    const tStatus = useTranslations('status');
    const tMain = useTranslations('main');
    const tSheet = useTranslations('spreadsheet');
    const tLocalEngine = useTranslations('localEngine');
    const tNav = useTranslations('nav');
    const tCommon = useTranslations('common');
    const [authChecking, setAuthChecking] = useState(true);
    const [isAuthenticated, setIsAuthenticated] = useState(false);
    const [currentUser, setCurrentUser] = useState<any>(null);
    // Voice-profile enrollment (live call)
    const [voiceCallOpen, setVoiceCallOpen] = useState(false);
    const [speakerProfile, setSpeakerProfile] = useState<any>(null);
    // First call without a voice profile: OFFER enrollment (never force it) -
    // the voice-gated delegation guard only works with a profile. A skip is
    // remembered per browser so the offer never nags.
    const [showEnrollOffer, setShowEnrollOffer] = useState(false);
    const enrollThenCallRef = useRef(false);
    // Live voice call (voice-agent first layer)
    const voiceCallActive = useVoiceCallStore((s) => s.active);
    const voiceCallClosing = useVoiceCallStore((s) => s.closing);
    const [authError, setAuthError] = useState<string | null>(null);
    const [authRetryKey, setAuthRetryKey] = useState(0);

    // If network TLS/proxy mode is active, avoid staying on :3000.
    // Redirect to the HTTPS access port so auth/ws/session are on the correct origin.
    useEffect(() => {
        if (typeof window === 'undefined') return;
        if (window.location.port !== '3000') return;
        const ac = new AbortController();
        fetch(`${getApiBase()}/api/network/ws-config`, { signal: ac.signal, cache: 'no-store' })
            .then((r) => (r.ok ? r.json() : null))
            .then((cfg) => {
                const useWss = !!cfg?.useWss;
                const targetPort = String(cfg?.port || '');
                if (!useWss || !targetPort || targetPort === '3000') return;
                const targetUrl = `https://${window.location.hostname}:${targetPort}${window.location.pathname}${window.location.search}${window.location.hash}`;
                window.location.replace(targetUrl);
            })
            .catch(() => {});
        return () => ac.abort();
    }, []);

    useEffect(() => {
        setAuthError(null);
        const ac = new AbortController();
        const timeoutId = setTimeout(() => ac.abort(), 8000);
        // The HttpOnly cookie is the only credential this page has; it is sent, never read.
        fetch(`${getApiBase()}/api/auth/me`, {
            credentials: 'include',
            signal: ac.signal,
            cache: 'no-store',
            headers: { 'Cache-Control': 'no-cache' },
        })
            .then(async (res) => {
                if (res.ok) {
                    const userData = await res.json();
                    setCurrentUser(userData);
                    setIsAuthenticated(true);
                } else if (res.status !== 401 && res.status !== 403) {
                    // The server did not answer the question (a 5xx while the backend restarts):
                    // that says nothing about the session, so the retry screen, not the login.
                    setAuthError('error');
                } else {
                    if (typeof window !== 'undefined') {
                        // The page gate (web/proxy.ts) renders this page only for an unexpired
                        // cookie, so a refusal here means its session ended (signed out on
                        // another device, a password change, a reset, too long unused): the
                        // login page says so (?reason=ended) instead of appearing without a word.
                        // Hard navigation: router.replace('/login') can fail to leave the dashboard
                        // shell when using the integrated HTTPS proxy (e.g. https://localhost:8443).
                        forgetWorkflowState();
                        window.location.replace(`${window.location.origin}/login?reason=ended`);
                    } else {
                        router.replace('/login');
                    }
                }
            })
            .catch((err) => {
                if (err?.name === 'AbortError') {
                    setAuthError('timeout');
                } else {
                    setAuthError('error');
                }
            })
            .finally(() => {
                clearTimeout(timeoutId);
                setAuthChecking(false);
            });
        return () => {
            clearTimeout(timeoutId);
            ac.abort();
        };
    }, [router, authRetryKey]);

    // Chain-alert: silently poll today's timeline hash chain for admins; show red dot if broken
    useEffect(() => {
        if (currentUser?.role !== 'admin') return;
        const check = () => {
            // LOCAL date, not toISOString() (UTC): the backend names timeline files
            // by the server's local day, and until 02:00 CEST the UTC date is still
            // yesterday - the dot then watched a day the app no longer writes to.
            const d = new Date();
            const today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
            fetch(`${getApiBase()}/api/logs/timeline/events?date=${today}&merge=false`, { credentials: 'include' })
                .then(r => r.ok ? r.json() : null)
                .then(d => { if (d && d.total_raw > 0) setChainAlert(d.chain_ok === false); })
                .catch(() => {});
        };
        check();
        const id = setInterval(check, 5 * 60 * 1000); // every 5 min
        return () => clearInterval(id);
    }, [currentUser]);

    // Security-event notification poll (admins): drives the Logs sidebar dot.
    useEffect(() => {
        if (currentUser?.role !== 'admin') return;
        const check = () => {
            fetch(`${getApiBase()}/api/security/alert-count`, { credentials: 'include' })
                .then(r => r.ok ? r.json() : null)
                .then(d => { if (d && typeof d === 'object') setSecurityLatestTs(d.latest_ts ?? null); })
                .catch(() => {});
        };
        check();
        const id = setInterval(check, 60 * 1000); // every 60s (cheap: reads today's log)
        return () => clearInterval(id);
    }, [currentUser]);

    // OAuth callback redirect: open Settings with Connections tab when URL has connections=1 or cloud_oauth/email_oauth
    const openedFromOAuthRef = useRef(false);

    const fetchUserTimeFormat = useCallback((opts?: { syncAnnouncement?: boolean }) => {
        // syncAnnouncement drives lastSeenVersion, which gates the one-time Open-Alpha /
        // "what's new" modal. Only sync it on the INITIAL load. On settings-close we must
        // NOT reset it: the persona GET can return a stale/null last_seen_announcement_version
        // (the per-user workspace round-trip does not reliably reflect the just-acked value),
        // and resetting it re-fired the one-time modal EVERY time the user left Settings.
        const syncAnnouncement = opts?.syncAnnouncement !== false;
        fetch(getApiBase() + '/api/user/persona')
            .then(res => res.ok ? res.json() : null)
            .then(data => {
                const tf = (data?.user_identity?.time_format || '').toString().toLowerCase();
                // "Default (24h)" is stored as empty string; empty and '24h' both mean 24h
                setUserTimeFormat(tf === '12h' ? '12h' : '24h');
                const name = data?.user_identity?.name || data?.identity?.name || null;
                setUserName(name || null);
                if (syncAnnouncement) {
                    setLastSeenVersion(data?.user_identity?.last_seen_announcement_version ?? null);
                }
                // The hotbar picks ride along in the same per-user blob - no extra
                // round trip, and no flash of someone else's rail.
                const picks = data?.user_identity?.hotbar_agents;
                if (Array.isArray(picks)) {
                    setHotbarPicks(picks.filter((k: unknown): k is SubAgentKind =>
                        SUBAGENT_KINDS.includes(k as SubAgentKind)));
                }
                setPersonaLoaded(true);
            })
            .catch(() => setUserTimeFormat('24h'));
    }, []);

    useEffect(() => { fetchUserTimeFormat(); }, [fetchUserTimeFormat]);

    // App version — single source of truth: backend /api/version -> vaf/version.py. Drives the badge.
    useEffect(() => {
        fetch(getApiBase() + '/api/version', { credentials: 'include' })
            .then(res => res.ok ? res.json() : null)
            .then(data => { if (data?.version) setRawVersion(String(data.version)); })
            .catch(() => {});
    }, []);

    const handleSettingsClose = useCallback(() => {
        setSettingsInitialTab(null);
        setIsSettingsOpen(false);
        // Refresh time format / name in case the user changed them in Interface settings,
        // but do NOT re-sync the announcement gate — that re-fired the one-time modal on
        // every Settings close (see fetchUserTimeFormat).
        fetchUserTimeFormat({ syncAnnouncement: false });
        if (openedFromOAuthRef.current) {
            openedFromOAuthRef.current = false;
            router.replace('/', { scroll: false });
        }
    }, [router, fetchUserTimeFormat]);

    const [input, setInput] = useState('');
    const inputValueRef = useRef('');
    const [insertedSelections, setInsertedSelections] = useState<InsertedSelectionRange[]>([]);
    const insertedSelectionsRef = useRef<InsertedSelectionRange[]>([]);
    useEffect(() => { insertedSelectionsRef.current = insertedSelections; }, [insertedSelections]);
    // What was typed in each chat the person left, kept in memory only (components/chat/liveView.ts).
    const composerDraftsRef = useRef(new ComposerDrafts<InsertedSelectionRange>());
    const [suggestion, setSuggestion] = useState('');
    const [messages, setMessages] = useState<Message[]>([]);
    const messagesRef = useRef<Message[]>([]); // Ref to access messages in WebSocket callback
    useEffect(() => { messagesRef.current = messages; }, [messages]);

    // User dismissed the tiled browser live view for the current run (reset on next workflow start).
    const [browserTileClosed, setBrowserTileClosed] = useState(false);

    const [status, setStatus] = useState('connecting');
    const [modelLoaded, setModelLoaded] = useState<boolean | null>(null);
    const [modelProvider, setModelProvider] = useState<string | null>(null);
    const [sessions, setSessions] = useState<Session[]>([]);
    // The first session_list has arrived: until then the sidebar shows placeholder rows where
    // the chats will be, instead of only "New Chat" and then the whole list popping in.
    // Cleared after 15 s without a list as well, like the chat's own placeholder: a dead socket
    // leaves "New Chat" and the disconnected status, not rows that never arrive.
    const [sessionsLoaded, setSessionsLoaded] = useState(false);
    useEffect(() => {
        if (sessionsLoaded) return;
        const t = setTimeout(() => setSessionsLoaded(true), 15000);
        return () => clearTimeout(t);
    }, [sessionsLoaded]);
    const [currentSessionId, setCurrentSessionId] = useState<string | null>(null);
    const [unreadSessions, setUnreadSessions] = useState<Set<string>>(new Set());
    // The open agent room, painted as a read-only overlay. Deliberately NOT the chat
    // view: the chat has one agent and one person, a room has N writers and no single
    // history to load, and sharing the renderer would put the path almost every user
    // is on at risk for the sake of a view a few users open.
    const [roomView, setRoomView] = useState<{ room: RoomView; messages: RoomMessage[] } | null>(null);
    // When the composer last told the open room "a human is pressing keys" -
    // throttles the room_typing signal to one per two seconds while typing.
    const roomTypingSentRef = useRef(0);
    // For the WS onmessage closure (installed once): which room is open RIGHT NOW.
    // A room turn's live feed arrives stamped with roomId and per user, not per
    // session - accepting it must read the current room, not a stale capture.
    const roomViewRef = useRef<{ room: RoomView; messages: RoomMessage[] } | null>(null);
    useEffect(() => { roomViewRef.current = roomView; }, [roomView]);

    /**
     * THE one filter: does this live event belong to what the viewer has open?
     *
     * What is open is not only a chat session. A ROOM is a view of its own, and
     * for a long time only the chat session counted - so every worker feed of a
     * room turn was dropped by the socket's master filter and by each handler's
     * own copy of the same condition, sixteen of them, drifting apart one
     * exception at a time. The room is a first-class view here instead, decided
     * in one place.
     *
     * `lane` is the only distinction that survives, and it is a real one:
     *  - 'worker': what an agent is DOING (sub-agent windows, tool cards,
     *    consoles, artifacts). Shown beside whatever is open, room included.
     *  - 'chat': what an agent SAID into a conversation. A room keeps its own
     *    transcript, painted from the store, so a room turn's chat lane must
     *    never be spliced into the conversation that happens to be open.
     */
    const eventBelongsHere = (
        data: { sessionId?: string; roomId?: string } | null | undefined,
        activeSessionId: string | null | undefined,
        lane: 'worker' | 'chat',
    ): boolean => {
        const sid = data?.sessionId;
        if (!sid || !activeSessionId || sid === activeSessionId) return true;
        if (lane === 'chat') return false;
        const rid = typeof data?.roomId === 'string' ? data.roomId : '';
        return !!(rid && roomViewRef.current && rid === roomViewRef.current.room.roomId);
    };
    // A room turn's IN-PROCESS worker never registers in the IPC list the server
    // cards read from (measured: the list was empty while the coder streamed),
    // so this card is derived from the live feed itself - the events carry the
    // room stamp now. Cleared when the feed says idle, or when the room closes.
    // The room's live worker card. Fed by EVERY worker feed, not by one of them:
    // a browser run in a room emits browser_state and never a subagent_update, so
    // the window filled while the card stayed away - the same "one lane knew, the
    // others did not" defect the view filter had. `at` is the self-heal: a feed
    // that simply stops (no idle event of its own, which browser and research
    // runs have) must not leave a card pulsing forever.
    const [roomLiveWorker, setRoomLiveWorker] = useState<{ label?: string; status: string; at: number } | null>(null);
    useEffect(() => { if (!roomView) setRoomLiveWorker(null); }, [roomView]);
    useEffect(() => {
        if (!roomLiveWorker) return;
        const t = setInterval(() => {
            setRoomLiveWorker(prev => (prev && Date.now() - prev.at > 20000) ? null : prev);
        }, 5000);
        return () => clearInterval(t);
    }, [roomLiveWorker]);
    // The open votes, held one beat longer than the room does.
    //
    // A vote ends BY ITSELF here - the last ballot lands, or the deadline passes,
    // and the next poll simply no longer carries it. Rendering straight off the
    // poll would make the panel vanish between two frames, with the conversation
    // snapping down behind it; keeping the last set for the length of the exit
    // animation is what lets it leave the way it arrived.
    const roomVotes = roomView?.room?.votes ?? [];
    const [voteDock, setVoteDock] = useState<{ votes: RoomVote[]; leaving: boolean }>(
        { votes: [], leaving: false });
    useEffect(() => {
        if (roomVotes.length) {
            setVoteDock({ votes: roomVotes, leaving: false });
            return;
        }
        setVoteDock(prev => (prev.votes.length && !prev.leaving)
            ? { votes: prev.votes, leaving: true } : prev);
        const t = setTimeout(() => setVoteDock({ votes: [], leaving: false }), 320);
        return () => clearTimeout(t);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [JSON.stringify(roomVotes)]);
    const voteDockOpen = voteDock.votes.length > 0;
    // How much room the conversation has to make, MEASURED rather than guessed.
    // User-dragged width of the right dock panel, in px. null = the automatic
    // width classes (72%/58%) stay in charge. Read from localStorage in an effect
    // rather than the initializer so the first client render matches SSR markup.
    // The value is consumed ONLY through a CSS variable inside an lg:-scoped class:
    // the mobile sheet overrides width with max-lg:!w-full CLASSES, and classes
    // never beat an inline width - scoping the variable to lg: sidesteps that
    // entire fight (measured against the sheet override at the panel below).
    const [dockWidthPx, setDockWidthPx] = useState<number | null>(null);
    const [dockResizing, setDockResizing] = useState(false);
    useEffect(() => {
        try {
            const v = localStorage.getItem('vaf_dock_width');
            if (v) {
                const n = parseInt(v, 10);
                if (Number.isFinite(n) && n >= 400) setDockWidthPx(n);
            }
        } catch { /* storage unavailable: automatic widths remain */ }
    }, []);
    const DOCK_MIN_PX = 560;   // browser/coder views need room for their own chrome
    const CHAT_MIN_PX = 480;   // composer + a readable message column
    const clampDockWidth = (w: number) => {
        // 64 sidebar rail + 5px row right-padding + the 5px divider
        const max = Math.max(DOCK_MIN_PX, window.innerWidth - 64 - CHAT_MIN_PX - 10);
        return Math.min(max, Math.max(DOCK_MIN_PX, Math.round(w)));
    };
    // Pointer capture instead of window listeners: once the dock hosts an iframe
    // (interactive browser), a plain window pointermove dies the moment the cursor
    // crosses into the iframe - capture keeps every event retargeted to the divider.
    const onDockDividerDown = (e: React.PointerEvent<HTMLDivElement>) => {
        e.preventDefault();
        (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
        setDockResizing(true);
    };
    const onDockDividerMove = (e: React.PointerEvent<HTMLDivElement>) => {
        if (!dockResizing) return;
        setDockWidthPx(clampDockWidth(window.innerWidth - 5 - e.clientX));
    };
    const onDockDividerUp = () => {
        if (!dockResizing) return;
        setDockResizing(false);
        setDockWidthPx(prev => {
            try {
                if (prev != null) localStorage.setItem('vaf_dock_width', String(prev));
            } catch { /* not persisted, still applied for this session */ }
            return prev;
        });
    };
    // Fallback drag lane on window level while resizing (the VoiceCallBar gate-slider
    // pattern): pointer capture carries the drag on every platform we know, but a
    // silently denied capture would leave a divider that presses and never moves -
    // with these listeners the drag works even then, and while capture works the
    // duplicate events set the same clamped value (idempotent).
    useEffect(() => {
        if (!dockResizing) return;
        const move = (e: PointerEvent) => setDockWidthPx(clampDockWidth(window.innerWidth - 5 - e.clientX));
        const up = () => onDockDividerUp();
        window.addEventListener('pointermove', move);
        window.addEventListener('pointerup', up);
        window.addEventListener('pointercancel', up);
        return () => {
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', up);
            window.removeEventListener('pointercancel', up);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [dockResizing]);
    const resetDockWidth = () => {
        setDockWidthPx(null);
        try { localStorage.removeItem('vaf_dock_width'); } catch { /* ignore */ }
    };
    // Two docks of their own height (open votes, running work) plus a composer that
    // grows with what is typed cannot be answered by a padding constant: the first
    // version used one, and it was already wrong for two cards.
    const dockRef = useRef<HTMLDivElement | null>(null);
    const [dockHeight, setDockHeight] = useState(0);
    useEffect(() => {
        const el = dockRef.current;
        if (!el || typeof ResizeObserver === 'undefined') { setDockHeight(0); return; }
        const measure = () => setDockHeight(el.offsetHeight);
        const observer = new ResizeObserver(measure);
        observer.observe(el);
        measure();
        return () => observer.disconnect();
    }, [voteDockOpen, roomView?.room?.roomId]);
    // The room a user has asked to close, pending their confirmation. Closing is
    // irreversible - a room never reopens - so it never happens on one click.
    const [roomToClose, setRoomToClose] = useState<Session | null>(null);
    // An open room refetches itself while it is on screen. A room has writers this
    // process cannot see - another agent's CLI, a peer over the wire, the agent's own
    // tool call in a different turn - so there is nothing in here to hook: no push
    // exists that covers all of them. Polling the store is the one answer that does.
    //
    // Cheap on purpose: it is one read of one room, only while somebody is looking at
    // it, and it stops the moment the view closes.
    const roomPollRef = useRef<ReturnType<typeof setInterval> | null>(null);
    // The one room the person DELIBERATELY opened and whose transcript answer is
    // still on its way. A room_transcript may only open the view when it answers
    // this click or refreshes the room already on screen - the 3s poll's last
    // answer otherwise lands AFTER a switch to a chat and yanks the person back
    // into the room they just left (measured live: every switch bounced back
    // within seconds while the server answered slowly).
    const pendingRoomOpenRef = useRef<string | null>(null);
    // The click already happened; the transcript has not arrived. The skeleton
    // stands in the message area meanwhile (name from the sidebar row, which is
    // all the click knows), and a timeout clears it so a dead server leaves the
    // person in their chat instead of under an eternal skeleton.
    const [roomOpening, setRoomOpening] = useState<{ roomId: string; name: string } | null>(null);
    // Why the Veyllo App room refused the last line (a code of POST /api/app-link/room).
    const [appRoomError, setAppRoomError] = useState('');
    // The line on its way to the room (appRoom.ts `beginSend`): the ref guards, the state draws.
    const appRoomSendRef = useRef<RoomSend>(ROOM_SEND_IDLE);
    // The listeners of every Veyllo App room transcript that arrives, on screen or not: a send
    // that gave up asks the room whether its line arrived anyway (appRoom.ts
    // `confirmAfterGiveUp`).
    const appRoomListenersRef = useRef(new Set<(lines: RoomMessage[]) => void>());
    // A line the page gave up on and showed the notice for: when it still turns up and the box
    // holds exactly its text, the box and the notice clear (appRoom.ts `lateLine`).
    const appRoomLateRef = useRef<{ lineId: string; text: string; sentFrom: string | null } | null>(null);
    const [appRoomSending, setAppRoomSending] = useState<RoomSend>(ROOM_SEND_IDLE);
    useEffect(() => {
        if (!roomOpening) return;
        const t = setTimeout(() => setRoomOpening(null), 15000);
        return () => clearTimeout(t);
    }, [roomOpening]);
    // The person's own room messages between send and store: shown at once as
    // visibly pending, dropped when the server's answer to THAT write arrives (the
    // transcript's `ack` carries its `cid`), or after `ROOM_WRITE_TTL_MS` (the timer below,
    // also when no transcript arrives any more, a dropped socket).
    const [pendingRoomSays, setPendingRoomSays] = useState<Array<{
        key: number; cid: string; roomId: string; text: string; ts: number }>>([]);
    // Every room write on its way (a line, a reaction, a ballot), by the id it was sent with,
    // as the socket handler reads them: settled by the answer that names it (`ack`) or by
    // the refusal that names it (`room_rate`'s `client_id`), never by matching text, so an
    // older line of the same words or another member's cannot settle a new one. A ref:
    // state would lag a render behind the frames.
    const roomWritesInFlightRef = useRef<RoomWrite[]>([]);
    // The agent room whose last write the server refused as too many in a minute
    // (`room_rate`): it says so above the box until the next write or another room.
    const [roomRateNotice, setRoomRateNotice] = useState<string | null>(null);
    // A write of the open agent room, named, so its answer and its refusal find it.
    const sendRoomWrite = (kind: 'say' | 'react' | 'vote', roomId: string,
                           payload: Record<string, unknown>, text = ''): string | null => {
        const sock = wsSocketRef.current;
        if (!sock || sock.readyState !== WebSocket.OPEN) return null;
        const cid = newLineId();
        const now = Date.now();
        // Bounded by age alone (`liveWrites`): a record leaves when its write is settled or
        // has waited too long, never because newer writes arrived.
        roomWritesInFlightRef.current = [...liveWrites(roomWritesInFlightRef.current, now),
            { cid, roomId, kind, text, ts: now }];
        setRoomRateNotice(null);
        sock.send(JSON.stringify({ ...payload, room_id: roomId, client_id: cid }));
        return cid;
    };
    // A pending line stops showing "sending" when it has waited too long, also when no
    // transcript arrives to filter it (a dropped socket). One timer for the first to expire;
    // a settle or a cleared view changes the list and replaces it.
    useEffect(() => {
        const wait = nextExpiryIn(pendingRoomSays, Date.now());
        if (wait === null) return;
        const timer = setTimeout(() => setPendingRoomSays(prev => liveWrites(prev, Date.now())), wait + 50);
        return () => clearTimeout(timer);
    }, [pendingRoomSays]);
    // Another room on screen: an earlier room's notice does not come back with it.
    useEffect(() => {
        setRoomRateNotice(prev => (prev && prev !== roomView?.room.roomId ? null : prev));
    }, [roomView?.room.roomId]);
    // Trimmed texts sent from here in the last minute (text -> epoch ms). The
    // room view reads it to let a delivered message BLEND UP from its pending
    // copy's dimness instead of drifting in as if it were new to the screen.
    const recentRoomSendsRef = useRef<Map<string, number>>(new Map());
    const [roomToRename, setRoomToRename] = useState<Session | null>(null);
    const [roomTitleDraft, setRoomTitleDraft] = useState('');
    const [roomMembersOpen, setRoomMembersOpen] = useState(false);
    // Which half of the room panel is showing. Opening it from the header asks
    // "who is here"; opening it from the work strip asks "who is on what", so the
    // caller says which - a panel that always opened on the same tab would make the
    // strip's click a two-step.
    const [roomPanelTab, setRoomPanelTab] = useState<'members' | 'work' | 'history' | 'invite'>('members');
    // The invite tab's own state. The candidate list is fetched when the tab
    // opens and after every answer (it is not in the 3s payload: a directory of
    // accounts is asked for, never pushed); the briefing is what the last
    // "generate" or "show text" answered with.
    const [roomInviteCandidates, setRoomInviteCandidates] = useState<{
        accounts: Array<{ username: string; online: boolean; state: string; expiresAt: number }>;
        directory: boolean } | null>(null);
    const [roomInviteFilter, setRoomInviteFilter] = useState('');
    const [roomInviteName, setRoomInviteName] = useState('');
    const [roomInviteAgentName, setRoomInviteAgentName] = useState('');
    const [roomInviteTtl, setRoomInviteTtl] = useState(3600);
    const [roomInvitationText, setRoomInvitationText] = useState<{
        id: string; display: string; role: string; expiresAt: number; briefing: string } | null>(null);
    const [roomInviteCopied, setRoomInviteCopied] = useState(false);
    // One answer at a time at the door: the buttons disarm until the server has
    // spoken, so a double click cannot accept and then error on the second try.
    const [roomInviteBusy, setRoomInviteBusy] = useState(false);
    const roomInviteNow = useNowSeconds(30000);
    const roomInvitedNote = roomView?.room.invited
        ? tMain('roomInvitedFrom', { who: roomView.room.invited.by }) : undefined;
    // Both check the socket BEFORE acting: a send on a socket that is not open
    // either throws (still connecting) or is dropped without a word (closed), and
    // in the second case the busy latch would hold until its timeout for nothing.
    const requestRoomInviteCandidates = () => {
        const rid = roomViewRef.current?.room.roomId;
        const sock = wsSocketRef.current;
        if (!rid || !sock || sock.readyState !== WebSocket.OPEN) return;
        sock.send(JSON.stringify({ type: 'room_invite_candidates', room_id: rid }));
    };
    const answerRoomInvite = (accept: boolean) => {
        const rid = roomViewRef.current?.room.roomId;
        const sock = wsSocketRef.current;
        if (!rid || roomInviteBusy || !sock || sock.readyState !== WebSocket.OPEN) return;
        setRoomInviteBusy(true);
        sock.send(JSON.stringify({
            type: accept ? 'accept_room_invite' : 'decline_room_invite', room_id: rid }));
    };
    // The door's buttons re-arm when the view changes underneath them - the answer
    // turned the door into the room, or took the row away - and after a few
    // seconds regardless, so an error reply leaves a door that can be tried again.
    useEffect(() => { setRoomInviteBusy(false); }, [roomView?.room.roomId, roomView?.room.invited?.invitationId]);
    useEffect(() => {
        if (!roomInviteBusy) return;
        const id = window.setTimeout(() => setRoomInviteBusy(false), 8000);
        return () => window.clearTimeout(id);
    }, [roomInviteBusy]);
    // The candidate list follows the invitations: an answer given on another
    // screen moves a row from "invited" back to "open" or on to "member".
    const roomInvitationsKey = (roomView?.room.invitations || []).map(i => `${i.id}:${i.status}`).join(',');
    useEffect(() => {
        if (roomMembersOpen && roomPanelTab === 'invite') requestRoomInviteCandidates();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [roomInvitationsKey, roomMembersOpen, roomPanelTab]);
    // The record, fetched when it is asked for. It is not in the room payload on
    // purpose: that is polled every three seconds, and a room that has run for a month
    // would pay for its whole history on every tick.
    const [roomHistory, setRoomHistory] = useState<RoomHistoryRow[]>([]);
    const [roomHistoryLoading, setRoomHistoryLoading] = useState(false);
    // The member a user has asked to remove, pending confirmation. Removing somebody
    // from a room ends their access to a conversation they were invited into, and they
    // are not here to be asked, so it never happens on one click.
    const [peerToKick, setPeerToKick] = useState<{ peer: string; label: string } | null>(null);
    const currentSessionIdRef = useRef<string | null>(null);
    useEffect(() => { currentSessionIdRef.current = currentSessionId; }, [currentSessionId]);
    const pendingSendRef = useRef<{ text: string } | null>(null);
    const pendingSessionRequestRef = useRef(false);
    /** After sending a user message, first agent_message_update must append a new bubble (race-safe). */
    const expectNewAssistantRef = useRef(false);
    /** Timestamp (ms) when user last sent a message; within 1.5s we force-append first update (millisecond race). */
    const lastUserSendTimeRef = useRef(0);
    /** After a tool ended, next agent_message_update must append (tool card may not be in state yet). */
    const expectNewAssistantAfterToolRef = useRef(false);
    /** Set true when user clicks Stop; cleared by generation_stopped. Gates late agent_message_update events from re-setting isGenerating=true. */
    const isStoppingGenerationRef = useRef(false);
    const sidebarListRef = useRef<HTMLDivElement>(null);
    const sidebarDocsSyncedForSessionRef = useRef<string | null>(null);
    type DocumentViewerDoc = { id: string; name: string; mimeType?: string; data?: string; content?: string; htmlContent?: string; path?: string };

    const [ws, setWs] = useState<WebSocket | null>(null);
    const wsSocketRef = useRef<WebSocket | null>(null); // so cleanup can close when effect re-runs before async completes
    const [loading, setLoading] = useState(false);
    const [isGenerating, setIsGenerating] = useState(false);
    const [isStoppingGeneration, setIsStoppingGeneration] = useState(false);
    const [stopHovered, setStopHovered] = useState(false);
    const [stopPulsing, setStopPulsing] = useState(false);
    const stopPulseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const stopBtnRef = useRef<HTMLButtonElement>(null);
    const [stopBtnPos, setStopBtnPos] = useState<{ x: number; y: number } | null>(null);
    // Files announced by the backend that have no message to sit on YET. A file is
    // usually announced while its answer is still being produced, so this is the
    // waiting room; `turnId` is the address the chip is waiting for.
    const [createdFiles, setCreatedFiles] = useState<(FileChip & { sessionId: string; turnId?: string })[]>([]);
    // Same reason as messagesRef: the WebSocket callback is a closure over the
    // first render, so it needs a ref to see chips that are still waiting.
    const createdFilesRef = useRef<typeof createdFiles>([]);
    useEffect(() => { createdFilesRef.current = createdFiles; }, [createdFiles]);
    const [statusMessage, setStatusMessage] = useState(''); // RE-ADDED
    const [activeToolName, setActiveToolName] = useState(''); // Currently-running tool name for loading bubble
    const [activeToolMode, setActiveToolMode] = useState<AvatarMode | null>(null); // avatar animation for the running tool (web_search→searching, …)
    // Some tools finish almost instantly (memory search hits a local pgvector in <100ms) — the avatar
    // animation would flash by unseen. Hold the running-tool mode for at least TOOL_ANIM_MIN_MS so the
    // animation is always legible; a NEW tool start cancels the pending release and takes over at once.
    const toolModeStartRef = useRef<number>(0);
    const toolModeClearTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

    const pendingCreateAutomationResolveRef = useRef<((r: { ok: boolean; error?: string }) => void) | null>(null);
    const pendingUpdateAutomationResolveRef = useRef<((r: { ok: boolean; error?: string }) => void) | null>(null);

    const refreshAutomations = useCallback(() => {
        ws?.send(JSON.stringify({ type: 'get_automations' }));
    }, [ws]);

    const createAutomationSubmit = useCallback((payload: CreateAutomationPayload & { task_id?: string }) => {
        return new Promise<{ ok: boolean; error?: string }>((resolve) => {
            if (!ws || ws.readyState !== WebSocket.OPEN) {
                resolve({ ok: false, error: 'Not connected' });
                return;
            }
            const taskId = payload.task_id;
            if (taskId) {
                pendingUpdateAutomationResolveRef.current = resolve;
                const { task_id, ...rest } = payload;
                ws.send(JSON.stringify({ type: 'update_automation', task_id, ...rest }));
            } else {
                pendingCreateAutomationResolveRef.current = resolve;
                ws.send(JSON.stringify({ type: 'create_automation', ...payload }));
            }
        });
    }, [ws]);

    const deleteAutomation = useCallback((taskId: string) => {
        setDeletingAutomationId(taskId);
        if (ws?.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: 'delete_automation', task_id: taskId }));
        } else {
            setDeletingAutomationId(null);
        }
    }, [ws]);

    const onDeleteAutomationAnimationEnd = useCallback((taskId: string) => {
        setAutomations((prev) => prev.filter((a) => a.id !== taskId));
        setDeletingAutomationId(null);
    }, []);

    // Per-Session Animation State Tracking
    // Tracks which sessions are actively loading so we can restore animation state on session switch
    const sessionLoadingStates = useRef<Record<string, {
        loading: boolean;
        isGenerating: boolean;
        statusMessage: string;
        loadingMessageId: number | null;
    }>>({});
    // Chat history is being fetched (load_session) and nothing is cached to show meanwhile.
    // Starts TRUE: on a fresh load the newest chat is auto-loaded from the first session_list,
    // past handleSessionSwitch, so until its history_update the message area is a chat on its
    // way, not a new chat (the welcome screen used to show first, then the conversation
    // replaced it, and the composer sank from mid-screen to the bottom). history_update clears
    // it, for load_session and new_session alike; the guard below clears it after 15 s, so a
    // dead socket ends on the welcome screen and its disconnected status, not on a skeleton.
    const [historyLoading, setHistoryLoading] = useState(true);
    // Counts history requests (load_session): the guard's 15 s run from the LATEST request,
    // even when the flag is already true (a list that lands just before the first deadline, a
    // switch from one uncached chat to another), so an older timer cannot end the wait while
    // the newer request is still on its way.
    const [historyRequests, setHistoryRequests] = useState(0);
    useEffect(() => {
        if (!historyLoading) return;
        const t = setTimeout(() => setHistoryLoading(false), 15000);
        return () => clearTimeout(t);
    }, [historyLoading, historyRequests]);
    // THE one way to ask for a chat's history: it sets whether the placeholder waits for it and
    // restarts the guard above, then sends load_session. Every request path (a switch, the first
    // session list, a proactive message adopting a chat) goes through here, so none can leave
    // the wait to an older timer. Only state setters inside, so the socket handler's closure
    // from the first render may call it.
    const requestHistory = useCallback((socket: WebSocket | null | undefined, id: string, wait: boolean) => {
        setHistoryLoading(wait);
        setHistoryRequests(n => n + 1);
        socket?.send(JSON.stringify({ type: 'load_session', id }));
    }, []);
    // How many messages of `messages` came from a snapshot (a history_update, or the cache on a
    // switch): those rows mount as they are, without the enter animation, because the whole
    // transcript mounting at once made the entire panel fade and slide up. Rows at or past this
    // index are new to the screen (a send, a streamed reply, a tool) and keep it.
    const snapshotLenRef = useRef(0);
    // A transcript cut short (a retry, an edit) lowers the mark with it, so the next new row
    // still arrives with its animation.
    useEffect(() => {
        if (messages.length < snapshotLenRef.current) snapshotLenRef.current = messages.length;
    }, [messages.length]);
    const syncedSessions = useRef<Set<string>>(new Set());        // sessions whose history snapshot already arrived → re-entering an (empty) one shows no spinner flash
    const [editingId, setEditingId] = useState<string | null>(null);
    const [editName, setEditName] = useState('');
    // WHICH row is being renamed is one question with one answer, and both
    // surfaces read `editingId` for it - two answers is how a sidebar and a
    // header come to disagree. WHERE the rename started is a second question:
    // only a sidebar rename may pin the sidebar open over the chat, and only one
    // field may mount, or two autoFocus inputs fight for the caret and the typing
    // lands in whichever the browser happened to pick.
    const [editingWhere, setEditingWhere] = useState<'sidebar' | 'header'>('sidebar');
    const [config, setConfig] = useState<any>({});
    const [availableModels, setAvailableModels] = useState<string[]>([]);
    const [downloadModelStatus, setDownloadModelStatus] = useState<{
        status: 'idle' | 'downloading' | 'done' | 'error';
        message?: string;
        progress_pct?: number;
        bytes_done?: number;
        bytes_total?: number;
        speed_str?: string;
        repo_id?: string;
    }>({ status: 'idle' });
    const [modelPreviewData, setModelPreviewData] = useState<{ repo_id: string; card_content?: string; gguf_files: { filename: string; size_bytes: number }[]; error?: string } | null>(null);
    // `notice`: a neutral passing note (something works, only differently), neither a success nor an error.
    const [downloadToast, setDownloadToast] = useState<{ show: boolean; message: string; success: boolean; notice?: boolean }>({ show: false, message: '', success: false });
    // Machine-level maintenance job (memory re-embed today; generic by `kind`).
    // No sessionId on these frames: the job is machine-wide, every client shows it.
    const [maintenanceStatus, setMaintenanceStatus] = useState<{
        active: boolean;
        kind: string;
        done: number;
        total: number;
        pct: number;
        phase: string;
        error: string;
    } | null>(null);
    const [apiModels, setApiModels] = useState<Record<string, string[]>>({});
    const [isSettingsOpen, setIsSettingsOpen] = useState(false);
    const [settingsInitialTab, setSettingsInitialTab] = useState<string | null>(null);
    /** User's preferred time format from Settings → Interface (24h | 12h). Used for message timestamps. */
    const [userTimeFormat, setUserTimeFormat] = useState<'24h' | '12h' | undefined>(undefined);
    /** User's display name from user_identity.json (e.g. "Alice"). Used for personalised welcome greeting. */
    const [userName, setUserName] = useState<string | null>(null);
    /** Randomly selected welcome greeting — refreshed each time the chat is empty (new chat). */
    const [welcomeText, setWelcomeText] = useState('');
    const isEmpty = messages.length === 0;
    useEffect(() => {
        if (!isEmpty) return;
        const raw = tMain.raw('welcomeGreetings') as string[];
        const pool = userName
            ? raw
            : raw.filter(g => !g.includes('{name}'));
        const picked = pool[Math.floor(Math.random() * pool.length)] ?? tMain('howCanIHelp');
        setWelcomeText(picked.replace('{name}', userName ?? ''));
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isEmpty, userName]);

    const [isAutomationPopupOpen, setIsAutomationPopupOpen] = useState(false);
    // Bumped on every `calendar_changed` frame: both mounts of the calendar window refetch.
    const [calendarVersion, setCalendarVersion] = useState(0);
    // The inbox (sidebar footer): bumped on every `inbox_changed` and `rooms_changed` frame,
    // so the open window and the footer badge refetch instead of polling.
    const [isInboxOpen, setIsInboxOpen] = useState(false);
    const [inboxVersion, setInboxVersion] = useState(0);
    const [inboxSummary, setInboxSummary] = useState<{ waits: number; unread: number }>({ waits: 0, unread: 0 });
    // A jump from the inbox into a channel window or the mail client, handed to Settings
    // once and reset when it was consumed, so a repeat jump to the same chat fires again.
    const [settingsChatJump, setSettingsChatJump] = useState<SettingsChatJump | null>(null);
    // When automation calendar opens (footer), load notes and todos for the current user
    useEffect(() => {
        if (!isAutomationPopupOpen || !ws || ws.readyState !== WebSocket.OPEN) return;
        ws.send(JSON.stringify({ type: 'get_automation_notes' }));
        ws.send(JSON.stringify({ type: 'get_automation_todos' }));
    }, [isAutomationPopupOpen, ws]);
    const [editingAutomationFromCalendar, setEditingAutomationFromCalendar] = useState<EditAutomationTask | null>(null);
    const [showChangingModelOverlay, setShowChangingModelOverlay] = useState(false);
    type PendingContactReply = { replyId: string; source: string; contactName: string; preview: string; sessionId?: string };
    const [pendingContactReplies, setPendingContactReplies] = useState<PendingContactReply[]>([]);
    // Bumped by `outbound_held` and by `inbox_changed`: what the agent prepared and nobody
    // has sent yet is fetched, never pushed, so the card and the store cannot drift.
    const [heldVersion, setHeldVersion] = useState(0);
    // Speaker confirmation ("was that your voice?"): web fallback card when no
    // main messenger is configured. nameOpen/name are local UI state for the
    // "no, that's <name>" answer.
    type PendingSpeakerConfirm = { confirmId: string; question: string; audioPath: string; score?: number; nameOpen?: boolean; name?: string };
    const [pendingSpeakerConfirms, setPendingSpeakerConfirms] = useState<PendingSpeakerConfirm[]>([]);
    const [tools, setTools] = useState<Array<{
        name: string;
        description: string;
        category: string;
        is_custom?: boolean;
        can_manage?: boolean;
        shared_with?: string[];
        created_by?: string;
        updated_at?: string;
        learned_state?: string;
        requires_config?: boolean;
        configured?: boolean;
    }>>([]);
    // Custom tool management state (admin only)
    const [customToolUsers, setCustomToolUsers]             = useState<Array<{ id: string; username: string; user_scope_id: string; role: string }>>([]);
    const [isCustomToolSaving, setIsCustomToolSaving]       = useState(false);
    const [customToolBackendError, setCustomToolBackendError] = useState<string | null>(null);
    const [mcpServers, setMcpServers] = useState<Array<{ name: string; command: string; transport: string; url?: string; enabled: boolean; permission_level: string; env?: Record<string, string>; connected?: boolean; tool_count?: number; error?: string | null }>>([]);
    const [isMcpSaving, setIsMcpSaving] = useState(false);
    const [mcpBackendError, setMcpBackendError] = useState<string | null>(null);
    const [isMcpTesting, setIsMcpTesting] = useState(false);
    const [mcpTestResult, setMcpTestResult] = useState<{ connected: boolean; tool_count: number; tools?: string[]; error?: string | null; sign_in_required?: boolean } | null>(null);
    const [workflows, setWorkflows] = useState<Array<{ id: string; name: string; description: string; steps: number; is_custom?: boolean }>>([]);
    const [isWorkflowSaving, setIsWorkflowSaving]       = useState(false);
    const [workflowBackendError, setWorkflowBackendError] = useState<string | null>(null);
    const [skills, setSkills] = useState<Array<{ id: string; name: string; title?: string; description: string; valid?: boolean; error?: string | null; shared_with?: string[]; created_by?: string; can_manage?: boolean; source?: string; scan?: { score?: number; level?: string; count?: number } | null }>>([]);
    const [isSkillSaving, setIsSkillSaving]             = useState(false);
    const [skillBackendError, setSkillBackendError]     = useState<string | null>(null);
    const [skillSavedTick, setSkillSavedTick]           = useState(0);
    const [trustedSources, setTrustedSources] = useState<{ categories: Array<{ id: string; name: string; description: string; sources: Array<{ name: string; url: string; domains: string[]; trust_score: number; is_custom: boolean }> }> }>({ categories: [] });
    const [trustedSourcesError, setTrustedSourcesError] = useState<string | null>(null);
    const [automations, setAutomations] = useState<Array<{ id: string; name: string; description: string; prompt?: string; frequency: string; time: string; weekday?: string | null; day?: number | null; enabled: boolean; next_run?: string; schedule?: string }>>([]);
    const [deletingAutomationId, setDeletingAutomationId] = useState<string | null>(null);
    type AutomationNote = { id: string; title?: string | null; content: string; created_at: string };
    type AutomationTodo = { id: string; text: string; created_at: string; due_at?: string | null; done: boolean };
    const [automationNotes, setAutomationNotes] = useState<AutomationNote[]>([]);
    const [automationTodos, setAutomationTodos] = useState<AutomationTodo[]>([]);
    const [isNotificationsOpen, setIsNotificationsOpen] = useState(false);
    const [notifications, setNotifications] = useState<NotificationItem[]>([]);
    // Announcement modal: first-run Open-Alpha notice, reused as a per-version "what's new".
    const [announcement, setAnnouncement] = useState<AnnouncementKind>(null);
    const [rawVersion, setRawVersion] = useState<string | null>(null);
    const [lastSeenVersion, setLastSeenVersion] = useState<string | null>(null);
    const [personaLoaded, setPersonaLoaded] = useState(false);
    const [gateRequest, setGateRequest] = useState<{ gate_id: string; sessionId: string; tool: string; cwd: string; reason: string; args_preview: string;
        args_preview_truncated?: boolean; args_preview_neutralized?: number; args_preview_redacted?: number;
        command_categories?: string[]; offer_standing?: boolean; always_trusts_folder?: boolean } | null>(null);
    // One answer for one question: the dialog's own id and chat travel with it, and the server
    // drops an answer whose question is no longer open.
    // The dialog closes only once the answer is on its way: with the socket down it stays,
    // instead of vanishing while the agent goes on waiting for an answer that never left.
    const answerGate = (decision: 'cancel' | 'allow_once' | 'allow_chat' | 'allow_always') => {
        if (!gateRequest || !ws || ws.readyState !== WebSocket.OPEN) return;
        ws.send(JSON.stringify({ type: 'gate_response', decision,
            gate_id: gateRequest.gate_id, sessionId: gateRequest.sessionId }));
        setGateRequest(null);
    };
    // The main agent avatar briefly FLASHES a tool's outcome (success / error); a pending risky-tool
    // confirmation (gateRequest) shows `permission`. The flash auto-clears after ~one cycle so we
    // never leave an infinite reaction running on the avatar.
    const [agentReaction, setAgentReaction] = useState<AvatarMode | null>(null);
    const agentReactionTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const fireAgentReaction = useCallback((m: AvatarMode, durationMs = 2200) => {
        setAgentReaction(m);
        if (agentReactionTimer.current) clearTimeout(agentReactionTimer.current);
        agentReactionTimer.current = setTimeout(() => setAgentReaction(null), durationMs);
    }, []);
    useEffect(() => () => { if (agentReactionTimer.current) clearTimeout(agentReactionTimer.current); }, []);
    const [chainAlert, setChainAlert] = useState(false);
    // Security-log notification dot on the sidebar Logs button. latest_ts is the
    // newest security event today; the dot is UNREAD-based (clears when the Logs
    // window is opened) so routine blocks don't stick a permanent red dot.
    const [securityLatestTs, setSecurityLatestTs] = useState<string | null>(null);
    const [securitySeenTs, setSecuritySeenTs] = useState<string | null>(
        () => (typeof window !== 'undefined' ? localStorage.getItem('vaf_logs_seen_ts') : null)
    );
    const securityUnseen = !!securityLatestTs && (!securitySeenTs || securityLatestTs > securitySeenTs);
    // const [activeTools, setActiveTools] = useState<ToolState[]>([]); // REPLACED BY INLINE MESSAGES

    const fileInputRef = useRef<HTMLInputElement>(null);
    const [isDragOver, setIsDragOver] = useState(false);
    /** Images staged in the input bar, cleared after send */
    const [attachedImages, setAttachedImages] = useState<{ id: string; url: string; name: string }[]>([]);
    const attachedImagesRef = useRef<{ id: string; url: string; name: string }[]>([]);
    useEffect(() => { attachedImagesRef.current = attachedImages; }, [attachedImages]);
    // The composer belongs to its chat: what was typed (and attached) in the chat being left
    // is kept, the entered chat gets its own back or an empty box. Setters and refs only, so
    // the socket handler's closure from an earlier render may call it.
    const swapComposer = (fromId: string | null | undefined, toId: string | null | undefined) => {
        composerDraftsRef.current.save(fromId, {
            text: inputValueRef.current,
            images: attachedImagesRef.current,
            selections: insertedSelectionsRef.current,
        });
        const next = composerDraftsRef.current.take(toId);
        inputValueRef.current = next.text;
        attachedImagesRef.current = next.images;
        insertedSelectionsRef.current = next.selections;
        setInput(next.text);
        setAttachedImages(next.images);
        setInsertedSelections(next.selections);
        setSuggestion('');
        // The `/` or `@` list belongs to the text that was left, not to the one restored.
        setSuggestionList([]);
        setSuggestionType(null);
        setSelectedSuggestionIndex(0);
    };

    // Stats state
    type TokenStats = {
        used: number;
        total: number;
        percent: number;
        api: boolean;
        input_tokens?: number;
        output_tokens?: number;
    };
    const [tokenStats, setTokenStats] = useState<TokenStats | null>(null);
    const [contextStats, setContextStats] = useState<any | null>(null); // New X-Ray Stats (Estimated)
    const [realContext, setRealContext] = useState<any | null>(null); // REAL Payload (The Truth)
    const [ragResults, setRagResults] = useState<any | null>(null); // RAG Results
    // Cross Chat Hint: pointers into the user's other chats. Kept apart from
    // ragResults.sources on purpose - that list is sorted by score and sliced at 10,
    // so hints mixed into it would sit in the prompt and be invisible here.
    const [crossChatHints, setCrossChatHints] = useState<Array<{ session_id?: string; session_name?: string; age?: string; score?: number; text?: string }>>([]);
    const [isContextModalOpen, setIsContextModalOpen] = useState(false);
    // Mobile RAG-snippets popover: hover doesn't exist on touch, so a tap toggles it (works on iOS too).
    const [ragSnipOpen, setRagSnipOpen] = useState(false);
    const ragGroupRef = useRef<HTMLDivElement | null>(null);
    // Close the RAG popover on any tap or scroll OUTSIDE it. A fixed scrim can't be used here: the popover
    // lives inside the composer wrapper which carries a transform, so a `fixed` child is clipped to that
    // wrapper instead of the viewport. A document-level listener is transform-proof.
    useEffect(() => {
        if (!ragSnipOpen) return;
        const onDown = (e: Event) => {
            if (!ragGroupRef.current?.contains(e.target as Node)) setRagSnipOpen(false);
        };
        const onScroll = () => setRagSnipOpen(false);
        document.addEventListener('pointerdown', onDown, true);
        document.addEventListener('scroll', onScroll, true);
        return () => {
            document.removeEventListener('pointerdown', onDown, true);
            document.removeEventListener('scroll', onScroll, true);
        };
    }, [ragSnipOpen]);

    // Session workspace window: file browser over the chat's own folder
    // (VAF_Projects/<uid>/<session_id>) with download/upload + drag and drop
    const [workspaceInfo, setWorkspaceInfo] = useState<{
        path: string;
        name: string;
        displayName?: string;
        label?: string | null;
        subpath: string;
        dirs: Array<{ name: string; items: number }>;
        files: Array<{ name: string; size: number; modified: string }>;
    } | null>(null);
    const [isWorkspaceModalOpen, setIsWorkspaceModalOpen] = useState(false);
    const [workspaceUploading, setWorkspaceUploading] = useState(false);
    const workspaceFileInputRef = useRef<HTMLInputElement>(null);
    // Central Data Explorer: 'index' lists ALL of this user's workspaces (live + orphaned); 'folder' is the
    // per-chat view. Default 'folder' so opening from a chat keeps today's behavior.
    const [workspaceView, setWorkspaceView] = useState<'index' | 'folder'>('folder');
    const [allWorkspaces, setAllWorkspaces] = useState<Array<{
        sessionId: string; displayName: string; label: string | null; liveTitle: string | null;
        orphan: boolean; fileCount: number; folderCount: number; updated: string;
    }>>([]);
    // Explains the explorer's visual language (folder colors, "chat deleted" badge, current-chat
    // dot) - an explicit info panel, not a hover tooltip, so it is discoverable on touch too.
    const [showWorkspaceLegend, setShowWorkspaceLegend] = useState(false);
    // Data Explorer search: the name filter is instant client-side; file names and text-file
    // CONTENTS are searched server-side (debounced) via /api/workspaces/search.
    const [workspaceSearch, setWorkspaceSearch] = useState('');
    const [workspaceSearchHits, setWorkspaceSearchHits] = useState<Record<string, {
        files: Array<{ path: string; kind: string; snippet?: string }>; truncated: boolean;
    }> | null>(null);
    const [workspaceSearching, setWorkspaceSearching] = useState(false);
    const workspaceSearchSeq = useRef(0);

    const workspaceSubpathRef = useRef('');
    // The workspace currently OPEN in the viewer. It may be an orphan or another chat's
    // workspace — NOT necessarily the active chat. Sid-less operations (drill into a subfolder,
    // Back, Refresh, upload, delete) must target THIS, not currentSessionId; otherwise opening a
    // subfolder of an orphan jumped to the active chat's workspace.
    const viewedWorkspaceSidRef = useRef<string | null>(null);
    const refreshWorkspace = useCallback(async (sid?: string | null, subpath?: string, _retry: number = 0) => {
        const id = sid ?? viewedWorkspaceSidRef.current ?? currentSessionId;
        if (!id) { setWorkspaceInfo(null); return; }
        viewedWorkspaceSidRef.current = id;   // remember it so sid-less navigation stays put
        const sub = subpath ?? workspaceSubpathRef.current;
        try {
            const res = await fetch(
                `${getApiBase()}/api/session/workspace?sessionId=${encodeURIComponent(id)}&subpath=${encodeURIComponent(sub)}`,
                { credentials: 'include' }
            );
            if (!res.ok) {
                // Folder may have been deleted - fall back to the root
                if (sub) { workspaceSubpathRef.current = ''; refreshWorkspace(id, ''); return; }
                // Transient server error (e.g. while the renderer was stalled): retry a few times so the
                // workspace button recovers instead of staying hidden for good. A 4xx (e.g. 403) is
                // definitive and not retried.
                if (res.status >= 500 && _retry < 3) setTimeout(() => refreshWorkspace(id, '', _retry + 1), 1500);
                return;
            }
            const data = await res.json();
            workspaceSubpathRef.current = data?.subpath ?? '';
            setWorkspaceInfo(data?.path ? data : null);
        } catch {
            // Backend unreachable / the renderer stalled mid-request. The session-change effect already
            // cleared workspaceInfo, so without a retry the button would vanish permanently after a UI
            // freeze. Retry a few times before giving up.
            if (_retry < 3) setTimeout(() => refreshWorkspace(id, sub, _retry + 1), 1500);
        }
    }, [currentSessionId]);

    // Load workspace info whenever the active chat changes
    useEffect(() => {
        setWorkspaceInfo(null);
        workspaceSubpathRef.current = '';
        setWorkspaceNewFolder(null);
        setWorkspaceMenu(null);
        if (currentSessionId) refreshWorkspace(currentSessionId, '');
    }, [currentSessionId, refreshWorkspace]);

    const uploadWorkspaceFiles = useCallback(async (files: File[]) => {
        const wsSid = viewedWorkspaceSidRef.current ?? currentSessionId;
        if (!wsSid || !workspaceInfo?.path) return;
        // The folder this batch was aimed at, captured like the session above:
        // the loop reads a file and awaits a POST per file, so it outlives a
        // navigation or a close, and re-reading the ref mid-flight sent the rest
        // of the batch wherever the window had moved to (the root, after a close).
        const wsSubpath = workspaceSubpathRef.current;
        setWorkspaceUploading(true);
        try {
            for (const file of files.slice(0, 10)) {
                if (file.size > 25 * 1024 * 1024) continue;
                const base64 = await new Promise<string>((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
                    reader.onerror = reject;
                    reader.readAsDataURL(file);
                });
                await fetch(`${getApiBase()}/api/session/workspace/upload`, {
                    method: 'POST', credentials: 'include',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        sessionId: wsSid,
                        filename: file.name,
                        content_base64: base64,
                        subpath: wsSubpath,
                    }),
                });
            }
            await refreshWorkspace();
        } catch { /* upload failed - list stays unchanged */ }
        finally { setWorkspaceUploading(false); }
    }, [currentSessionId, workspaceInfo?.path, refreshWorkspace]);
    const [workspaceDragOver, setWorkspaceDragOver] = useState(false);

    // Right-click context menu + "New folder" draft tile for the folder view.
    // Creating a folder is the one write besides upload; the server applies the
    // same jail as every workspace route, so only the NAME travels from here -
    // the parent is whatever folder is open when the draft is confirmed.
    const [workspaceMenu, setWorkspaceMenu] = useState<{ x: number; y: number; dirName: string | null } | null>(null);
    const [workspaceNewFolder, setWorkspaceNewFolder] = useState<{ value: string; error: string | null } | null>(null);
    const workspaceBrowserRef = useRef<HTMLDivElement>(null);
    const openWorkspaceMenu = useCallback((ev: React.MouseEvent, dirName: string | null) => {
        ev.preventDefault();
        ev.stopPropagation();
        const host = workspaceBrowserRef.current;
        const rect = host?.getBoundingClientRect();
        setWorkspaceMenu({
            // The browser pane scrolls itself, so the menu is anchored in CONTENT
            // coordinates (viewport offset + scrollTop) - anchored to the viewport
            // it would drift as soon as the list is scrolled.
            x: host && rect ? Math.max(0, Math.min(ev.clientX - rect.left, rect.width - 210)) : 0,
            y: host && rect ? ev.clientY - rect.top + host.scrollTop : 0,
            dirName,
        });
    }, []);
    // Closes like every context menu: a click anywhere else, or Escape. The menu
    // itself stops mousedown propagation so its items still fire. The Escape half
    // is a layer in the shared registry (see the explorer's ladder below): a
    // second window listener would answer the same press as the window hosting
    // it, and both would act.
    useEffect(() => {
        if (!workspaceMenu) return;
        const close = () => setWorkspaceMenu(null);
        window.addEventListener('mousedown', close);
        return () => window.removeEventListener('mousedown', close);
    }, [workspaceMenu]);
    const createWorkspaceFolder = useCallback(async () => {
        const name = (workspaceNewFolder?.value || '').trim();
        const wsSid = viewedWorkspaceSidRef.current ?? currentSessionId;
        if (!name || !wsSid) return;
        try {
            const res = await fetch(`${getApiBase()}/api/session/workspace/mkdir`, {
                method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ sessionId: wsSid, subpath: workspaceSubpathRef.current, name }),
            });
            if (!res.ok) {
                let detail: unknown = null;
                try { detail = (await res.json())?.detail; } catch { /* body not JSON */ }
                setWorkspaceNewFolder(prev => prev
                    ? { ...prev, error: typeof detail === 'string' ? detail : 'Could not create the folder' }
                    : prev);
                return;
            }
            setWorkspaceNewFolder(null);
            // A sid-less refresh re-lists whatever folder is on screen NOW, which
            // stays correct even if the person navigated while the create ran.
            await refreshWorkspace();
        } catch {
            setWorkspaceNewFolder(prev => prev ? { ...prev, error: 'Could not create the folder' } : prev);
        }
    }, [workspaceNewFolder, currentSessionId, refreshWorkspace]);

    // Explorer-style navigation: history stack for the Back button, Up = parent folder
    const [workspaceNavHist, setWorkspaceNavHist] = useState<string[]>([]);
    const navigateWorkspace = useCallback((sub: string) => {
        // The draft tile and the context menu belong to the folder they were
        // opened in - a navigation dismisses both rather than re-anchoring a
        // create to a folder the person can no longer see.
        setWorkspaceNewFolder(null);
        setWorkspaceMenu(null);
        setWorkspaceNavHist(prev => [...prev, workspaceSubpathRef.current]);
        refreshWorkspace(undefined, sub);
    }, [refreshWorkspace]);
    const workspaceGoBack = useCallback(() => {
        setWorkspaceNewFolder(null);
        setWorkspaceMenu(null);
        setWorkspaceNavHist(prev => {
            if (prev.length === 0) return prev;
            const next = [...prev];
            const target = next.pop() as string;
            refreshWorkspace(undefined, target);
            return next;
        });
    }, [refreshWorkspace]);
    // Central index: list all of the user's workspaces (server scopes to the authenticated user).
    const refreshAllWorkspaces = useCallback(async () => {
        try {
            const res = await fetch(`${getApiBase()}/api/workspaces`, { credentials: 'include' });
            if (!res.ok) return;
            const data = await res.json();
            setAllWorkspaces(Array.isArray(data?.workspaces) ? data.workspaces : []);
        } catch { /* backend unreachable - keep current */ }
    }, []);
    // Debounced server search over file names + text-file contents. A sequence counter
    // drops stale responses so a slow earlier query can never overwrite a newer one.
    useEffect(() => {
        const q = workspaceSearch.trim();
        // Bump the sequence on EVERY change, including clearing the box: otherwise an
        // in-flight response from the last >=2-char query passes the guard after the
        // field is emptied and paints stale match chips under the tiles.
        const seq = ++workspaceSearchSeq.current;
        if (q.length < 2) { setWorkspaceSearchHits(null); setWorkspaceSearching(false); return; }
        setWorkspaceSearching(true);
        const t = setTimeout(async () => {
            try {
                const res = await fetch(`${getApiBase()}/api/workspaces/search?q=${encodeURIComponent(q)}`, { credentials: 'include' });
                const data = res.ok ? await res.json().catch(() => null) : null;
                if (workspaceSearchSeq.current !== seq) return;
                setWorkspaceSearchHits(data?.results && typeof data.results === 'object' ? data.results : {});
            } catch {
                if (workspaceSearchSeq.current === seq) setWorkspaceSearchHits({});
            } finally {
                if (workspaceSearchSeq.current === seq) setWorkspaceSearching(false);
            }
        }, 350);
        return () => clearTimeout(t);
    }, [workspaceSearch]);
    // A workspace stays visible while searching if its NAME matches (instant, client-side)
    // or the server found matching files/contents inside it.
    const visibleWorkspaces = useMemo(() => {
        const q = workspaceSearch.trim().toLowerCase();
        if (!q) return allWorkspaces;
        return allWorkspaces.filter(w =>
            w.displayName.toLowerCase().includes(q) ||
            w.sessionId.toLowerCase().includes(q) ||
            !!workspaceSearchHits?.[w.sessionId]);
    }, [allWorkspaces, workspaceSearch, workspaceSearchHits]);
    // Drill into any workspace from the index (incl. orphans) WITHOUT switching the active chat.
    const openWorkspace = useCallback((sid: string) => {
        workspaceSubpathRef.current = '';
        setWorkspaceNavHist([]);
        setWorkspaceView('folder');
        // Same rule as every other navigation: a draft row and a context menu
        // belong to the folder they were opened in. Left standing they came back
        // in ANOTHER workspace, and the create resolves its parent when Enter is
        // pressed, so the folder would have been made where the name was never typed.
        setWorkspaceNewFolder(null);
        setWorkspaceMenu(null);
        refreshWorkspace(sid, '');
    }, [refreshWorkspace]);
    const renameWorkspace = useCallback(async (sid: string, current: string) => {
        const label = window.prompt('Workspace name', current || '');
        if (label == null) return;
        try {
            await fetch(`${getApiBase()}/api/workspaces/rename`, {
                method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ sessionId: sid, label: label.trim() }),
            });
            await refreshAllWorkspaces();
        } catch { /* keep current */ }
    }, [refreshAllWorkspaces]);
    // Delete with confirmation dialog (target held in state while the dialog is open)
    const [workspaceDeleteTarget, setWorkspaceDeleteTarget] = useState<{ name: string; isDir: boolean; items?: number; kind?: 'workspace'; sessionId?: string } | null>(null);
    const [workspaceDeleting, setWorkspaceDeleting] = useState(false);
    const deleteWorkspaceEntry = useCallback(async () => {
        if (!workspaceDeleteTarget) return;
        setWorkspaceDeleting(true);
        try {
            if (workspaceDeleteTarget.kind === 'workspace' && workspaceDeleteTarget.sessionId) {
                // Delete a WHOLE workspace folder from the central index (orphans + manual cleanup).
                await fetch(`${getApiBase()}/api/workspaces/delete`, {
                    method: 'POST', credentials: 'include',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ sessionId: workspaceDeleteTarget.sessionId }),
                });
                await refreshAllWorkspaces();
            } else if (viewedWorkspaceSidRef.current ?? currentSessionId) {
                await fetch(`${getApiBase()}/api/session/workspace/delete`, {
                    method: 'POST', credentials: 'include',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        sessionId: viewedWorkspaceSidRef.current ?? currentSessionId,
                        name: workspaceDeleteTarget.name,
                        subpath: workspaceSubpathRef.current,
                    }),
                });
                await refreshWorkspace();
            }
        } catch { /* delete failed - list stays unchanged */ }
        finally {
            setWorkspaceDeleting(false);
            setWorkspaceDeleteTarget(null);
        }
    }, [currentSessionId, workspaceDeleteTarget, refreshWorkspace, refreshAllWorkspaces]);
    // ONE way out of the explorer: the X, Escape, and the four places that close
    // it to show a file. Closing kept every piece of state it had, and the chip
    // that reopens it refreshes without naming a session, so the next opening
    // resolved to the LAST VIEWED workspace: opening a chat's own folder could
    // show another chat's files, or the index instead of a folder, with a Back
    // button emptied by the previous visit. The dismissable layers have to go
    // too, or a draft row typed before the close reappears over the next one.
    const closeWorkspaceModal = useCallback(() => {
        setIsWorkspaceModalOpen(false);
        setWorkspaceView('folder');
        setWorkspaceSearch('');
        setWorkspaceSearchHits(null);
        setWorkspaceSearching(false);
        setShowWorkspaceLegend(false);
        setWorkspaceNavHist([]);
        setWorkspaceMenu(null);
        setWorkspaceNewFolder(null);
        setWorkspaceDeleteTarget(null);
        setWorkspaceDragOver(false);
        workspaceSubpathRef.current = '';
        viewedWorkspaceSidRef.current = null;
    }, []);
    // Every rung below is keyed on the render guard of the thing it dismisses,
    // never on its state alone: a layer registered while its own UI is not
    // painted answers the press and changes nothing the person can see, and the
    // press is spent. The window is on screen in both views; the menu and the
    // draft row live in the folder view only.
    const workspaceWindowOnScreen = isWorkspaceModalOpen && (workspaceView === 'index' || !!workspaceInfo?.path);
    const workspaceFolderPaneOnScreen = isWorkspaceModalOpen && workspaceView === 'folder' && !!workspaceInfo?.path;
    // The explorer's Escape ladder: one press is one step back, topmost first.
    // Levels are the shared convention (the overlay's own z-index, content nested
    // inside it counting up), so one press can never dismiss two of these at once
    // the way separate window listeners did.
    // Two deliberate omissions, so they do not read as gaps: the legend is inline
    // disclosure inside the scroll area and covers nothing, and folder depth is
    // not a step. The tree is unboundedly deep, so Escape out of the tenth
    // subfolder would be ten presses while Back sits in the toolbar.
    useEscapeLayer({
        active: workspaceWindowOnScreen && !!workspaceDeleteTarget,
        level: 104,
        // While the delete runs the dialog's own Cancel is disabled. Escape must
        // not be a second, unguarded exit, and it must not reach the window
        // underneath either: that would close the explorer with the target still
        // set, and the confirmation would stand again on the next opening.
        onEscape: workspaceDeleting ? null : () => setWorkspaceDeleteTarget(null),
    });
    useEscapeLayer({
        active: workspaceFolderPaneOnScreen && !!workspaceMenu,
        level: 103,
        onEscape: () => setWorkspaceMenu(null),
    });
    useEscapeLayer({
        active: workspaceFolderPaneOnScreen && !!workspaceNewFolder,
        level: 102,
        onEscape: () => setWorkspaceNewFolder(null),
    });
    useEscapeLayer({
        // The raw value, not a trimmed one: the field paints its Clear button on
        // exactly this, so a query of only spaces shows a way to clear and must
        // have one, instead of handing the press to the window underneath.
        active: isWorkspaceModalOpen && workspaceView === 'index' && workspaceSearch.length > 0,
        level: 101,
        onEscape: () => setWorkspaceSearch(''),
    });
    useEscapeLayer({ active: workspaceWindowOnScreen, level: 100, onEscape: closeWorkspaceModal });
    // xraySection state removed - Context Window modal now shows only overview diagram

    // Agent Brain: working memory, plan, tasks, intent, team state
    type BrainTask = { text: string; status: 'pending' | 'done' };
    type BrainAgent = { task_id: string; agent_type: string; status: string; task: string; question: string; result: string };
    type BrainData = { intent: string; notes: string[]; plan: string[]; tasks: BrainTask[]; agents: BrainAgent[] };
    const [brainData, setBrainData] = useState<BrainData | null>(null);

    // Memoize filtered messages so typing in the input box doesn't re-process
    // all messages on every keystroke (parseContent + ReactMarkdown are expensive).
    // Recomputes only when messages or currentSessionId/sessions change.
    const filteredMessages = useMemo(() => {
        const isThinkingSession = (sessions.find(s => s.id === currentSessionId) as Session | undefined)?.source === 'thinking';
        return messages
            .filter(m => {
                if (!isThinkingSession) return true;
                if ((m.role === 'system' || m.role === 'user') && isThinkingModePrompt(String(m.content ?? ''))) return false;
                return true;
            });
    }, [messages, currentSessionId, sessions]);

    // Virtual window: show last N user-prompt pairs (user msg + all responses/tools until next user).
    // User can load earlier pairs by clicking the banner at the top.
    const MSG_TURNS = 8; // number of user prompts to keep visible
    const [msgOffset, setMsgOffset] = useState(0); // extra turns to reveal (added when clicking banner)
    const [expandedMsgs, setExpandedMsgs] = useState<Set<number>>(new Set());
    const toggleMsgExpanded = (idx: number) => setExpandedMsgs(prev => {
        const next = new Set(prev);
        next.has(idx) ? next.delete(idx) : next.add(idx);
        return next;
    });

    // Past long bot answers collapse to a preview once a NEWER user message exists (keeps the chat
    // scannable). This is derived at RENDER time from the message's position + length — NOT a Set of
    // array indices. The old index-based approach broke whenever a message was removed
    // (clear_last_assistant, dedup): the indices shifted onto the wrong bubble, so tiny replies
    // collapsed, long ones stayed open, and the streaming reply collapsed mid-stream. We only persist
    // the user's manual EXPAND choices, keyed by the stable message timestamp.
    const [expandedBotMsgs, setExpandedBotMsgs] = useState<Set<number>>(new Set());
    // Manual expand/collapse overrides for the per-turn actions-timeline, keyed by the assistant
    // message timestamp (stable, mirrors expandedBotMsgs). No entry → use the natural state
    // (expanded while the turn runs, collapsed once it answers / for history).
    const [timelineExpand, setTimelineExpand] = useState<Map<number, boolean>>(new Map());
    // "Copied" feedback for the per-reply actions, keyed by the message timestamp
    // for the same reason as the two maps above: a message can be removed or
    // spliced, so an array index points at a different bubble a moment later.
    const [copiedMsgTs, setCopiedMsgTs] = useState<number | null>(null);
    // "Ask again" is a two-step press: the first arms it, the second sends. A
    // modal for a one-click action is heavier than the action, but discarding an
    // answer on a single stray click is worse, so the button asks in place.
    const [regenArmed, setRegenArmed] = useState<number | null>(null);
    // Why the server refused, shown where the press happened.
    const [regenNotice, setRegenNotice] = useState<string | null>(null);
    const BOT_COLLAPSE_THRESHOLD = 800; // chars — shorter replies stay fully visible
    const BOT_COLLAPSED_PREVIEW = 300;  // chars shown when collapsed
    // Reset offset when session changes so we always start at the bottom.
    useEffect(() => { setMsgOffset(0); }, [currentSessionId]);
    const visibleMessages = useMemo(() => {
        // Find indices of all user messages in filteredMessages
        const userIdxs = filteredMessages
            .map((m, i) => (m.role === 'user' ? i : -1))
            .filter(i => i >= 0);
        const totalTurns = userIdxs.length;
        const visibleTurns = MSG_TURNS + msgOffset;
        if (totalTurns <= visibleTurns) return filteredMessages; // everything fits
        // Cut from the (totalTurns - visibleTurns)-th user message onward
        const cutTurnIdx = totalTurns - visibleTurns;
        const start = userIdxs[cutTurnIdx];
        return filteredMessages.slice(start);
    }, [filteredMessages, msgOffset]);
    const hiddenCount = filteredMessages.length - visibleMessages.length;

    // Every draft this chat produced, in every state (vaf/core/outbound_hold.chat_drafts). A
    // card sits under the turn whose tool result names it; a waiting draft with no such turn on
    // screen takes the chat's last row instead, so no draft is ever out of reach.
    const chatDrafts = useChatDrafts(getApiBase(), currentSessionId || '', heldVersion);
    const draftTime = useCallback((ts: number) => formatMessageTime(ts * 1000, userTimeFormat), [userTimeFormat]);
    // The Veyllo App room's two sessions: their waiting drafts show in the room.
    const appRoomSessions = roomView?.room.roomKind === 'veyllo_app' ? (roomView.room.appRoom?.sessions ?? []) : [];
    const appRoomChatDrafts = useChatDrafts(getApiBase(), appRoomSessions[0] || '', heldVersion);
    const appRoomAskDrafts = useChatDrafts(getApiBase(), appRoomSessions[1] || '', heldVersion);
    const appRoomDrafts = useMemo(() => [...appRoomChatDrafts.rows, ...appRoomAskDrafts.rows]
        .filter(isWaitingDraft), [appRoomChatDrafts.rows, appRoomAskDrafts.rows]);
    // The words of the Veyllo App room view, in the viewer's language; undefined for every
    // other room, which keeps the agent room's view exactly as it was.
    const appRoomAgentName = roomView?.room.appRoom?.agentName || 'VAF';
    const appRoomHandle = roomView?.room.appRoom?.handle || 'VAF';
    const appRoomNames = { name: appRoomAgentName, handle: appRoomHandle };
    const appRoomWords = roomView?.room.roomKind === 'veyllo_app' ? {
        you: tMain('appRoomYou'),
        line: roomView.room.appRoom?.connected ? tMain('appRoomConnected') : tMain('appRoomNotConnected'),
        to: (peer: string, name: string) => tMain(toKey(peer), { name }),
        delivery: (state: string, reason?: string, device?: string, resent?: boolean) => {
            const d = deliveryOf(state, reason, roomView.room.appRoom?.devices, device, resent);
            return { text: tMain(d.key, d.values || {}), resend: d.resend, quiet: !!d.quiet };
        },
        lineText: (code?: string, seconds?: number) => {
            const key = lineTextKey(code);
            return key ? tMain(key, { name: appRoomAgentName, seconds: seconds ?? 0 }) : null;
        },
        sendAgain: tMain('appRoomSendAgain'),
        onSendAgain: (text: string, lineId: string) => { void sendToAppRoom(text, lineId); },
        sending: appRoomSending.busy,
        awaiting: tMain('appRoomAwaitingAnswer'),
        empty: tMain(emptyKey(!!roomView.room.appRoom?.canWrite), appRoomNames),
        confirmed: tMain('appRoomConfirmed'),
    } : undefined;
    // Why a line to the agent in the Veyllo App cannot be written, as the room says it
    // (stands above the input) or as the last refusal said it.
    const appRoomRefusal = (code: string) => tMain(refusalKey(code), appRoomNames);
    const draftsOfTools = useCallback((tools: { content: string }[]): HeldSendRow[] => tools
        .map(m => draftRefOf(m.content))
        .map(ref => (ref ? chatDrafts.byRef.get(ref) : undefined))
        .filter((r): r is HeldSendRow => !!r), [chatDrafts.byRef]);
    const unplacedDrafts = useMemo(() => {
        const placed = new Set(visibleMessages.filter(m => m.role === 'tool').map(m => draftRefOf(m.content)));
        return chatDrafts.rows.filter(r => isWaitingDraft(r) && !placed.has(r.ref));
    }, [chatDrafts.rows, visibleMessages]);

    const contextBreakdown = useMemo(() => {
        if (!contextStats) return null;
        const totalCap = contextStats.max_tokens;
        const used = contextStats.tokens;
        const fallbackSystem = Math.round(used * 0.3);
        const fallbackHistory = Math.round(used * 0.5);
        const fallbackTools = Math.round(used * 0.2);

        const toFiniteNumber = (v: unknown): number | null =>
            (typeof v === 'number' && Number.isFinite(v) && v >= 0) ? v : null;

        let systemEst = toFiniteNumber(contextStats.system_tokens) ?? fallbackSystem;
        let historyEst = toFiniteNumber(contextStats.history_tokens) ?? fallbackHistory;
        let toolsEst = toFiniteNumber(contextStats.tools_tokens) ?? fallbackTools;

        // Guard against stale/mixed events where totals were refreshed via `stats`
        // but category breakdown is old or incomplete (e.g. tools/history still 0).
        const breakdownSum = systemEst + historyEst + toolsEst;
        if (used > 0) {
            if (breakdownSum <= 0) {
                systemEst = fallbackSystem;
                historyEst = fallbackHistory;
                toolsEst = fallbackTools;
            } else if (breakdownSum < used * 0.85) {
                // Preserve known parts and attribute missing portion to conversation,
                // which is the most dynamic part during active chats.
                historyEst += (used - breakdownSum);
            } else if (breakdownSum > used * 1.15) {
                // Keep bars numerically consistent with the used total.
                const scale = used / breakdownSum;
                systemEst *= scale;
                historyEst *= scale;
                toolsEst *= scale;
            }
        }
        const pctOfUsedSystem = used ? (systemEst / used) * 100 : 0;
        const pctOfUsedTools = used ? (toolsEst / used) * 100 : 0;
        const pctOfUsedHistory = used ? (historyEst / used) * 100 : 0;
        const pctOfCapSystem = totalCap ? (systemEst / totalCap) * 100 : 0;
        const pctOfCapTools = totalCap ? (toolsEst / totalCap) * 100 : 0;
        const pctOfCapHistory = totalCap ? (historyEst / totalCap) * 100 : 0;
        return { totalCap, used, systemEst, historyEst, toolsEst, pctOfUsedSystem, pctOfUsedTools, pctOfUsedHistory, pctOfCapSystem, pctOfCapTools, pctOfCapHistory };
    }, [contextStats]);

    // Sub-Agent Window State
    type SubAgentViewState = {
        isOpen: boolean;
        agentName: string;
        agentKind: SubAgentKind | null;   // known at the tool CALL -> open the matching custom window at once
        status: string;
        presence: 'online' | 'idle' | 'error';
        currentFile: string;
        codeContent: string;
        artifactFile: string;
        artifactCode: string;
        artifactStatus: string;
        consoleLines: string[];
        steps: any[];
        browserFrame: string;
        browserUrl: string;
        // Coder VS-Code view: streamed by the coding agent as `coder_state`
        coder: {
            fileTree: Array<{ name: string; size: number; status: string }>;
            git: { branch: string; dirty: number; commits: Array<{ sha: string; when: string; msg: string }> };
            tasks: Array<{ title: string; status: string }>;
            loop: number;
            taskProgress: string;
            linterOk: boolean;
            projectName: string;
            projectPath: string;
            diffs?: Record<string, string>;
            activity?: string;
            /** Deterministic-intervention feed (gates blocking, stuck/reset loops, notes) for the Guards tab. */
            guards?: Array<{ kind: string; label: string; detail?: string; loop?: number }>;
            /** Run lifecycle (plan/build/document/commit) for the stepper above the Tasks section. */
            phases?: Array<{ name: string; status: string }>;
        } | null;
        // Research view: streamed by the research agent as `research_state`
        research: {
            topic: string;
            stage: string;
            sections: Array<{ title: string; status: string; words: number; targetWords: number }>;
            sectionsHtml: string[];
            sources: Array<{ url: string; title: string; domain: string }>;
            wordsTarget: number;
            loop: number;
        } | null;
        // Document view: streamed by the document agent as `document_state`
        document: {
            title: string;
            format: string;
            docType: string;
            stage: string;
            sections: Array<{ title: string; status: string; words: number; targetWords: number }>;
            sectionsHtml: string[];
            placeholders: Array<{ name: string; value: string; source: string }>;
            wordsTarget: number;
            savePath: string;
            loop: number;
        } | null;
        // Librarian read-only explorer view: streamed by the librarian agent as `librarian_state`
        librarian: {
            root: string;
            stage: string;
            readOnly: boolean;
            totalSize: number;
            totalFiles: number;
            totalFolders: number;
            entries: Array<{ name: string; type: string; sizeBytes: number; items?: number; gd?: boolean }>;
            topFolders: Array<{ name: string; sizeBytes: number }>;
            drives: Array<{ name: string; kind: 'disk' | 'home' | 'cloud'; usedBytes: number; totalBytes: number; connected?: boolean }>;
            search: { query: string; hits?: number | null } | null;
            activity: Array<{ cls: string; text: string }>;
            currentFolder: {
                path: string;
                name: string;
                fileCount: number;
                folderCount: number;
                totalSize: number;
                types: Array<{ type: string; count: number }>;
                entries: Array<{ name: string; type: string; isDir: boolean; sizeBytes: number; items?: number; modified: string; match?: boolean }>;
            } | null;
        } | null;
        // Browser agent live window: streamed as `browser_state` (+ the browserFrame screenshot)
        browser: {
            task: string;
            url: string;
            status: string;
            step: number;
            maxSteps: number;
            vision: string;
            actions: Array<{ verb: string; text: string; status: string }>;
            history: string[];
        } | null;
        // Interactive browser: the person drives the sandbox Chromium by hand.
        // active=true carries the stream URL for the KasmVNC iframe; active=false
        // is a surfaced refusal (busy/error) shown in the window's empty state, or
        // status 'starting', set by the client while its start awaits the reply.
        interactive: {
            active: boolean;
            status: string;
            streamUrl: string;
            saving: boolean;
            reason: string;
            viewerConnected: boolean;
        } | null;
    };
    const IDLE_SUB_AGENT_STATE: SubAgentViewState = useMemo(() => ({
        isOpen: false,
        agentName: "Sub-Agent",
        agentKind: null,
        status: "Idle",
        presence: "idle",
        currentFile: "",
        codeContent: "",
        artifactFile: "",
        artifactCode: "",
        artifactStatus: "Idle",
        consoleLines: [],
        steps: [],
        browserFrame: "",
        browserUrl: "",
        coder: null,
        research: null,
        document: null,
        librarian: null,
        browser: null,
        interactive: null,
    }), []);
    const [subAgentState, setSubAgentState] = useState<SubAgentViewState>(IDLE_SUB_AGENT_STATE);
    // The window's state is ONE object, so a chat switch must swap it like the
    // message list: what session A's coder streamed is not what session B shows.
    // Snapshots keyed by session; restored on switch-in, idle when none exists.
    const sessionSubAgentStates = useRef<Record<string, SubAgentViewState>>({});
    // Watchdog input: bumped by every subAgentState write. A window whose feed has
    // gone silent (its terminal event was addressed to a chat we had already left)
    // must stop claiming a running worker at some point; the heartbeats arrive
    // every few seconds while anything runs, so 30s of silence means stale.
    const subAgentLastEventAtRef = useRef<number>(0);
    useEffect(() => { subAgentLastEventAtRef.current = Date.now(); }, [subAgentState]);
    useEffect(() => {
        const claimsRunning = subAgentState.presence === 'online' ||
            subAgentState.steps.some((s: { status?: string }) => s?.status === 'running' || s?.status === 'pending');
        if (!claimsRunning) return;
        const t = setInterval(() => {
            if (Date.now() - subAgentLastEventAtRef.current <= 30000) return;
            setSubAgentState(prev => {
                const stillClaims = prev.presence === 'online' ||
                    prev.steps.some((s: { status?: string }) => s?.status === 'running' || s?.status === 'pending');
                if (!stillClaims) return prev;
                // Settle the same way the idle/error frame would have: presence down,
                // open steps to 'timeout' (a finished status, so the window becomes
                // closable), and a status text that says what happened.
                return {
                    ...prev,
                    presence: prev.presence === 'error' ? 'error' as const : 'idle' as const,
                    status: 'Timeout: no updates received',
                    steps: prev.steps.map((s: { status?: string }) =>
                        (s?.status === 'running' || s?.status === 'pending') ? { ...s, status: 'timeout' } : s),
                };
            });
        }, 5000);
        return () => clearInterval(t);
    }, [subAgentState]);

    // Document Editor: one state entry per session (like Viewer); includes content so unsaved edits survive chat switch.
    const [sessionEditorState, setSessionEditorState] = useState<Record<string, SessionEditorDocumentState>>({});
    const defaultEditorState = useMemo(
        () => ({ isOpen: false as const, filePath: '', title: 'Document', docxModel: null as NativeDocxDocument | null }),
        []
    );
    const documentEditorState = currentSessionId
        ? (sessionEditorState[currentSessionId] ?? defaultEditorState)
        : defaultEditorState;
    const setDocumentEditorState = useCallback((
        valueOrUpdater: SessionEditorDocumentState | ((prev: SessionEditorDocumentState) => SessionEditorDocumentState)
    ) => {
        if (!currentSessionId) return;
        setSessionEditorState(prev => {
            const current = prev[currentSessionId] ?? defaultEditorState;
            const next = typeof valueOrUpdater === 'function' ? valueOrUpdater(current) : valueOrUpdater;
            return { ...prev, [currentSessionId]: next };
        });
    }, [currentSessionId, defaultEditorState]);
    const setDocumentEditorStateForSession = useCallback((sessionId: string, valueOrUpdater: SessionEditorDocumentState | ((prev: SessionEditorDocumentState) => SessionEditorDocumentState)) => {
        setSessionEditorState(prev => {
            const current = prev[sessionId] ?? defaultEditorState;
            const next = typeof valueOrUpdater === 'function' ? valueOrUpdater(current) : valueOrUpdater;
            return { ...prev, [sessionId]: next };
        });
    }, [defaultEditorState]);

    // Document Viewer: one state entry per session so switching chats never overwrites or loses data.
    // Deleting a chat is irreversible and takes its attachments with it, so it
    // asks first - the same decision the room dialog already guards. The arming
    // delay is shared by both: a destructive button under the cursor is pressed
    // before it is read, and three seconds is long enough to read the sentence
    // above it.
    const [chatToDelete, setChatToDelete] = useState<{ id: string; title: string; isThinking: boolean } | null>(null);
    const [deleteArmedIn, setDeleteArmedIn] = useState(0);
    // Keeping a copy is the default: the common regret is a chat deleted for
    // tidiness that the agent later needed, not an archive that grew.
    const [archiveOnDelete, setArchiveOnDelete] = useState(true);
    const [sessionViewerState, setSessionViewerState] = useState<Record<string, { isOpen: boolean; documents: DocumentViewerDoc[] }>>({});
    const defaultViewerState = useMemo(() => ({ isOpen: false as const, documents: [] as DocumentViewerDoc[] }), []);

    // Keeping a copy is the default every time the dialog opens, not only the
    // first: unticking it once used to make every later delete - including one
    // the server forced this dialog for - quietly skip the archive.
    useEffect(() => { if (chatToDelete) setArchiveOnDelete(true); }, [chatToDelete]);
    // One timer for both destructive dialogs: opening either arms it, and it
    // counts down to zero once. Cleared on close so a reopened dialog waits again.
    useEffect(() => {
        if (!chatToDelete && !roomToClose) { setDeleteArmedIn(0); return; }
        setDeleteArmedIn(3);
        const t = setInterval(() => setDeleteArmedIn(n => (n <= 1 ? 0 : n - 1)), 1000);
        return () => clearInterval(t);
    }, [chatToDelete, roomToClose]);
    const documentViewerState = currentSessionId
        ? (sessionViewerState[currentSessionId] ?? defaultViewerState)
        : defaultViewerState;
    // Attachment indexing status per session (for the Document Viewer header indicator + banner).
    const [attachmentIndexStatus, setAttachmentIndexStatus] = useState<Record<string, 'indexing' | 'ready' | 'error'>>({});
    const [attachmentIndexCount, setAttachmentIndexCount] = useState<Record<string, number>>({});
    // DURABLE "indexing finished this session" - the transient status above
    // auto-clears after 4s (header back to neutral), which re-locked the learn
    // button right after it turned gold (first live run).
    const [attachmentIndexedDone, setAttachmentIndexedDone] = useState<Record<string, boolean>>({});
    const activeAttachmentIndexStatus = currentSessionId ? attachmentIndexStatus[currentSessionId] : undefined;
    const activeAttachmentIndexCount = currentSessionId ? attachmentIndexCount[currentSessionId] : undefined;
    // True while the LLM is indexing attached documents — blocks prompting + closing the
    // Document Viewer, and surfaces the stop button so the user can cancel.
    const isIndexing = activeAttachmentIndexStatus === 'indexing';
    const setDocumentViewerState = useCallback((
        valueOrUpdater: { isOpen: boolean; documents: DocumentViewerDoc[] } | ((prev: { isOpen: boolean; documents: DocumentViewerDoc[] }) => { isOpen: boolean; documents: DocumentViewerDoc[] })
    ) => {
        if (!currentSessionId) return;
        setSessionViewerState(prev => {
            const current = prev[currentSessionId] ?? defaultViewerState;
            const next = typeof valueOrUpdater === 'function' ? valueOrUpdater(current) : valueOrUpdater;
            return { ...prev, [currentSessionId]: next };
        });
    }, [currentSessionId, defaultViewerState]);
    const setDocumentViewerStateForSession = useCallback((sessionId: string, valueOrUpdater: { isOpen: boolean; documents: DocumentViewerDoc[] } | ((prev: { isOpen: boolean; documents: DocumentViewerDoc[] }) => { isOpen: boolean; documents: DocumentViewerDoc[] })) => {
        setSessionViewerState(prev => {
            const current = prev[sessionId] ?? defaultViewerState;
            const next = typeof valueOrUpdater === 'function' ? valueOrUpdater(current) : valueOrUpdater;
            return { ...prev, [sessionId]: next };
        });
    }, [defaultViewerState]);

    // Code Viewer state (VS Code-like editor panel for .py/.js/.ts etc.)
    const [codeViewerState, setCodeViewerState] = useState<{ isOpen: boolean; filePath: string; title?: string; initialContent?: string; liveRefresh?: boolean; loadedContent?: string }>({
        isOpen: false, filePath: '',
    });

    // HTML Viewer state (native iframe preview for .html/.htm files)
    const [htmlViewerState, setHtmlViewerState] = useState<{ isOpen: boolean; filePath: string; title?: string; initialContent?: string }>({
        isOpen: false, filePath: '',
    });

    // Spreadsheet viewer state (read-only Excel view of an .xlsx/.xlsm by path). `nonce` reloads
    // the same file: the agent rewrote it, or it was opened again.
    const [spreadsheetViewerState, setSpreadsheetViewerState] = useState<{ isOpen: boolean; filePath: string; title?: string; nonce: number }>({
        isOpen: false, filePath: '', nonce: 0,
    });
    // The one opener: every surface that shows a workbook by path comes through here.
    const openSpreadsheetViewer = useCallback((path: string, title?: string) => {
        setImageViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));
        setHtmlViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));
        setCodeViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));
        setSpreadsheetViewerState(prev => ({
            isOpen: true,
            filePath: path,
            title: title || path.split(/[\\/]/).pop() || path,
            nonce: prev.filePath === path ? prev.nonce + 1 : prev.nonce,
        }));
        setShowSubAgentPanel(true);
    }, []);

    // Image Viewer state (dedicated viewer for image files — NOT the DocumentViewer,
    // and never synced as a sidebar document, so images are not RAG-indexed as text).
    // `description` holds the one-time vision description (shown in the viewer AND sent to
    // the agent each turn while the viewer is open, via imageViewerContext).
    const [imageViewerState, setImageViewerState] = useState<{ isOpen: boolean; filePath: string; title?: string; src?: string; description?: string; descLoading?: boolean }>({
        isOpen: false, filePath: '',
    });
    // Yellow-marked region the user drew in the Image Viewer to ask about. While set (and the
    // viewer is open) it rides every chat message as `markedRegion` so the backend runs vision
    // on that region for this question. Cleared via the chip ✕ (bumps markClearToken to reset
    // the viewer's drawing) or when the viewer closes.
    const [imageMark, setImageMark] = useState<ImageMark | null>(null);
    const [markClearToken, setMarkClearToken] = useState(0);
    const clearImageMark = useCallback(() => { setImageMark(null); setMarkClearToken(t => t + 1); }, []);

    // Open an image in the dedicated Image Viewer and (once) fetch its vision description so it
    // shows in the viewer AND stays in the agent's context while the viewer is open.
    const openImageInViewer = useCallback((path: string, name: string, src?: string) => {
        setImageViewerState({ isOpen: true, filePath: path, title: name, src, description: '', descLoading: true });
        setShowSubAgentPanel(true);
        if (!currentSessionId) { setImageViewerState(prev => ({ ...prev, descLoading: false })); return; }
        fetch(`${getApiBase()}/api/image/describe`, {
            method: 'POST', credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sessionId: currentSessionId, path }),
        })
            .then(r => r.ok ? r.json() : { description: '' })
            .then(d => setImageViewerState(prev => prev.filePath === path ? { ...prev, description: d?.description || '', descLoading: false } : prev))
            .catch(() => setImageViewerState(prev => prev.filePath === path ? { ...prev, descLoading: false } : prev));
    }, [currentSessionId]);

    // ── Workspace file actions (download + open in viewer) ──────────────────
    const workspaceFileAbsPath = useCallback((name: string) => {
        if (!workspaceInfo?.path) return '';
        const sub = workspaceInfo.subpath ? `/${workspaceInfo.subpath}` : '';
        return `${workspaceInfo.path}${sub}/${name}`;
    }, [workspaceInfo?.path, workspaceInfo?.subpath]);

    // The same wheel, addressable by absolute path: the idle sub-agent windows
    // browse folders of their own, so they cannot go through the modal's
    // current-folder state. One opener for every surface, or the file-type
    // routing (image/html/code/office) forks per caller.
    const openWorkspaceFileAt = useCallback(async (full: string, name: string) => {
        if (!full) return;
        const ext = (name.split('.').pop() || '').toLowerCase();
        // Images open in the dedicated Image Viewer — never the DocumentViewer — and are
        // NOT synced as sidebar documents, so opening one never RAG-indexes it as text.
        if (isImageFile(name)) {
            openImageInViewer(full, name, `${getApiBase()}/api/file?path=${encodeURIComponent(full)}`);
            closeWorkspaceModal();
            return;
        }
        // Binary/office documents that need the DocumentViewer's rich rendering.
        // Text formats (.md/.txt/...) open in the CodeViewer instead (with a
        // Markdown preview toggle there), so every path opens them consistently.
        const docExts = new Set([
            'pdf', 'docx', 'xlsx', 'xlsm', 'pptx', 'rtf', 'csv',
        ]);
        // HTML → HtmlViewer (rendered Preview/Source toggle), like the file-chip flow — not raw code.
        if (isHtmlFile(name)) {
            setHtmlViewerState({ isOpen: true, filePath: full, title: name });
            setShowSubAgentPanel(true);
            closeWorkspaceModal();
            return;
        }
        if (!docExts.has(ext) && (isCodeFile(name) || isTextFile(name))) {
            setCodeViewerState({ isOpen: true, filePath: full, title: name });
            setShowSubAgentPanel(true);
            closeWorkspaceModal();
            return;
        }
        try {
            const res = await fetch(`${getApiBase()}/api/file?path=${encodeURIComponent(full)}`);
            if (!res.ok) return;
            const blob = await res.blob();
            const mimeType = blob.type || 'application/octet-stream';
            const isImage = /^(png|jpe?g|gif|webp|svg|bmp|ico)$/.test(ext);
            const isBinaryDoc = /^(pdf|docx|xlsx|xlsm|pptx)$/.test(ext);
            // The backend extracts the agent-visible text from `data` (base64), so
            // every opened doc carries `data`. The DocumentViewer additionally
            // renders binary docs from `data`, images/markdown/html from `content`.
            const dataUri: string = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(String(reader.result));
                reader.onerror = reject;
                reader.readAsDataURL(blob);
            });
            let entry: DocumentViewerDoc;
            if (isBinaryDoc) {
                entry = { id: crypto.randomUUID(), name, mimeType, data: dataUri };
            } else if (isImage) {
                entry = { id: crypto.randomUUID(), name, mimeType, content: dataUri, data: dataUri };
            } else {
                entry = { id: crypto.randomUUID(), name, mimeType, content: await blob.text(), data: dataUri };
            }
            setDocumentViewerState(prev => {
                const newList = [...prev.documents.filter(d => d.name !== name), entry];
                // Sync to the backend so the agent sees the opened file's content
                // (same path as attaching/drag-drop). Without this it only knows
                // the filename and guesses at the path.
                if (ws && currentSessionId) {
                    ws.send(JSON.stringify({
                        type: 'set_sidebar_documents',
                        sessionId: currentSessionId,
                        documents: newList.filter(d => d.data).map(d => ({ name: d.name, data: d.data, mimeType: d.mimeType })),
                    }));
                    sidebarDocsSyncedForSessionRef.current = currentSessionId;
                }
                return { ...prev, isOpen: true, documents: newList };
            });
            setShowSubAgentPanel(true);
            closeWorkspaceModal();
        } catch { /* network/permission error - keep the workspace open */ }
    }, [setDocumentViewerState, ws, currentSessionId, openImageInViewer, closeWorkspaceModal]);
    // Click a workspace file -> open it in the right panel AND make it visible to
    // the agent (synced as a sidebar document, exactly like attaching a file).
    // Documents (PDF, Office, Markdown, HTML, images, text) open in the
    // DocumentViewer; genuine code files open in the CodeViewer (whose content
    // already reaches the agent via the codeViewerFile chip on send).
    const openWorkspaceFile = useCallback(async (name: string) => {
        const full = workspaceFileAbsPath(name);
        if (!full) return;
        await openWorkspaceFileAt(full, name);
    }, [workspaceFileAbsPath, openWorkspaceFileAt]);


    // Suggestion State
    const [suggestionList, setSuggestionList] = useState<any[]>([]);
    const [suggestionType, setSuggestionType] = useState<'tool' | 'workflow' | 'member' | null>(null);
    const [selectedSuggestionIndex, setSelectedSuggestionIndex] = useState(0);
    const inputRef = useRef<HTMLTextAreaElement>(null);
    const ghostRef = useRef<HTMLDivElement>(null);   // inline-autocomplete mirror; kept scroll-synced with the textarea
    const suggestionListRef = useRef<HTMLDivElement>(null);

    // Re-focus input whenever the agent finishes generating
    useEffect(() => {
        if (!isGenerating) inputRef.current?.focus();
    }, [isGenerating]);

    // Scroll Sync for Suggestions
    useEffect(() => {
        if (suggestionListRef.current && suggestionList.length > 0) {
            const activeItem = suggestionListRef.current.children[selectedSuggestionIndex] as HTMLElement;
            if (activeItem) {
                const container = suggestionListRef.current;
                const itemTop = activeItem.offsetTop;
                const itemBottom = itemTop + activeItem.offsetHeight;
                const containerTop = container.scrollTop;
                const containerBottom = containerTop + container.offsetHeight;

                if (itemTop < containerTop) {
                    container.scrollTop = itemTop;
                } else if (itemBottom > containerBottom) {
                    container.scrollTop = itemBottom - container.offsetHeight;
                }
            }
        }
    }, [selectedSuggestionIndex, suggestionList.length]);

    const handleInputChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
        const val = e.target.value;
        setInput(val);

        // A keypress while a room is open tells that room's other viewers a
        // human is composing. Throttled to one signal per two seconds; nothing
        // fires on an emptied box (that is deletion or a send, not composing)
        // and nothing ever fires for ordinary chats - typing there stays local.
        if (roomView && !roomView.room.closed && !roomView.room.invited && val.trim()
            && roomView.room.roomKind !== 'veyllo_app'
            && ws && ws.readyState === WebSocket.OPEN) {
            const now = Date.now();
            if (now - roomTypingSentRef.current > 2000) {
                roomTypingSentRef.current = now;
                ws.send(JSON.stringify({ type: 'room_typing', room_id: roomView.room.roomId }));
            }
        }

        // Simple trigger logic: Check last word
        const words = val.split(' ');
        const lastWord = words[words.length - 1];

        if (lastWord.startsWith('/')) {
            const query = lastWord.slice(1).toLowerCase();
            const commands = [
                { name: 'clear', description: tNav('clearConversation') },
                { name: 'help', description: tNav('help') },
                { name: 'settings', description: tNav('settings') },
                { name: 'stop', description: tNav('stopSpeaking') },
                { name: 'new', description: tNav('newSession') },
                { name: 'load', description: tNav('loadSession') },
            ];

            // Ensure tools are loaded if list is empty
            if (tools.length === 0 && ws) {
                ws.send(JSON.stringify({ type: 'get_tools' }));
            }
            // Load MCP server list + connection status (for the Advanced-tab "N connected" count)
            if (ws) {
                ws.send(JSON.stringify({ type: 'get_mcp_servers' }));
            }

            // Merge Tools + Commands (Tools First!)
            const allOptions = [
                ...tools.map(t => ({ name: t.name, description: t.description })),
                ...commands
            ];

            const filtered = allOptions
                .filter(c => c.name.toLowerCase().includes(query))
                .slice(0, 15); // Increased limit

            setSuggestionList(filtered);
            setSuggestionType('tool');
            setSelectedSuggestionIndex(0);
        } else if (lastWord.startsWith('@')) {
            const query = lastWord.slice(1).toLowerCase();
            // In a room, "@" means a PERSON. It is the room's addressing rule - a
            // leading mention wakes exactly that participant and nobody else - and
            // offering workflows there answered a question nobody asked while hiding
            // the only list that matters. Whoever is open decides what "@" completes.
            if (roomView) {
                // In the Veyllo App room "@" only ever names the VAF agent: a line without it
                // goes to the agent in the Veyllo App anyway.
                const members = (roomView.room.members_list || [])
                    .filter(m => m.peer !== roomView.room.me
                        && (roomView.room.roomKind !== 'veyllo_app' || m.peer === roomView.room.agentPeer)
                        && m.label.toLowerCase().includes(query))
                    .slice(0, 10)
                    // In the Veyllo App room the completion inserts the handle, the one word
                    // after "@" that is sure to reach the VAF agent (a name of several words
                    // is matched by its first word).
                    .map(m => ({ name: roomView.room.roomKind === 'veyllo_app'
                        ? (roomView.room.appRoom?.handle || m.label) : m.label,
                        description: m.card?.skills || m.role }));
                setSuggestionList(members);
                setSuggestionType('member');
                setSelectedSuggestionIndex(0);
                return;
            }
            // Workflows are loaded in `workflows` state
            const filtered = workflows
                .filter(w =>
                    (w.name && w.name.toLowerCase().includes(query)) ||
                    (w.id && w.id.toLowerCase().includes(query))
                )
                .slice(0, 10); // Predictive limit
            setSuggestionList(filtered);
            setSuggestionType('workflow');
            setSelectedSuggestionIndex(0);
        } else {
            setSuggestionList([]);
            setSuggestionType(null);
            setSelectedSuggestionIndex(0);
        }
    };

    const handleSuggestionClick = (item: any) => {
        const words = input.split(' ');
        words.pop(); // Remove partial
        const prefix = suggestionType === 'tool' ? '/' : '@';
        // Use ID for workflows if available, else name
        const value = suggestionType === 'workflow' ? (item.id || item.name) : item.name;
        const newValue = [...words, prefix + value].join(' ') + ' ';
        setInput(newValue);
        setSuggestionList([]);
        setSuggestionType(null);
        setSelectedSuggestionIndex(0);
        inputRef.current?.focus();
    };

    // Workflow Store
    const { workflow: activeWorkflow, isOpen: workflowPanelOpen, loadWorkflow, updateStepStatus, appendWorkflowLine, clearWorkflow } = useWorkflowStore();
    // Does the stored run belong to the OPEN chat? The store is a global singleton,
    // so without this gate a run started in chat A kept the stop button and the
    // runtime panel alive in every other chat. A run with no recorded session
    // (persisted before the field existed) keeps the old everywhere reading.
    const workflowBelongsHere = !activeWorkflow?.sessionId || activeWorkflow.sessionId === currentSessionId;
    // Check if a workflow is actively running IN THIS chat
    const isWorkflowRunning = activeWorkflow?.status === 'running' && workflowBelongsHere;

    // Ref for WebSocket access (to avoid stale closure)
    const isWorkflowRunningRef = useRef(isWorkflowRunning);
    useEffect(() => { isWorkflowRunningRef.current = isWorkflowRunning; }, [isWorkflowRunning]);

    // Ask the backend whether the run this panel shows is actually still going.
    // Workflow panel events are fire and forget (no queue, no replay, no sequence numbers),
    // so a socket that dies mid-run leaves the panel frozen on its last received state and
    // the client cannot even detect the gap (live incident 2026-07-20).
    const requestWorkflowRunState = useCallback(() => {
        const sock = wsSocketRef.current;
        const wf = useWorkflowStore.getState().workflow;
        if (!sock || sock.readyState !== WebSocket.OPEN) return;
        if (!wf || wf.status !== 'running') return;
        try {
            sock.send(JSON.stringify({
                type: 'get_workflow_run_state',
                workflowId: wf.id,
                // The run's own chat when recorded: after a switch the panel asks
                // about ITS run, not about whatever chat happens to be open.
                sessionId: wf.sessionId || currentSessionIdRef.current || undefined,
            }));
        } catch { /* the socket died again; the next trigger retries */ }
    }, []);
    const requestWorkflowRunStateRef = useRef(requestWorkflowRunState);
    useEffect(() => { requestWorkflowRunStateRef.current = requestWorkflowRunState; }, [requestWorkflowRunState]);

    // Triggers. A timer alone is not enough: browsers freeze timers in hidden tabs (and
    // Safari suspends them outright), so "I came back to the tab" would never fire. The
    // visibility and focus events are the ones that match what the user actually does.
    useEffect(() => {
        const onWake = () => requestWorkflowRunState();
        const onVisible = () => { if (document.visibilityState === 'visible') onWake(); };
        document.addEventListener('visibilitychange', onVisible);
        window.addEventListener('focus', onWake);
        // Also on mount: a tab reload rehydrates the panel from sessionStorage, and a panel
        // restored as "running" may be describing a run that finished long ago.
        const t = setTimeout(onWake, 1500);
        return () => {
            document.removeEventListener('visibilitychange', onVisible);
            window.removeEventListener('focus', onWake);
            clearTimeout(t);
        };
    }, [requestWorkflowRunState]);

    // TTS State
    const [playingMessageId, setPlayingMessageId] = useState<number | null>(null);
    const [loadingMessageId, setLoadingMessageId] = useState<number | null>(null);

    // Refs for WebSocket access
    const loadingMessageIdRef = useRef<number | null>(null);
    useEffect(() => { loadingMessageIdRef.current = loadingMessageId; }, [loadingMessageId]);

    const handleSpeak = (index: number, text: string) => {
        if (playingMessageId === index) {
            handleStopSpeech();
            return;
        }

        // Stop any current speech
        if (playingMessageId !== null) {
            ws?.send(JSON.stringify({ type: 'stop_speech' }));
        }

        // Only show TTS loading animation when TTS is enabled (avoids endless loading when TTS is off)
        if (config.speech_tts_enabled) {
            setLoadingMessageId(index);
        }

        // Send speak command immediately. 
        // We wait for 'tts_state' event (status='playing') to switch to playing state.
        ws?.send(JSON.stringify({ type: 'speak', text }));
    };

    const handleStopSpeech = () => {
        // Stop frontend audio
        if (currentAudioRef.current) {
            currentAudioRef.current.pause();
            currentAudioRef.current = null;
        }
        setPlayingMessageId(null);
        setLoadingMessageId(null);
        ws?.send(JSON.stringify({ type: 'stop_speech' }));
    };

    const [isRecording, setIsRecording] = useState(false);
    const [isProcessingAudio, setIsProcessingAudio] = useState(false);
    // The dictation's place in the speech queue (stt_wait): its own place and expected
    // wait only, cleared by stt_result / stt_error.
    const [sttWait, setSttWait] = useState<{ position: number; etaMs: number | null } | null>(null);
    const sttWaitText = sttWait
        ? (sttWait.etaMs !== null
            ? tMain('sttWaiting', { position: sttWait.position,
                seconds: Math.max(1, Math.round(sttWait.etaMs / 1000)) })
            : tMain('sttWaitingNoEta', { position: sttWait.position }))
        : '';
    // A queued chat turn's place in line (chat_wait, and history_update.chatWait on a reload
    // or chat switch): its own place and expected wait only, shown under the loading dots of
    // that chat, cleared when the turn starts, completes or is stopped.
    // `more`: the server counts places only so far; the place is then "position or later",
    // at least position - 1 ahead.
    const [chatWait, setChatWait] = useState<{ sessionId: string; position: number; etaMs: number | null; more: boolean } | null>(null);
    const clearChatWait = useCallback((sessionId?: string | null) => {
        setChatWait(prev => (prev && (!sessionId || prev.sessionId === sessionId)) ? null : prev);
    }, []);
    const chatWaitLine = (chatWait && chatWait.position > 0 && chatWait.sessionId === currentSessionId)
        ? (chatWait.more
            ? tMain('chatWaitingMany', { count: chatWait.position - 1 })
            : chatWait.etaMs === null
            ? tMain('chatWaitingNoEta', { position: chatWait.position })
            : chatWait.etaMs < 90000
                ? tMain('chatWaiting', { position: chatWait.position,
                    seconds: Math.max(1, Math.round(chatWait.etaMs / 1000)) })
                : tMain('chatWaitingMinutes', { position: chatWait.position,
                    minutes: Math.round(chatWait.etaMs / 60000) }))
        : '';
    // An Office document's preview waits for the converter (document_preview_wait): its own
    // place and expected wait, kept PER CHAT and shown in the document viewer's header of the
    // chat on screen. The server sends a place only when it changes, so a chat switched away
    // from and back to keeps its entry; the entry goes on the grant (position 0), on busy and
    // when that chat's documents arrive.
    const [docPreviewWaits, setDocPreviewWaits] = useState<Record<string, { name: string; position: number; etaMs: number | null }>>({});
    const clearDocPreviewWait = useCallback((sessionId?: string | null) => {
        if (!sessionId) return;
        setDocPreviewWaits(prev => {
            if (!(sessionId in prev)) return prev;
            const next = { ...prev };
            delete next[sessionId];
            return next;
        });
    }, []);
    const docPreviewWait = currentSessionId ? docPreviewWaits[currentSessionId] : undefined;
    const docPreviewNotice = (docPreviewWait && docPreviewWait.position > 0)
        ? (docPreviewWait.etaMs === null
            ? tMain('docPreviewWaitingNoEta', { position: docPreviewWait.position })
            : tMain('docPreviewWaiting', { position: docPreviewWait.position,
                seconds: Math.max(1, Math.round(docPreviewWait.etaMs / 1000)) }))
        : undefined;
    const [sttEnabled, setSttEnabled] = useState(false); // Track STT status
    const [memoryLearning, setMemoryLearning] = useState<{ active: boolean; message: string } | null>(null);
    const memoryLearningTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    // Batched document learning (learn_state frames): batch N of M for the banner
    // and the per-document button states. Keys are ints/strings by contract.
    const [learnState, setLearnState] = useState<{
        docName: string; docTag?: string; batch: number; batchesTotal: number;
        phase: 'learning' | 'done' | 'stopped' | 'capped' | 'failed' | 'refused' | string;
    } | null>(null);
    // Per-document button state (keyed by name) + the running job's taskId for Cancel.
    const [learnDocStates, setLearnDocStates] = useState<Record<string, 'learning' | 'learned' | 'error' | undefined>>({});
    const learnTaskIdRef = useRef<string | null>(null);
    // The page-walk animation in the Document Viewer (2s per page, back to top
    // at the end) listened to the old chat-lane's cursor events; the batched
    // job drives the SAME event from its learn_state frames.
    const learnCursorActiveRef = useRef(false);
    const [volume, setVolume] = useState(0);
    const mediaRecorderRef = useRef<MediaRecorder | null>(null);
    const audioChunksRef = useRef<Blob[]>([]);
    const mediaStreamRef = useRef<MediaStream | null>(null);
    const audioContextRef = useRef<AudioContext | null>(null);
    const analyserRef = useRef<AnalyserNode | null>(null);
    const silenceStartRef = useRef<number | null>(null);
    const hasSpokenRef = useRef(false);
    const animationFrameRef = useRef<number | null>(null);
    const currentAudioRef = useRef<HTMLAudioElement | null>(null);
    // Holds completion-chime Audio elements until they finish, so the GC can't collect
    // a locally-scoped Audio mid-playback (which cut the sound off).
    const completionSoundsRef = useRef<Set<HTMLAudioElement>>(new Set());
    const pendingSttSendRef = useRef<ReturnType<typeof setTimeout> | null>(null);

    const scrollRef = useRef<HTMLDivElement>(null);
    const containerRef = useRef<HTMLDivElement>(null);
    // A chat's position when it was left: the number, and the first visible message with its
    // offset (components/chat/chatAnchor.ts), which is what a return places when it can.
    type SavedChatScroll = { scrollTop: number; wasAtBottom: boolean; anchor: ChatAnchor | null };
    const sessionScrollPositions = useRef<Record<string, SavedChatScroll>>({});
    const isAtBottomRef = useRef(true);
    // `'bottom'` and a saved position restore a view that was just switched to, whatever the
    // person does; `followFrom` follows only while nobody touched the chat since that moment.
    const pendingScrollRestore = useRef<SavedChatScroll | 'bottom' | { followFrom: number } | null>(null);
    // The prompt navigator's jump, parked until the widened window is on screen.
    const pendingJumpRef = useRef<number | null>(null);

    // ── Every programmatic scroll of the chat column goes through setChatScroll ──
    //
    // The column holds the position it was put in: the per-frame loop further
    // down remembers the INTENDED scrollTop and puts the view back whenever
    // something moved it without a person having touched the wheel, a key or the
    // surface (the engine does exactly that on its own; measured in the tray
    // window). That guard cannot tell our own writes from the engine's, so a
    // write that does not also declare the new position as the intent is undone
    // within a frame: the scroll happens and is reverted before the next paint,
    // which on screen is indistinguishable from a control that does nothing.
    //
    // Deliberate: one setter, rather than the convention "remember to update the
    // intent as well". Four sites move this column - the answer follow, the
    // session-switch restore, the sub-agent panel's height preservation and the
    // prompt navigator's jump - and only the first of them remembered; the other
    // three were reverted silently. tests/test_chat_autoscroll_guard.py pins that
    // no site assigns scrollTop on this container by hand again.
    const scrollIntentRef = useRef<number | null>(null);
    // When a person last touched the chat (wheel, touch, key, a press on the scroller), on
    // the `performance.now()` clock; written by the position guard below. A follow frame
    // armed before that moment does not run: the person moved after the follow was decided.
    const lastHumanRef = useRef(0);
    const setChatScroll = useCallback((target: number) => {
        const c = containerRef.current;
        if (!c) return;
        // Clamp here instead of relying on the browser to do it. Measured in the
        // tray window (WKWebView): a write of 2610 whose maximum was 1761 landed
        // at 969, because it hit a layout still being recomputed. Chrome clamps
        // to scrollHeight minus clientHeight; writing the real maximum ourselves
        // removes the guesswork. Callers may therefore pass scrollHeight for
        // "the bottom".
        const max = Math.max(0, c.scrollHeight - c.clientHeight);
        const want = Math.min(max, Math.max(0, target));
        scrollIntentRef.current = want;   // this IS the intent now
        c.scrollTop = want;
        // Same threshold as the scroll listener, so the two never disagree about
        // whether the view is following the newest message.
        isAtBottomRef.current = want >= max - 50;
    }, []);

    // Bring one message into view, addressed by its index in the FULL `messages`
    // array - the number the bubbles carry as `data-msg-idx`. Returns false when
    // that bubble is not rendered (its turn is outside the virtual window), which
    // is the caller's cue to widen the window and ask again.
    //
    // Deliberate: no scrollIntoView. Measured in the desktop window against this
    // very container, behavior:'smooth' moves it 0px; and a smooth animation
    // would in any case be fought frame by frame by the position guard above,
    // which only ever knows the one position it was told to hold.
    //
    // Without `offset` the bubble is centred (the prompt navigator); with it, the bubble's
    // top is put `offset` px below the column's top edge (a return to a chat left scrolled
    // up, see readChatAnchor).
    const scrollChatToMessage = useCallback((trueIdx: number, offset?: number) => {
        const c = containerRef.current;
        if (!c) return false;
        const el = c.querySelector<HTMLElement>(`[data-msg-idx="${trueIdx}"]`);
        if (!el) return false;
        // Rectangles, not offsetTop: the bubble's offsetParent is not the
        // scroller, so its offsetTop is measured against something else entirely.
        const rowTop = el.getBoundingClientRect().top;
        const viewTop = c.getBoundingClientRect().top;
        if (offset !== undefined) {
            setChatScroll(anchoredScrollTop(c.scrollTop, rowTop, viewTop, offset));
            return true;
        }
        setChatScroll(c.scrollTop + (rowTop - viewTop) - Math.max(0, (c.clientHeight - el.offsetHeight) / 2));
        return true;
    }, [setChatScroll]);

    // The first message whose bubble is still visible at the column's top edge, with its
    // offset from that edge; null when no bubble is rendered. Saved when a chat is left,
    // because the number alone lands on other content when the column's width differs on
    // the return (the agent window reopens, or stays closed because its worker finished).
    // `shown` is the array the bubbles were rendered from: the anchor carries that message's
    // key, so the server's transcript, which lacks the browser's log lines, still finds it.
    const readChatAnchor = useCallback((shown: Message[]): ChatAnchor | null => {
        const c = containerRef.current;
        if (!c) return null;
        const rows: ChatAnchorRow[] = [];
        c.querySelectorAll<HTMLElement>('[data-msg-idx]').forEach(el => {
            const idx = Number(el.dataset.msgIdx);
            if (!Number.isFinite(idx)) return;
            const r = el.getBoundingClientRect();
            rows.push({ idx, top: r.top, bottom: r.bottom });
        });
        const picked = pickAnchor(rows, c.getBoundingClientRect().top);
        return picked && { ...picked, key: anchorKey(shown, picked.idx) ?? undefined };
    }, []);

    const artifactDirtyRef = useRef(false);
    const artifactLastEditRef = useRef(0);
    const artifactSendTimeoutRef = useRef<NodeJS.Timeout | null>(null);
    const subAgentStepsRef = useRef<Array<{ id: string; status: string; title?: string; description?: string }>>([]);
    const lastSubAgentStatusRef = useRef<string>('');
    const subAgentLogSetRef = useRef<Set<string>>(new Set());
    const subAgentAutoCloseRef = useRef<NodeJS.Timeout | null>(null);
    const subAgentManualOpenRef = useRef(false);
    const subAgentUserClosedRef = useRef(false);  // User explicitly closed panel - don't auto-reopen
    // THE PERSON OPENED THE BROWSER WINDOW, and only the person may make it go
    // away. Distinct from subAgentManualOpenRef on purpose: that flag is shared
    // with every worker view and is RESET by each auto-open when agent data
    // streams - which is precisely how a browser the person opened by hand got
    // auto-closed after an agent run (and, on a failed run, closed over an
    // error). This one is set by the globe AND by the hotbar icons, cleared only
    // by the person's own close or a session switch, and while the window shows
    // the kind the person opened it never closes itself: after an agent run -
    // successful, failed or stopped - it stays. It stores the KIND rather than a
    // boolean so the hold is exactly as wide as the person's click: a hand-opened
    // coder window does not also hold a research view a later run swapped in
    // (the same per-kind semantics the browser had when it was a boolean).
    const handOpenedKindRef = useRef<SubAgentKind | null>(null);
    // The timer that gives up on the globe's browser start (BROWSER_START_TIMEOUT_MS).
    const pendingBrowserStartRef = useRef<number | null>(null);
    // Ends that wait. Called wherever the pending start is dropped (socket closed, chat
    // switched, New Chat), answered, replaced by a new start, and on unmount, so no timer
    // outlives the start it belongs to. Touches only the ref, so an old render's copy in a
    // long-lived closure does the same.
    const clearBrowserStartWait = () => {
        if (pendingBrowserStartRef.current) window.clearTimeout(pendingBrowserStartRef.current);
        pendingBrowserStartRef.current = null;
    };
    useEffect(() => () => clearBrowserStartWait(), []);
    // Current task has a custom view (coder/research/browser): keep the window
    // closed until the first custom data arrives — never flash the generic window.
    const subAgentCustomViewRef = useRef(false);
    const subAgentOutputSetRef = useRef<Set<string>>(new Set());
    const [showSubAgentPanel, setShowSubAgentPanel] = useState(true);
    const [subAgentSheetOpen, setSubAgentSheetOpen] = useState(false);  // mobile: dock opened as a full-screen sheet
    const subAgentUnmountRef = useRef<NodeJS.Timeout | null>(null);

    const preserveChatScroll = (update: () => void) => {
        const container = containerRef.current;
        if (!container) {
            update();
            return;
        }
        const prevScrollTop = container.scrollTop;
        const prevScrollHeight = container.scrollHeight;
        const wasAtBottom = prevScrollTop + container.clientHeight >= prevScrollHeight - 8;
        update();
        requestAnimationFrame(() => {
            const nextContainer = containerRef.current;
            if (!nextContainer) return;
            // A chat that just came back holds its first visible message in place (the
            // position guard does that every frame). The height change measured here lies
            // below the view (the server's picture is shorter at its end than the kept one),
            // so adding it to the old number moved the view off that message: 84 px measured
            // when a replayed agent window reopened.
            if (heldReturnAnchor()) return;
            if (wasAtBottom) {
                setChatScroll(nextContainer.scrollHeight);
                return;
            }
            const scrollDelta = nextContainer.scrollHeight - prevScrollHeight;
            setChatScroll(prevScrollTop + scrollDelta);
        });
    };

    const appendSubAgentLine = (line: string) => {
        if (!line) return;
        // Dedup by content only (strip leading [HH:MM:SS] timestamp) so the same
        // message from repeated Rich TUI re-renders doesn't appear multiple times.
        const contentKey = line.replace(/^\[\d{2}:\d{2}:\d{2}\] /, '');
        if (subAgentLogSetRef.current.has(contentKey)) return;
        subAgentLogSetRef.current.add(contentKey);
        const lineLower = line.toLowerCase();
        const isFailure = lineLower.includes('failed') || lineLower.includes('timeout') || lineLower.includes('error');
        setSubAgentState(prev => {
            const lines = [...prev.consoleLines];
            // Streaming TUI redraws emit progressively longer versions of the
            // same line ("ent", "ent navigation.", "ent navigation. The …").
            // Replace the previous fragment in place instead of stacking them.
            const last = lines[lines.length - 1];
            if (last) {
                const lastKey = last.replace(/^\[\d{2}:\d{2}:\d{2}\] /, '');
                if (lastKey.length >= 4 && contentKey.startsWith(lastKey)) {
                    lines[lines.length - 1] = line;
                    return {
                        ...prev,
                        consoleLines: lines.slice(-500),
                        ...(isFailure ? { status: line.trim().slice(0, 120) } : {})
                    };
                }
                if (contentKey.length >= 4 && lastKey.startsWith(contentKey)) {
                    return prev; // shorter fragment of what is already shown
                }
            }
            lines.push(line);
            return {
                ...prev,
                consoleLines: lines.slice(-500),
                ...(isFailure ? { status: line.trim().slice(0, 120) } : {})
            };
        });
    };

    const appendSubAgentBlock = (block: string, keyHint?: string) => {
        if (!block) return;
        const key = `${keyHint || ''}:${block.length}:${block.slice(0, 200)}`;
        if (subAgentOutputSetRef.current.has(key)) return;
        subAgentOutputSetRef.current.add(key);
        setSubAgentState(prev => ({
            ...prev,
            consoleLines: [...prev.consoleLines, block].slice(-500)
        }));
    };

    const openSubAgentWindow = (manual: boolean) => {
        // Don't open Sub-Agent window when a workflow is running - output goes to workflow terminal
        if (isWorkflowRunningRef.current && !manual) {
            return;
        }
        if (manual) {
            subAgentManualOpenRef.current = true;
            subAgentUserClosedRef.current = false;  // User opened - clear "user closed" flag
            if (subAgentAutoCloseRef.current) {
                clearTimeout(subAgentAutoCloseRef.current);
                subAgentAutoCloseRef.current = null;
            }
        } else {
            subAgentManualOpenRef.current = false;
        }
        preserveChatScroll(() => {
            setSubAgentState(prev => ({ ...prev, isOpen: true }));
        });
    };

    const closeSubAgentWindow = (manual: boolean) => {
        if (manual) {
            subAgentManualOpenRef.current = false;
            subAgentUserClosedRef.current = true;  // User explicitly closed - don't auto-reopen
        }
        preserveChatScroll(() => {
            setSubAgentState(prev => ({ ...prev, isOpen: false }));
        });
    };

    // Sub-Agent Window: hide when a workflow is running to avoid overlay
    const subAgentStateRef = useRef(subAgentState);
    useEffect(() => { subAgentStateRef.current = subAgentState; }, [subAgentState]);
    useEffect(() => {
        if (!isWorkflowRunning) return;
        if (!subAgentStateRef.current.isOpen) return;
        if (subAgentAutoCloseRef.current) {
            clearTimeout(subAgentAutoCloseRef.current);
            subAgentAutoCloseRef.current = null;
        }
        preserveChatScroll(() => setSubAgentState(prev => ({ ...prev, isOpen: false })));
    }, [isWorkflowRunning]);

    // Cache State: each chat's messages as the first picture for a switch back, in MEMORY
    // only. The server's history_update and live_replay replace it (components/chat/liveView.ts).
    // It used to be written to localStorage, keyed by chat id alone and never cleared at
    // logout, so a second account on the same browser could see the first one's chats.
    const sessionCache = useRef<Record<string, Message[]>>({});
    // The transcript of a chat with a running turn, held until the live_replay right behind
    // it arrives: both are drawn in one go, so the kept picture is never swapped for a
    // transcript without the running reply in between. A replay that does not come within
    // LIVE_HISTORY_HOLD_MS still lets the transcript through.
    const liveHistoryRef = useRef(new LiveHistoryHold<Message>(LIVE_HISTORY_HOLD_MS));
    const applyLiveHistory = (sessionId?: string) => {
        const held = liveHistoryRef.current.take(sessionId);
        if (!held) return;
        if (sessionId && sessionId !== currentSessionIdRef.current) return;   // the person moved on
        snapshotLenRef.current = held.length;
        setMessages(held);
        setHistoryLoading(false);
    };
    const holdLiveHistory = (sessionId: string, messages: Message[]) => {
        liveHistoryRef.current.hold(sessionId, messages, () => applyLiveHistory(sessionId));
    };
    // Coming back to a chat that was left at its bottom keeps it pinned there once the
    // server's transcript and replay are in, not only on the kept first picture.
    const stickToBottomRef = useRef<string | null>(null);
    // Until when the chat follows its bottom as it grows (see the scroll keeper below).
    const bottomPinUntilRef = useRef(0);
    // The counterpart for a chat left scrolled up: its saved position, parked again for the
    // server's transcript, and from the end of its replay held by its first visible message
    // until the same deadline (`armed`). A switch overwrites it; a touch, a prompt jump or a
    // send ends it. `idx` is where its message is in the messages on screen (resolveAnchor),
    // null when it is not there.
    const returnAnchorRef = useRef<{ sid: string; saved: SavedChatScroll & { anchor: ChatAnchor }; armed: boolean; idx: number | null } | null>(null);
    // Re-resolved on every commit of the messages, before the next frame of the position guard
    // (a layout effect): the server's transcript replaces the kept picture, and the guard
    // measures the bubble that carries this index in the DOM it is holding.
    useLayoutEffect(() => {
        const back = returnAnchorRef.current;
        if (back) back.idx = resolveAnchor(messages, back.saved.anchor);
    }, [messages]);
    // The person asked for another place (a prompt jump, a send that follows the answer):
    // no return hold and no bottom pin may pull the view back from it.
    // The one clear of everything a return holds: the anchor of a chat left scrolled up, the
    // stick of a chat left at its bottom that still waits for its replay (which would park the
    // bottom over the person's choice), and the pin. A touch on the scroller ends it the same
    // way. A send clears the stick too: the stick only parks the bottom, which is where a send
    // goes anyway, and the follow keeps it there.
    const endReturnHold = () => {
        returnAnchorRef.current = null;
        stickToBottomRef.current = null;
        bottomPinUntilRef.current = 0;
    };
    // The server's transcript of the chat coming back is placed by its saved position too,
    // as the bottom stick parks 'bottom' for a chat left at its bottom.
    const parkReturnAnchor = (sid: string) => {
        const back = returnAnchorRef.current;
        if (back && back.sid === sid) pendingScrollRestore.current = back.saved;
    };
    // The return hold of the open chat while it runs, else null.
    const heldReturnAnchor = () => {
        const back = returnAnchorRef.current;
        return back && back.armed && back.sid === currentSessionIdRef.current
            && bottomPinUntilRef.current > performance.now() ? back : null;
    };
    // A reconnect re-asks for the open chat; when the server refuses (the chat was deleted
    // meanwhile) the page takes the chat the server auto-loaded instead.
    const reaskRef = useRef<string | null>(null);
    const autoLoadedRef = useRef<string | null>(null);
    // The account of this page load's first connect (undefined before it). A later connect
    // of another account reloads the page (web/lib/socketAccount.ts); the frames that arrive
    // until the reload are not applied.
    const firstAccountRef = useRef<string | null | undefined>(undefined);
    // How many chat sockets this page load opened: only the first may set the baseline.
    const socketCountRef = useRef(0);
    const reloadingRef = useRef(false);
    const sessionsRef = useRef<Session[]>([]);
    useEffect(() => {
        sessionsRef.current = sessions;
    }, [sessions]);

    // The stored copy an older version left behind goes on the first load.
    useEffect(() => {
        purgeLegacySessionCache();
    }, []);

    useEffect(() => {
        if (!currentSessionId) return;
        // Bounded on every update (messages per chat), and in chats when one joins.
        sessionCache.current = cacheChat(sessionCache.current, currentSessionId, messages, {
            currentSessionId,
            sessionIdsInOrder: sessionsRef.current.map((s) => s.id),
        });
    }, [messages, currentSessionId]);

    useEffect(() => {
        if (roomPollRef.current) { clearInterval(roomPollRef.current); roomPollRef.current = null; }
        const roomId = roomView?.room.roomId;
        // A closed room takes nothing more, so there is nothing to poll for.
        if (!roomId || roomView?.room.closed) return;
        roomPollRef.current = setInterval(() => {
            // Via the ref, not the captured socket: the closure would hold the value
            // from the render that started the interval, which is null on a reconnect.
            // The Veyllo App room has its own command, which names no room: the server
            // answers for the connection's own account.
            wsSocketRef.current?.send(JSON.stringify(roomOpenCommand(roomId)));
        }, 3000);
        return () => {
            if (roomPollRef.current) { clearInterval(roomPollRef.current); roomPollRef.current = null; }
        };
    }, [roomView?.room.roomId, roomView?.room.closed]);

    // Open the Veyllo App room: the skeleton at once, the room view when its transcript comes.
    const openAppRoom = () => {
        pendingRoomOpenRef.current = APP_ROOM_ID;
        if (roomViewRef.current?.room.roomId !== APP_ROOM_ID) {
            setRoomOpening({ roomId: APP_ROOM_ID, name: APP_ROOM_TITLE });
        }
        setAppRoomError('');
        wsSocketRef.current?.send(JSON.stringify(roomOpenCommand(APP_ROOM_ID)));
    };

    // A line in the Veyllo App room: to the agent in the Veyllo App, or, led by "@" and the
    // agent's name, to the VAF agent (the server decides, vaf/core/app_link/room.py). The box
    // clears only when the line was taken; a refusal keeps it and says why under the input.
    const sendToAppRoom = async (text: string, resendOf?: string) => {
        // One line on its way at a time (appRoom.ts `beginSend`): a double Enter or a second
        // click on "Send again" while a request is open sends nothing.
        const next = beginSend(appRoomSendRef.current, text, resendOf);
        if (!next) return;
        appRoomSendRef.current = next;
        // Sending is "take me to my line", as in a chat: the view follows the sending row from
        // here, wherever the person was reading. Scrolling up DURING the send still holds the
        // view (the scroll listener, and `goToTakenLine` at the answer), and so does scrolling
        // in the moment between the answer and the frame that would follow it (`followFrom`).
        // A return hold still running would pull the view back from the line: the box is
        // outside the scroller, so the send is no touch that ends it.
        isAtBottomRef.current = true;
        endReturnHold();
        setAppRoomSending(next);
        setAppRoomError('');
        const sentFrom = roomViewRef.current?.room.roomId ?? null;
        // The line's own id, so the page can recognise it in the room if it stops waiting.
        const lineId = newLineId();
        appRoomLateRef.current = null;
        const refresh = () => {
            const socket = wsSocketRef.current;
            if (socket && socket.readyState === WebSocket.OPEN) {
                try { socket.send(JSON.stringify(roomOpenCommand(APP_ROOM_ID))); } catch { /* the poll refreshes */ }
            }
        };
        // The line was taken: clear the box (only where it was written) and go to the line.
        const taken = () => {
            setInput(prev => (clearAfterSend(sentFrom, roomViewRef.current?.room.roomId ?? null, text, prev)
                ? '' : prev));
            // The new line is where the view goes once the room answers, while the room is
            // still what is on screen and the view still follows (appRoom.ts `goToTakenLine`).
            if (goToTakenLine(roomViewRef.current?.room.roomId ?? null, isAtBottomRef.current)) {
                pendingScrollRestore.current = { followFrom: performance.now() };
            }
            refresh();
        };
        try {
            // A request that never answers ends after SEND_TIMEOUT_MS (appRoom.ts
            // `sendWithTimeout`, the body included).
            const outcome = await sendWithTimeout(fetch, `${getApiBase()}/api/app-link/room`, {
                method: 'POST', credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ text: next.text, ...(next.resendOf ? { resend_of: next.resendOf } : {}),
                    ...(lineId ? { client_id: lineId } : {}) }),
            });
            if (outcome.status === 'ok') {
                taken();
            } else if (outcome.status === 'refused') {
                setAppRoomError(String(outcome.data.code || 'failed'));
            } else if (outcome.status === 'timeout') {
                // The browser stopped waiting, the server may not have: ask the room (without
                // marking it read) until the line shows or the wait ends. A line that is there
                // was taken after all, and a second Enter would send it twice.
                const found = await confirmAfterGiveUp(wsSocketRef.current, cb => {
                    appRoomListenersRef.current.add(cb);
                    return () => { appRoomListenersRef.current.delete(cb); };
                }, lineId);
                if (found) {
                    taken();
                } else {
                    setAppRoomError('timeout');
                    if (lineId) appRoomLateRef.current = { lineId, text: next.text, sentFrom };
                }
            } else {
                setAppRoomError('failed');
            }
        } finally {
            appRoomSendRef.current = ROOM_SEND_IDLE;
            setAppRoomSending(ROOM_SEND_IDLE);
        }
    };

    const handleSessionSwitch = (id: string) => {
        // A room is shown in the same place a conversation is, so picking a
        // conversation has to put it away. Without this, clicking a chat while a room
        // is open would load that chat underneath and keep showing the room. The
        // pending mark goes with it, or an unanswered room click would still adopt
        // a transcript that arrives after this switch.
        pendingRoomOpenRef.current = null;
        setRoomOpening(null);
        setPendingRoomSays([]);
        roomWritesInFlightRef.current = [];
        setRoomRateNotice(null);
        setRoomView(null);
        setRoomMembersOpen(false);
        if (currentSessionId === id) return;

        // 1. Save current session state before switching (messages + animation). Document Viewer is already keyed by session in state.
        if (currentSessionId) {
            sessionCache.current[currentSessionId] = messages;
            const container = containerRef.current;
            if (container) {
                sessionScrollPositions.current[currentSessionId] = {
                    scrollTop: container.scrollTop,
                    wasAtBottom: isAtBottomRef.current,
                    anchor: readChatAnchor(messages),
                };
            }
            sessionLoadingStates.current[currentSessionId] = {
                loading,
                isGenerating,
                statusMessage,
                loadingMessageId
            };
            sessionSubAgentStates.current[currentSessionId] = subAgentState;
        }

        // 2. Swap the Sub-Agent window like the message list: the leaving chat's
        // worker view is snapshotted above, the entering chat gets its own snapshot
        // back (closed - reopening is the live feed's or the user's call) or idle.
        // Leaving only isOpen:false here is how session A's "running" coder kept
        // the stop button and the delegate avatar alive in session B.
        subAgentUserClosedRef.current = false;  // Reset for new session
        handOpenedKindRef.current = null;   // the hand-opened window belongs to the previous chat
        clearBrowserStartWait();            // so does its pending browser start, dropped below
        const restoredSubAgent = sessionSubAgentStates.current[id] ?? IDLE_SUB_AGENT_STATE;
        // Restored with presence DEMOTED: while this chat was closed, its worker's
        // terminal event went to nobody, so the snapshot may claim "running" about
        // work that finished long ago. A worker that truly still runs re-arms the
        // window with its next heartbeat within seconds; a finished one stays down
        // instead of pinning the stop button on a chat that is idle.
        setSubAgentState({
            ...dropPendingBrowserStart(restoredSubAgent),
            isOpen: false,
            presence: restoredSubAgent.presence === 'error' ? 'error' : 'idle',
        });
        // The handler's step-merge base reads this ref, not the state: it must
        // swap with the window or the next heartbeat merges the OLD chat's steps.
        subAgentStepsRef.current = Array.isArray(restoredSubAgent.steps) ? restoredSubAgent.steps : [];

        // 2b. Per-turn transient state is the previous chat's: the tool avatar and
        // its minimum-hold timer, and the stop press feedback (ripple, disarm flag).
        // None of these are addressed by session, so a switch must clear them or
        // they play on over the next chat.
        if (toolModeClearTimerRef.current) { clearTimeout(toolModeClearTimerRef.current); toolModeClearTimerRef.current = null; }
        setActiveToolName('');
        setActiveToolMode(null);
        isStoppingGenerationRef.current = false;
        setIsStoppingGeneration(false);
        if (stopPulseTimerRef.current) { clearTimeout(stopPulseTimerRef.current); stopPulseTimerRef.current = null; }
        setStopPulsing(false);
        setStopBtnPos(null);
        setStopHovered(false);

        // 3. Optimistic Switch (viewer state is derived from sessionViewerState[id] automatically).
        // The ref moves at once: an event of the chat being left that arrives before the next
        // render would otherwise pass the session filter and paint into this one.
        currentSessionIdRef.current = id;
        swapComposer(currentSessionId, id);
        setCurrentSessionId(id);
        setUnreadSessions(prev => { const next = new Set(prev); next.delete(id); return next; });
        expectNewAssistantRef.current = false;
        lastUserSendTimeRef.current = 0;
        expectNewAssistantAfterToolRef.current = false;
        const cached = sessionCache.current[id] || [];
        snapshotLenRef.current = cached.length;
        setMessages(cached);
        // Per-turn ephemeral state belongs to the previous session, not this one - clear it so a
        // stale RAG-snippets badge / context X-ray cannot linger across a switch (defense-in-depth
        // for user isolation; the backend now scopes these pushes to the owner). Repopulates on the
        // next turn of this session.
        setRagResults(null);
        setRealContext(null);
        const savedScroll = sessionScrollPositions.current[id] as SavedChatScroll | undefined;
        pendingScrollRestore.current = savedScroll ?? 'bottom';
        stickToBottomRef.current = (!savedScroll || savedScroll.wasAtBottom) ? id : null;
        const savedAnchor = savedScroll && !savedScroll.wasAtBottom ? savedScroll.anchor : null;
        returnAnchorRef.current = savedScroll && savedAnchor
            ? { sid: id, saved: { ...savedScroll, anchor: savedAnchor }, armed: false, idx: resolveAnchor(cached, savedAnchor) }
            : null;
        // The pin of the chat being left ends here; this chat arms its own at its replay.
        bottomPinUntilRef.current = 0;

        // 4. Restore animation state for target session (or default to idle)
        const targetState = sessionLoadingStates.current[id];
        if (targetState) {
            setLoading(targetState.loading);
            setIsGenerating(targetState.isGenerating);
            setStatusMessage(targetState.statusMessage);
            setLoadingMessageId(targetState.loadingMessageId);
        } else {
            // No saved state = assume idle
            setLoading(false);
            setIsGenerating(false);
            setStatusMessage('');
            setLoadingMessageId(null);
        }

        // 5. Request sync — show a loading spinner only when there's nothing cached AND we have not
        //    already synced this session (a new/empty chat has nothing to load → no spinner flash).
        requestHistory(ws, id, cached.length === 0 && !syncedSessions.current.has(id));
        // Entering the chat a stored workflow run belongs to: ask the backend
        // whether that run is actually still going. Its events were addressed to
        // this chat while another one was open (nobody was subscribed), so the
        // panel's last received state can be arbitrarily stale. Sent after
        // load_session on the same socket, so the subscription is already moved
        // when the server answers.
        const wfStored = useWorkflowStore.getState().workflow;
        if (wfStored?.sessionId === id && wfStored.status === 'running') {
            requestWorkflowRunStateRef.current?.();
        }
    };
    // Where to go once a chat is actually GONE. Split out of performChatDelete
    // because the moment moved: the server now decides whether a delete may
    // happen without a dialog, so the switch belongs to its answer, not to the
    // sending of the command. Idempotent on purpose - the answer and the fresh
    // session list can both arrive, and whichever is second finds the app has
    // already moved. Rooms are filtered out first: the fallback after a delete
    // must never hand a room id to the session loader.
    const switchAfterDelete = useCallback((id: string) => {
        if (currentSessionId !== id) return;
        const remaining = conversationsOnly(sessions).filter(sess => sess.id !== id);
        const empty = remaining.find(sess => (sess.messageCount || 0) === 0);
        if (empty) {
            handleSessionSwitch(empty.id);
        } else if (remaining.length > 0) {
            handleSessionSwitch(remaining[0].id);
        } else {
            setTimeout(() => {
                wsSocketRef.current?.send(JSON.stringify({ type: 'new_session' }));
            }, 100);
        }
    }, [currentSessionId, sessions, handleSessionSwitch]);
    // The socket's onmessage closure is built once and keeps whatever it captured,
    // so the answer handler reaches this through the latest-callback ref the
    // workflow poller already uses rather than through a stale copy.
    const switchAfterDeleteRef = useRef(switchAfterDelete);
    useEffect(() => { switchAfterDeleteRef.current = switchAfterDelete; }, [switchAfterDelete]);

    // Asking for a chat to go. `confirmed` reports that a person read the dialog;
    // without it the server checks the record itself and answers
    // session_delete_result instead of removing anything. The browser does not
    // decide emptiness any more: its row carries a message count that nothing
    // refreshes after a turn, and an attachment list it only has for chats this
    // browser has opened.
    const performChatDelete = useCallback((target: { id: string; isThinking: boolean; archive?: boolean; confirmed?: boolean }) => {
        wsSocketRef.current?.send(JSON.stringify({
            type: target.isThinking ? 'hide_session' : 'delete_session', id: target.id,
            archive: !!target.archive, confirmed: !!target.confirmed,
        }));
        if (target.confirmed) switchAfterDelete(target.id);
    }, [switchAfterDelete]);

    // Keep the selected chat visible in the sidebar (don't jump to the top)
    useEffect(() => {
        if (!currentSessionId || !sidebarListRef.current) return;
        const el = sidebarListRef.current.querySelector(`[data-session-id="${currentSessionId}"]`);
        if (el) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }, [currentSessionId]);

    const [reconnectAttempt, setReconnectAttempt] = useState(0);
    // '' = same-origin (a real proxy fronts us), otherwise ws(s)://host:port. Written
    // where the chat socket resolves it; read by the interactive browser's stream URL.
    const wsBaseResolvedRef = useRef<string>('');
    const [drawerOpen, setDrawerOpen] = useState(false);  // mobile sidebar drawer (max-md only; desktop keeps the hover-rail)
    useEffect(() => {
        if (typeof window === 'undefined') return;
        // Only open the socket once authenticated — opening with an absent/expired token makes the
        // backend reject the handshake, which (with reconnects) would otherwise hammer /ws.
        if (authChecking || !isAuthenticated) return;
        let reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
        let cancelled = false;
        (async () => {
            let base: string;
            const port = window.location.port || '';
            // Same-origin whenever a proxy serves this page, so /ws rides the front door the
            // page came through. Every HTTPS page did: the Next server never speaks TLS, and
            // the integrated proxy relays /ws itself, as does a reverse proxy in front of it.
            // Asking ws-config instead names the port the proxy BOUND, which is not the port
            // the browser dialled once anything remaps it (a VM or container port forward, a
            // NAT, a load balancer): measured on a forwarded :18443, the socket dialled :8443,
            // never connected, and the chat and the interactive browser stayed dead.
            if (window.location.protocol === 'https:' || port === '80' || port === '') {
                base = '';
            } else {
                try {
                    const r = await fetch(`${getApiBase() || ''}/api/network/ws-config`, { credentials: 'include' });
                    if (!r.ok) throw new Error('');
                    const { useWss, port: backendPort } = await r.json();
                    const protocol = useWss ? 'wss' : 'ws';
                    base = `${protocol}://${window.location.hostname}:${backendPort}`;
                } catch {
                    base = getWsBase();
                }
            }
            if (cancelled) return;
            // Remember what this resolved to. The interactive browser's stream needs the
            // very same answer, and re-deriving it from getWsBase() is how it ended up
            // dialling the TLS-only port: that helper is the FALLBACK below, while the
            // real answer comes from /api/network/ws-config, which knows that the local
            // desktop must use the plain internal channel (its self-signed cert is
            // rejected by the desktop's web engine).
            wsBaseResolvedRef.current = base;
            // No token in the address: the handshake carries the HttpOnly cookie, the same one
            // every request of this page sends (a program's own token may still go in the address).
            const wsUrl = (base ? base + '/ws' : '/ws');
            const socket = new WebSocket(wsUrl);
            wsSocketRef.current = socket;
            socketCountRef.current += 1;
            const firstSocket = socketCountRef.current === 1;
            let opened = false;
            socket.onopen = () => {
            opened = true;
            setStatus('connected');
            socket.send(JSON.stringify({ type: 'get_sessions' }));
            socket.send(JSON.stringify({ type: 'get_config' }));
            socket.send(JSON.stringify({ type: 'get_models' }));
            socket.send(JSON.stringify({ type: 'get_workflows' })); // Fetch workflows for autocomplete
            socket.send(JSON.stringify({ type: 'get_skills' }));    // Fetch skills (second routing tier)
            socket.send(JSON.stringify({ type: 'get_tools' }));     // Fetch tools for reference
            socket.send(JSON.stringify({ type: 'speaker_profile_get' })); // Voice profile (call button offers enrollment without one)
            socket.send(JSON.stringify({ type: 'get_maintenance_status' })); // Late joiner: a running migration pushed its frames before we connected
            // Reconnect: a panel still showing "running" may be describing a run that ended
            // while we were disconnected - every event in that window went to nobody.
            // Deferred so the connection has been subscribed to a session first; asking in
            // this handler would be answered for the auto-subscribed newest session, not the
            // one the panel belongs to.
            setTimeout(() => { requestWorkflowRunStateRef.current?.(); }, 1200);
        };
        // ONE dispatch for a frame, whoever hands it over: the socket below, and the
        // `live_replay` branch, which feeds a chat's recorded live events through the very
        // same handlers so a replayed event is drawn exactly like a live one.
        const handleFrame = (data: any) => {
            try {

                // CRITICAL: Filter by session to prevent cross-contamination!
                const activeSessionId = currentSessionIdRef.current;

                // THE master filter, and it asks the one question every handler
                // below asks: is this event for the view that is OPEN? A room
                // counts as open here - its worker feeds carry the room they were
                // ordered from, and this gate used to drop every one of them
                // whenever the chat behind the room was a different session (which
                // it usually is). Per-handler lanes still narrow it further.
                if (!eventBelongsHere(data, activeSessionId, 'worker')) {
                    // Exception: events that intentionally target other sessions must pass
                    // through so the UI can react (show an unread badge, append proactive
                    // automation results, etc.) instead of being silently dropped.
                    // message_complete / generation_stopped / the attachment index family are
                    // whitelisted because their handlers do per-session BOOKKEEPING first and
                    // gate every visible mutation on the active session themselves. Dropping
                    // them here is what froze sessionLoadingStates at "generating" forever:
                    // the terminal event for a chat raced the switch away from it, lost, and
                    // the stale flag re-armed the stop button on every later visit.
                    const crossSessionAllowed = (
                        data.type === 'session_list' ||
                        data.type === 'history_update' ||
                        data.type === 'contact_reply_pending' ||
                        data.type === 'session_unread' ||
                        data.type === 'agent_message_append' ||
                        data.type === 'message_complete' ||
                        data.type === 'generation_stopped' ||
                        data.type === 'attachment_indexing' ||
                        data.type === 'attachment_indexed' ||
                        data.type === 'attachment_index_error' ||
                        data.type === 'attachment_index_cancelled' ||
                        // A preview's place is kept per chat, so the grant or busy of a chat
                        // switched away from must still clear its entry (the toast is gated).
                        data.type === 'document_preview_wait' ||
                        data.type === 'document_preview_busy'
                    );
                    if (!crossSessionAllowed) {
                        console.log(`🔍 [FILTER] Rejecting ${data.type}: backend=${data.sessionId}, frontend=${activeSessionId}`);
                        return;
                    }
                }

                // ONE place notices that a worker is alive in the open room, for
                // every kind of worker. Only subagent_update used to do it, so a
                // browser or research run - which speak their own feed and never
                // that one - filled the window and left the transcript without a
                // card. The card is a fact about work, not about one message type.
                {
                    const workerLabels: Record<string, string> = {
                        coder_state: 'Coder', research_state: 'Recherche',
                        document_state: 'Dokument', librarian_state: 'Bibliothek',
                        browser_state: 'Browser', learn_state: 'Lernen',
                    };
                    const label = workerLabels[String(data.type)];
                    const rid = typeof data.roomId === 'string' ? data.roomId : '';
                    if (label && rid && roomViewRef.current
                        && rid === roomViewRef.current.room.roomId) {
                        const detail = String(
                            data.activity || data.stage || data.step || data.task
                            || data.topic || data.title || data.phase || '',
                        ).trim();
                        setRoomLiveWorker({ label, status: detail || `${label} läuft`,
                                            at: Date.now() });
                    }
                }

                // A chat's recorded live events (vaf/core/live_view.py), sent right after its
                // history_update: what the running turn and its workers did while this view
                // showed another chat. Each one goes through this same dispatch, marked as a
                // replay so it stays quiet (no reaction, no cursor, no hold timer).
                if (data.type === 'live_replay') {
                    // The open chat's own record only (never a room's, never a chat left since).
                    if (!data.sessionId || !activeSessionId || !eventBelongsHere(data, activeSessionId, 'chat')
                        || !Array.isArray(data.events)) return;
                    // The transcript held for this replay first, in the same task as the
                    // events below, so React draws them as one picture.
                    applyLiveHistory(data.sessionId);
                    const replayed = data.events.filter((ev: any) => ev && typeof ev === 'object'
                        && typeof ev.type === 'string' && ev.type !== 'live_replay');
                    const plan = planReplay(replayed);
                    // The server's picture of the workers replaces the one kept for this chat;
                    // replaying it on top of the kept window would show every line twice. The
                    // console's duplicate filters go with it, or every line this page already
                    // showed once would be refused and the console would come back empty.
                    if (plan.workerEvents) {
                        subAgentStepsRef.current = [];
                        lastSubAgentStatusRef.current = '';
                        subAgentLogSetRef.current = new Set();
                        subAgentOutputSetRef.current = new Set();
                        setSubAgentState({ ...IDLE_SUB_AGENT_STATE, isOpen: false });
                    }
                    // A workflow that finished while away is not replayed at all: the store holds
                    // one workflow for every chat, and a finished one of this chat must not take
                    // the place (or the controls) of a workflow another chat is running.
                    for (const ev of replayed) {
                        if (plan.workflowDone && /^workflow_/.test(ev.type)) continue;
                        handleFrame({ ...ev, replay: true });
                    }
                    // A worker that already said it is done stays closed, as it would have.
                    if (plan.finishedWorker) setSubAgentState(prev => ({ ...prev, isOpen: false }));
                    // The panel of this chat's workflow, still kept as running from before the
                    // person left, closes now instead of seconds later.
                    if (closesOwnWorkflow(plan, useWorkflowStore.getState().workflow?.sessionId, data.sessionId)) {
                        useWorkflowStore.getState().closeWorkflow();
                    }
                    // What the replay drew was already there: no row of it slides in, and a
                    // chat left at its bottom is at its bottom again.
                    setMessages(prev => { snapshotLenRef.current = prev.length; return prev; });
                    // Only for the chat the switch was made to, and only once: every load ends in
                    // exactly one replay, which is where the stick ends.
                    if (stickToBottomRef.current === data.sessionId) {
                        pendingScrollRestore.current = 'bottom';
                        bottomPinUntilRef.current = performance.now() + BOTTOM_PIN_MS;
                    }
                    stickToBottomRef.current = null;
                    // A chat left scrolled up: from here its first visible message is held in
                    // place until the same deadline, through the agent window this replay may
                    // have reopened (see the position guard).
                    const back = returnAnchorRef.current;
                    if (back && back.sid === data.sessionId && !back.armed) {
                        back.armed = true;
                        bottomPinUntilRef.current = performance.now() + BOTTOM_PIN_MS;
                    }
                    return;
                }

                if (data.type === 'new_log') {
                    const entry = data.entry || {};
                    const src = String(entry.source || "");
                    const rawMsg = String(entry.message || "");
                    const msgLower = rawMsg.toLowerCase();
                    const srcLower = src.toLowerCase();
                    const isSubAgentLog =
                        msgLower.includes('sub-agent') ||
                        msgLower.includes('subagent') ||
                        srcLower.includes('sub-agent') ||
                        srcLower.includes('subagent');
                    if (isSubAgentLog) {
                        const timeStamp = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
                        appendSubAgentLine(`[${timeStamp}] ${rawMsg}`);
                        // Only open if not already open - avoids duplicate open from tool_update + domain_log.
                        // Custom-view tasks wait for their custom data instead of the generic window.
                        if (!subAgentStateRef.current.isOpen && !subAgentCustomViewRef.current) {
                            openSubAgentWindow(false);
                        }
                    } else if (subAgentState.isOpen && (src === 'System' || src === 'Info') && rawMsg) {
                        // Suppress repetitive generic runner lines; detailed progress comes via subagent_update.
                        if (/^running:\s*research agent\b/i.test(rawMsg.trim())) return;
                        const timeStamp = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
                        appendSubAgentLine(`[${timeStamp}] ${src}: ${rawMsg}`);
                    }

                    // ACTIVE TOOLS HANDLING via tool_update
                    // Legacy code removed

                    // Skip "Agent Thinking..." as requested
                    if (src === 'Agent' && rawMsg.toLowerCase().includes('thinking')) {
                        return;
                    }

                    if (src.includes('Step') || src.includes('Router') || src.includes('System') || src.includes('Agent') || src.includes('Info')) {
                        const cleanMsg = rawMsg.replace(/^\|\s*/, '');

                        // Strip ALL dots, ellipsis, and whitespace from start/end
                        // Also remove "Thinking" if it stands alone or with dots
                        let displayMsg = cleanMsg.replace(/^[\.\u2026\s]+|[\.\u2026\s]+$/g, '');

                        // If message is just "Thinking", ignore it (UI handles this via loading state)
                        if (displayMsg.toLowerCase() === 'thinking') displayMsg = '';

                        // ROBUST FILTER: If removing all non-alphanumeric chars results in empty string, ignore it.
                        // This catches "...", ". . .", "___", etc.
                        if (displayMsg.replace(/[\W_]/g, '').length === 0) return;

                        // Do not set statusMessage here: we add this as a system step below; showing it again as ghost loader causes duplicate (prominent + faded).
                        // Insert system step before the next assistant (so it appears above the reply), not at the end – avoids "system messages below LLM answer" when logs arrive after the answer.
                        setMessages(prev => {
                            const newContent = `${src}: ${cleanMsg}`;
                            const last = prev[prev.length - 1];
                            if (last && last.role === 'system' && last.content === newContent) return prev;
                            const lastUserIdx = prev.map((m, i) => ({ role: m.role, i })).filter(({ role }) => role === 'user').pop()?.i ?? -1;
                            const insertAt = prev.findIndex((m, i) => i > lastUserIdx && m.role === 'assistant');
                            const idx = insertAt === -1 ? prev.length : insertAt;
                            const next = [...prev];
                            next.splice(idx, 0, { role: 'system', content: newContent, timestamp: Date.now() });
                            return next.length > MAX_LIVE_MESSAGES ? next.slice(-MAX_LIVE_MESSAGES) : next;
                        });
                    }
                }
                else if (data.type === 'tool_update') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;

                    const { subType, toolId, name, data: eventData, timestamp } = data;
                    const toolName = String(name || '').toLowerCase();
                    const isSubAgentTool = /(?:^|[^a-z])(librarian|research|document|coding|browser)_agent(?:$|[^a-z])/.test(toolName);

                    // Track active tool for loading bubble + the avatar's tool animation. The mode is held
                    // for at least TOOL_ANIM_MIN_MS so a fast tool's animation stays readable (see ref above).
                    if (subType === 'start') {
                        if (toolModeClearTimerRef.current) { clearTimeout(toolModeClearTimerRef.current); toolModeClearTimerRef.current = null; }
                        toolModeStartRef.current = Date.now();
                        setActiveToolName(String(name || '').replace(/_/g, ' '));
                        setActiveToolMode(toolAvatarMode(String(name || '')));
                    } else if (subType === 'end' || subType === 'error') {
                        if (toolModeClearTimerRef.current) { clearTimeout(toolModeClearTimerRef.current); toolModeClearTimerRef.current = null; }
                        const release = () => { setActiveToolName(''); setActiveToolMode(null); toolModeClearTimerRef.current = null; };
                        const elapsed = Date.now() - toolModeStartRef.current;
                        // A replayed end is history: no minimum hold for an animation nobody saw start.
                        if (data.replay || elapsed >= TOOL_ANIM_MIN_MS) release();
                        else toolModeClearTimerRef.current = setTimeout(release, TOOL_ANIM_MIN_MS - elapsed);
                    }

                    if (subType === 'start' && isSubAgentTool) {
                        lastSubAgentStatusRef.current = '';
                        subAgentUserClosedRef.current = false;  // New task - user wants to see it
                        // The main agent CALLS the sub-agent by name -> we know the kind right now and open
                        // the matching custom window immediately (it renders a loading shell until data
                        // streams), instead of showing the generic console first.
                        const startKind = subAgentKindFromName(String(name || ''));
                        subAgentCustomViewRef.current = startKind !== null;  // now correct for all 5 kinds
                        openSubAgentWindow(false);  // no-op during a workflow (workflow guard inside)
                        const title = String(name || 'Sub-Agent').replace(/_/g, ' ').replace(/\b\w/g, (c: string) => c.toUpperCase());
                        setSubAgentState(prev => ({
                            ...prev,
                            agentKind: startKind,
                            status: 'Running...',
                            presence: 'online',
                            // Clear ALL stale per-view state on each new task start — a re-run (or a
                            // different kind) must never show the previous run's data through the new gate.
                            browserFrame: '',
                            browserUrl: '',
                            interactive: null,
                            consoleLines: [],
                            coder: null,
                            research: null,
                            document: null,
                            librarian: null,
                            browser: null,
                            steps: [
                                ...prev.steps.filter((s: { id: string }) => s.id !== toolId),
                                { id: toolId, title, status: 'running', actions: [] as Array<{ type: string; details: string }> }
                            ]
                        }));
                    }
                    if (subType === 'end' || subType === 'error') {
                        if (isSubAgentTool) {
                            const isAsyncMarker = eventData != null && String(eventData).includes('[SUBAGENT_ASYNC:');
                            if (!isAsyncMarker) {
                                setSubAgentState(prev => ({
                                    ...prev,
                                    status: subType === 'error' ? 'Failed' : 'Completed',
                                    presence: 'idle',
                                    steps: prev.steps.map((s: { id: string; status: string }) =>
                                        s.id === toolId ? { ...s, status: 'completed' as const } : s
                                    )
                                }));
                                if (eventData) {
                                    const blockTitle = String(name || 'Sub-Agent').replace(/_/g, ' ');
                                    appendSubAgentBlock(`### ${blockTitle}\n${eventData}`, toolId);
                                }
                            }
                        }
                    }
                    if (subAgentState.isOpen) {
                        const timeStamp = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
                        const statusLabel = subType === 'start' ? 'Start' : subType === 'end' ? 'End' : 'Error';
                        const payload = eventData ? ` - ${eventData}` : '';
                        appendSubAgentLine(`[${timeStamp}] ${statusLabel}: ${name}${payload}`);
                    }

                    setMessages(prev => {
                        // Check if tool message exists
                        const existingIdx = prev.findIndex(m => m.toolId === toolId);

                        if (subType === 'start') {
                            if (existingIdx !== -1) return prev; // Duplicate start
                            const appended: Message[] = [...prev, {
                                role: 'tool',
                                content: '', // Result empty at start
                                timestamp: Date.now(),
                                toolId: toolId,
                                toolName: name,
                                toolArgs: eventData, // Arguments passed in data
                                toolStatus: 'running',
                                toolStartTime: Date.now()
                            }];
                            return appended.length > MAX_LIVE_MESSAGES ? appended.slice(-MAX_LIVE_MESSAGES) : appended;
                        }
                        else if (subType === 'end' || subType === 'error') {
                            let resolvedIdx = existingIdx;
                            if (resolvedIdx === -1) {
                                // toolId was lost on history_update rebuild — fall back to last
                                // running tool message with the same name
                                const fallback = prev
                                    .map((m, i) => ({ m, i }))
                                    .filter(({ m }) => m.role === 'tool' && m.toolName === name && m.toolStatus === 'running')
                                    .pop();
                                resolvedIdx = fallback?.i ?? -1;
                            }
                            if (resolvedIdx === -1) return prev; // truly not found
                            expectNewAssistantAfterToolRef.current = true;
                            const newMessages = [...prev];
                            newMessages[resolvedIdx] = {
                                ...newMessages[resolvedIdx],
                                toolId: toolId, // restore toolId in case it was lost
                                // Stopped or out of time: abandoned, not finished - say so
                                // instead of a green check (a send may have left).
                                toolStatus: data.aborted ? 'unknown' : subType === 'error' ? 'error' : 'completed',
                                content: eventData,
                                toolEndTime: Date.now()
                            };
                            return newMessages;
                        }
                        return prev;
                    });

                    // Flash the main agent avatar with the tool's outcome. A plan-gate / policy block
                    // arrives as the tool RESULT ([PLAN REQUIRED] / Security Error) -> `blocked` (bumps a wall).
                    // Not for a replayed end: that outcome happened while another chat was open.
                    if (!data.replay && (subType === 'end' || subType === 'error')) {
                        const res = String(eventData ?? '');
                        if (res.includes('[PLAN REQUIRED]') || res.startsWith('Security Error:')) {
                            fireAgentReaction('blocked');
                        } else {
                            fireAgentReaction(subType === 'error' ? 'error' : 'success');
                        }
                    }

                    // When execute_workflow finishes, force-close any workflow panel still in
                    // 'running' state — workflow_done may have been lost in the WebSocket queue
                    if ((subType === 'end' || subType === 'error') && name === 'execute_workflow') {
                        const wfStore = useWorkflowStore.getState();
                        if (wfStore.workflow && wfStore.workflow.status === 'running') {
                            const finalStatus = subType === 'error' ? 'failed' : 'completed';
                            wfStore.workflow.steps.forEach((step: { id: string; status: string }) => {
                                if (step.status === 'idle' || step.status === 'running') {
                                    updateStepStatus(step.id, finalStatus as 'failed' | 'success', 100, undefined);
                                }
                            });
                            useWorkflowStore.setState(s => ({
                                workflow: s.workflow ? { ...s.workflow, status: finalStatus as VAFWorkflow['status'] } : null
                            }));
                        }
                    }

                    // Clear status message when tool runs
                    setStatusMessage('');

                    // Drive agent-cursor animation (a live tool only: a replay moves no cursor)
                    if (!data.replay && toolName === 'learn_attached_knowledge') {
                        if (subType === 'start') {
                            window.dispatchEvent(new CustomEvent('agent-cursor', { detail: { phase: 'start' } }));
                        } else if (subType === 'end' || subType === 'error') {
                            window.dispatchEvent(new CustomEvent('agent-cursor', { detail: { phase: 'end' } }));
                        }
                    } else if (!data.replay && subType === 'start') {
                        if (toolName === 'create_workflow') {
                            let args: Record<string, unknown> = {};
                            try { args = JSON.parse(eventData || '{}'); } catch { /* empty */ }
                            window.dispatchEvent(new CustomEvent('agent-cursor', {
                                detail: { phase: 'tool-sequence', tool: toolName, args }
                            }));
                        }
                    }
                }
                else if (data.type === 'cursor_animation') {
                    window.dispatchEvent(new CustomEvent('agent-cursor', { detail: data }));
                }
                else if (data.type === 'stats') {
                    // Update stats if session matches OR if it's a global update (no sessionId)
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    setTokenStats(data.stats);
                    // Also drive the context bar (X / Y Tokens) from stats so it's never stuck at 0
                    // when context_status is not received (e.g. headless only sends stats)
                    const s = data.stats;
                    if (s && typeof s.used === 'number' && typeof s.total === 'number') {
                        const percent = s.percent != null ? s.percent : (s.total ? Math.round((s.used / s.total) * 1000) / 10 : 0);
                        setContextStats((prev: any) => ({
                            ...(prev || {}),
                            tokens: s.used,
                            max_tokens: s.total,
                            percent,
                            message_count: prev?.message_count ?? 0,
                            ...(s.input_tokens != null && { input_tokens: s.input_tokens }),
                            ...(s.output_tokens != null && { output_tokens: s.output_tokens }),
                        }));
                    }
                }
                else if (data.type === 'contact_reply_pending') {
                    setPendingContactReplies(prev => [...prev, {
                        replyId: data.replyId,
                        source: data.source || 'whatsapp',
                        contactName: data.contactName || '',
                        preview: data.preview || '',
                        sessionId: data.sessionId,
                    }]);
                }
                else if (data.type === 'contact_reply_result' && data.replyId) {
                    setPendingContactReplies(prev => prev.filter(p => p.replyId !== data.replyId));
                }
                else if (data.type === 'speaker_confirm_pending') {
                    // Every field forwarded explicitly (unforwarded = silently dropped)
                    setPendingSpeakerConfirms(prev => [...prev.filter(p => p.confirmId !== data.confirmId), {
                        confirmId: data.confirmId,
                        question: data.question || '',
                        audioPath: data.audioPath || '',
                        score: data.score,
                    }]);
                }
                else if (data.type === 'speaker_confirm_result' && data.confirmId) {
                    setPendingSpeakerConfirms(prev => prev.filter(p => p.confirmId !== data.confirmId));
                }
                else if (data.type === 'gate_required') {
                    // Field by field on purpose, and ALL of them: a field left out here is
                    // silently dropped, which is how the redaction notes never reached the dialog.
                    setGateRequest({
                        // The answer names the question it answers: the server ignores one
                        // without the id, so a stale dialog cannot approve a later command.
                        gate_id: String(data.gate_id || ''), sessionId: String(data.sessionId || ''),
                        tool: data.tool, cwd: data.cwd || '', reason: data.reason || '',
                        args_preview: data.args_preview || '',
                        args_preview_truncated: !!data.args_preview_truncated,
                        args_preview_neutralized: Number(data.args_preview_neutralized) || 0,
                        args_preview_redacted: Number(data.args_preview_redacted) || 0,
                        command_categories: Array.isArray(data.command_categories) ? data.command_categories : undefined,
                        // What the gate will keep: a forced question offers no standing
                        // answer, and "always" trusts no folder for a tool outside one.
                        offer_standing: data.offer_standing !== false,
                        always_trusts_folder: data.always_trusts_folder !== false,
                    });
                }
                else if (data.type === 'gate_decision' || data.type === 'gate_expired') {
                    // Answered in another tab, cancelled by Stop, or no longer open: close the
                    // dialog of THAT question only, never a newer one.
                    setGateRequest(prev => (prev && (!data.gate_id || prev.gate_id === data.gate_id)) ? null : prev);
                }
                else if (data.type === 'context_status') {
                    // The gauge describes the context of the view that is OPEN, and
                    // this handler used to merge whatever arrived last, from any
                    // session - so a room showed some other conversation's numbers,
                    // and a chat showed the room turn's. It is a worker lane: a room
                    // turn's context belongs beside the room it is answering.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    // Merge into existing contextStats so partial updates (e.g. load_session
                    // sending only user_turn_count) don't wipe token counts set by 'stats'.
                    setContextStats((prev: any) => ({ ...(prev || {}), ...data.stats }));
                }
                else if (data.type === 'real_context_payload') {
                    setRealContext(data);
                }
                else if (data.type === 'rag_results') {
                    setRagResults(data);
                }
                else if (data.type === 'cross_chat_hints') {
                    // Sent on every turn the lane runs, empty list included, so the panel
                    // stops showing the previous turn's hints.
                    setCrossChatHints(Array.isArray(data.hints) ? data.hints : []);
                }
                else if (data.type === 'attachment_indexing' || data.type === 'attachment_indexed' || data.type === 'attachment_index_error' || data.type === 'attachment_index_cancelled') {
                    // Attachment lane indexing status -> Document Viewer header indicator + banner.
                    const sid: string | undefined = data.sessionId;
                    if (sid) {
                        if (data.type === 'attachment_index_cancelled') {
                            // User cancelled via the stop button — drop the status entirely so the
                            // banner disappears and prompting/closing unblocks immediately.
                            setAttachmentIndexStatus(prev => {
                                const next = { ...prev }; delete next[sid]; return next;
                            });
                            setAttachmentIndexCount(prev => {
                                const next = { ...prev }; delete next[sid]; return next;
                            });
                        } else {
                            const status: 'indexing' | 'ready' | 'error' =
                                data.type === 'attachment_indexing' ? 'indexing'
                                    : data.type === 'attachment_indexed' ? 'ready' : 'error';
                            setAttachmentIndexStatus(prev => ({ ...prev, [sid]: status }));
                            // Durable half for the learn button: ready survives the
                            // 4s header auto-clear; a NEW indexing round un-readies.
                            setAttachmentIndexedDone(prev => ({ ...prev, [sid]: status === 'ready' }));
                            if (status === 'indexing' && typeof data.count === 'number') {
                                setAttachmentIndexCount(prev => ({ ...prev, [sid]: data.count }));
                            }
                            // Auto-clear the transient 'ready'/'error' so the header returns to neutral.
                            if (status !== 'indexing') {
                                setTimeout(() => {
                                    setAttachmentIndexStatus(prev => {
                                        if (prev[sid] !== status) return prev;
                                        const next = { ...prev };
                                        delete next[sid];
                                        return next;
                                    });
                                }, status === 'ready' ? 4000 : 8000);
                            }
                        }
                    }
                }
                else if (data.type === 'agent_message_update') {
                    // The turn streams, so it no longer waits in line.
                    if (data.sessionId) clearChatWait(data.sessionId);
                    // CRITICAL: Only update if this message belongs to the current session!
                    // If user switched chats while bot was typing, ignore this update.
                    const activeSessionId = currentSessionIdRef.current;
                    if (!activeSessionId && data.sessionId) {
                        setCurrentSessionId(data.sessionId);
                        requestHistory(wsSocketRef.current, data.sessionId, true);
                    } else if (!eventBelongsHere(data, activeSessionId, 'chat')) {
                        // Update per-session state even if not the active session
                        // So when user switches back, animations are correct
                        if (data.sessionId) {
                            const previousState = sessionLoadingStates.current[data.sessionId];
                            sessionLoadingStates.current[data.sessionId] = {
                                loading: false,
                                isGenerating: previousState?.isGenerating ?? true,
                                statusMessage: '',
                                loadingMessageId: null
                            };
                        }
                        return;
                    }

                    // A round-tagged update (the chat lane): placed by its round, never by
                    // position, and never cut down to a delta of the previous bubble. The
                    // force-append refs are consumed as on the path below, so a later
                    // untagged update starts from the same state.
                    if (typeof data.round === 'number') {
                        const roundUpd = {
                            round: data.round,
                            content: String(data.content ?? ''),
                            answer: typeof data.answer === 'boolean' ? data.answer : undefined,
                            turnId: data.turnId ?? undefined,
                        };
                        const knownRound = placeRoundUpdate(messagesRef.current, { ...roundUpd, now: Date.now() }).created === false;
                        setLoading(false);
                        if (!knownRound && !isStoppingGenerationRef.current) {
                            setIsGenerating(true);
                            setStatusMessage('');
                            setActiveToolName('');
                            if (activeSessionId) {
                                sessionLoadingStates.current[activeSessionId] = {
                                    loading: false,
                                    isGenerating: true,
                                    statusMessage: '',
                                    loadingMessageId: null
                                };
                            }
                        }
                        setMessages(prev => {
                            expectNewAssistantRef.current = false;
                            expectNewAssistantAfterToolRef.current = false;
                            lastUserSendTimeRef.current = 0;
                            const placed = placeRoundUpdate(prev, { ...roundUpd, now: Date.now() });
                            if (!placed.created) return placed.messages;
                            // A new bubble can be where a file announced for this exchange
                            // belongs (its last assistant message).
                            const waiting = createdFilesRef.current.filter(f => f.turnId && f.turnId === data.turnId);
                            const target = chipTargetIndex(placed.messages, data.turnId);
                            return waiting.length > 0 && target !== undefined
                                ? withChips(placed.messages, target, waiting) : placed.messages;
                        });
                        return;
                    }

                    // Same rules as inside setMessages: detect streaming updates to the existing assistant bubble.
                    const prevMsgs = messagesRef.current;
                    const lastMsg = prevMsgs[prevMsgs.length - 1];
                    const expectNew = expectNewAssistantRef.current;
                    const expectAfterTool = expectNewAssistantAfterToolRef.current;
                    const tSend = lastUserSendTimeRef.current;
                    const withinUserSendWindow = tSend && (Date.now() - tSend < 1500);
                    const forceAppend = expectNew || expectAfterTool || withinUserSendWindow;
                    const inPlaceAssistantStream = !!(lastMsg && lastMsg.role === 'assistant' && !forceAppend);

                    setLoading(false);
                    // Only mark "generating" when starting a new assistant bubble. Re-applying full text
                    // after stream (or out-of-order vs message_complete) was leaving Stop stuck on.
                    // Also skip if user just clicked Stop — late-queued WS events must not re-arm isGenerating.
                    if (!inPlaceAssistantStream && !isStoppingGenerationRef.current) {
                        setIsGenerating(true);
                        setStatusMessage('');
                        setActiveToolName('');
                        if (activeSessionId) {
                            sessionLoadingStates.current[activeSessionId] = {
                                loading: false,
                                isGenerating: true,
                                statusMessage: '',
                                loadingMessageId: null
                            };
                        }
                    }

                    setMessages(prev => {
                        const last = prev[prev.length - 1];
                        const expectNewInner = expectNewAssistantRef.current;
                        if (expectNewInner) expectNewAssistantRef.current = false;
                        const expectAfterToolInner = expectNewAssistantAfterToolRef.current;
                        if (expectAfterToolInner) expectNewAssistantAfterToolRef.current = false;
                        // Within 1.5s of user send: force append once (handles ms-level race before state has user msg)
                        const t = lastUserSendTimeRef.current;
                        const withinUserSendWindowInner = t && (Date.now() - t < 1500);
                        if (withinUserSendWindowInner) lastUserSendTimeRef.current = 0;
                        const forceAppendInner = expectNewInner || expectAfterToolInner || withinUserSendWindowInner;
                        if (last && last.role === 'assistant' && !forceAppendInner) {
                            const newMsgs = [...prev];
                            // Carry the address forward on every update: this bubble is what
                            // a file created during this exchange has to find.
                            newMsgs[newMsgs.length - 1] = { ...last, content: data.content, turnId: data.turnId ?? last.turnId };
                            return newMsgs;
                        }
                        // New turn (user just sent), after tool end, or within user-send window. Append a new assistant bubble.
                        // Backend sends full accumulated content; show only the delta after the previous
                        // assistant text so the user sees a separate answer bubble (e.g. after tool use).
                        let content = data.content ?? '';
                        const lastAssistantIdx = prev.map((m, i) => ({ m, i })).filter(({ m }) => m.role === 'assistant').pop()?.i;
                        if (lastAssistantIdx !== undefined) {
                            const prevContent = String(prev[lastAssistantIdx].content ?? '').trim();
                            const newTrimmed = String(content).trim();
                            if (prevContent.length > 0 && newTrimmed.length >= prevContent.length && newTrimmed.startsWith(prevContent)) {
                                const delta = newTrimmed.slice(prevContent.length).replace(/^\s*\n+/, '').trim();
                                if (delta.length > 0) content = delta;
                            }
                        }
                        // A new bubble also carries the exchange it belongs to, and any
                        // file already announced for it can move in right away.
                        const appended: Message[] = [...prev, { role: 'assistant', content, timestamp: Date.now(), turnId: data.turnId }];
                        const waiting = createdFilesRef.current.filter(f => f.turnId && f.turnId === data.turnId);
                        return waiting.length > 0 ? withChips(appended, appended.length - 1, waiting) : appended;
                    });
                }
                else if (data.type === 'agent_message_append') {
                    // Proactive, COMPLETE standalone message (e.g. an automation result).
                    // Always append it as its own new bubble — never stream/merge in-place.
                    const activeSessionId = currentSessionIdRef.current;
                    const content = String(data.content ?? '');
                    if (content.trim().length === 0) return;

                    // No active session yet: adopt the target session and load it from disk
                    // (the message was already persisted server-side, so it will appear).
                    if (!activeSessionId && data.sessionId) {
                        setCurrentSessionId(data.sessionId);
                        requestHistory(wsSocketRef.current, data.sessionId, true);
                        return;
                    }
                    // Targets a different conversation: surface an unread badge, don't inject here.
                    if (!eventBelongsHere(data, activeSessionId, 'chat')) {
                        setUnreadSessions(prev => new Set(prev).add(data.sessionId));
                        return;
                    }
                    // Active session: append a fresh bubble. Do NOT touch isGenerating —
                    // this is a finished message, not a live turn.
                    setLoading(false);
                    setMessages(prev => [...prev, { role: data.role || 'assistant', content, timestamp: Date.now(), kind: data.kind }]);
                }
                else if (data.type === 'clear_last_assistant') {
                    // Remove faulty assistant message so only the retry response is shown (empty-response retry).
                    // We must remove the last *assistant* message, not the last message: the "Empty response..."
                    // system log is often appended before this event, so the last message can be system.
                    const activeSessionId = currentSessionIdRef.current;
                    if (!eventBelongsHere(data, activeSessionId, 'chat')) return;
                    // A named round: only that round's bubble of this turn goes, and nothing
                    // when it has none (an earlier round's bubble is text already read).
                    if (typeof data.round === 'number') {
                        setMessages(prev => removeRoundBubble(prev, data.round));
                        return;
                    }
                    setMessages(prev => {
                        const lastAssistantEntry = prev.map((m, i) => ({ m, i })).filter(({ m }) => m.role === 'assistant').pop();
                        if (!lastAssistantEntry) return prev;
                        const { m: lastAssMsg, i: lastAssistantIdx } = lastAssistantEntry;
                        // Guard: do NOT clear a completed response from a previous turn.
                        // If the agent fails before streaming any text in the current turn,
                        // there is no streaming bubble to clear — without this guard, repeated
                        // retries would erase previous-turn assistant messages one by one.
                        // lastUserSendTimeRef is non-zero only while waiting for the first
                        // streaming chunk (reset to 0 once streaming starts, so mid-stream
                        // retries are always allowed through).
                        const lastSendTime = lastUserSendTimeRef.current;
                        if (lastSendTime && (lastAssMsg.timestamp ?? 0) < lastSendTime - 500) return prev;
                        return prev.slice(0, lastAssistantIdx).concat(prev.slice(lastAssistantIdx + 1));
                    });
                }
                else if (data.type === 'tts_audio') {
                    console.log('[TTS] Received tts_audio, audio length:', data.audio?.length);
                    // Stop any current audio
                    if (currentAudioRef.current) {
                        currentAudioRef.current.pause();
                    }

                    // Play new audio. Decode base64 into a Blob object URL instead of a
                    // data: URI - cloud TTS answers can be 10+ MB WAV and giant data
                    // URIs are slow/fragile as Audio sources.
                    const byteString = atob(data.audio);
                    const byteArray = new Uint8Array(byteString.length);
                    for (let i = 0; i < byteString.length; i++) {
                        byteArray[i] = byteString.charCodeAt(i);
                    }
                    const audioBlob = new Blob([byteArray], { type: 'audio/wav' });
                    const audioSrc = URL.createObjectURL(audioBlob);
                    console.log('[TTS] Creating Audio element from blob, bytes:', byteArray.length);
                    const audio = new Audio(audioSrc);
                    currentAudioRef.current = audio;

                    audio.onplay = () => {
                        console.log('[TTS] Audio started playing');
                        // Transition from loading to playing
                        if (loadingMessageIdRef.current !== null) {
                            setPlayingMessageId(loadingMessageIdRef.current);
                            setLoadingMessageId(null);
                        }
                    };

                    audio.onended = () => {
                        console.log('[TTS] Audio ended');
                        setPlayingMessageId(null);
                        currentAudioRef.current = null;
                        URL.revokeObjectURL(audioSrc);
                    };

                    audio.onerror = (e) => {
                        console.error("[TTS] Audio playback error", e);
                        setPlayingMessageId(null);
                        setLoadingMessageId(null);
                        currentAudioRef.current = null;
                        URL.revokeObjectURL(audioSrc);
                    };

                    audio.play().then(() => {
                        console.log('[TTS] play() promise resolved');
                    }).catch(e => {
                        console.error("[TTS] Autoplay failed", e);
                        setPlayingMessageId(null);
                        setLoadingMessageId(null);
                    });
                }
                else if (data.type === 'tts_state') {
                    if (data.status === 'loading') {
                        // Only show TTS loading when TTS is enabled (server may send loading from other code paths)
                        if (config.speech_tts_enabled) {
                            let targetIndex = -1;
                            if (loadingMessageIdRef.current !== null) {
                                targetIndex = loadingMessageIdRef.current;
                            } else {
                                const currentMessages = messagesRef.current;
                                for (let i = currentMessages.length - 1; i >= 0; i--) {
                                    if (currentMessages[i].role === 'assistant') {
                                        targetIndex = i;
                                        break;
                                    }
                                }
                            }
                            if (targetIndex !== -1) {
                                setLoadingMessageId(targetIndex);
                            }
                        }
                    }
                    else if (data.status === 'playing') {
                        // Find target message
                        let targetIndex = -1;

                        // Use Ref to get current loading ID (avoids closure staleness)
                        if (loadingMessageIdRef.current !== null) {
                            targetIndex = loadingMessageIdRef.current;
                        } else {
                            // Auto-TTS: Assume last assistant message
                            const currentMessages = messagesRef.current;
                            for (let i = currentMessages.length - 1; i >= 0; i--) {
                                if (currentMessages[i].role === 'assistant') {
                                    targetIndex = i;
                                    break;
                                }
                            }
                        }

                        if (targetIndex !== -1) {
                            setPlayingMessageId(targetIndex);
                            setLoadingMessageId(null);
                        }
                    } else if (data.status === 'stopped') {
                        setPlayingMessageId(null);
                        setLoadingMessageId(null);
                        if (data.reason === 'busy') {
                            setDownloadToast({ show: true, message: tMain('ttsBusy'), success: false });
                            setTimeout(() => setDownloadToast(prev => ({ ...prev, show: false })), 4000);
                        }
                    }
                }
                else if (data.type === 'message_complete') {
                    clearChatWait(data.sessionId);
                    if (data.sessionId) {
                        sessionLoadingStates.current[data.sessionId] = {
                            loading: false,
                            isGenerating: false,
                            statusMessage: '',
                            loadingMessageId: null
                        };
                    }
                    const activeSessionId = currentSessionIdRef.current;
                    const completeIsActiveSession = !data.sessionId || data.sessionId === activeSessionId;
                    if (!completeIsActiveSession) {
                        // A chat the user is not looking at finished its turn: mark it
                        // unread so the sidebar says so, and change nothing on screen.
                        setUnreadSessions(prev => new Set(prev).add(data.sessionId));
                    }
                    if (completeIsActiveSession) {
                        // The turn is over: loader too, not only the stop button. A turn
                        // that never streamed (system-log-only reply) otherwise leaves the
                        // dots running with nothing later to clear them.
                        setLoading(false);
                        setIsGenerating(false);
                        setIsStoppingGeneration(false);
                        // And nothing in THIS chat can still be running a tool. A tool end
                        // that fired while another chat was open went to nobody (the socket
                        // was subscribed elsewhere), so its card would say "running" and
                        // "waiting for output" forever. Settled here without a result text -
                        // the persisted history carries the real output for the next load.
                        setMessages(prev => prev.some(m => m.role === 'tool' && m.toolStatus === 'running')
                            ? prev.map(m => (m.role === 'tool' && m.toolStatus === 'running')
                                ? { ...m, toolStatus: 'completed' as const } : m)
                            : prev);
                        // Final-answer punctuation reaction: a trailing '?' replays the "permission" asking
                        // animation, a trailing '!' the "exclaim" twin — each for 3s — to punctuate the close.
                        try {
                            const finalContent = String(data.content ?? '')
                                || (messagesRef.current.filter(m => m.role === 'assistant').pop()?.content ?? '');
                            const lastCh = parseThinkBlocks(finalContent).answer.trim().slice(-1);
                            if (!data.replay && lastCh === '?') fireAgentReaction('permission', 3000);
                            else if (!data.replay && lastCh === '!') fireAgentReaction('exclaim', 3000);
                        } catch { /* cosmetic only */ }
                        // The turn is over, so its answer exists: everything still waiting
                        // for THIS turn can be placed now. Chips waiting for another turn
                        // stay - the async coder announces its files long after the turn
                        // that started it has completed, and dropping them here is what
                        // made them surface on an unrelated later answer.
                        setCreatedFiles(pending => {
                            // Unaddressed chips (emitted outside any turn) ride along: they
                            // have nothing better to wait for, and a completed turn is the
                            // same target the old code would have picked.
                            // ...but only this chat's: a chip of another chat never lands here.
                            const ready = pending.filter(f => (!f.turnId || f.turnId === data.turnId)
                                && (!f.sessionId || f.sessionId === data.sessionId));
                            if (ready.length > 0) {
                                setMessages(prev => {
                                    let out = prev;
                                    for (const chip of ready) {
                                        // Last resort when a turn produced no answer at all:
                                        // a visible chip on the newest answer beats a chip
                                        // that waits for a message that will never arrive.
                                        const idx = chipTargetIndex(out, chip.turnId) ?? chipTargetIndex(out, undefined);
                                        if (idx !== undefined) out = withChips(out, idx, [chip]);
                                    }
                                    return out;
                                });
                            }
                            return pending.filter(f => !ready.includes(f));
                        });
                    }
                    // Completion sound: play when model has finished (Web UI only).
                    // Active session only - this event now crosses the session filter for
                    // bookkeeping, and a background chat finishing must not ding this one.
                    // Use same-origin relative URL so it works through HTTPS proxy (no mixed content)
                    if (completeIsActiveSession && !data.replay) try {
                        const soundUrl = '/sounds/tts01.mp3';
                        const audio = new Audio(soundUrl);
                        audio.volume = 0.6;
                        // Retain a reference until playback ends, otherwise the GC can
                        // collect this locally-scoped Audio mid-play and cut the sound off.
                        completionSoundsRef.current.add(audio);
                        const release = () => completionSoundsRef.current.delete(audio);
                        audio.addEventListener('ended', release);
                        audio.addEventListener('error', release);
                        audio.play().catch(() => { release(); /* autoplay policy / user mute */ });
                    } catch {
                        // ignore if Audio or play fails
                    }
                    // Auto-TTS: Speak the response if enabled (active session only, same reason)
                    if (completeIsActiveSession && !data.replay && config.tts_auto_speak && config.speech_tts_enabled && data.content) {
                        // Don't auto-speak if already playing/loading
                        if (playingMessageId === null && loadingMessageId === null) {
                            ws?.send(JSON.stringify({
                                type: 'speak',
                                text: data.content
                            }));
                        }
                    }
                }
                else if (data.type === 'session_delete_result') {
                    // The answer to the trash icon. It carries `id`, not
                    // `sessionId`, deliberately: the master filter above drops any
                    // event stamped with a session that is not the open one, and
                    // the chat being deleted usually is not.
                    const id = data.id as string;
                    if (data.needsConfirm) {
                        // Refused: the record holds something. Open the dialog the
                        // shortcut used to skip, naming the row while the sidebar
                        // still has it - the fresh list arrives right after this.
                        const row = sessionsRef.current.find(s => s.id === id);
                        setChatToDelete({
                            id,
                            title: chatLabel(row?.title),
                            isThinking: (row as { source?: string } | undefined)?.source === 'thinking',
                        });
                    } else if (data.deleted) {
                        switchAfterDeleteRef.current?.(id);
                    } else {
                        // Nothing was removed: another tab got there first, or the
                        // record was already gone. No session list follows a delete
                        // that deleted nothing, so ask for one rather than leaving a
                        // row that points at nothing.
                        wsSocketRef.current?.send(JSON.stringify({ type: 'get_sessions' }));
                    }
                }
                else if (data.type === 'session_unread') {
                    const sid = data.sessionId as string;
                    if (sid && sid !== currentSessionIdRef.current) {
                        setUnreadSessions(prev => new Set(prev).add(sid));
                    }
                }
                else if (data.type === 'session_list') {
                    setSessions(data.sessions);
                    setSessionsLoaded(true);

                    // Rooms ride at the top of this list and are not conversations, so
                    // every decision below is taken over the chats alone. Without this
                    // the first auto-load would hand a room id to load_session, which
                    // the backend refuses - a user in a room would open to an error.
                    const chats: Session[] = conversationsOnly(data.sessions);

                    // A room that has left the list is a room nobody can still take
                    // part in - closed, or left. Keeping its view open would leave the
                    // user reading a conversation the sidebar says does not exist, and
                    // typing into a composer whose messages are refused. Keyed on the
                    // LIST rather than on a "closed" message, so this holds however the
                    // room went away.
                    setRoomView(prev => {
                        if (!prev) return prev;
                        const stillThere = roomStillListed(prev.room.roomId, data.sessions as Session[]);
                        if (!stillThere) setRoomMembersOpen(false);
                        return stillThere ? prev : null;
                    });

                    // Only auto-create if we have NO sessions and NO active session selected
                    if (chats.length === 0 && !activeSessionId) {
                        wsSocketRef.current?.send(JSON.stringify({ type: 'new_session' }));
                        return;
                    }

                    // Auto-select latest if none selected (initial load)
                    // or if the current session no longer exists in the list.
                    // NOTE: send via wsSocketRef — the `ws` STATE captured by this
                    // onmessage closure is still null on the first connect, which
                    // silently dropped the initial load_session (chat stayed empty
                    // until the user switched away and back).
                    if (chats.length > 0) {
                        const sessionIds = new Set(chats.map((s: Session) => s.id));
                        if (!activeSessionId || !sessionIds.has(activeSessionId)) {
                            setCurrentSessionId(chats[0].id);
                            // The history is on its way again: a list that arrives after the
                            // 15 s guard gave up must not show the welcome screen and a centred
                            // composer until history_update (it also re-arms the guard).
                            requestHistory(wsSocketRef.current, chats[0].id, true);
                        }
                    }
                }
                else if (data.type === 'app_room_changed') {
                    // The Veyllo App room changed (a line, a delivery, an answer). A signal, not
                    // the room: the list is asked again for the row's count, and an open room
                    // view fetches itself at once instead of at the next poll.
                    wsSocketRef.current?.send(JSON.stringify({ type: 'get_sessions' }));
                    if (roomViewRef.current?.room.roomId === APP_ROOM_ID) {
                        wsSocketRef.current?.send(JSON.stringify(roomOpenCommand(APP_ROOM_ID)));
                    }
                }
                else if (data.type === 'rooms_changed') {
                    // The agent opened or joined a room. A signal, not a list: the
                    // engine does not build the sidebar payload, so it says the answer
                    // changed and the browser asks the question it already knows how
                    // to ask. Without this a new room was invisible until the whole
                    // interface was reloaded by hand. The inbox lists rooms too.
                    wsSocketRef.current?.send(JSON.stringify({ type: 'get_sessions' }));
                    setInboxVersion(v => v + 1);
                }
                else if (data.type === 'outbound_held') {
                    // The agent prepared an outward message on this person's own chat turn and
                    // it is parked for them (vaf/core/outbound_hold.py). A signal, not the
                    // draft: the card fetches what is waiting, so it cannot disagree with the
                    // store about ids or state.
                    setHeldVersion(v => v + 1);
                }
                else if (data.type === 'inbox_changed') {
                    // A conversation list changed underneath the browser (a stored message,
                    // a mark, a mail sync). A signal, not the rows: the open inbox window and
                    // the footer badge refetch, debounced. A held draft rides the same signal,
                    // because the store announces one exactly as it announces a message.
                    setInboxVersion(v => v + 1);
                    setHeldVersion(v => v + 1);
                }
                else if (data.type === 'calendar_changed') {
                    // The calendar changed underneath the browser (a tool, a route, a sync
                    // sweep). A signal, not the events: the open window refetches the month
                    // it shows, the dashboard its list.
                    setCalendarVersion(v => v + 1);
                }
                else if (data.type === 'room_transcript') {
                    // Already in canonical order when it arrives: the backend sorts by
                    // (lamport, sender, seq) so that every surface shows the same
                    // sequence. Re-sorting here by timestamp would undo that, because
                    // wall clocks differ between the machines in a room.
                    //
                    // Adopted only when it answers the click the person just made or
                    // refreshes the room already on screen. Unconditional adoption
                    // let the poll's last in-flight answer re-open the room seconds
                    // AFTER the person had switched to a chat - on a slow server,
                    // every attempt to leave the room bounced straight back.
                    {
                        const rid = data.room?.roomId;
                        const wanted = (roomViewRef.current && roomViewRef.current.room.roomId === rid)
                            || pendingRoomOpenRef.current === rid;
                        if (wanted) {
                            if (pendingRoomOpenRef.current === rid) pendingRoomOpenRef.current = null;
                            setRoomOpening(null);
                            setRoomView({ room: data.room, messages: data.messages || [] });
                            // A pending say has arrived when the answer to THAT write comes
                            // (`ack`, the id it was sent with), never because some line of the
                            // same text is in the room: an older one or another member's is not
                            // this send. Expired ones go too, so a send the room never answered
                            // does not sit as "sending" forever.
                            const ack = typeof data.ack === 'string' ? data.ack : '';
                            setPendingRoomSays(prev => liveWrites(afterAnswer(prev, ack), Date.now())
                                .filter(p => p.roomId === rid));
                            roomWritesInFlightRef.current = liveWrites(
                                afterAnswer(roomWritesInFlightRef.current, ack), Date.now());
                        }
                        if (rid === APP_ROOM_ID) {
                            const lines: RoomMessage[] = data.messages || [];
                            // A send that gave up asks whether its line arrived anyway.
                            appRoomListenersRef.current.forEach(cb => cb(lines));
                            // A line the notice was shown for that turns up later: clear the
                            // box and the notice while the box still holds exactly its text.
                            const late = appRoomLateRef.current;
                            if (late) {
                                const verdict = lateLine(lines, late.lineId, late.sentFrom,
                                    roomViewRef.current?.room.roomId ?? null, late.text, inputValueRef.current || '');
                                if (verdict !== 'wait') appRoomLateRef.current = null;
                                const effect = lateEffect(verdict);
                                if (effect.box) setInput('');
                                if (effect.notice) setAppRoomError('');
                            }
                        }
                    }
                }
                else if (data.type === 'room_invite_candidates') {
                    if (data.roomId === roomViewRef.current?.room.roomId) {
                        setRoomInviteCandidates({
                            accounts: Array.isArray(data.accounts) ? data.accounts : [],
                            directory: data.directory !== false,
                        });
                    }
                }
                else if (data.type === 'room_invitation') {
                    // The briefing for one agent invitation - freshly minted, or an
                    // open one shown again. Kept apart from roomView so the poll
                    // never overwrites it.
                    setRoomInvitationText(data.invitation || null);
                    setRoomInviteCopied(false);
                }
                else if (data.type === 'room_task_history') {
                    // The record, answered once per click. Kept apart from roomView so
                    // the three-second poll never overwrites it and never carries it.
                    setRoomHistory(Array.isArray(data.tasks) ? data.tasks : []);
                    setRoomHistoryLoading(false);
                }
                else if (data.type === 'workflow_start') {
                    if (!eventBelongsHere(data, activeSessionId, 'chat')) return;

                    loadWorkflow({
                        id: data.workflowId || 'wf-' + Date.now(),
                        name: data.name || 'Workflow',
                        // The run's chat: the store is global, so this is what lets the
                        // panel and the stop button stay out of every other chat.
                        sessionId: data.sessionId || activeSessionId || null,
                        steps: data.steps || [],
                        currentStepId: null,
                        status: 'running'
                    });

                    // Fresh run: drop any stale browser frame and re-arm the tiled live view.
                    setBrowserTileClosed(false);
                    setSubAgentState(prev => ({ ...prev, browserFrame: '', browserUrl: '' }));

                    // NOTE: We do NOT add a chat message here anymore!
                    // The workflow is already shown in:
                    // 1. The Runtime Panel on the right side
                    // 2. The inline WorkflowChatElement parsed from [WORKFLOW_ASYNC:...] text
                    // Adding a message here caused duplicate workflow elements in the chat.
                }
                else if (data.type === 'workflow_update') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    updateStepStatus(data.stepId, data.status, data.progress, data.result);
                }
                else if (data.type === 'workflow_done') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    // Mark all pending steps as failed/done so the store triggers auto-close
                    const wfStore = useWorkflowStore.getState();
                    if (wfStore.workflow) {
                        const finalStatus = data.success ? 'success' : 'failed';
                        wfStore.workflow.steps.forEach(step => {
                            if (step.status === 'idle' || step.status === 'running') {
                                updateStepStatus(step.id, finalStatus, 100, undefined);
                            }
                        });
                        // Force workflow status update so auto-close fires
                        useWorkflowStore.setState(s => ({
                            workflow: s.workflow ? { ...s.workflow, status: data.success ? 'completed' : 'failed' } : null
                        }));
                    }
                    // Browser is done with the workflow → remove the tiled live view.
                    setSubAgentState(prev => ({ ...prev, browserFrame: '', browserUrl: '' }));
                }
                else if (data.type === 'workflow_output_stream') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    const line = typeof data.line === 'string' ? data.line : '';
                    appendWorkflowLine(line);
                }
                else if (data.type === 'workflow_run_state') {
                    // The backend's answer to "is the run my panel shows still going?".
                    // Workflow panel events are fire and forget, so a socket that dies mid-run
                    // leaves the panel on its last received state with no way to notice the
                    // gap (live incident 2026-07-20: frozen at "step 1 running, 50%").
                    // 'ended' is NEUTRAL on purpose: the run is over, but this answer does not
                    // know how it turned out, so the panel must not invent success or failure.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    const wfNow = useWorkflowStore.getState().workflow;
                    if (!wfNow) return;
                    if (data.workflowId && wfNow.id && data.workflowId !== wfNow.id) return;
                    if (data.state === 'running' || data.state === 'paused' || data.state === 'ended') {
                        useWorkflowStore.getState().reconcileWorkflow(data.state);
                    }
                }
                else if (data.type === 'document_ready') {
                    // Read the session from the ref, not the closure: onmessage is bound once
                    // per socket, so the captured currentSessionId is stale (null on first
                    // connect) and the strict equality below would silently drop the event.
                    const activeSid = currentSessionIdRef.current;
                    const sid = data.sessionId || activeSid;
                    const fp = data.filePath || '';
                    // Office/HTML documents open in the DocumentEditor; text formats
                    // (.md/.txt/...) open in the CodeViewer (with a Markdown preview
                    // toggle) so every path routes them the same way. A workbook opens in
                    // the read-only spreadsheet viewer: the table editor would save back
                    // only text cells and show a different picture of the file.
                    const docExts = ['html', 'htm', 'docx', 'pptx', 'rtf'];
                    const ext = (fp.split('/').pop() || '').split('.').pop()?.toLowerCase() || '';
                    const isDocumentFile = docExts.includes(ext);
                    if (sid) {
                        if (isSpreadsheetFile(fp)) {
                            if (sid === activeSid) openSpreadsheetViewer(fp, data.title || undefined);
                        } else if (!isDocumentFile && (isCodeFile(fp) || isTextFile(fp))) {
                            // Code files → CodeViewer (not DocumentEditor)
                            if (sid === activeSid) {
                                setCodeViewerState({ isOpen: true, filePath: fp, title: data.title || fp.split('/').pop() || 'Code' });
                                setShowSubAgentPanel(true);
                                setDocumentViewerStateForSession(sid, (prev) => ({ ...prev, isOpen: false }));
                                setDocumentEditorStateForSession(sid, (prev) => ({ ...prev, isOpen: false }));
                            }
                        } else {
                            // Document files → DocumentEditor. The agent rewrote a file this chat
                            // has open with UNSAVED changes: the draft stays and the editor says
                            // so, instead of being thrown away for the new file.
                            setDocumentEditorStateForSession(sid, (prev) => (
                                prev.isOpen && prev.filePath === fp && prev.dirty
                                    ? { ...prev, externalChange: true }
                                    // Another file while this draft has unsaved changes: the
                                    // draft stays and the editor offers the new file instead of
                                    // replacing it without a word.
                                    : prev.isOpen && prev.dirty && prev.filePath && prev.filePath !== fp
                                    ? { ...prev, pendingFile: { path: fp, title: data.title || 'Document' } }
                                    : {
                                        isOpen: true,
                                        filePath: fp,
                                        title: data.title || 'Document',
                                        content: undefined,
                                        docxModel: null,
                                        fileInfo: null,
                                        dirty: false,
                                        externalChange: false,
                                        loadNonce: prev.filePath === fp ? (prev.loadNonce ?? 0) + 1 : 0,
                                    }
                            ));
                            if (sid === activeSid) {
                                setShowSubAgentPanel(true);
                                setDocumentViewerStateForSession(sid, (prev) => ({ ...prev, isOpen: false }));
                                setSpreadsheetViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));
                            }
                        }
                    }
                }
                else if (data.type === 'editor_apply_edit') {
                    const sid = data.sessionId || currentSessionId;
                    const start = typeof data.start === 'number' ? data.start : undefined;
                    const end = typeof data.end === 'number' ? data.end : undefined;
                    const selectionIndex = typeof data.selectionIndex === 'number' ? data.selectionIndex : 0;
                    const newText = typeof data.newText === 'string' ? data.newText : '';
                    if (!sid || start === undefined || end === undefined) return;
                    setSessionEditorState(prev => {
                        const cur = prev[sid];
                        if (!cur) return prev;
                        if (cur.docxModel) {
                            const nextModel = replaceTextInNativeDocx(cur.docxModel, start, end, newText);
                            return {
                                ...prev,
                                [sid]: {
                                    ...cur,
                                    docxModel: nextModel,
                                    content: flattenNativeDocxText(nextModel),
                                },
                            };
                        }
                        if (!cur.content) return prev;
                        const nextContent = replaceTextInHtml(cur.content, start, end, newText);
                        return { ...prev, [sid]: { ...cur, content: nextContent } };
                    });
                    setInsertedSelections(prev => prev.filter((_, i) => i !== selectionIndex));
                }
                else if (data.type === 'sidebar_documents_set') {
                    const contents = (data.contents || []) as Array<{ name: string; content: string; data?: string; mimeType?: string; htmlContent?: string; path?: unknown }>;
                    const sid = data.sessionId || activeSessionId;
                    clearDocPreviewWait(sid);
                    const updater = (prev: { isOpen: boolean; documents: DocumentViewerDoc[] }) => {
                        if (contents.length === 0) return { ...prev, documents: [] };
                        return {
                            ...prev,
                            isOpen: true,
                            documents: contents.map((c, i) => {
                                const prevDoc = prev.documents[i];
                                // Keep locally-loaded clean content (e.g. a workspace-opened
                                // markdown file) for DISPLAY: the backend's extracted text is
                                // LLM-formatted ("## File: <tmpname>" + a ``` code fence) and
                                // would render as a code block. Normal attachments have no
                                // local content, so they fall back to the backend extraction.
                                const localContent = prevDoc?.name === c.name
                                    && typeof prevDoc?.content === 'string' && prevDoc.content.length > 0
                                    ? prevDoc.content : null;
                                return {
                                    ...(prevDoc || {}),
                                    id: (prev.documents.length === contents.length && prevDoc?.name === c.name && prevDoc?.id)
                                        ? prevDoc.id
                                        : `doc-${i}-${crypto.randomUUID().slice(0, 8)}`,
                                    name: c.name,
                                    content: localContent ?? c.content ?? prevDoc?.content ?? '',
                                    ...(c.data != null && { data: c.data }),
                                    ...(c.mimeType != null && { mimeType: c.mimeType }),
                                    ...(typeof c.htmlContent === 'string' && c.htmlContent.length > 0 && { htmlContent: c.htmlContent }),
                                    // The persisted file: an attached workbook is drawn from it.
                                    ...(typeof c.path === 'string' && { path: c.path }),
                                };
                            }),
                        };
                    };
                    if (sid) setDocumentViewerStateForSession(sid, updater);
                    else setDocumentViewerState(updater);
                    if (contents.length > 0) {
                        setShowSubAgentPanel(true);
                        // The newer view wins the dock: the attachments, not a workbook opened earlier.
                        setSpreadsheetViewerState(prev => (prev.isOpen ? { ...prev, isOpen: false } : prev));
                    }
                }
                else if (data.type === 'sidebar_documents_restored') {
                    // Server sends previously-saved sidebar documents when a session is loaded
                    // (e.g. after page refresh). Only restore if the sidebar is currently empty
                    // so we don't overwrite a freshly-attached document.
                    const contents = (data.contents || []) as Array<{ name: string; content: string; mimeType?: string; path?: unknown }>;
                    const sid = data.sessionId || activeSessionId;
                    if (contents.length > 0) {
                        const updater = (prev: { isOpen: boolean; documents: DocumentViewerDoc[] }) => {
                            if (prev.documents.length > 0) return prev; // already has docs, don't overwrite
                            return {
                                isOpen: true,
                                documents: contents.map((c, i) => ({
                                    id: `doc-${i}-${crypto.randomUUID().slice(0, 8)}`,
                                    name: c.name,
                                    content: c.content ?? '',
                                    ...(c.mimeType != null && { mimeType: c.mimeType }),
                                    ...(typeof c.path === 'string' && { path: c.path }),
                                })),
                            };
                        };
                        if (sid) setDocumentViewerStateForSession(sid, updater);
                        else setDocumentViewerState(updater);
                        setShowSubAgentPanel(true);
                    }
                }
                else if (data.type === 'subagent_update') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    if (data.roomId && roomViewRef.current && data.roomId === roomViewRef.current.room.roomId) {
                        // The one feed that says WHEN a worker is finished, so it is
                        // also the one that may take the card away.
                        const presence = String(data.presence || '').trim().toLowerCase();
                        if (presence === 'idle' || presence === 'error') setRoomLiveWorker(null);
                        else setRoomLiveWorker({
                            label: String(data.agentName || '').replace(/ Agent$/, '') || undefined,
                            status: String(data.status || '').trim() || 'working',
                            at: Date.now(),
                        });
                    }
                    const statusText = String(data.status || '').trim();
                    const modelLabel = data.model ? `• ${String(data.model)}` : '';
                    const statusLine = `${statusText}${modelLabel ? ` ${modelLabel}` : ''}`.trim();
                    const incomingSteps = Array.isArray(data.steps) ? data.steps.filter((s: unknown) => s && typeof s === 'object') : [];
                    const prevSteps = Array.isArray(subAgentStepsRef.current) ? subAgentStepsRef.current : [];
                    // Keep previous step list if this update carries only status text.
                    // Otherwise, status-only updates clear steps and cause repeated generic "Running ..." entries.
                    let newSteps: any[] = incomingSteps.length > 0 ? incomingSteps : [...prevSteps];
                    // When agent signals idle/completed, mark any leftover "running" steps as completed
                    // so the stop button hides and the UI reflects the finished state.
                    const incomingPresence = String(data.presence || '').trim().toLowerCase();
                    if (incomingPresence === 'idle' || incomingPresence === 'error') {
                        const hasRunning = newSteps.some((s: any) => s?.status === 'running');
                        if (hasRunning) {
                            newSteps = newSteps.map((s: any) =>
                                s?.status === 'running'
                                    ? { ...s, status: incomingPresence === 'error' ? 'failed' : 'completed' }
                                    : s
                            );
                        }
                    }
                    newSteps = newSteps.filter((s: any) => s && typeof s === 'object');
                    const prevMap = new Map(
                        prevSteps.map((step: { id?: string; status?: string }) => [step.id ?? '', step.status])
                    );
                    const statusLines: string[] = [];

                    if (incomingSteps.length > 0) {
                        newSteps.forEach((step: any) => {
                            if (!step || typeof step !== 'object') return;
                            const sid = step.id ?? '';
                            const prevStatus = prevMap.get(sid);
                            if (!prevStatus || prevStatus !== step.status) {
                                const label = step.status === 'completed'
                                    ? 'Completed'
                                    : step.status === 'running'
                                        ? 'Running'
                                        : 'Pending';
                                const detail = step.description ? ` - ${step.description}` : '';
                                const stitle = step.title != null ? String(step.title) : 'Step';
                                statusLines.push(`${label}: ${stitle}${detail}`);
                            }
                        });
                    }

                    if (statusLines.length > 0) {
                        const timeStamp = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
                        statusLines.forEach(line => appendSubAgentLine(`[${timeStamp}] ${line}`));
                    }

                    subAgentStepsRef.current = newSteps;
                    const statusLower = String(data.status || '').toLowerCase();
                    const isGenericHeartbeatStatus = statusLower.startsWith('running sub-agent tasks');
                    const isDetailedStatus = !!statusText && !isGenericHeartbeatStatus;
                    if (isDetailedStatus && statusText !== lastSubAgentStatusRef.current) {
                        const timeStamp = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
                        appendSubAgentLine(`[${timeStamp}] ${statusText}`);
                        lastSubAgentStatusRef.current = statusText;
                    }
                    setSubAgentState(prev => {
                    const nextPresence: 'online' | 'idle' | 'error' =
                        incomingPresence === 'online' || incomingPresence === 'idle' || incomingPresence === 'error'
                            ? incomingPresence
                            : prev.presence;
                    // Sub-agent is busy only when presence says online or status clearly says so — not when idle/error.
                    const isRunning =
                        nextPresence === 'online' ||
                        (nextPresence !== 'idle' &&
                            nextPresence !== 'error' &&
                            (statusLower.includes('running') || statusLower.includes('pending')));
                    // A custom kind can open as soon as it is known (the custom view renders a loading shell
                    // without data) — START already opened it; this keeps a status tick consistent. (The old
                    // data gate also missed document + the browser object.)
                    // Never during a running workflow: the workflow terminal is the single display
                    // for embedded sub-agent steps (the stream handlers already route there) - this
                    // direct isOpen set bypassed openSubAgentWindow's workflow guard, so the coder
                    // heartbeat opened a duplicate window next to the runtime panel (live incident).
                    const shouldOpen = isRunning && !subAgentUserClosedRef.current && !isWorkflowRunningRef.current;
                    return {
                        ...prev,
                        isOpen: shouldOpen ? true : prev.isOpen,
                        agentName: data.agentName || prev.agentName,
                        // Keep detailed progress text visible; don't overwrite it every second with generic heartbeat status.
                        status: isGenericHeartbeatStatus && prev.status ? prev.status : (statusLine || prev.status),
                        presence: nextPresence,
                        currentFile: data.file || prev.currentFile,
                        codeContent: data.code || prev.codeContent,
                        steps: newSteps,
                        artifactFile: artifactDirtyRef.current ? prev.artifactFile : (data.file || prev.artifactFile),
                        artifactCode: artifactDirtyRef.current ? prev.artifactCode : (data.code || prev.artifactCode),
                        artifactStatus: artifactDirtyRef.current ? prev.artifactStatus : (data.code || data.file ? 'Synced' : prev.artifactStatus)
                    };
                    });
                }
                else if (data.type === 'coder_state') {
                    // Live project state from the coding agent: file tree, git,
                    // loop/task progress. Powers the VS-Code view in SubAgentWindow.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    // First custom data -> now the window may open (in its custom look)
                    if (!subAgentUserClosedRef.current) openSubAgentWindow(false);
                    setSubAgentState(prev => ({
                        ...prev,
                        coder: {
                            fileTree: Array.isArray(data.fileTree) ? data.fileTree : (prev.coder?.fileTree ?? []),
                            git: data.git ?? prev.coder?.git ?? { branch: '', dirty: 0, commits: [] },
                            tasks: Array.isArray(data.tasks) ? data.tasks : (prev.coder?.tasks ?? []),
                            loop: typeof data.loop === 'number' ? data.loop : (prev.coder?.loop ?? 0),
                            taskProgress: data.taskProgress ?? prev.coder?.taskProgress ?? '',
                            linterOk: typeof data.linterOk === 'boolean' ? data.linterOk : (prev.coder?.linterOk ?? true),
                            projectName: data.projectName ?? prev.coder?.projectName ?? '',
                            projectPath: data.projectPath ?? prev.coder?.projectPath ?? '',
                            // Per-file red/green diff for the editor's live "what is being edited" view.
                            // Was dropped here (built field-by-field), so the diff never reached the window.
                            diffs: (data.diffs && typeof data.diffs === 'object') ? data.diffs : (prev.coder?.diffs ?? {}),
                            // Live current action ("Loop 26", "Checking quality...") for the header's
                            // liveness signal in file-less phases (docs/verify). Forward it too, else
                            // the field-by-field rebuild drops it (same trap as diffs above).
                            activity: typeof data.activity === 'string' ? data.activity : (prev.coder?.activity ?? ''),
                            // Gate/loop feed for the Guards tab - same field-by-field trap.
                            guards: Array.isArray(data.guards) ? data.guards : (prev.coder?.guards ?? []),
                            // Lifecycle stepper - same trap again.
                            phases: Array.isArray(data.phases) ? data.phases : (prev.coder?.phases ?? []),
                        },
                    }));
                }
                else if (data.type === 'research_state') {
                    // Live research state: outline, sources, finished section html.
                    // Powers the paper-style research view in SubAgentWindow.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    // First custom data -> now the window may open (in its custom look)
                    if (!subAgentUserClosedRef.current) openSubAgentWindow(false);
                    setSubAgentState(prev => ({
                        ...prev,
                        research: {
                            topic: data.topic ?? prev.research?.topic ?? '',
                            stage: data.stage ?? prev.research?.stage ?? '',
                            sections: Array.isArray(data.sections) ? data.sections : (prev.research?.sections ?? []),
                            sectionsHtml: Array.isArray(data.sectionsHtml) ? data.sectionsHtml : (prev.research?.sectionsHtml ?? []),
                            sources: Array.isArray(data.sources) ? data.sources : (prev.research?.sources ?? []),
                            wordsTarget: typeof data.wordsTarget === 'number' ? data.wordsTarget : (prev.research?.wordsTarget ?? 0),
                            loop: typeof data.loop === 'number' ? data.loop : (prev.research?.loop ?? 0),
                        },
                    }));
                }
                else if (data.type === 'document_state') {
                    // Live document state: sections, growing section html, placeholders.
                    // Powers the paper-style document view in SubAgentWindow.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    if (!subAgentUserClosedRef.current) openSubAgentWindow(false);
                    setSubAgentState(prev => ({
                        ...prev,
                        document: {
                            title: data.title ?? prev.document?.title ?? '',
                            format: data.format ?? prev.document?.format ?? 'docx',
                            docType: data.docType ?? prev.document?.docType ?? 'report',
                            stage: data.stage ?? prev.document?.stage ?? '',
                            sections: Array.isArray(data.sections) ? data.sections : (prev.document?.sections ?? []),
                            sectionsHtml: Array.isArray(data.sectionsHtml) ? data.sectionsHtml : (prev.document?.sectionsHtml ?? []),
                            placeholders: Array.isArray(data.placeholders) ? data.placeholders : (prev.document?.placeholders ?? []),
                            wordsTarget: typeof data.wordsTarget === 'number' ? data.wordsTarget : (prev.document?.wordsTarget ?? 0),
                            savePath: data.savePath ?? prev.document?.savePath ?? '',
                            loop: typeof data.loop === 'number' ? data.loop : (prev.document?.loop ?? 0),
                        },
                    }));
                }
                else if (data.type === 'librarian_state') {
                    // Live read-only state from the librarian agent: filesystem map,
                    // folder sizes, storage/drives, Google Drive, optional search.
                    // Powers the explorer view in SubAgentWindow.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    if (!subAgentUserClosedRef.current) openSubAgentWindow(false);
                    setSubAgentState(prev => ({
                        ...prev,
                        librarian: {
                            root: data.root ?? prev.librarian?.root ?? '~',
                            stage: data.stage ?? prev.librarian?.stage ?? '',
                            readOnly: typeof data.readOnly === 'boolean' ? data.readOnly : (prev.librarian?.readOnly ?? true),
                            totalSize: typeof data.totalSize === 'number' ? data.totalSize : (prev.librarian?.totalSize ?? 0),
                            totalFiles: typeof data.totalFiles === 'number' ? data.totalFiles : (prev.librarian?.totalFiles ?? 0),
                            totalFolders: typeof data.totalFolders === 'number' ? data.totalFolders : (prev.librarian?.totalFolders ?? 0),
                            entries: Array.isArray(data.entries) ? data.entries : (prev.librarian?.entries ?? []),
                            topFolders: Array.isArray(data.topFolders) ? data.topFolders : (prev.librarian?.topFolders ?? []),
                            drives: Array.isArray(data.drives) ? data.drives : (prev.librarian?.drives ?? []),
                            search: data.search ?? prev.librarian?.search ?? null,
                            activity: Array.isArray(data.activity) ? data.activity : (prev.librarian?.activity ?? []),
                            currentFolder: data.currentFolder ?? prev.librarian?.currentFolder ?? null,
                        },
                    }));
                }
                else if (data.type === 'learn_state') {
                    // Batched document learning: batch N of M. Drives the learning
                    // banner and the per-document learn button. Terminal phases
                    // (done/stopped/capped/failed) keep the last frame visible so the
                    // outcome is readable; the completion chat message carries the
                    // full numbers.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    const _phase = String(data.phase ?? 'learning');
                    const _docName = String(data.docName ?? '');
                    setLearnState({
                        docName: _docName,
                        docTag: data.docTag ? String(data.docTag) : undefined,
                        batch: typeof data.batch === 'number' ? data.batch : 0,
                        batchesTotal: typeof data.batchesTotal === 'number' ? data.batchesTotal : 0,
                        phase: _phase,
                    });
                    if (_docName) {
                        setLearnDocStates(prev => ({
                            ...prev,
                            [_docName]: _phase === 'learning' ? 'learning'
                                : _phase === 'done' ? 'learned'
                                : _phase === 'failed' ? 'error' : undefined,
                        }));
                    }
                    // Drive the viewer's page-walk animation exactly like the old
                    // chat lane did (same agent-cursor event; the viewer prefers
                    // its real page count over the total we pass). A replayed frame starts
                    // no walk; the next live one does.
                    if (!data.replay && _phase === 'learning' && !learnCursorActiveRef.current) {
                        learnCursorActiveRef.current = true;
                        window.dispatchEvent(new CustomEvent('agent-cursor', {
                            detail: { phase: 'start', total: (typeof data.batchesTotal === 'number' && data.batchesTotal > 0) ? data.batchesTotal : 1 },
                        }));
                    } else if (_phase !== 'learning' && learnCursorActiveRef.current) {
                        learnCursorActiveRef.current = false;
                        window.dispatchEvent(new CustomEvent('agent-cursor', { detail: { phase: 'end' } }));
                    }
                    if (_phase !== 'learning') learnTaskIdRef.current = null;
                }
                else if (data.type === 'learn_started') {
                    learnTaskIdRef.current = String(data.taskId ?? '') || null;
                    const _n = String(data.name ?? '');
                    if (_n) setLearnDocStates(prev => ({ ...prev, [_n]: 'learning' }));
                }
                else if (data.type === 'learn_denied') {
                    const _n = String(data.name ?? '');
                    const reason = String(data.reason ?? '');
                    const already = reason === 'already_learned';
                    // Already learned is a SUCCESS state for the button, not an error.
                    if (_n) setLearnDocStates(prev => ({ ...prev, [_n]: already ? 'learned' : undefined }));
                    const detail = String(data.message ?? '');
                    setMessages(prev => [...prev, {
                        role: 'system',
                        content: already
                            ? `✓ ${detail || tMain('learnAlreadyLearned')}`
                            : `⚠️ ${tMain('learnDenied')}${reason ? ` (${reason})` : ''}`,
                        timestamp: Date.now(),
                    }]);
                }
                else if (data.type === 'browser_state') {
                    // Live structured state from the browser agent: task, step, action plan,
                    // visited URLs, vision. Powers the dock of the browser window (the
                    // screenshot arrives separately as browser_frame_update).
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    if (!subAgentUserClosedRef.current) openSubAgentWindow(false);
                    setSubAgentState(prev => ({
                        ...prev,
                        browser: {
                            task: data.task ?? prev.browser?.task ?? '',
                            url: data.url ?? prev.browser?.url ?? '',
                            status: data.status ?? prev.browser?.status ?? 'running',
                            step: typeof data.step === 'number' ? data.step : (prev.browser?.step ?? 0),
                            maxSteps: typeof data.maxSteps === 'number' ? data.maxSteps : (prev.browser?.maxSteps ?? 0),
                            vision: data.vision ?? prev.browser?.vision ?? 'auto',
                            actions: Array.isArray(data.actions) ? data.actions : (prev.browser?.actions ?? []),
                            history: Array.isArray(data.history) ? data.history : (prev.browser?.history ?? []),
                        },
                    }));
                }
                else if (data.type === 'browser_interactive_state') {
                    // Interactive browser lease status. active carries the stream path the
                    // iframe loads; busy/error are kept as a surfaced refusal; every other
                    // status (stopped, agent takeover) clears the interactive view so the
                    // ordinary agent/empty rendering takes the window back.
                    //
                    // The document URL stays RELATIVE, i.e. same-origin: it then rides the
                    // front door this page is already on (dev server, or the HTTPS proxy
                    // when LAN hosting is on) and no scheme has to be guessed. Guessing it
                    // is what broke this lane once - the backend port speaks HTTPS while
                    // TLS is on, and an http:// iframe URL got an empty response back.
                    // Only the stream SOCKET needs an address of its own, because the dev
                    // server cannot proxy websockets at all; getWsBase is the app's single
                    // answer to "where is the backend socket", and the VNC client derives
                    // ws/wss from this page's protocol exactly as getWsBase does, so host
                    // and port are the only two things it has to be told.
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    // Every state for this chat replaces a pending 'starting' below, so the
                    // start's give-up timer has nothing left to clear.
                    clearBrowserStartWait();
                    {
                        const st = String(data.status ?? '');
                        // The run only BORROWED the browser: an agent_done that says
                        // resumable means an interactive lease was evicted for this very
                        // run, and the window it belonged to is this one. Hand the person
                        // the browser back instead of letting the window close over them -
                        // unless they closed it themselves in the meantime, which is the
                        // one signal that outranks the give-back. The hand-opened kind is
                        // the second, client-side trigger: the server's resumable only
                        // exists when the run EVICTED a live lease, but a hand-opened
                        // window whose lease had already ended (or whose run died in an
                        // error before any takeover) deserves its browser back just the
                        // same - the person's click is the fact, not the server's memory.
                        if (st === 'stopped' && String(data.reason ?? '') === 'agent_done'
                            && (data.resumable || handOpenedKindRef.current === 'browser')
                            && subAgentStateRef.current.isOpen
                            && subAgentStateRef.current.agentKind === 'browser'
                            && !subAgentUserClosedRef.current) {
                            socket.send(JSON.stringify({
                                type: 'browser_interactive_start',
                                sessionId: data.sessionId || activeSessionId,
                            }));
                        }
                        let streamUrl = String(data.streamPath || '');
                        const resolvedBase = wsBaseResolvedRef.current;
                        if (streamUrl && resolvedBase) {
                            // Not same-origin: the viewer has to be told where the socket
                            // lives, because the front door serving this page cannot proxy
                            // websockets. Empty base means a real proxy IS in front, and
                            // then the viewer's own defaults (this page's host, port and
                            // protocol) are already right.
                            try {
                                const u = new URL(resolvedBase);
                                streamUrl += `&host=${encodeURIComponent(window.location.hostname)}`
                                          + `&port=${encodeURIComponent(u.port)}`;
                                // Only ever SET when secure: the viewer reads this as a
                                // truthy string, so "encrypt=0" would read as TRUE. Absent
                                // means "derive from this page's protocol", which is right
                                // for the plain case.
                                if (u.protocol === 'wss:') streamUrl += '&encrypt=1';
                            } catch { /* leave it relative; the viewer's defaults apply */ }
                        }
                        setSubAgentState(prev => ({
                            ...prev,
                            interactive: st === 'active'
                                ? {
                                    active: true,
                                    status: st,
                                    streamUrl,
                                    saving: !!data.saving,
                                    reason: String(data.reason ?? ''),
                                    viewerConnected: !!data.viewerConnected,
                                }
                                // agent_active WITH a stream path is the run's watch-only
                                // live view (view_only rides in the URL, granted only to
                                // the run's own session); without one it stays the bare
                                // refusal and clears like every other non-active status.
                                : (st === 'agent_active' && streamUrl)
                                    ? { active: false, status: st, streamUrl, saving: false, reason: String(data.reason ?? ''), viewerConnected: !!data.viewerConnected }
                                    : (st === 'busy' || st === 'error')
                                        ? { active: false, status: st, streamUrl: '', saving: false, reason: String(data.reason ?? ''), viewerConnected: false }
                                        : null,
                        }));
                    }
                }
                else if (data.type === 'artifact_update') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    setSubAgentState(prev => {
                        const incomingFile = data.file ?? prev.artifactFile;
                        const incomingCode = data.code ?? prev.artifactCode;
                        if (artifactDirtyRef.current) {
                            if (incomingCode === prev.artifactCode) {
                                artifactDirtyRef.current = false;
                                return {
                                    ...prev,
                                    artifactFile: incomingFile,
                                    artifactStatus: 'Saved'
                                };
                            }
                            return prev;
                        }
                        return {
                            ...prev,
                            artifactFile: incomingFile,
                            artifactCode: incomingCode,
                            artifactStatus: 'Saved'
                        };
                    });
                }
                else if (data.type === 'subagent_output') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    if (data.output) {
                        const prefix = data.agentType ? `### ${data.agentType.replace(/_/g, ' ')}` : '### Sub-Agent Output';
                        // If workflow is running, send to workflow terminal instead of sub-agent window
                        if (isWorkflowRunningRef.current) {
                            appendWorkflowLine(`${prefix}\n${data.output}`);
                        } else {
                            appendSubAgentBlock(`${prefix}\n${data.output}`, data.taskId);
                        }
                    }
                }
                else if (data.type === 'subagent_output_stream') {
                    if (!eventBelongsHere(data, activeSessionId, 'worker')) return;
                    const line = typeof data.line === 'string' ? data.line : '';
                    if (line) {
                        const timeStamp = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
                        const formattedLine = `[${timeStamp}] ${line}`;
                        // If workflow is running, send to workflow terminal instead of sub-agent window
                        if (isWorkflowRunningRef.current) {
                            appendWorkflowLine(formattedLine);
                        } else {
                            appendSubAgentLine(formattedLine);
                            setSubAgentState(prev => ({ ...prev, isOpen: true }));
                        }
                    }
                }
                else if (data.type === 'history_update') {
                    const prevSessionId = currentSessionIdRef.current;
                    // The connect-time auto-load is the server's pick (the newest chat). A view
                    // that already shows a chat - a reconnect - keeps it and asks for it again,
                    // which also subscribes this new socket to it.
                    if (data.autoLoad) autoLoadedRef.current = data.sessionId;
                    if (data.autoLoad && prevSessionId && data.sessionId !== prevSessionId) {
                        reaskRef.current = prevSessionId;
                        requestHistory(wsSocketRef.current, prevSessionId, false);
                        return;
                    }
                    if (data.sessionId === reaskRef.current) reaskRef.current = null;
                    currentSessionIdRef.current = data.sessionId;
                    setCurrentSessionId(data.sessionId);
                    // The place of this chat's queued turn, read field by field: a reload or a
                    // chat switch shows it at once instead of waiting for the next change.
                    const historyWaitPosition = data.chatWait ? (Number(data.chatWait.position) || 0) : 0;
                    setChatWait(historyWaitPosition > 0 && data.sessionId
                        ? { sessionId: data.sessionId, position: historyWaitPosition,
                            etaMs: typeof data.chatWait.eta_ms === 'number' ? data.chatWait.eta_ms : null,
                            more: data.chatWait.more === true }
                        : null);
                    // New Chat reaches a new session only through here, past handleSessionSwitch.
                    if (data.sessionId !== prevSessionId) {
                        clearBrowserStartWait();
                        setSubAgentState(dropPendingBrowserStart);
                        // The composer belongs to its chat (New Chat, an adopted chat). The first
                        // chat of a page load adopts what is already typed.
                        if (prevSessionId) swapComposer(prevSessionId, data.sessionId);
                    }
                    // A chat opened from the server (load or auto-load, which carry `live`):
                    // its kept preview place goes, the live_replay behind this brings it back
                    // when the server still has one.
                    if (typeof data.live === 'boolean') clearDocPreviewWait(data.sessionId);
                    // Do not clear Document Viewer documents here – they are kept per session in sessionViewerState and would be lost on second switch-back
                    sidebarDocsSyncedForSessionRef.current = null;

                    // Restore active state
                    const isActive = !!data.isActive;
                    // Race guard, NARROW on purpose: the server's isActive is answered by
                    // the queue per session and is the truth. The one honest gap is the
                    // enqueue race - the user just pressed send and this snapshot was
                    // computed before the chat frame reached the queue - so the local
                    // "generating" flag only counts within a short window after a local
                    // send (the ref is zeroed on every session switch). The former
                    // unconditional `isActive || local flag` was a workaround for the old
                    // always-false backend signal, and it made a stale flag for a
                    // backgrounded chat re-arm the stop button on every visit, forever.
                    const { active: effectiveActive, hadLocalGenerating } = entryActivity(
                        isActive, sessionLoadingStates.current[data.sessionId],
                        lastUserSendTimeRef.current, Date.now());
                    const status = data.currentStatus && isActive ? `Agent: ${data.currentStatus}` : '';
                    setLoading(effectiveActive);
                    setIsGenerating(effectiveActive);
                    setStatusMessage(status);
                    syncedSessions.current.add(data.sessionId);
                    // history snapshot arrived (active OR idle/empty) → stop the load spinner. A
                    // running chat's transcript waits for its live_replay, and so does the spinner.
                    if (data.live !== true) setHistoryLoading(false);

                    // Update per-session loading state tracking. loadingMessageId is the
                    // TTS spinner's index into the LOCAL message list; the server's message
                    // count indexes a differently built array, so it is never carried over.
                    sessionLoadingStates.current[data.sessionId] = {
                        loading: effectiveActive,
                        isGenerating: effectiveActive,
                        statusMessage: status,
                        loadingMessageId: null
                    };

                    // Parse server messages and preserve server order (index) so sort is stable.
                    // Rebuilt field by field in ONE helper (historyMessage), which also carries
                    // the answer's turn and its stored files.
                    const serverMsgs: Array<Message & { _order: number }> = data.messages
                        .filter((m: any) => m.role !== 'system') // Hide raw system prompts from server (we have better local logs)
                        .map((m: any, idx: number) => historyMessage(m, idx, Date.now()) as Message & { _order: number });

                    // Best practice for reload/network stability:
                    // When no generation is active, treat backend history as source of truth.
                    // This avoids expensive cache/orphan merge work on large chats and prevents
                    // stale cached fragments (e.g. partial thinking chunks) from reordering UI.
                    if (!isActive && !hadLocalGenerating) {
                        const finalServerMsgs = serverMsgs.map(({ _order, ...msg }) => msg) as Message[];
                        // Guard: don't wipe existing messages if server sends an empty history
                        // during reconnect for the SAME session (transient backend restore).
                        // But always apply when switching to a different session (e.g. new_session
                        // sends messages:[] intentionally to clear the chat).
                        const sessionSwitched = data.sessionId !== prevSessionId;
                        if (sessionSwitched || finalServerMsgs.length > 0 || messagesRef.current.length === 0) {
                            snapshotLenRef.current = finalServerMsgs.length;
                            setMessages(finalServerMsgs);
                            if (stickToBottomRef.current === data.sessionId) pendingScrollRestore.current = 'bottom';
                            parkReturnAnchor(data.sessionId);
                        }

                        // If a chat was queued before we had a session, send it now.
                        if (pendingSendRef.current && data.sessionId) {
                            const pending = pendingSendRef.current;
                            pendingSendRef.current = null;
                            pendingSessionRequestRef.current = false;
                            ws?.send(JSON.stringify({
                                type: 'chat',
                                content: pending.text,
                                sessionId: data.sessionId
                            }));
                        }
                        return;
                    }

                    // MERGE STRATEGY: UNION with Server Priority
                    // 1. Hydrate Server Messages with Cache details (e.g. Tool args/status)
                    // 2. Inject Cached Messages that are missing from Server (e.g. System logs, Pending/Streaming Assistant response)

                    const cachedMsgs = sessionCache.current[data.sessionId] || [];

                    // Normalize content for comparison (strip <think> and <Action> blocks so a server
                    // "answer only" version matches the cache "think + action + answer" version)
                    const normContent = (s: string) => (s ?? '')
                        .replace(/<think>[\s\S]*?<\/think>/gi, '')
                        .replace(/<Action>[\s\S]*?<\/Action>/gi, '')
                        .replace(/\s+/g, ' ')
                        .trim()
                        .slice(0, 400);

                    const hydratedServerMsgs = serverMsgs.map((srvMsg: Message & { _order?: number }) => {
                        if (srvMsg.role === 'tool') {
                            // 1) Exact content match (tool already completed on client too)
                            const exactMatch = cachedMsgs.find(cm =>
                                cm.role === 'tool' &&
                                cm.content === srvMsg.content
                            );
                            if (exactMatch) {
                                return { ...srvMsg, ...exactMatch, _order: srvMsg._order };
                            }
                            // 2) Running→completed match: client has content='' (still running),
                            //    server already has the result. Preserve toolId/toolArgs from
                            //    client but take the completed content from server.
                            const runningMatch = cachedMsgs.find(cm =>
                                cm.role === 'tool' &&
                                cm.toolStatus === 'running' &&
                                (cm.content === '' || cm.content == null) &&
                                cm.toolName === srvMsg.toolName
                            );
                            if (runningMatch) {
                                return {
                                    ...srvMsg,
                                    toolId: runningMatch.toolId,
                                    toolArgs: runningMatch.toolArgs,
                                    toolStartTime: runningMatch.toolStartTime,
                                    toolStatus: 'completed' as const,
                                    _order: srvMsg._order
                                };
                            }
                        }
                        // Assistant: prefer cache version if it contains <think> OR <Action> tags
                        // so the Thinking / Action panels survive reload (server may store answer-only).
                        if (srvMsg.role === 'assistant') {
                            const srvNorm = normContent(String(srvMsg.content ?? ''));
                            // A round entry is one round's text: only the cached bubble of the
                            // same round with the same text is its copy. The time window would
                            // match every round of the turn, whose times are a millisecond apart.
                            const sameMsg = (cm: Message) => typeof srvMsg.round === 'number'
                                ? (cm.round === srvMsg.round && normContent(String(cm.content ?? '')) === srvNorm)
                                : (normContent(String(cm.content ?? '')) === srvNorm || Math.abs((cm.timestamp ?? 0) - (srvMsg.timestamp ?? 0)) < 2000);
                            const withThink = cachedMsgs.find(cm =>
                                cm.role === 'assistant' &&
                                sameMsg(cm) &&
                                (/<think>[\s\S]*?<\/think>/i.test(String(cm.content ?? '')) || /<Action>[\s\S]*?<\/Action>/i.test(String(cm.content ?? '')))
                            );
                            if (withThink) {
                                return { ...srvMsg, content: withThink.content, _order: srvMsg._order };
                            }
                        }
                        return srvMsg;
                    });

                    // Kept rows next to the server's: only the browser's own system log lines.
                    // The running turn's prompt comes with this history_update and its cards
                    // and streamed text with the live_replay behind it, so a kept copy of any
                    // of them could only be stale (keepCachedOrphan).
                    const orphans = cachedMsgs.filter(m => keepCachedOrphan(m, hydratedServerMsgs, lastUserSendTimeRef.current, cachedMsgs))
                        .map((m, idx) => ({ ...m, _order: 100000 + idx })); // So orphans sort after server when timestamps tie

                    // Sort by _order only so server order is strict (fixes user message appearing below assistant when backend timestamps differ or are equal)
                    let finalMsgs = [...hydratedServerMsgs, ...orphans].sort((a, b) =>
                        ((a as any)._order ?? 0) - ((b as any)._order ?? 0)
                    );
                    // Strip _order before setting state
                    finalMsgs = finalMsgs.map(({ _order, ...msg }) => msg) as Message[];

                    // Fix order after reload: cached orphans (system + tool) are appended at end. For each assistant that has system/tool after it, move that run before the assistant. Process from end so indices stay valid. Sort each moved block: system before tool.
                    const assistantIndices = finalMsgs.map((m, i) => ({ role: m.role, i })).filter(({ role }) => role === 'assistant').map(({ i }) => i);
                    for (let a = assistantIndices.length - 1; a >= 0; a--) {
                        const assistantIdx = assistantIndices[a];
                        if (assistantIdx + 1 >= finalMsgs.length) continue;
                        let artifactEnd = assistantIdx + 1;
                        while (artifactEnd < finalMsgs.length && (finalMsgs[artifactEnd].role === 'system' || finalMsgs[artifactEnd].role === 'tool')) artifactEnd++;
                        const runLength = artifactEnd - (assistantIdx + 1);
                        if (runLength <= 0) continue;
                        const turnArtifacts = finalMsgs.splice(assistantIdx + 1, runLength);
                        const systemFirst = [...turnArtifacts.filter((m) => m.role === 'system'), ...turnArtifacts.filter((m) => m.role === 'tool')];
                        finalMsgs.splice(assistantIdx, 0, ...systemFirst);
                        // Update indices for assistants we haven't processed yet (they shifted right)
                        for (let j = 0; j < a; j++) {
                            if (assistantIndices[j] >= assistantIdx) assistantIndices[j] += systemFirst.length;
                        }
                    }

                    // Deduplicate: when switching back to a session, cache + server can both contribute
                    // the same messages (server content cleaned, timestamps differ), causing duplicates
                    const norm = (s: string) => (s ?? '')
                        .replace(/<think>[\s\S]*?<\/think>/gi, '')
                        .replace(/<Action>[\s\S]*?<\/Action>/gi, '')
                        .replace(/\s+/g, ' ')
                        .trim()
                        .slice(0, 400);
                    finalMsgs = finalMsgs.filter((msg, i) => {
                        // Not the person's own messages: the only ones taken from the kept copy
                        // are counted prompts (keepCachedOrphan), and the same words asked twice
                        // are two messages, never one.
                        if (msg.role === 'user') return true;
                        const n = norm(String(msg.content ?? ''));
                        const firstIdx = finalMsgs.findIndex(m => m.role === msg.role && norm(String(m.content ?? '')) === n);
                        return firstIdx === i;
                    });

                    // NOTE: Do NOT sort by timestamp here. The _order-based sort + reorder
                    // logic above already produces correct chronological ordering. A timestamp
                    // sort destroys that order for network clients where client-side timestamps
                    // (Date.now() on the browser) differ from server-side timestamps — causing
                    // system/tool messages to appear ABOVE the user prompt instead of below it.

                    // Merge thinking-only assistant orphans into adjacent answer assistant messages.
                    // During streaming, delta extraction after tool use can split one model response
                    // into two assistant messages (thinking-only + answer-only). On history reload,
                    // cached orphans can survive and appear below the answer. Use parseContent() so
                    // we catch complete and incomplete thinking blocks consistently.
                    for (let i = finalMsgs.length - 1; i >= 0; i--) {
                        const msg = finalMsgs[i];
                        if (msg.role !== 'assistant') continue;
                        const content = String(msg.content ?? '');
                        const parsedCurrent = parseContent(content);
                        const hasThinking = !!parsedCurrent.thought && parsedCurrent.thought.trim().length > 0;
                        const hasVisibleAnswer = !!parsedCurrent.answer && parsedCurrent.answer.trim().length > 0;
                        if (!hasThinking || hasVisibleAnswer) continue; // not thinking-only

                        // Look backward first (thinking orphan sorted after answer)
                        let merged = false;
                        for (let j = i - 1; j >= 0; j--) {
                            if (finalMsgs[j].role === 'user') break;
                            if (finalMsgs[j].role === 'assistant') {
                                const tc = String(finalMsgs[j].content ?? '');
                                const parsedTarget = parseContent(tc);
                                if (parsedTarget.answer && parsedTarget.answer.trim().length > 0) {
                                    finalMsgs[j] = { ...finalMsgs[j], content: content + '\n\n' + tc };
                                    finalMsgs.splice(i, 1);
                                    merged = true;
                                    break;
                                }
                            }
                        }
                        if (merged) continue;
                        // Look forward (thinking before answer)
                        for (let j = i + 1; j < finalMsgs.length; j++) {
                            if (finalMsgs[j].role === 'user') break;
                            if (finalMsgs[j].role === 'assistant') {
                                const tc = String(finalMsgs[j].content ?? '');
                                const parsedTarget = parseContent(tc);
                                if (parsedTarget.answer && parsedTarget.answer.trim().length > 0) {
                                    finalMsgs[j] = { ...finalMsgs[j], content: content + '\n\n' + tc };
                                    finalMsgs.splice(i, 1);
                                    break;
                                }
                            }
                        }
                    }

                    // Final safety net: within each turn (between user messages), enforce
                    // role order: system → tool → assistant. This catches any edge cases
                    // where the reorder/merge/dedup pipeline left messages out of order
                    // (e.g. cache+server timestamp mismatches on network clients).
                    {
                        const roleWeight = (r: string) => r === 'system' ? 0 : r === 'tool' ? 1 : 2;
                        let turnStart = 0;
                        for (let i = 0; i <= finalMsgs.length; i++) {
                            if (i === finalMsgs.length || finalMsgs[i].role === 'user') {
                                // Sort the turn segment [turnStart, i) by role, stable
                                if (i - turnStart > 1) {
                                    const segment = finalMsgs.slice(turnStart, i)
                                        .map((m, idx) => ({ m, idx }))
                                        .sort((a, b) => {
                                            const wa = roleWeight(a.m.role);
                                            const wb = roleWeight(b.m.role);
                                            if (wa !== wb) return wa - wb;
                                            return a.idx - b.idx; // stable: preserve relative order within same role
                                        })
                                        .map(({ m }) => m);
                                    finalMsgs.splice(turnStart, i - turnStart, ...segment);
                                }
                                turnStart = i + 1; // next segment starts after user message
                            }
                        }
                    }

                    // A running turn (`live`): drawn together with its live_replay, which brings
                    // the streamed text and the cards this transcript does not have yet.
                    if (data.live === true) {
                        holdLiveHistory(data.sessionId, finalMsgs);
                    } else {
                        snapshotLenRef.current = finalMsgs.length;
                        setMessages(finalMsgs);
                        if (stickToBottomRef.current === data.sessionId) pendingScrollRestore.current = 'bottom';
                        parkReturnAnchor(data.sessionId);
                    }

                    // If a chat was queued before we had a session, send it now.
                    if (pendingSendRef.current && data.sessionId) {
                        const pending = pendingSendRef.current;
                        pendingSendRef.current = null;
                        pendingSessionRequestRef.current = false;
                        ws?.send(JSON.stringify({
                            type: 'chat',
                            content: pending.text,
                            sessionId: data.sessionId
                        }));
                    }
                }
                else if (data.type === 'error') {
                    // A room write refused as too many in a minute, named by the id it was sent
                    // with (`client_id`): only THAT write is settled. A refused line leaves the
                    // pending list and goes back into the box if the box is empty; a refused
                    // reaction or ballot restores nothing. Every other line on its way stays.
                    if (data.code === 'room_rate') {
                        // Only in the room it was written in: a refusal that arrives after a
                        // switch drops the pending copy and puts nothing into the other room's
                        // box, where it could go to the wrong room (`boxAfterRefusal`).
                        const cid = typeof data.client_id === 'string' ? data.client_id : '';
                        const openRoom = roomViewRef.current?.room.roomId ?? null;
                        const settled = afterRefusal(liveWrites(roomWritesInFlightRef.current, Date.now()), cid);
                        const refused = settled.refused;
                        if (refused) {
                            roomWritesInFlightRef.current = settled.writes;
                            setPendingRoomSays(prev => prev.filter(p => p.cid !== refused.cid));
                            setInput(prev => boxAfterRefusal(prev, refused, openRoom));
                        }
                        const rid = refusalNotice(refused, openRoom);
                        if (rid) setRoomRateNotice(rid);
                    }
                    // The server refused the chat a reconnect asked for again (deleted meanwhile):
                    // the view takes the chat the server auto-loaded for this connection instead
                    // of keeping a picture of a chat it no longer shows. (A reconnect of another
                    // account never gets here: the page reloads on its first frame.)
                    if (reaskRef.current && autoLoadedRef.current) {
                        const fallback = autoLoadedRef.current;
                        reaskRef.current = null;
                        requestHistory(wsSocketRef.current, fallback, true);
                    }
                }
                else if (data.type === 'context_checkpoint') {
                    // Backend intentionally compressed history — clear local session cache so
                    // old messages are not re-injected as "orphans" on the next history_update.
                    const sid = data.session_id || currentSessionIdRef.current;
                    if (sid) {
                        sessionCache.current[sid] = [];
                    }
                }
                else if (data.type === 'config_update') {
                    setConfig(data.config);
                }
                else if (data.type === 'config_saved') {
                    // Refetched either way: after a refused save this puts the stored
                    // settings back in place of the change the page already shows.
                    ws?.send(JSON.stringify({ type: 'get_config' }));
                    if (data.status === 'error') {
                        console.error('Settings not saved:', data.error);
                        alert(tMain('settingsSaveFailed'));
                    }
                    // Provider or other critical change: show overlay and reload after 5s
                    if (data.requires_refresh) {
                        setShowChangingModelOverlay(true);
                        setTimeout(() => {
                            setShowChangingModelOverlay(false);
                            window.location.reload();
                        }, 5000);
                    }
                }
                else if (data.type === 'models_list') {
                    setAvailableModels(data.models || []);
                }
                else if (data.type === 'model_preview') {
                    if (data.error && !data.gguf_files?.length) {
                        setModelPreviewData({ repo_id: data.repo_id || '', gguf_files: [], error: data.error });
                    } else {
                        setModelPreviewData({
                            repo_id: data.repo_id || '',
                            card_content: data.card_content,
                            gguf_files: data.gguf_files || [],
                            error: data.error
                        });
                    }
                }
                else if (data.type === 'model_download_progress') {
                    // Show the banner for ANY download in progress -- including tray/auto (first-run)
                    // downloads, not only ones started from the WebUI (which pre-set 'downloading').
                    setDownloadModelStatus(prev => ({
                        status: 'downloading',
                        repo_id: data.repo_id ?? prev.repo_id,
                        progress_pct: data.progress_pct,
                        bytes_done: data.bytes_done,
                        bytes_total: data.bytes_total,
                        speed_str: data.speed_str
                    }));
                }
                else if (data.type === 'model_download_done') {
                    // A vLLM model's closing frame carries no model list (it is no GGUF): the
                    // list on the page stays as it was instead of being emptied.
                    if (Array.isArray(data.models)) setAvailableModels(data.models);
                    setDownloadModelStatus(data.success ? { status: 'done' } : { status: 'error', message: data.error || 'Download failed' });
                    setDownloadToast({ show: true, message: data.success ? 'Model downloaded.' : (data.error || 'Download failed'), success: data.success });
                    setTimeout(() => setDownloadToast(prev => ({ ...prev, show: false })), 4000);
                    if (data.success) setTimeout(() => setDownloadModelStatus({ status: 'idle' }), 3000);
                    if (!data.success) setTimeout(() => setDownloadModelStatus({ status: 'idle' }), 5000);
                }
                else if (data.type === 'maintenance_progress') {
                    // Field-by-field on purpose (an unforwarded field is silently dropped).
                    const active = data.active === true;
                    const next = {
                        active,
                        kind: String(data.kind ?? ''),
                        done: typeof data.done === 'number' ? data.done : 0,
                        total: typeof data.total === 'number' ? data.total : 0,
                        pct: typeof data.pct === 'number' ? data.pct : 0,
                        phase: String(data.phase ?? ''),
                        error: String(data.error ?? ''),
                    };
                    // The late-joiner snapshot answers even when nothing ever ran;
                    // an inactive frame with no kind is "no job", not "job finished".
                    if (!active && !next.kind) {
                        setMaintenanceStatus(null);
                    } else {
                        setMaintenanceStatus(next);
                        if (!active) {
                            // Completed (or failed): keep the closing state readable, then clear.
                            setTimeout(() => setMaintenanceStatus(prev =>
                                prev && !prev.active ? null : prev), next.error ? 15000 : 6000);
                        }
                    }
                }
                else if (data.type === 'api_models' || data.type === 'api_models_list') {
                    setApiModels(prev => ({ ...prev, [data.provider]: data.models }));
                }
                else if (data.type === 'tools_list') {
                    setTools(data.tools || []);
                }
                // ── Custom tool WS responses ──────────────────────────────────
                else if (data.type === 'custom_tool_created' || data.type === 'custom_tool_updated' || data.type === 'custom_tool_deleted' || data.type === 'custom_tool_permissions_updated') {
                    // Operation succeeded — clear saving state and error
                    setIsCustomToolSaving(false);
                    setCustomToolBackendError(null);
                    // Backend also broadcasts a tools_list refresh (handled by the tools_list branch above)
                }
                else if (data.type === 'custom_tool_error') {
                    // Backend rejected the operation (e.g. no BaseTool subclass found, invalid name)
                    setIsCustomToolSaving(false);
                    setCustomToolBackendError(data.error || 'Unknown error');
                }
                else if (data.type === 'mcp_servers') {
                    // Configured MCP servers + live connection status
                    setMcpServers(data.servers || []);
                }
                else if (data.type === 'mcp_server_saved' || data.type === 'mcp_server_deleted') {
                    // Save/delete succeeded. The reply carries the refreshed list, so the UI updates
                    // immediately without a separate get_mcp_servers round-trip.
                    setIsMcpSaving(false);
                    setMcpBackendError(null);
                    if (Array.isArray(data.servers)) {
                        setMcpServers(data.servers);
                    } else {
                        ws?.send(JSON.stringify({ type: 'get_mcp_servers' }));
                    }
                    // A freshly-added server may still be downloading (npx) on first run, so its first
                    // status is "offline". Refresh again shortly so it turns green without a manual click.
                    if (data.type === 'mcp_server_saved') {
                        setTimeout(() => { try { ws?.send(JSON.stringify({ type: 'get_mcp_servers' })); } catch { /* ws closed */ } }, 8000);
                    }
                }
                else if (data.type === 'mcp_server_error') {
                    setIsMcpSaving(false);
                    setMcpBackendError(data.error || 'Unknown error');
                }
                else if (data.type === 'mcp_server_test_result') {
                    setIsMcpTesting(false);
                    setMcpTestResult({ connected: !!data.connected, tool_count: data.tool_count || 0, tools: data.tools || [], error: data.error ?? null, sign_in_required: !!data.sign_in_required });
                }
                else if (data.type === 'custom_tool_users') {
                    // List of non-admin users for the share picker
                    setCustomToolUsers(data.users || []);
                }
                else if (data.type === 'custom_tool_source') {
                    // Source code response — the SettingsModal stores this in its
                    // customToolEditor state via a ref.  We surface it here so the
                    // parent can pass it down. For now we fire an event via a custom
                    // DOM event so the modal can pick it up without prop drilling.
                    window.dispatchEvent(new CustomEvent('vaf:custom_tool_source', {
                        detail: { name: data.name, source: data.source }
                    }));
                }
                // ─────────────────────────────────────────────────────────────
                else if (data.type === 'workflows_list') {
                    console.log('[Workflows]', data.workflows);
                    setWorkflows(data.workflows || []);
                }
                else if (data.type === 'workflow_created' || data.type === 'workflow_updated' || data.type === 'workflow_deleted') {
                    setIsWorkflowSaving(false);
                    setWorkflowBackendError(null);
                    // workflows_list refresh is sent by the backend immediately after
                }
                else if (data.type === 'workflow_error') {
                    setIsWorkflowSaving(false);
                    setWorkflowBackendError(data.error || 'Unknown error');
                }
                else if (data.type === 'skills_list') {
                    setSkills(data.skills || []);
                }
                else if (data.type === 'skill_created' || data.type === 'skill_updated' || data.type === 'skill_deleted') {
                    setIsSkillSaving(false);
                    setSkillBackendError(null);
                    setSkillSavedTick(t => t + 1);  // closes the editor; skills_list broadcast refreshes the grid
                }
                else if (data.type === 'skill_permissions_updated') {
                    setIsSkillSaving(false);
                    setSkillBackendError(null);
                }
                else if (data.type === 'skill_error') {
                    setIsSkillSaving(false);
                    setSkillBackendError(data.error || 'Unknown error');
                }
                else if (data.type === 'trusted_sources_list') {
                    setTrustedSources({ categories: data.categories || [] });
                    setTrustedSourcesError(null);
                }
                else if (data.type === 'trusted_source_updated') {
                    if (data.ok) {
                        setTrustedSources({ categories: data.categories || [] });
                        setTrustedSourcesError(null);
                    } else {
                        setTrustedSourcesError(data.error || 'Error');
                    }
                }
                else if (data.type === 'speaker_profile') {
                    setSpeakerProfile(data.profile || null);
                }
                else if (data.type === 'config') {
                    setConfig(data.config);
                    setSttEnabled(data.config.stt_enabled === true);
                    // Extract initial available models if present in config (legacy method)
                    if (data.config.llm_available_models) {
                        setAvailableModels(data.config.llm_available_models);
                    }
                }
                else if (data.type === 'automations_list') {
                    setAutomations(data.automations || []);
                }
                else if (data.type === 'create_automation_result') {
                    const resolve = pendingCreateAutomationResolveRef.current;
                    pendingCreateAutomationResolveRef.current = null;
                    resolve?.({ ok: data.ok === true, error: data.error });
                }
                else if (data.type === 'update_automation_result') {
                    const resolve = pendingUpdateAutomationResolveRef.current;
                    pendingUpdateAutomationResolveRef.current = null;
                    resolve?.({ ok: data.ok === true, error: data.error });
                    if (data.ok === true) ws?.send(JSON.stringify({ type: 'get_automations' }));
                }
                else if (data.type === 'delete_automation_result') {
                    if (data.ok === true) {
                        ws?.send(JSON.stringify({ type: 'get_automations' }));
                    } else {
                        setDeletingAutomationId(null);
                    }
                }
                else if (data.type === 'notification' && data.notification) {
                    setNotifications(prev => [data.notification, ...prev].slice(0, 200));
                }
                else if (data.type === 'notifications_list' && Array.isArray(data.notifications)) {
                    setNotifications(data.notifications);
                }
                else if (data.type === 'automation_notes_list') {
                    setAutomationNotes(Array.isArray(data.notes) ? data.notes : []);
                }
                else if (data.type === 'automation_todos_list') {
                    setAutomationTodos(Array.isArray(data.todos) ? data.todos : []);
                }
                else if (data.type === 'create_automation_note_result' && data.ok === true) {
                    if (data.note && typeof data.note === 'object' && data.note.id) {
                        setAutomationNotes(prev => [...prev, data.note]);
                    } else {
                        ws?.send(JSON.stringify({ type: 'get_automation_notes' }));
                    }
                }
                else if (data.type === 'create_automation_todo_result' && data.ok === true) {
                    if (data.todo && typeof data.todo === 'object' && data.todo.id) {
                        setAutomationTodos(prev => [...prev, data.todo]);
                    } else {
                        ws?.send(JSON.stringify({ type: 'get_automation_todos' }));
                    }
                }
                else if (data.type === 'update_automation_todo_result' && data.ok === true) {
                    ws?.send(JSON.stringify({ type: 'get_automation_todos' }));
                }
                else if (data.type === 'delete_automation_note_result' && data.ok === true) {
                    if (data.id) {
                        setAutomationNotes(prev => prev.filter(n => n.id !== data.id));
                    } else {
                        ws?.send(JSON.stringify({ type: 'get_automation_notes' }));
                    }
                }
                else if (data.type === 'delete_automation_todo_result' && data.ok === true) {
                    if (data.id) {
                        setAutomationTodos(prev => prev.filter(t => t.id !== data.id));
                    } else {
                        ws?.send(JSON.stringify({ type: 'get_automation_todos' }));
                    }
                }
                else if (data.type === 'model_state') {
                    if (typeof data.loaded === 'boolean') {
                        setModelLoaded(data.loaded);
                    }
                    if (typeof data.provider === 'string') {
                        setModelProvider(data.provider);
                    }
                }
                else if (data.type === 'chat_wait') {
                    // A queued chat turn's place in line; position 0 = a worker took it.
                    const waitSessionId = typeof data.sessionId === 'string' ? data.sessionId : '';
                    const waitPosition = Number(data.position) || 0;
                    if (waitPosition > 0 && waitSessionId) {
                        setChatWait({ sessionId: waitSessionId, position: waitPosition,
                            etaMs: typeof data.eta_ms === 'number' ? data.eta_ms : null,
                            more: data.more === true });
                    } else {
                        clearChatWait(waitSessionId);
                    }
                }
                else if (data.type === 'document_preview_wait') {
                    // An Office document's preview waits for the converter; position 0 = its turn now.
                    // Kept per chat (also for a chat not on screen: crossSessionAllowed).
                    const previewSessionId = typeof data.sessionId === 'string' ? data.sessionId : '';
                    const previewName = typeof data.name === 'string' ? data.name : '';
                    const previewPosition = Number(data.position) || 0;
                    if (previewPosition > 0 && previewSessionId) {
                        setDocPreviewWaits(prev => ({ ...prev, [previewSessionId]: { name: previewName,
                            position: previewPosition,
                            etaMs: typeof data.eta_ms === 'number' ? data.eta_ms : null } }));
                    } else {
                        clearDocPreviewWait(previewSessionId);
                    }
                }
                else if (data.type === 'document_preview_busy') {
                    // The converter was busy for too long: the document shows in the simpler
                    // layout. A passing notice, not an error: the neutral toast, and only in the
                    // chat on screen (the bookkeeping runs for every chat).
                    const busySessionId = typeof data.sessionId === 'string' ? data.sessionId : '';
                    clearDocPreviewWait(busySessionId);
                    if (!busySessionId || busySessionId === activeSessionId) {
                        const busyName = typeof data.name === 'string' ? data.name : '';
                        setDownloadToast({ show: true, message: tMain('docPreviewBusy', { name: busyName }), success: false, notice: true });
                        setTimeout(() => setDownloadToast(prev => ({ ...prev, show: false })), 4000);
                    }
                }
                else if (data.type === 'stt_wait') {
                    // The dictation waits for the speech recognizer: position 0 = it is its turn now.
                    const position = Number(data.position) || 0;
                    setSttWait(position > 0
                        ? { position, etaMs: typeof data.eta_ms === 'number' ? data.eta_ms : null }
                        : null);
                }
                else if (data.type === 'stt_result') {
                    setSttWait(null);
                    // STT transcription result: append to existing input so multiple voice segments accumulate
                    const text = (data.text || '').trim();
                    if (text) {
                        const prev = inputValueRef.current || '';
                        const newValue = prev ? prev.trimEnd() + ' ' + text : text;
                        setInput(newValue);
                        setIsProcessingAudio(false);

                        // Reset timer so we only send after user stops speaking (last segment + 0.5s)
                        if (pendingSttSendRef.current) clearTimeout(pendingSttSendRef.current);
                        pendingSttSendRef.current = setTimeout(() => {
                            pendingSttSendRef.current = null;
                            sendMessage(undefined, newValue);
                        }, 500);
                    } else {
                        setIsProcessingAudio(false);
                    }
                }
                else if (data.type === 'stt_error') {
                    setSttWait(null);
                    console.error('STT Error:', data.error);
                    if (data.code === 'busy') {
                        // The recognizer was busy for too long: a passing notice, not an error dialog.
                        setDownloadToast({ show: true, message: tMain('sttBusy'), success: false });
                        setTimeout(() => setDownloadToast(prev => ({ ...prev, show: false })), 4000);
                    } else {
                        alert(`Voice Error: ${data.error}`);
                    }
                    setIsProcessingAudio(false);
                }
                else if (data.type === 'autosuggest_result') {
                    setSuggestion(data.suggestion || '');
                }
                else if (data.type === 'regenerate_refused') {
                    // The server holds the authority on whether a turn or a specialist
                    // is still running, so the answer comes back rather than being
                    // predicted here. Nothing was discarded when this arrives.
                    setRegenArmed(null);
                    setRegenNotice(
                        data.reason === 'busy' ? tMain('msgActionRegenerateBusy')
                            : data.reason === 'subagent' ? tMain('msgActionRegenerateSubagent')
                                : tMain('msgActionRegenerateFailed')
                    );
                    setTimeout(() => setRegenNotice(null), 4000);
                }
                else if (data.type === 'generation_stopped') {
                    // A stopped turn leaves the line too (Stop drops what was still queued).
                    clearChatWait(data.sessionId);
                    // Update per-session loading state
                    if (data.sessionId) {
                        sessionLoadingStates.current[data.sessionId] = {
                            loading: false,
                            isGenerating: false,
                            statusMessage: '',
                            loadingMessageId: null
                        };
                    }
                    // Only update UI if this is the active session
                    const activeSessionId = currentSessionIdRef.current;
                    if (!data.sessionId || data.sessionId === activeSessionId) {
                        // Keep isStoppingGenerationRef true for 3s after stop is acknowledged.
                        // The backend confirms stop immediately but the agent loop may still
                        // be running and send late agent_message_update events that would
                        // re-arm isGenerating and bring the stop button back.
                        // The ref guards those late events (line: !isStoppingGenerationRef.current).
                        setTimeout(() => { isStoppingGenerationRef.current = false; }, 3000);
                        setLoading(false);
                        setIsGenerating(false);
                        setIsStoppingGeneration(false);
                        setLoadingMessageId(null);
                        // Clear workflow runtime so stop button hides (workflow was stopped)
                        clearWorkflow();
                    }
                }
                else if (data.type === 'file_created') {
                    const sid = data.sessionId || currentSessionIdRef.current || '';
                    const activeSessionId = currentSessionIdRef.current;
                    if (!data.sessionId || data.sessionId === activeSessionId) {
                        // Keep the workspace chip/window in sync with new files — but only while the
                        // viewer is showing the active chat's workspace, so a background file event
                        // never yanks the view away from another workspace the user is browsing.
                        if (!data.replay && (viewedWorkspaceSidRef.current == null || viewedWorkspaceSidRef.current === activeSessionId)) {
                            refreshWorkspace(activeSessionId);
                        }
                        const newChip = {
                            path: data.filePath,
                            name: data.title || data.filePath.split('/').pop() || 'file',
                            sessionId: sid,
                            turnId: data.turnId || undefined,
                            // Why the file exists and which step made it: a check picture
                            // ("check") is drawn in that step instead of as an attachment.
                            purpose: typeof data.purpose === 'string' ? data.purpose : undefined,
                            toolId: typeof data.toolId === 'string' ? data.toolId : undefined,
                        };
                        setCreatedFiles(prev => {
                            // Avoid duplicates
                            if (prev.some(f => f.path === data.filePath)) return prev;
                            return [...prev, newChip];
                        });
                        // The workbook on screen was just written again (the agent edited it):
                        // the viewer loads it afresh.
                        setSpreadsheetViewerState(prev => (prev.isOpen && prev.filePath === data.filePath ? { ...prev, nonce: prev.nonce + 1 } : prev));
                        // Attach right away IF the answer this file belongs to already
                        // exists. It usually does not - files are announced from inside a
                        // tool call - and then the chip waits in createdFiles for its turn
                        // instead of being stapled onto the previous turn's answer.
                        setMessages(prev => {
                            const idx = chipTargetIndex(prev, newChip.turnId);
                            if (idx === undefined) return prev;
                            return withChips(prev, idx, [newChip]);
                        });
                    }
                }
                else if (data.type === 'browser_frame_update') {
                    // Live browser screenshot from browser_agent. The frame is always stored; how it
                    // is shown depends on context:
                    //  • inside a workflow → the BrowserLiveTile docks left of the Workflow Runtime
                    //    window (tiled, no overlap), so we do NOT open the dock here.
                    //  • standalone → surface the SubAgent dock window as before.
                    const inWorkflow = isWorkflowRunningRef.current;
                    setSubAgentState(prev => ({
                        ...prev,
                        browserFrame: data.frame || '',
                        browserUrl: data.url || '',
                        agentName: prev.agentName || 'Browser Agent',
                        presence: prev.presence === 'error' ? prev.presence : 'online',
                        isOpen: (!inWorkflow && !subAgentUserClosedRef.current) ? true : prev.isOpen,
                    }));
                    if (!inWorkflow && !subAgentUserClosedRef.current) setShowSubAgentPanel(true);
                }
                else if (data.type === 'browser_step_update' && data.line) {
                    // browser-use agent step log line → SubAgent console
                    appendSubAgentLine(String(data.line));
                }
                else if (data.type === 'memory_learning') {
                    // Memory Learning status updates
                    if (data.status === 'started') {
                        if (memoryLearningTimeoutRef.current) clearTimeout(memoryLearningTimeoutRef.current);
                        setMemoryLearning({ active: true, message: data.message || 'Memory Learning in progress...' });
                        // If backend never sends completed/error (e.g. message dropped, server loop missing), auto-dismiss after 90s so UI is not stuck
                        memoryLearningTimeoutRef.current = setTimeout(() => {
                            memoryLearningTimeoutRef.current = null;
                            setMemoryLearning((prev) => prev?.active ? { active: false, message: 'Memory Learning finished.' } : prev);
                            setTimeout(() => setMemoryLearning(null), 4000);
                        }, 90000);
                    } else if (data.status === 'completed' || data.status === 'error') {
                        if (memoryLearningTimeoutRef.current) {
                            clearTimeout(memoryLearningTimeoutRef.current);
                            memoryLearningTimeoutRef.current = null;
                        }
                        setMemoryLearning({ active: false, message: data.message || 'Memory Learning complete!' });
                        setTimeout(() => setMemoryLearning(null), 4000);
                    }
                }
            } catch (e) { console.error(e); }
        };
        socket.onmessage = (event) => {
            if (reloadingRef.current) return;
            let data: any;
            try { data = JSON.parse(event.data); } catch (e) { console.error(e); return; }
            // The connection's first frame says whose it is. Another account than this page
            // load's first connect: reload before anything else of this socket is applied.
            if (data?.type === 'auth_state') {
                let reloadedOnce = false;
                try { reloadedOnce = sessionStorage.getItem(MISSING_BASELINE_RELOAD_KEY) === '1'; } catch { /* blocked */ }
                const noBaseline = firstAccountRef.current === undefined;
                let verdict = connectAccount(firstAccountRef.current, data.accountId,
                    { firstSocket, reloadedForMissingBaseline: reloadedOnce });
                // The one reload for a socket without a baseline is marked, so it cannot repeat;
                // a mark that cannot be written means no such reload at all (it could repeat
                // forever). A reload for a known other account never depends on the mark.
                if (verdict === 'reload' && noBaseline) {
                    let storage: Storage | null = null;
                    try { storage = sessionStorage; } catch { /* blocked */ }
                    if (!markMissingBaselineReload(storage)) verdict = 'adopt';
                }
                if (verdict === 'reload') {
                    reloadingRef.current = true;
                    // The old document sends nothing more: its socket closes at once, so a timer or
                    // an effect of this document (an autosuggest ask with the typed text, a
                    // run-state ask) cannot reach the next account's connection.
                    try { socket.close(); } catch { /* already closed */ }
                    // Nothing of the first account stays drawn or stored for the next document:
                    // the screen is hidden at once (no React round trip), and the workflow panel
                    // the tab keeps in sessionStorage (a reload keeps sessionStorage) goes.
                    document.documentElement.style.visibility = 'hidden';
                    forgetWorkflowState();
                    window.location.reload();
                    return;
                }
                if (verdict === 'adopt') {
                    firstAccountRef.current = typeof data.accountId === 'string' && data.accountId ? data.accountId : null;
                    try { sessionStorage.removeItem(MISSING_BASELINE_RELOAD_KEY); } catch { /* blocked */ }
                }
                return;
            }
            handleFrame(data);
        };
        const scheduleReconnect = () => {
            if (cancelled) return;
            // Exponential backoff with jitter, capped at 30s — no more fixed-interval hammering.
            const delay = Math.min(1000 * 2 ** Math.min(reconnectAttempt, 5), 30000);
            const jitter = Math.floor(Math.random() * 0.3 * delay);
            reconnectTimeout = setTimeout(() => {
                setStatus('connecting');
                setReconnectAttempt((a) => a + 1);
            }, delay + jitter);
        };
        socket.onclose = () => {
            // A socket this effect already replaced closes late: the state is the new
            // socket's now (the cleanup below has done this one's share).
            if (cancelled) return;
            // Closed for the reload to another account: no reconnect from this document.
            if (reloadingRef.current) return;
            setStatus('disconnected');
            setWs(null);
            // A browser start sent on this socket is answered on this socket or never.
            clearBrowserStartWait();
            setSubAgentState(dropPendingBrowserStart);
            // So is a preview's place: its grant or busy would go to this dead socket and
            // the notice would stay forever. The replay after the reconnect brings back the
            // places the server still holds.
            setDocPreviewWaits({});
            // A socket that closed WITHOUT ever opening = a rejected handshake (expired/invalid token,
            // or the server briefly down). Re-check auth before reconnecting so an expired session
            // routes cleanly to /login instead of hammering /ws.
            if (!opened) {
                fetch(`${getApiBase() || ''}/api/auth/me`, {
                    credentials: 'include',
                    cache: 'no-store',
                })
                    .then((res) => {
                        if (cancelled) return;
                        if (res.status === 401 || res.status === 403) {
                            setIsAuthenticated(false);
                            // The socket was refused and the cookie no longer works: the
                            // session ended, and the login page says so.
                            forgetWorkflowState();
                            window.location.replace(`${window.location.origin}/login?reason=ended`);
                            return;
                        }
                        scheduleReconnect();
                    })
                    .catch(() => scheduleReconnect());
                return;
            }
            scheduleReconnect();
        };
        socket.onerror = () => setStatus('disconnected');
        if (!cancelled) setWs(socket);
        })();
        return () => {
            cancelled = true;
            if (reconnectTimeout) clearTimeout(reconnectTimeout);
            if (memoryLearningTimeoutRef.current) clearTimeout(memoryLearningTimeoutRef.current);
            memoryLearningTimeoutRef.current = null;
            wsSocketRef.current?.close();
            wsSocketRef.current = null;
            setWs(null);
            clearBrowserStartWait();
            setSubAgentState(dropPendingBrowserStart);
        };
    }, [reconnectAttempt, isAuthenticated, authChecking]);

    // Open Settings with Connections tab when returning from OAuth callback; refresh config to show new account
    useEffect(() => {
        if (!isAuthenticated || authChecking) return;
        const conn = searchParams.get('connections');
        const cloudOauth = searchParams.get('cloud_oauth');
        const emailOauth = searchParams.get('email_oauth');
        if (conn === '1' || cloudOauth || emailOauth) {
            openedFromOAuthRef.current = true;
            setIsSettingsOpen(true);
            setSettingsInitialTab('connections');
            if (ws?.readyState === WebSocket.OPEN) {
                ws.send(JSON.stringify({ type: 'get_config' }));
            }
        }
    }, [isAuthenticated, authChecking, searchParams, ws]);

    // Download a generated file safely. In the desktop window the QtWebEngine blob
    // (<a download>) path is brittle/blocked, so use the native Save-As bridge
    // (same one the workspace panel uses); in a real browser, fetch -> blob ->
    // download. Either way a failure shows a toast instead of navigating the whole
    // window to raw JSON with no way back. Never render created-file chips as raw
    // <a> navigations.
    const notifyDownloadError = useCallback((name: string, code?: number | string) => {
        setDownloadToast({ show: true, message: `Could not open "${name}"${code ? ` (${code})` : ''}`, success: false });
        setTimeout(() => setDownloadToast(prev => ({ ...prev, show: false })), 4000);
    }, []);

    const safeDownloadFile = useCallback(async (path: string, name: string) => {
        const api = (window as unknown as { pywebview?: { api?: { save_file_as?: (p: string) => Promise<{ ok?: boolean; error?: string; cancelled?: boolean }> } } }).pywebview?.api;
        if (api?.save_file_as) {
            try {
                const r = await api.save_file_as(path);
                if (r && r.ok === false && !r.cancelled) notifyDownloadError(name, r.error);
            } catch {
                notifyDownloadError(name);
            }
            return;
        }
        try {
            const res = await fetch(`${getApiBase()}/api/file?path=${encodeURIComponent(path)}`, { credentials: 'include' });
            if (!res.ok) { notifyDownloadError(name, res.status); return; }
            const blob = await res.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = name;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        } catch {
            notifyDownloadError(name);
        }
    }, [notifyDownloadError]);

    const handleAnnouncementClose = useCallback(() => {
        const acked = acknowledgedVersion(rawVersion);
        setLastSeenVersion(acked || null);  // local update so the decision effect won't re-fire
        setAnnouncement(null);
        if (acked) {
            fetch(getApiBase() + '/api/user/user-identity', {
                method: 'PUT', credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ last_seen_announcement_version: acked }),
            }).catch(() => {});
        }
    }, [rawVersion]);

    // First-run Open-Alpha notice (or a per-version "what's new"). Gated on persona AND version both
    // loaded so it never flashes; the per-user last_seen_announcement_version drives show-once.
    useEffect(() => {
        if (!isAuthenticated || authChecking || !personaLoaded || !rawVersion || announcement) return;
        const kind = decideAnnouncement(lastSeenVersion, rawVersion);
        if (kind) setAnnouncement(kind);
    }, [isAuthenticated, authChecking, personaLoaded, rawVersion, lastSeenVersion, announcement]);

    useEffect(() => {
        if (ws && status === 'connected' && input.length >= 2) {
            const timeoutId = setTimeout(() => {
                ws.send(JSON.stringify({ type: 'get_autosuggest', text: input }));
            }, 300);
            return () => clearTimeout(timeoutId);
        } else {
            setSuggestion('');
        }
    }, [input, ws, status]);

    useEffect(() => {
        // The signature moves on EVERY pass, also when a parked restore below takes the pass:
        // skipped there, it kept the state of before the restore (the Veyllo App room: "a line
        // is sending"), and the next send, which sets that same state again, read as no
        // change and the view stayed short of its waiting row.
        const grew = _chatGrew();
        if (pendingScrollRestore.current !== null) {
            const restore = pendingScrollRestore.current;
            pendingScrollRestore.current = null;
            requestAnimationFrame(() => {
                const container = containerRef.current;
                if (!container) return;
                if (restore !== 'bottom' && 'followFrom' in restore) {
                    // A follow, not a switch: a person who scrolled since it was parked keeps
                    // the view where they put it.
                    if (lastHumanRef.current > restore.followFrom) return;
                    setChatScroll(container.scrollHeight);
                    return;
                }
                // A chat left scrolled up comes back at the same message and offset; the
                // number below is the fallback when that bubble is not rendered (its turn lies
                // outside the virtual window, which every switch resets) or its message is not
                // in these messages any more. The index is resolved against the messages this
                // render drew: the server's transcript lacks the browser's log lines.
                const anchor = restore !== 'bottom' && !restore.wasAtBottom ? restore.anchor : null;
                const at = anchor ? resolveAnchor(messages, anchor) : null;
                if (anchor && at !== null && scrollChatToMessage(at, anchor.offset)) return;
                setChatScroll(restore === 'bottom' || restore.wasAtBottom
                    ? container.scrollHeight
                    : restore.scrollTop);
            });
        } else if (isAtBottomRef.current && grew) {
            // Set the position directly instead of asking for a smooth scroll.
            // Measured in the desktop window against this very container: an
            // identical call with behavior:'smooth' moves it 0px, while the same
            // target without smooth moves it the full 1163px. The call ran, the
            // view simply never went anywhere, which is why the chat appeared to
            // "stop following" while nothing in the code looked wrong.
            // It would be the wrong tool here even where it works: the stream
            // emits every 80ms (headless_runner.STREAM_EMIT_THROTTLE_SEC) while a
            // smooth animation needs 300-500ms, so each one is retargeted long
            // before it arrives and the view crawls behind the text forever.
            // Inside requestAnimationFrame, so the height being measured is the
            // one the browser has finished with rather than one mid-update.
            // setChatScroll writes the real maximum and declares it as the
            // intent; see its comment for why both halves are needed.
            // A person who scrolls between here and the frame keeps the view where they put
            // it: the follow was decided before they moved. Their own input is the signal,
            // not `isAtBottomRef`, which a scroll the engine makes by itself also moves.
            const armedAt = performance.now();
            requestAnimationFrame(() => {
                if (lastHumanRef.current > armedAt) return;
                setChatScroll(containerRef.current?.scrollHeight ?? 0);
            });
        }
    }, [messages, loading, roomView?.messages.length, appRoomDrafts.length, dockHeight, appRoomSending.busy]);

    // Run the prompt navigator's parked jump once the widened window has been
    // committed and laid out. Parked rather than timed: the previous version
    // waited a fixed 80ms for a render it could not observe, so a slower commit
    // meant the bubble did not exist yet and the click did nothing at all.
    useEffect(() => {
        const idx = pendingJumpRef.current;
        if (idx === null) return;
        const raf = requestAnimationFrame(() => {
            pendingJumpRef.current = null;
            scrollChatToMessage(idx);
        });
        return () => cancelAnimationFrame(raf);
    }, [visibleMessages, msgOffset, scrollChatToMessage]);

    // Track whether the user is scrolled to the bottom
    // Data URIs are text. A 1024px screenshot arrives as ~800 KB of base64 sitting
    // in the DOM, and the engine re-reads it on every layout pass instead of
    // holding a decoded resource. Measured in the tray window (WKWebView): such an
    // image reports complete=false and the view jumped onto that very message on
    // every keystroke - 1689 to 969, straight onto the image, with no layout change
    // and no scroll call of our own. Chrome hides the cost because a data URI is
    // complete immediately there; cheap it is not.
    //
    // A blob URL is a real resource: fetched once, kept decoded, referenced by a
    // short string. The data URI itself is untouched because it is what gets SENT
    // to the model; only the on-screen source changes. One path for every engine,
    // deliberately: a WebKit-only branch would be code that no other platform ever
    // executes, which is exactly how the hardcoded mmproj name and the grep -P in
    // vaf.sh survived for so long.
    const ChatImage = ({ src, alt }: { src: string; alt: string }) => {
        const [shown, setShown] = useState(src);
        useEffect(() => {
            if (!src.startsWith('data:')) { setShown(src); return; }
            let url = '';
            let cancelled = false;
            (async () => {
                try {
                    const blob = await (await fetch(src)).blob();
                    if (cancelled) return;
                    url = URL.createObjectURL(blob);
                    setShown(url);
                } catch { /* keep the data URI: showing the image matters more */ }
            })();
            return () => { cancelled = true; if (url) URL.revokeObjectURL(url); };
        }, [src]);
        return (
            // eslint-disable-next-line @next/next/no-img-element
            <img
                src={shown}
                alt={alt}
                width={180}
                height={96}
                decoding="sync"
                className="h-24 max-w-[180px] object-cover rounded-xl border border-gray-200 shadow-sm"
                title={alt}
            />
        );
    };

    // Did the conversation actually change, or is this just another render?
    // The effect below lists `messages` as a dependency, but a dependency is only
    // a hint: React re-runs it whenever the identity changed, and the array is
    // rebuilt on renders that have nothing to do with new content. Measured in the
    // tray window: every single keystroke produced a scroll write, and WebKit
    // answered each one by scrolling somewhere else entirely. A scroll that fires
    // when nothing was said is wrong in every engine; it was only visible in this one.
    const _chatSigRef = useRef('');
    const _chatGrew = () => {
        const last = messages[messages.length - 1];
        // The Veyllo App room's waiting drafts end its transcript and arrive after it, and its
        // notice grows the dock: a view that was at the bottom follows both, or the last card
        // opens behind the composer or under the notice.
        const sig = `${messages.length}:${String(last?.content ?? '').length}:${roomView?.messages.length ?? 0}:${appRoomDrafts.length}:${dockHeight}:${appRoomSending.busy}`;
        if (sig === _chatSigRef.current) return false;
        _chatSigRef.current = sig;
        return true;
    };

    // The chat keeps the position it was put in.
    //
    // Measured in the tray window (WKWebView): with an image in the conversation,
    // every keystroke moved the view from 1689 to 969, straight onto the image.
    // Ruled out by measurement, each with its own run: content height (constant at
    // 2610), visible height (constant at 921), the image reloading (no load events),
    // scroll anchoring (WebKit has none), our own writes (only the correct value
    // appeared), scrollTo and scrollIntoView (never called), and the input growing
    // (52px throughout). The engine moves the view on its own, and no API we call
    // asks it to.
    //
    // So this does not try to prevent the move; it undoes it. The position we
    // intend is remembered, and anything that changes it without a person having
    // touched the wheel, a key, or the surface is put back in the same frame -
    // before the next paint, so nothing is visible. A real interaction updates the
    // intent instead, which is what keeps this from fighting the user. Our own
    // writes declare the intent through setChatScroll (declared with the ref, up
    // where containerRef is), which is what keeps this from undoing them.
    useEffect(() => {
        const el = containerRef.current;
        if (!el) return;
        let raf = 0;
        let lastHuman = 0;
        const human = () => {
            lastHuman = performance.now();
            lastHumanRef.current = lastHuman;
            scrollIntentRef.current = el.scrollTop;
            // The person decides: no pin, no bottom waiting for a replay still on its way and
            // no message held where the chat came back.
            endReturnHold();
        };
        const evts: (keyof HTMLElementEventMap)[] = ['wheel', 'touchstart', 'touchmove', 'keydown', 'mousedown'];
        evts.forEach(e => el.addEventListener(e, human, { passive: true }));
        scrollIntentRef.current = el.scrollTop;
        const tick = () => {
            // Pinned to the bottom for a moment (a chat came back from the server): the
            // intent is the bottom as it moves, not the number it was when it was set, so
            // what still lays itself out (a card unfolding, a window narrowing the column)
            // does not push the newest content below the edge. Any touch ends it.
            // A chat that came back scrolled up holds its first visible message at its
            // offset instead, for the same deadline: the agent window's width transition
            // and the transcript swap move the content under a fixed number.
            let tolerance = 8;
            if (bottomPinUntilRef.current > performance.now() && performance.now() - lastHuman >= 300) {
                const back = heldReturnAnchor();
                if (back) {
                    const row = back.idx === null ? null : el.querySelector<HTMLElement>(`[data-msg-idx="${back.idx}"]`);
                    // Not rendered, or its message is gone: the number the restore wrote stands.
                    if (row) {
                        const target = anchoredScrollTop(el.scrollTop, row.getBoundingClientRect().top,
                            el.getBoundingClientRect().top, back.saved.anchor.offset);
                        scrollIntentRef.current = Math.min(Math.max(0, el.scrollHeight - el.clientHeight), Math.max(0, target));
                        // To the pixel: the message is the point, and a shift of a few px
                        // is what the hold is there to undo.
                        tolerance = 1;
                    }
                } else {
                    scrollIntentRef.current = Math.max(0, el.scrollHeight - el.clientHeight);
                }
            } else if (returnAnchorRef.current?.armed && bottomPinUntilRef.current <= performance.now()) {
                // The hold is over (deadline passed): a later transcript of this chat is placed
                // where it is, not at the position of the return. Only the deadline ends it here:
                // input of the last 300 ms merely postpones the hold (a scroll in the chat being
                // left, then a replay of this one inside that window), and clearing it then
                // handed the rest of the deadline to the bottom pin below.
                returnAnchorRef.current = null;
            }
            const want = scrollIntentRef.current;
            const now = el.scrollTop;
            const recentlyHuman = performance.now() - lastHuman < 300;
            if (want !== null && !recentlyHuman && Math.abs(now - want) > tolerance) {
                el.scrollTop = want;                 // put it back, same frame
            } else if (recentlyHuman || want === null) {
                scrollIntentRef.current = now;       // the person decides where we are
            }
            raf = requestAnimationFrame(tick);
        };
        raf = requestAnimationFrame(tick);
        return () => { cancelAnimationFrame(raf); evts.forEach(e => el.removeEventListener(e, human)); };
    }, [authChecking, authError, isAuthenticated]);


    // The dependencies are the three gates that decide whether the chat column is
    // rendered at all. Without them this listener was never attached: on the first
    // commit `authChecking` is true, so the render above returns a spinner INSTEAD
    // of the chat, `containerRef.current` is null, and the effect bails out. An
    // empty dependency list then meant it never ran again for the life of the page.
    // The consequence was silent and permanent: `isAtBottomRef` kept its initial
    // `true`, so the auto-scroll below fired unconditionally on every streamed
    // chunk and pulled the view back down even while the person was reading
    // something further up. Anyone adding a fourth early return has to add its gate
    // here too; the guard test pins that this list stays non-empty.
    useEffect(() => {
        const container = containerRef.current;
        if (!container) return;
        const handleScroll = () => {
            const { scrollTop, scrollHeight, clientHeight } = container;
            isAtBottomRef.current = scrollTop + clientHeight >= scrollHeight - 50;
        };
        container.addEventListener('scroll', handleScroll, { passive: true });
        return () => container.removeEventListener('scroll', handleScroll);
    }, [authChecking, authError, isAuthenticated]);

    // Keep inputValueRef in sync so WebSocket handlers see latest input (e.g. STT append)
    useEffect(() => {
        inputValueRef.current = input;
    }, [input]);

    // Clear pending STT auto-send on unmount
    useEffect(() => {
        return () => {
            if (pendingSttSendRef.current) {
                clearTimeout(pendingSttSendRef.current);
                pendingSttSendRef.current = null;
            }
        };
    }, []);

    // Sync sttEnabled state with config changes
    useEffect(() => {
        setSttEnabled(config.stt_enabled === true);

        // Initialize context stats placeholder only — the backend sends the real
        // max_tokens (model-specific context window) via the 'stats' event.
        // Never override once we have backend stats; that would reset DeepSeek's
        // 64k / Claude's 200k back to the local n_ctx value.
        if (!contextStats) {
            const isApi = config.provider && config.provider !== 'local';
            const nCtx = config.n_ctx ?? 8192;
            // Reasonable placeholder: API providers are always at least 128k
            const max_tokens = isApi ? 128000 : nCtx;
            setContextStats({
                tokens: 0,
                max_tokens,
                percent: 0,
                message_count: 0
            });
        }
    }, [config]); // eslint-disable-line react-hooks/exhaustive-deps

    // Fetch brain data when the context modal opens.
    // The session id is REQUIRED: the working memory is stored per chat, and a
    // request without one used to be served the legacy shared store that
    // session-less lanes (scheduled automations) write into - so the panel
    // showed an automation's goal inside an unrelated chat. currentSessionId is
    // in the dep array for the same reason: switching chats with the modal open
    // must refetch, not keep the previous chat's brain on screen.
    useEffect(() => {
        if (!isContextModalOpen) return;
        if (!currentSessionId) { setBrainData(null); return; }
        let cancelled = false;
        fetch(`${getApiBase()}/api/agent/brain?session_id=${encodeURIComponent(currentSessionId)}`,
              { credentials: 'include' })
            .then(r => r.ok ? r.json() : null)
            .then(d => { if (!cancelled) setBrainData(d && !d.error ? d : null); })
            .catch(() => { if (!cancelled) setBrainData(null); });
        return () => { cancelled = true; };
    }, [isContextModalOpen, currentSessionId]);

    // ESC: close the context window. Level 100 is its own z-[100].
    useEscapeLayer({ active: isContextModalOpen, level: 100, onEscape: () => setIsContextModalOpen(false) });

    const stopGeneration = () => {
        if (!ws || !currentSessionId) return;
        // Unblock attachment indexing locally right away (the backend cancels the task
        // server-side too) so prompting + closing the Document Viewer recover instantly.
        if (isIndexing) {
            const sid = currentSessionId;
            setAttachmentIndexStatus(prev => { const next = { ...prev }; delete next[sid]; return next; });
            setAttachmentIndexCount(prev => { const next = { ...prev }; delete next[sid]; return next; });
        }
        // Stop scope (chat-while-subagent-runs): while a reply is streaming, a press stops
        // ONLY the generation — the backend keeps active sub-agents alive (scoped stop).
        // When nothing is streaming but a sub-agent runs, the press can only mean the
        // sub-agent → that IS the explicit stop-sub-agent action (scope 'all').
        const stopScope = (!isGenerating && isSubAgentRunning) ? 'all' : undefined;
        if (isStoppingGenerationRef.current) {
            // Already stopping a generation; still send the stop so any in-flight indexing
            // for this session is cancelled, then bail out of the pulse/animation setup.
            ws.send(JSON.stringify({ type: 'stop_generation', sessionId: currentSessionId, ...(stopScope ? { scope: stopScope } : {}) }));
            return;
        }
        isStoppingGenerationRef.current = true;
        setIsStoppingGeneration(true);
        // Capture button position for portal ripples before state change
        if (stopBtnRef.current) {
            const r = stopBtnRef.current.getBoundingClientRect();
            setStopBtnPos({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
        }
        // Ripple pulses for minimum 3 full cycles (3 × 1.1s ≈ 3.3s) regardless of how fast the backend stops
        setStopPulsing(true);
        if (stopPulseTimerRef.current) clearTimeout(stopPulseTimerRef.current);
        stopPulseTimerRef.current = setTimeout(() => { setStopPulsing(false); setStopBtnPos(null); }, 3500);
        ws.send(JSON.stringify({
            type: 'stop_generation',
            sessionId: currentSessionId,
            ...(stopScope ? { scope: stopScope } : {})
        }));
    };

    const sendMessage = async (e?: React.FormEvent, overrideText?: string) => {
        e?.preventDefault();
        const combined = [input, ...insertedSelections.map((s) => s.text)].filter(Boolean).join('\n\n');
        const textToSend = overrideText ?? combined;
        const imagesToSend = [...attachedImages];
        if (!textToSend.trim() || !ws) return;

        // A room is open: the composer writes into the ROOM, not into the conversation
        // underneath it. Without this the box would look like it belonged to what is on
        // screen and quietly send somewhere else - the worst of the three possible
        // behaviours, worse than refusing. The room repaints from the store rather than
        // from an optimistic local echo, because a room has N writers and only the
        // store knows the order they landed in.
        if (roomView) {
            // A closed room takes nothing more. The backend refuses it too, and that
            // refusal is the one that counts - this only spares the user watching
            // their sentence disappear into an error.
            if (roomView.room.closed) return;
            // Invited, not in: the door has two buttons and no message box. The
            // server refuses this too (an invitee is not a member); this only keeps
            // the sentence in the box instead of showing an error for it.
            if (roomView.room.invited) return;
            // The chat path checks this further down; this branch returns before it
            // reaches that check. On a CLOSING socket the browser drops the frame
            // with nothing but a console warning - so the message vanished while
            // the input cleared, and the person believed it was sent (measured
            // live: a room message arrived minutes late, after retyping). Keeping
            // the text in the box is the honest failure.
            if (ws.readyState !== WebSocket.OPEN) return;
            // Trimmed HERE so the pending copy is byte-identical to what the
            // store will carry: the server strips the text, and the reconcile
            // below matches exactly - an untrimmed pending copy (a phone's
            // autocomplete trailing space) never matched and stood as a
            // duplicate under its own delivered message for 30 seconds.
            const roomText = textToSend.trim();
            if (roomView.room.roomKind === 'veyllo_app') {
                // No chooser: the server addresses the line (the app's agent, or the VAF
                // agent when the line starts with "@" and its name).
                void sendToAppRoom(roomText);
                return;
            }
            const cid = sendRoomWrite('say', roomView.room.roomId,
                { type: 'room_say', text: roomText }, roomText);
            if (!cid) return;
            // On screen at once, visibly pending, settled by the answer that names
            // it - the wait for the 3s poll made a sent message look lost.
            setPendingRoomSays(prev => [...prev, {
                key: Date.now() + Math.random(), cid, roomId: roomView.room.roomId,
                text: roomText, ts: Date.now(),
            }]);
            // Remembered for the blend-up when the store echoes it back; old
            // entries expire so the map never grows past a minute of sending.
            for (const [t, ts] of recentRoomSendsRef.current) {
                if (Date.now() - ts > 60000) recentRoomSendsRef.current.delete(t);
            }
            recentRoomSendsRef.current.set(roomText, Date.now());
            setInput('');
            return;
        }

        // Block prompting while attachments are still being indexed for retrieval.
        if (isIndexing) return;

        // Compute code viewer chip metadata upfront (no content stored in message state)
        const _cvChip = codeViewerState.isOpen && codeViewerState.loadedContent ? {
            name: codeViewerState.filePath.split('/').pop() || codeViewerState.title || 'File',
            path: codeViewerState.filePath,
            ext: (codeViewerState.filePath.split('.').pop() || '').toLowerCase(),
            lineCount: codeViewerState.loadedContent.split('\n').length,
        } : undefined;

        setMessages(prev => [...prev, {
            role: 'user',
            content: textToSend,
            timestamp: Date.now(),
            sidebarDocs: documentViewerState.documents.length > 0
                ? documentViewerState.documents.map(d => d.name)
                : undefined,
            codeViewerFile: _cvChip,
            images: imagesToSend.length > 0 ? imagesToSend.map(({ url, name }) => ({ url, name })) : undefined,
        }]);
        // Sending is an explicit "I want to see what happens next": the view
        // follows the answer from here, wherever the person was reading before.
        // Without this the auto-scroll only ever CONTINUES to stick to the
        // bottom and never returns to it, so anyone who had scrolled up to look
        // at an earlier message stayed there while their own message and the
        // whole reply appeared out of sight below. Reading further up DURING a
        // stream still stops the view from being dragged down; that is the
        // scroll listener's job and it is not touched here.
        // A return hold still running (a chat just came back scrolled up) would pull the view
        // back to its saved message every frame: the composer is outside the scroller, so the
        // send is no touch that ends it.
        isAtBottomRef.current = true;
        endReturnHold();
        expectNewAssistantRef.current = true;
        lastUserSendTimeRef.current = Date.now();
        // A place from an earlier turn of this chat is over: a turn stopped within the
        // server's grace can still report its first place after the stop, and this turn
        // reports its own once it has waited.
        clearChatWait(currentSessionIdRef.current);
        // The waiting room is NOT cleared here any more. It used to be, because
        // chips were placed on arrival and the list was only a leftover; now a
        // chip waits here for the answer it belongs to, and a coder that is still
        // running has every right to still be waiting. Entries leave the list when
        // their turn completes.
        setIsStoppingGeneration(false);
        setLoading(true);
        setIsGenerating(true);
        if (currentSessionId) {
            sessionLoadingStates.current[currentSessionId] = {
                loading: true,
                isGenerating: true,
                statusMessage: '',
                loadingMessageId: null
            };
        }

        if (!currentSessionId) {
            pendingSendRef.current = { text: textToSend };
            if (!pendingSessionRequestRef.current) {
                pendingSessionRequestRef.current = true;
                ws.send(JSON.stringify({ type: 'new_session' }));
            }
            setInput('');
            setSuggestion('');
            return;
        }

        // Only send name+mimeType (no base64) — backend already has content from set_sidebar_documents.
        // Sending base64 on every message caused double-processing of large PDFs and WS message bloat.
        const sidebarPayload = documentViewerState.documents.length > 0
            ? documentViewerState.documents.map(d => ({ name: d.name, mimeType: d.mimeType || '' }))
            : undefined;
        const editorDoc =
            documentEditorState.isOpen && (documentEditorState.docxModel || documentEditorState.content)
                ? (() => {
                    if (documentEditorState.docxModel) {
                        return {
                            name: documentEditorState.title || 'Document',
                            content: flattenNativeDocxText(documentEditorState.docxModel),
                        };
                    }
                    // DOMParser, not a div's innerHTML: the editor holds files from anywhere, and
                    // innerHTML on an element of THIS document fires an <img onerror> as the app.
                    // A parsed document is inert - no handler runs, nothing loads.
                    const parsed = new DOMParser().parseFromString(documentEditorState.content || '', 'text/html');
                    // textContent joins adjacent blocks without a separator (<p>a</p><p>b</p> reads
                    // "ab"), and the editor writes blocks without whitespace between them.
                    parsed.body?.querySelectorAll('p, div, li, br, tr, h1, h2, h3, h4, h5, h6, blockquote, pre, ul, ol, table, section, article, header, footer')
                        .forEach((el) => el.after('\n'));
                    parsed.body?.querySelectorAll('td, th').forEach((el) => el.after('\t'));
                    const text = (parsed.body?.textContent || '').replace(/\n{3,}/g, '\n\n');
                    return { name: documentEditorState.title || 'Document', content: text.trim() };
                })()
                : undefined;
        const editorSelectionsPayload =
            insertedSelections
                .filter((s) => s.documentId === 'editor')
                .map((s) => ({ start: s.start, end: s.end, text: s.text }));
        // Pass code viewer file to backend (stored in runtime_state, injected per-turn, NOT stored in message history)
        const codeViewerFile = _cvChip && codeViewerState.loadedContent ? {
            name: _cvChip.name,
            path: _cvChip.path,
            content: codeViewerState.loadedContent.slice(0, 30000),
        } : undefined;
        // While the Image Viewer is open, send its vision description so the backend keeps it in
        // the agent's context for this turn (stored in runtime_state, injected per-turn, NOT in history).
        const imageViewerCtx = imageViewerState.isOpen && imageViewerState.description ? {
            name: imageViewerState.title || imageViewerState.filePath.split('/').pop() || 'image',
            path: imageViewerState.filePath,
            description: imageViewerState.description.slice(0, 8000),
        } : undefined;
        // Yellow-marked region (annotated full image + zoomed crop) — sent while a marking is
        // active so the backend runs vision on that region for THIS question.
        const markedRegion = imageViewerState.isOpen && imageMark ? {
            name: imageMark.name,
            annotated: imageMark.annotated,
            crop: imageMark.crop,
        } : undefined;
        ws.send(JSON.stringify({
            type: 'chat',
            content: textToSend,
            sessionId: currentSessionId,
            ...(sidebarPayload && sidebarPayload.length > 0 ? { sidebarDocuments: sidebarPayload } : {}),
            ...(editorDoc && editorDoc.content !== '' ? { editorDocument: editorDoc } : {}),
            ...(editorSelectionsPayload.length > 0 ? { editorSelections: editorSelectionsPayload } : {}),
            ...(codeViewerFile ? { codeViewerFile } : {}),
            ...(imageViewerCtx ? { imageViewerContext: imageViewerCtx } : {}),
            ...(markedRegion ? { markedRegion } : {}),
            // Vision: send images as file objects so web_server can route them to the vision pipeline
            ...(imagesToSend.length > 0 ? {
                files: imagesToSend.map(img => ({
                    name: img.name,
                    data: img.url,  // data URI — web_server strips the prefix
                    mimeType: img.url.split(';')[0].replace('data:', '') || 'image/jpeg',
                }))
            } : {}),
            // Which specialist's window is open while this was typed. The browser's
            // equivalent is captured SERVER-side from its lease and needs nothing
            // from here; these windows have no server-side existence, so the fact
            // has to travel with the turn - the shape the code and image viewers
            // already use. Sent per turn while the window stays open, so closing it
            // simply stops sending and the block disappears on its own.
            ...(subAgentWindowKind ? { subAgentWindow: subAgentWindowKind } : {}),
            ...(subAgentWindowKind && subAgentWindowDetailRef.current
                ? { subAgentWindowDetail: subAgentWindowDetailRef.current } : {}),
        }));
        setAttachedImages([]);
        // One-shot marking: the region vision ran for this question — clear it so unrelated
        // follow-up messages don't keep re-billing a region analysis (re-mark to ask again).
        if (markedRegion) clearImageMark();
        setInput('');
        setSuggestion('');
    };

    const fileToBase64 = (file: File): Promise<string> => {
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.readAsDataURL(file);
            reader.onload = () => resolve(reader.result as string);
            reader.onerror = error => reject(error);
        });
    };

    const ACCEPT_ATTACHMENTS = 'image/*,.pdf,.docx,.xlsx,.pptx,.txt,.md,.json,.csv,.py,.js,.ts,.tsx,.jsx,.html,.htm,.css,.scss,.yaml,.yml,.sh,.sql,.xml,.go,.rs,.java,.cpp,.c,.rb,.php';
    const acceptedExtensions = useMemo(() => new Set(ACCEPT_ATTACHMENTS.split(',').map(ext => ext.trim().toLowerCase())), []);

    /** Stage image files as previews in the input bar (sent alongside next message). */
    const addImagesAsAttachments = useCallback(async (newFiles: File[]) => {
        const imgFiles = newFiles.filter(f => f.type.startsWith('image/'));
        if (imgFiles.length === 0) return;
        const entries = await Promise.all(imgFiles.map(async (f) => ({
            id: crypto.randomUUID(),
            url: await fileToBase64(f),  // data URI – used both for preview and sending
            name: f.name,
        })));
        setAttachedImages(prev => [...prev, ...entries]);
    }, []);

    const addFilesAsAttachments = useCallback(async (newFiles: File[]) => {
        // Route image files to the vision pipeline instead of document viewer
        const imageFiles = newFiles.filter(f => f.type.startsWith('image/'));
        if (imageFiles.length > 0) addImagesAsAttachments(imageFiles);

        const nonImageFiles = newFiles.filter(f => !f.type.startsWith('image/'));
        // Size gate BEFORE base64: encoding inflates by ~1.37x, and the server's
        // WebSocket frame ceiling is 200 MB - 100 MB per file leaves the frame
        // headroom. Without this gate the socket simply dropped mid-upload and
        // the user saw only the reconnect banner.
        const MAX_ATTACH_BYTES = 100 * 1024 * 1024;
        const tooBig = nonImageFiles.filter(f => f.size > MAX_ATTACH_BYTES);
        if (tooBig.length > 0) {
            const names = tooBig.map(f => `${f.name} (${Math.round(f.size / (1024 * 1024))} MB)`).join(', ');
            setMessages(prev => [...prev, {
                role: 'system',
                content: `⚠️ ${names}: ${tMain('fileTooLargeToAttach', { limit: 100 })}`,
                timestamp: Date.now(),
            }]);
        }
        const filtered = nonImageFiles.filter(f => {
            if (f.size > MAX_ATTACH_BYTES) return false;
            const ext = '.' + (f.name.split('.').pop() ?? '').toLowerCase();
            return acceptedExtensions.has(ext);
        });
        if (filtered.length === 0) return;

        // Split into code files and document files
        const codeFiles = filtered.filter(f => isCodeFile(f.name));
        const docFiles = filtered.filter(f => !isCodeFile(f.name));

        // Code files → open in CodeViewer (read the content from the File object)
        if (codeFiles.length > 0) {
            const first = codeFiles[0]; // show the first one; user can attach more one at a time
            const text = await first.text();
            // HTML → HtmlViewer (rendered preview); other code → CodeViewer.
            if (isHtmlFile(first.name)) {
                setHtmlViewerState({ isOpen: true, filePath: first.name, title: first.name, initialContent: text });
            } else {
                setCodeViewerState({ isOpen: true, filePath: first.name, title: first.name, initialContent: text } as typeof codeViewerState);
            }
            setShowSubAgentPanel(true);
            // Also send as context attachment if there's content (so the agent can see the code)
        }

        // Document files → existing DocumentViewer logic
        if (docFiles.length > 0) {
            const base64List = await Promise.all(docFiles.map(f => fileToBase64(f)));
            const newDocs = docFiles.map((f, i) => ({
                id: crypto.randomUUID(),
                name: f.name,
                mimeType: f.type,
                data: base64List[i],
            }));
            setDocumentViewerState(prev => {
                const newList = [...prev.documents, ...newDocs];
                if (ws && currentSessionId) {
                    // Optimistic: extraction runs BEFORE the server's
                    // attachment_indexing event, and that window was silent -
                    // the user saw nothing between attaching and the banner.
                    // The real events overwrite this the moment they arrive.
                    setAttachmentIndexStatus(prev2 => ({ ...prev2, [currentSessionId]: 'indexing' }));
                    ws.send(JSON.stringify({
                        type: 'set_sidebar_documents',
                        sessionId: currentSessionId,
                        documents: newList.map(d => ({ name: d.name, data: d.data, mimeType: d.mimeType })),
                    }));
                    sidebarDocsSyncedForSessionRef.current = currentSessionId;
                }
                return { ...prev, documents: newList, isOpen: true };
            });
            setShowSubAgentPanel(true);
        }
    }, [ws, currentSessionId, acceptedExtensions]);

    const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
        const newFiles = e.target.files ? Array.from(e.target.files) : [];
        e.target.value = '';
        if (newFiles.length === 0) return;
        await addFilesAsAttachments(newFiles);
    };

    const handleDrop = useCallback((e: React.DragEvent) => {
        e.preventDefault();
        e.stopPropagation();
        setIsDragOver(false);
        // The Veyllo App room carries text only: a dropped file is refused with that sentence
        // instead of staging a chip its send would ignore.
        if (roomViewRef.current?.room.roomKind === 'veyllo_app') {
            setAppRoomError('text_only');
            return;
        }
        const files = e.dataTransfer.files ? Array.from(e.dataTransfer.files) : [];
        if (files.length > 0) addFilesAsAttachments(files);
    }, [addFilesAsAttachments]);

    const handleDragOver = useCallback((e: React.DragEvent) => {
        e.preventDefault();
        e.stopPropagation();
        if (e.dataTransfer.types.includes('Files')) setIsDragOver(true);
    }, []);

    const handleDragLeave = useCallback((e: React.DragEvent) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) setIsDragOver(false);
    }, []);


    const handleDocumentViewerAddFiles = async (files: File[]) => {
        if (!ws || !currentSessionId) return;
        const base64List = await Promise.all(files.map(f => fileToBase64(f)));
        const newDocs = files.map((f, i) => ({
            id: crypto.randomUUID(),
            name: f.name,
            mimeType: f.type,
            data: base64List[i],
        }));
        setDocumentViewerState(prev => {
            const newList = [...prev.documents, ...newDocs];
            ws.send(JSON.stringify({
                type: 'set_sidebar_documents',
                sessionId: currentSessionId,
                documents: newList.map(d => ({ name: d.name, data: d.data, mimeType: d.mimeType })),
            }));
            sidebarDocsSyncedForSessionRef.current = currentSessionId;
            return { ...prev, documents: newList };
        });
    };

    const handleDocumentViewerRemove = (id: string) => {
        setDocumentViewerState(prev => {
            const newList = prev.documents.filter(d => d.id !== id);
            const withData = newList.filter(d => d.data);
            if (ws && currentSessionId) {
                ws.send(JSON.stringify({
                    type: 'set_sidebar_documents',
                    sessionId: currentSessionId,
                    documents: withData.map(d => ({ name: d.name, data: d.data, mimeType: d.mimeType })),
                }));
            }
            return { ...prev, documents: newList };
        });
    };

    const handleDocumentViewerClose = () => {
        // While the LLM is indexing the attached documents, closing would clear them
        // mid-flight; keep the viewer open until indexing finishes or the user hits stop.
        if (isIndexing) return;
        if (ws && currentSessionId) {
            ws.send(JSON.stringify({ type: 'set_sidebar_documents', sessionId: currentSessionId, documents: [] }));
        }
        sidebarDocsSyncedForSessionRef.current = null;
        setDocumentViewerState({ isOpen: false, documents: [] });
    };

    // When we get a session after user already added docs (no session before), sync sidebar to backend
    useEffect(() => {
        if (!currentSessionId || !ws || sidebarDocsSyncedForSessionRef.current === currentSessionId) return;
        if (ws.readyState !== WebSocket.OPEN) return; // avoid "Still in CONNECTING state" when adding attachment early
        const withData = documentViewerState.documents.filter(d => d.data);
        if (withData.length === 0) return;
        ws.send(JSON.stringify({
            type: 'set_sidebar_documents',
            sessionId: currentSessionId,
            documents: withData.map(d => ({ name: d.name, data: d.data, mimeType: d.mimeType })),
        }));
        sidebarDocsSyncedForSessionRef.current = currentSessionId;
    }, [currentSessionId, ws, documentViewerState.documents]);

    const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        // Enter = send, Shift+Enter = new line
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            const hasContent = input.trim() || insertedSelections.length > 0;
            // Chat-while-subagent-runs: Enter must send while a sub-agent is active even
            // if isGenerating lingers (same unlock as the textarea/send-button gates).
            if (hasContent && !(isGenerating && !isSubAgentRunning) && !isIndexing) {
                sendMessage(undefined);
            }
            return;
        }

        // Handle suggestion popup navigation
        if (suggestionList.length > 0) {
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                setSelectedSuggestionIndex(prev =>
                    prev < suggestionList.length - 1 ? prev + 1 : 0
                );
                return;
            }
            if (e.key === 'ArrowUp') {
                e.preventDefault();
                setSelectedSuggestionIndex(prev =>
                    prev > 0 ? prev - 1 : suggestionList.length - 1
                );
                return;
            }
            if (e.key === 'Enter' || e.key === 'Tab') {
                if (suggestionList.length > 0) {
                    e.preventDefault();
                    handleSuggestionClick(suggestionList[selectedSuggestionIndex]);
                    return;
                }
            }
            if (e.key === 'Escape') {
                e.preventDefault();
                setSuggestionList([]);
                setSuggestionType(null);
                setSelectedSuggestionIndex(0);
                return;
            }
        }

        // Tab completion for inline suggestions
        if (e.key === 'Tab' && suggestion) {
            e.preventDefault();
            setInput(input + suggestion);
            setSuggestion('');
        }
    };

    // Auto-grow textarea: 1 line min, 10 lines max, then scrollbar
    const resizeInput = useCallback(() => {
        const el = inputRef.current;
        if (!el) return;
        el.style.height = 'auto';
        const lineHeight = 20;
        const maxHeight = lineHeight * 10;
        el.style.height = `${Math.min(el.scrollHeight, maxHeight)}px`;
    }, []);
    useEffect(() => {
        resizeInput();
    }, [input, resizeInput]);

    const getMicErrorMessage = (error: unknown) => {
        if (!(error instanceof DOMException)) {
            return 'Could not access microphone. Please try again.';
        }

        switch (error.name) {
            case 'NotAllowedError':
                return 'Microphone permission denied. Please allow access in your browser settings.';
            case 'NotFoundError':
                return 'No microphone found. Please connect a microphone and try again.';
            case 'NotReadableError':
                return 'Microphone is busy or unavailable. Close other apps using it, refresh this page, then try again.';
            case 'OverconstrainedError':
                return 'Microphone constraints could not be satisfied. Try a different device.';
            case 'SecurityError':
                return 'Microphone access blocked by browser security settings.';
            default:
                return `Could not access microphone (${error.name}). Please try again.`;
        }
    };

    const startRecording = async () => {
        if (!sttEnabled) {
            const confirmEnable = confirm("Voice Input is currently disabled. Would you like to open Settings to enable it?");
            if (confirmEnable) {
                setSettingsInitialTab(null);
                setIsSettingsOpen(true);
            }
            return;
        }

        if (!navigator.mediaDevices?.getUserMedia) {
            alert('Microphone access is not supported by this browser.');
            return;
        }

        if (!window.isSecureContext) {
            alert('Microphone access requires a secure context (HTTPS or localhost).');
            return;
        }

        try {
            // Release any previous mic/recorder so the device is free (reduces NotReadableError)
            releaseMic();
            await new Promise((r) => setTimeout(r, 400));

            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            mediaStreamRef.current = stream;

            // Audio Context for VAD (Voice Activity Detection)
            const audioContext = new AudioContext();
            audioContextRef.current = audioContext;
            const analyser = audioContext.createAnalyser();
            analyser.fftSize = 256;
            analyserRef.current = analyser;
            const source = audioContext.createMediaStreamSource(stream);
            source.connect(analyser);

            // Try to use audio/wav or audio/ogg for better compatibility with Whisper
            // Chrome default is webm/opus which some Whisper containers struggle with
            let mimeType = 'audio/webm';
            if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) {
                mimeType = 'audio/webm;codecs=opus';
            } else if (MediaRecorder.isTypeSupported('audio/ogg;codecs=opus')) {
                mimeType = 'audio/ogg;codecs=opus';
            }
            console.log('[STT] Using MediaRecorder mimeType:', mimeType);

            const mediaRecorder = new MediaRecorder(stream, { mimeType });
            mediaRecorderRef.current = mediaRecorder;
            audioChunksRef.current = [];

            mediaRecorder.ondataavailable = (event) => {
                if (event.data.size > 0) {
                    audioChunksRef.current.push(event.data);
                }
            };

            mediaRecorder.onstop = async () => {
                const audioBlob = new Blob(audioChunksRef.current, { type: mimeType });

                try {
                    // Convert webm/opus to WAV for better Whisper compatibility
                    console.log('[STT] Converting audio to WAV...');
                    const wavBlob = await toWav16k(audioBlob);
                    console.log('[STT] WAV conversion complete, size:', wavBlob.size);

                    // Convert to base64
                    const reader = new FileReader();
                    reader.readAsDataURL(wavBlob);
                    reader.onloadend = () => {
                        const base64Audio = reader.result as string;
                        setSttWait(null);   // a place shown for the last dictation is not this one's
                        // Send to backend
                        ws?.send(JSON.stringify({
                            type: 'process_audio',
                            audio: base64Audio.split(',')[1], // Remove data:audio/wav;base64, prefix
                            format: 'wav'
                        }));
                        setIsProcessingAudio(true);
                    };
                } catch (conversionError) {
                    console.warn('[STT] WAV conversion failed, sending original format:', conversionError);
                    // Fallback: send original format
                    const reader = new FileReader();
                    reader.readAsDataURL(audioBlob);
                    reader.onloadend = () => {
                        const base64Audio = reader.result as string;
                        setSttWait(null);
                        ws?.send(JSON.stringify({
                            type: 'process_audio',
                            audio: base64Audio.split(',')[1]
                        }));
                        setIsProcessingAudio(true);
                    };
                }

                // Stop all tracks
                stream.getTracks().forEach(track => track.stop());
                if (mediaStreamRef.current === stream) {
                    mediaStreamRef.current = null;
                }

                // Cleanup AudioContext
                if (audioContextRef.current) {
                    audioContextRef.current.close().catch(console.error);
                    audioContextRef.current = null;
                }
                if (animationFrameRef.current) {
                    cancelAnimationFrame(animationFrameRef.current);
                    animationFrameRef.current = null;
                }
                setVolume(0);
            };

            // VAD Logic setup
            hasSpokenRef.current = false;
            silenceStartRef.current = null;
            const dataArray = new Uint8Array(analyser.frequencyBinCount);

            const detectSilence = () => {
                if (!analyserRef.current) return;
                analyserRef.current.getByteFrequencyData(dataArray);

                // Calculate average volume
                let sum = 0;
                for (let i = 0; i < dataArray.length; i++) {
                    sum += dataArray[i];
                }
                const average = sum / dataArray.length;
                setVolume(average); // Update UI

                // Thresholds (adjustable)
                const SPEECH_THRESHOLD = 20;
                const SILENCE_DURATION = 1500; // 1.5 seconds

                if (average > SPEECH_THRESHOLD) {
                    hasSpokenRef.current = true;
                    silenceStartRef.current = null; // Reset silence timer
                } else {
                    if (hasSpokenRef.current) {
                        if (silenceStartRef.current === null) {
                            silenceStartRef.current = Date.now();
                        } else if (Date.now() - silenceStartRef.current > SILENCE_DURATION) {
                            // Auto-Stop
                            stopRecording();
                            return; // Exit loop
                        }
                    }
                }

                animationFrameRef.current = requestAnimationFrame(detectSilence);
            };

            mediaRecorder.start();
            detectSilence(); // Start VAD loop
            setIsRecording(true);
        } catch (error) {
            // Use console.warn instead of console.error to avoid triggering Next.js error overlay
            // This is an expected user-facing error (mic busy, permission denied, etc.)
            console.warn('[STT] Microphone access failed:', error instanceof Error ? error.message : error);
            alert(getMicErrorMessage(error));
        }
    };

    const releaseMic = useCallback(() => {
        if (animationFrameRef.current) {
            cancelAnimationFrame(animationFrameRef.current);
            animationFrameRef.current = null;
        }
        if (audioContextRef.current) {
            audioContextRef.current.close().catch(() => { });
            audioContextRef.current = null;
        }
        if (mediaRecorderRef.current && mediaRecorderRef.current.state === 'recording') {
            try {
                mediaRecorderRef.current.stop();
            } catch {
                // ignore
            }
            mediaRecorderRef.current = null;
        } else {
            mediaRecorderRef.current = null;
        }
        if (mediaStreamRef.current) {
            mediaStreamRef.current.getTracks().forEach((t) => t.stop());
            mediaStreamRef.current = null;
        }
        setVolume(0);
        setIsRecording(false);
    }, []);

    const stopRecording = () => {
        if (mediaRecorderRef.current && mediaRecorderRef.current.state === 'recording') {
            mediaRecorderRef.current.stop();
            setIsRecording(false);
        } else {
            releaseMic();
        }
    };

    useEffect(() => {
        return () => {
            releaseMic();
        };
    }, [releaseMic]);

    const startEditing = (s: Session, where: 'sidebar' | 'header') => {
        setEditingId(s.id);
        setEditingWhere(where);
        setEditName(chatLabel(s.title));
    };

    const submitRename = () => {
        // A room renames in the sidebar exactly as a conversation does, because that is
        // where a person looks for it. What differs is only where the new name goes: a
        // room's topic lives in its manifest, so it takes a different command, and the
        // row id is prefixed precisely so no session renamer can accept it by accident.
        const editingRoom = editingId ? sessions.find(s => s.id === editingId && isRoom(s)) : undefined;
        if (editingRoom && editName.trim()) {
            setSessions(prev => prev.map(s =>
                s.id === editingId ? { ...s, title: editName.trim() } : s
            ));
            ws?.send(JSON.stringify({
                type: 'rename_room', room_id: editingRoom.roomId, title: editName.trim(),
            }));
            setEditingId(null);
            return;
        }
        if (editingId && editName.trim()) {
            // Optimistic update to prevent flickering
            setSessions(prev => prev.map(s =>
                s.id === editingId ? { ...s, title: editName.trim() } : s
            ));

            ws?.send(JSON.stringify({ type: 'rename_session', id: editingId, newName: editName.trim() }));
            setEditingId(null);
        } else {
            setEditingId(null);
        }
    };

    const handleSaveConfig = (newConfig: any) => {
        const providerChanged = newConfig.provider !== config?.provider;
        if (providerChanged) {
            setShowChangingModelOverlay(true);
            setTimeout(() => {
                setShowChangingModelOverlay(false);
                window.location.reload();
            }, 5000);
        }
        ws?.send(JSON.stringify({ type: 'save_config', config: newConfig }));
        setConfig(newConfig);
    };

    const fetchApiModels = (provider: string, apiKey: string) => {
        ws?.send(JSON.stringify({ type: 'get_api_models', provider, api_key: apiKey }));
    };

    const refreshLocalModels = () => {
        ws?.send(JSON.stringify({ type: 'get_models' }));
    };

    const requestModelPreview = (repoId: string) => {
        const trimmed = repoId.trim();
        if (!trimmed) return;
        ws?.send(JSON.stringify({ type: 'get_model_preview', repo_id: trimmed }));
    };

    const downloadModel = (repoId: string, filename?: string) => {
        const trimmed = repoId.trim();
        if (!trimmed) return;
        setDownloadModelStatus({ status: 'downloading', repo_id: trimmed });
        ws?.send(JSON.stringify({ type: 'download_model', repo_id: trimmed, ...(filename ? { filename } : {}) }));
    };

    const cancelModelDownload = () => {
        ws?.send(JSON.stringify({ type: 'cancel_model_download' }));
    };

    const subAgentStatusLower = subAgentState.status.toLowerCase();
    const subPresence = subAgentState.presence;
    const subAgentTerminal = subPresence === 'idle' || subPresence === 'error';
    const hasActiveSubAgentStep = subAgentState.steps.some(
        (step) => step.status === 'running' || step.status === 'pending'
    );
    const allSubAgentStepsFinished =
        subAgentState.steps.length > 0 &&
        subAgentState.steps.every((step: { status?: string }) =>
            ['completed', 'failed', 'timeout'].includes(String(step.status || ''))
        );
    // Idle/error from backend wins over status text (avoids false "running" from unrelated substrings).
    const isSubAgentRunning =
        !subAgentTerminal &&
        !allSubAgentStepsFinished &&
        (subPresence === 'online' ||
            hasActiveSubAgentStep ||
            (subAgentState.steps.length === 0 &&
                (subAgentStatusLower.includes('running') || subAgentStatusLower.includes('pending'))));
    const hasCompletedOrDoneStep = subAgentState.steps.some(
        (step: { status?: string }) =>
            step.status === 'completed' || step.status === 'failed' || step.status === 'timeout'
    );
    // Allow close when subagent finished, failed, or timed out (so user can always close on error)
    const subAgentCanClose = !hasActiveSubAgentStep && (
        subAgentStatusLower.includes('completed') ||
        subAgentStatusLower.includes('done') ||
        subAgentStatusLower.includes('failed') ||
        subAgentStatusLower.includes('timeout') ||
        subAgentStatusLower.includes('error') ||
        (subAgentStatusLower.includes('idle') && hasCompletedOrDoneStep)
    );
    const subAgentHasContent = Boolean(
        subAgentState.steps.length ||
        subAgentState.artifactCode ||
        subAgentState.codeContent ||
        subAgentState.artifactFile ||
        subAgentState.currentFile
    );

    const providerName = modelProvider || config?.provider || 'local';
    const isLocalProvider = providerName === 'local';
    const isConnected = status === 'connected';
    // The footer badge: the inbox's counts, refetched on the signal (debounced) and on a reconnect.
    useEffect(() => {
        if (!isConnected) return;
        const id = setTimeout(() => {
            fetch(`${getApiBase()}/api/inbox/summary`, { credentials: 'include' })
                .then((r) => (r.ok ? r.json() : null))
                .then((data) => { if (data && typeof data.waits === 'number') setInboxSummary({ waits: data.waits, unread: Number(data.unread) || 0 }); })
                .catch(() => { });
        }, 400);
        return () => clearTimeout(id);
    }, [inboxVersion, isConnected]);
    const showIdleState = isConnected && isLocalProvider && modelLoaded === false;
    const connectionLabel = isConnected ? (showIdleState ? tStatus('idle') : tStatus('connected')) : tStatus('disconnected');

    const handleArtifactChange = (nextValue: string) => {
        const nextFile = subAgentState.artifactFile || subAgentState.currentFile;
        artifactDirtyRef.current = true;
        artifactLastEditRef.current = Date.now();
        setSubAgentState(prev => ({
            ...prev,
            artifactCode: nextValue,
            artifactFile: nextFile,
            artifactStatus: 'Editing'
        }));

        if (artifactSendTimeoutRef.current) {
            clearTimeout(artifactSendTimeoutRef.current);
        }

        artifactSendTimeoutRef.current = setTimeout(() => {
            const sessionId = currentSessionIdRef.current;
            if (!sessionId || !ws) return;
            setSubAgentState(prev => ({ ...prev, artifactStatus: 'Saving' }));
            ws.send(JSON.stringify({
                type: 'artifact_edit',
                sessionId,
                file: nextFile,
                code: nextValue,
                source: 'web'
            }));
        }, 500);
    };

    // A window whose interactive browser is live belongs to the person, not to the
    // run that just ended: the browser agent's give-back re-enters the interactive
    // mode moments after the run completes, and the auto-close below must neither
    // fire before that round trip nor after it.
    const interactiveDriving = !!subAgentState.interactive?.active;
    useEffect(() => {
        if (!subAgentState.isOpen) return;
        if (subAgentManualOpenRef.current) return;
        // A window the person opened by hand NEVER closes itself - not after a
        // successful agent run, not after a failed one. Any kind: the globe's
        // browser and the hotbar's specialists follow one rule. Checked here and
        // not via subAgentManualOpenRef, because every streamed agent event
        // resets that shared flag on its auto-open; this ref survives those, and
        // it is per KIND so the hold is exactly as wide as the person's click.
        if (handOpenedKindRef.current && subAgentState.agentKind === handOpenedKindRef.current) return;
        if (!subAgentCanClose || interactiveDriving) {
            if (subAgentAutoCloseRef.current) {
                clearTimeout(subAgentAutoCloseRef.current);
                subAgentAutoCloseRef.current = null;
            }
            return;
        }

        if (subAgentAutoCloseRef.current) {
            clearTimeout(subAgentAutoCloseRef.current);
        }

        subAgentAutoCloseRef.current = setTimeout(() => {
            setSubAgentState(prev => ({ ...prev, isOpen: false }));
            subAgentAutoCloseRef.current = null;
        }, 3000);

        return () => {
            if (subAgentAutoCloseRef.current) {
                clearTimeout(subAgentAutoCloseRef.current);
                subAgentAutoCloseRef.current = null;
            }
        };
    }, [subAgentCanClose, subAgentState.isOpen, subAgentState.agentKind, interactiveDriving]);

    // Mobile: the right dock (sub-agent + document/code/browser viewers) is hidden <lg. A mini-bar opens it
    // as a full-screen sheet on demand; reset the sheet once every dock panel has closed, so the next one
    // doesn't auto-reopen full-screen.
    // ONE list of the dock's viewers: `anyViewerOpen` is every viewer and editor, which all take
    // render priority over the sub-agent window; `anyDockPanelOpen` adds that window.
    const anyViewerOpen = documentEditorState.isOpen || documentViewerState.isOpen || codeViewerState.isOpen || htmlViewerState.isOpen || imageViewerState.isOpen || spreadsheetViewerState.isOpen;
    const anyDockPanelOpen = subAgentState.isOpen || anyViewerOpen;

    // What the browser button reports and what it toggles. Deliberately "the browser window
    // is open" and NOT "the browser window is visible": the dock has one slot and gives every
    // viewer/editor priority over the sub-agent window, which then waits underneath - the way
    // every other opener in this dock already behaves. Putting the viewers away instead would
    // be worse than a covered window: handleDocumentViewerClose detaches the chat's documents
    // on the server, and asking for a browser must never do that.
    const browserWindowOpen = subAgentState.isOpen && subAgentState.agentKind === 'browser';
    // A sub-agent that is actually RUNNING owns this window, and the button stands down for
    // the duration. Taking the slot would hide live work behind a browser view with no way
    // back inside the same run: agentKind has exactly two writers, the tool START and this
    // button, and no streamed state event restores it - so a hijacked coder would stay
    // hidden until the agent called the next sub-agent tool.
    const browserWindowBusy = isSubAgentRunning && subAgentState.agentKind !== 'browser';
    // Which specialist's window is open right now (browser excluded - it has its
    // own chip and its own richer context). One derivation, used by the chip in
    // the composer AND by the field the turn carries, so what the user is told
    // and what the model is told can never disagree.
    const subAgentWindowKind: SubAgentKind | null =
        subAgentState.isOpen && subAgentState.agentKind && subAgentState.agentKind !== 'browser'
            ? subAgentState.agentKind
            : null;
    // What the person is DOING inside the open window (the idle librarian's
    // folder, later other views' states). A ref, not state: it rides along with
    // the next send and re-renders nothing.
    const subAgentWindowDetailRef = useRef<string | null>(null);
    const handleSubAgentIdleContext = useCallback((detail: string | null) => {
        subAgentWindowDetailRef.current = detail;
    }, []);
    const subAgentWindowLabel = subAgentWindowKind
        ? (tMain(`subAgent${subAgentWindowKind.charAt(0).toUpperCase()}${subAgentWindowKind.slice(1)}Name` as never) as string)
        : '';
    // Sub-agent palette: the specialists the agent can hand work to, one plus
    // below the globe. Deliberately a full overlay rather than a dropdown - the
    // tiles carry an avatar and an explanation, and the same size as the memory
    // graph modal keeps the app's two "browse everything" surfaces consistent.
    const [subAgentPaletteOpen, setSubAgentPaletteOpen] = useState(false);
    // The explanation card over the palette: `auto` says it opened itself (and
    // will leave on its own), a hand-opened one stays until dismissed.
    const [subAgentHelpOpen, setSubAgentHelpOpen] = useState(false);
    const [subAgentHelpAuto, setSubAgentHelpAuto] = useState(false);
    const subAgentHelpTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const clearSubAgentHelpTimer = () => {
        if (subAgentHelpTimerRef.current) { clearTimeout(subAgentHelpTimerRef.current); subAgentHelpTimerRef.current = null; }
    };
    const markSubAgentHelpSeen = () => {
        try { localStorage.setItem(HOTBAR_HELP_SEEN_KEY, '1'); } catch { /* private mode */ }
    };
    // Dismissed on purpose, or ran its course: seen either way.
    const closeSubAgentHelp = () => {
        clearSubAgentHelpTimer();
        setSubAgentHelpOpen(false);
        setSubAgentHelpAuto(false);
        markSubAgentHelpSeen();
    };
    const openSubAgentHelpByHand = () => {
        clearSubAgentHelpTimer();
        setSubAgentHelpAuto(false);
        setSubAgentHelpOpen(true);
    };
    useEffect(() => {
        if (!subAgentPaletteOpen) {
            // Palette gone: the card goes with it, and an auto card that was
            // cut short is NOT marked seen - it shows again next time.
            clearSubAgentHelpTimer();
            setSubAgentHelpOpen(false);
            setSubAgentHelpAuto(false);
            return;
        }
        let seen = false;
        try { seen = localStorage.getItem(HOTBAR_HELP_SEEN_KEY) === '1'; } catch { seen = false; }
        // Small screens carry the sentence inline (the drawing needs its own
        // width and the rail it explains is hidden there), so no card.
        const wide = typeof window !== 'undefined' && window.matchMedia('(min-width: 768px)').matches;
        if (seen || !wide) return;
        setSubAgentHelpOpen(true);
        setSubAgentHelpAuto(true);
        subAgentHelpTimerRef.current = setTimeout(() => {
            subAgentHelpTimerRef.current = null;
            setSubAgentHelpOpen(false);
            setSubAgentHelpAuto(false);
            markSubAgentHelpSeen();
        }, HOTBAR_HELP_AUTO_MS);
        return () => clearSubAgentHelpTimer();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [subAgentPaletteOpen]);
    const [subAgentQuery, setSubAgentQuery] = useState('');
    // What the user put in the hotbar. Stored PER USER in user_identity.json (the
    // same blob the boot fetch already loads), not in browser storage: the rail is
    // one person's arrangement, and a second person signing in on the same machine
    // must not inherit it. Hydrated in fetchUserTimeFormat above.
    const [hotbarPicks, setHotbarPicks] = useState<SubAgentKind[]>([]);
    // What the rail actually shows: the picks MINUS anything this account may no
    // longer run. An admin can revoke a sub-agent after it was pinned, and a stored
    // pick must not outlive the permission - the stored list stays untouched, so the
    // icon returns by itself if the admin gives it back.
    const visibleHotbarPicks = useMemo(() => {
        const runnable = new Set(tools.map(t => t.name));
        return tools.length
            ? hotbarPicks.filter(k => runnable.has(SUBAGENT_TOOL_BY_KIND[k]))
            : hotbarPicks;   // list not loaded yet: show the rail rather than blink
    }, [hotbarPicks, tools]);
    const toggleHotbarPick = useCallback((kind: SubAgentKind) => {
        setHotbarPicks(prev => {
            const next = prev.includes(kind) ? prev.filter(k => k !== kind) : [...prev, kind];
            // Optimistic: the rail answers the click at once and the write follows.
            // An empty list is a real value ("I removed them all"), so it is sent as
            // [] rather than omitted - the route reads it from the exclude_none dict
            // for exactly that reason.
            fetch(getApiBase() + '/api/user/user-identity', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ hotbar_agents: next }),
            }).catch(() => { /* offline: the rail still works this session */ });
            return next;
        });
    }, []);
    // Level 85 is the palette's own z-[85].
    useEscapeLayer({ active: subAgentPaletteOpen, level: 85, onEscape: () => setSubAgentPaletteOpen(false) });
    // The card covers the palette, so it answers Escape first (one level up).
    useEscapeLayer({ active: subAgentPaletteOpen && subAgentHelpOpen, level: 86, onEscape: closeSubAgentHelp });
    const sendBrowserInteractive = useCallback((msg: Record<string, unknown>): boolean => {
        if (ws?.readyState === WebSocket.OPEN && currentSessionId) {
            ws.send(JSON.stringify({ ...msg, sessionId: currentSessionId }));
            return true;
        }
        return false;
    }, [ws, currentSessionId]);
    const stopBrowserInteractiveIfAny = useCallback(() => {
        if (subAgentState.interactive?.active) {
            sendBrowserInteractive({ type: 'browser_interactive_stop' });
        }
    }, [subAgentState.interactive, sendBrowserInteractive]);
    // Closing plays the window's slide-out FIRST and stops the stream after it:
    // cutting the lease first swaps the iframe for the empty view mid-animation.
    // Re-opening inside that gap cancels the pending stop, or the fresh lease the
    // person just asked for would be killed by the old window's timer.
    const pendingBrowserStopRef = useRef<number | null>(null);
    const closeBrowserWindowAnimated = () => {
        handOpenedKindRef.current = null;   // the person closed it: their hold is released
        closeSubAgentWindow(true);
        if (pendingBrowserStopRef.current) window.clearTimeout(pendingBrowserStopRef.current);
        pendingBrowserStopRef.current = window.setTimeout(() => {
            pendingBrowserStopRef.current = null;
            stopBrowserInteractiveIfAny();
        }, 340);
    };
    // A hotbar icon opens ITS sub-agent's window, running or not - the same move
    // the globe makes for the browser, minus the lease: these windows have no
    // server-side session to claim, so opening one is purely a view change.
    // Idle is a legitimate state here: the window then shows that kind's empty
    // shell, which is what "show me the coder" means when nothing has run yet.
    const toggleSubAgentWindow = useCallback((kind: SubAgentKind) => {
        setSubAgentState(prev => {
            if (prev.isOpen && prev.agentKind === kind) return prev;   // closed below
            return { ...prev, agentKind: kind };
        });
        if (subAgentStateRef.current.isOpen && subAgentStateRef.current.agentKind === kind) {
            // Second click on the icon that is already showing: close it, and let
            // the dock's slide-out play - closeSubAgentWindow only flips isOpen,
            // the animation lives in the dock and the window's exit hold.
            handOpenedKindRef.current = null;   // their hold ends with their close
            closeSubAgentWindow(true);
            return;
        }
        handOpenedKindRef.current = kind;       // this window is the person's until THEY close it
        openSubAgentWindow(true);
    }, []);

    const toggleBrowserWindow = () => {
        if (browserWindowBusy) return;
        if (browserWindowOpen) {
            closeBrowserWindowAnimated();
            return;
        }
        if (pendingBrowserStopRef.current) {
            window.clearTimeout(pendingBrowserStopRef.current);
            pendingBrowserStopRef.current = null;
        }
        handOpenedKindRef.current = 'browser';  // this window is the person's until THEY close it
        // The window picks its browser view off agentKind, so the button has to name the kind
        // it is opening. The last browser run's screenshot rides along on subAgentState and
        // reappears with the window; with no run behind it the window asks the server for the
        // INTERACTIVE stream - the reply decides whether the person gets to drive (active),
        // sees a refusal (busy/error), or an agent run keeps the window (agent_active).
        // No save flag: interactive use is always the persistent mode, decided
        // server-side; whether a login gets remembered is the browser's own ask.
        const sent = sendBrowserInteractive({ type: 'browser_interactive_start' });
        // The reply can take seconds (the pool may start the person's own browser, the
        // profile is checked and the logins restored first). Until it lands the window
        // says the browser is starting instead of claiming there is none; any reply
        // replaces this. Not over a live lease or an agent run, which keep their view: a
        // run is live while presence is online, before its watch grant has arrived too.
        setSubAgentState(prev => ({
            ...prev,
            agentKind: 'browser',
            interactive: sent && prev.presence !== 'online' && !prev.interactive?.active && prev.interactive?.status !== 'agent_active'
                ? { active: false, status: 'starting', streamUrl: '', saving: false, reason: '', viewerConnected: false }
                : prev.interactive,
        }));
        // Only a request that left the socket is waited on, and a new one restarts the wait.
        clearBrowserStartWait();
        pendingBrowserStartRef.current = sent
            ? window.setTimeout(() => {
                pendingBrowserStartRef.current = null;
                setSubAgentState(dropPendingBrowserStart);
            }, BROWSER_START_TIMEOUT_MS)
            : null;
        openSubAgentWindow(true);
    };
    useEffect(() => {
        if (!anyDockPanelOpen && subAgentSheetOpen) setSubAgentSheetOpen(false);
    }, [anyDockPanelOpen, subAgentSheetOpen]);
    // Below `lg` the dock is a full-screen sheet (z-[70]) whose back chevron covers the
    // header's Menu button; Escape leaves it the same way the chevron does: only the sheet
    // closes, the window keeps its state and the pill opens it again. It answers before the
    // code viewer's and the window's own Escape listeners inside it, so a press never closes
    // something the person was working in while the sheet stays. From `lg` up there is no
    // sheet and no layer: the desktop dock's Escape behaviour is untouched.
    // Word for word the query Tailwind 3 writes for the sheet's `max-lg:` classes, so the
    // layer exists exactly where the sheet does, at any fractional (zoomed) width; a
    // `max-width` cut below 1024 leaves a sliver, and the `width <` range form needs a newer
    // WebKit than the tray window may have.
    const dockIsSheet = useIsMobile('not all and (min-width: 1024px)');
    useEscapeLayer({ active: subAgentSheetOpen && dockIsSheet, level: 70, onEscape: () => setSubAgentSheetOpen(false) });

    useEffect(() => {
        if (subAgentState.isOpen && !showSubAgentPanel) {
            setShowSubAgentPanel(true);
        }
    }, [subAgentState.isOpen, showSubAgentPanel]);

    // The conversation container is ALWAYS centred; these are reading-width
    // caps, and which cap applies is the only thing a docked panel changes.
    // Whether the message ROWS centre inside it or take the left edge is not
    // decided here at all: that follows the column's real width via the
    // .vaf-msg-row container query in globals.css - a dock can be open on a
    // wide monitor with plenty of column left (centre), or the column can be
    // genuinely tight (left). Two earlier cuts keyed alignment on a dock flag
    // and each was wrong in one direction on the owner's screen. Alignment
    // never appears as a literal at the call sites: tailwind-merge would let
    // a later literal silently win over these variables.
    // The name of the chat that is open, in ONE place: the desktop header and the
    // small layout's bar both read this, so they cannot come to show different
    // names for the same chat. Empty while a room is open: the desktop band then
    // draws the room's own identity (RoomIdentity) in this slot, and below md the
    // transcript carries it as a sticky line.
    const currentChatTitle = useMemo(() => {
        if (roomView || !currentSessionId) return '';
        return chatLabel(sessions.find(s => s.id === currentSessionId)?.title);
    }, [roomView, currentSessionId, sessions]);
    const chatWidthClass = anyDockPanelOpen ? 'max-w-3xl mx-auto' : 'max-w-4xl mx-auto';
    const messagesAreaWidthClass = anyDockPanelOpen ? 'max-w-5xl mx-auto' : 'max-w-6xl mx-auto';

    if (authChecking) {
        return <AppShellSkeleton label={tAuth('checkingSession')} />;
    }
    if (authError) {
        return (
            <main className="h-screen flex flex-col items-center justify-center bg-gray-50 px-4">
                <p className="text-sm text-gray-600 text-center max-w-md">{tAuth('serverUnreachable')}</p>
                <button
                    type="button"
                    onClick={() => { setAuthError(null); setAuthChecking(true); setAuthRetryKey((k) => k + 1); }}
                    className="mt-4 px-4 py-2 bg-gray-900 text-white text-sm font-medium rounded-lg hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                >
                    {tAuth('retry')}
                </button>
            </main>
        );
    }
    if (!isAuthenticated) {
        return (
            <main className="h-screen flex flex-col items-center justify-center bg-gray-50">
                <p className="text-sm text-gray-500">{tAuth('redirectingToLogin')}</p>
            </main>
        );
    }

    return (
        <main
            className="h-screen flex flex-col bg-gray-50 text-gray-900 font-sans overflow-hidden relative"
            onDrop={handleDrop}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
        >
            {isDragOver && (
                <div className="fixed inset-0 z-[100] flex items-center justify-center bg-blue-100/95 pointer-events-none">
                    <span className="text-lg font-medium text-blue-700">{tMain('dropFilesHere')}</span>
                </div>
            )}
            {/* Mobile top bar — hamburger opens the sidebar drawer (desktop keeps the hover-rail) */}
            <div className="md:hidden shrink-0 h-14 flex items-center gap-2 px-3 border-b border-gray-200 bg-white z-30">
                <button type="button" onClick={() => setDrawerOpen(true)} aria-label="Menu" className="p-2.5 -ml-1 rounded-lg text-gray-700 hover:bg-gray-100 active:bg-gray-200 touch-target">
                    <Menu size={22} />
                </button>
                {/* The same name the desktop header shows, from the same derivation. Two
                    boxes rather than one, for a structural reason: the desktop header lives
                    INSIDE the chat column so it travels inward when the dock opens, while
                    this bar is a sibling of the whole row. Read only here - renaming stays
                    in the drawer, where the pencil already has a full touch target and this
                    bar has no room for one. */}
                <span className="min-w-0 flex-1 truncate text-sm font-medium text-gray-800">
                    {currentChatTitle}
                </span>
            </div>
            {pendingContactReplies.length > 0 && (
                <div className="shrink-0 bg-amber-50 border-b border-amber-200 px-4 py-3 flex items-center gap-4 flex-wrap">
                    {pendingContactReplies.slice(0, 3).map((p) => {
                        const channel = p.source === 'telegram' ? 'Telegram' : 'WhatsApp';
                        return (
                            <div key={p.replyId} className="flex items-center gap-3 bg-white rounded-lg border border-amber-200 p-3 shadow-sm min-w-0 max-w-2xl">
                                <div className="min-w-0 flex-1">
                                    <p className="text-sm font-medium text-amber-900">{tMain('contactReplyTitle')}</p>
                                    <p className="text-xs text-amber-800 mt-0.5">
                                        {tMain('contactReplyTo', { name: p.contactName || p.source, channel })}
                                    </p>
                                    <p className="text-xs text-gray-600 mt-1 truncate" title={p.preview}>{p.preview}</p>
                                </div>
                                <div className="flex gap-2 shrink-0">
                                    <button
                                        type="button"
                                        onClick={() => {
                                            setPendingContactReplies(prev => prev.filter(x => x.replyId !== p.replyId));
                                            ws?.send(JSON.stringify({ type: 'contact_reply_decision', replyId: p.replyId, decision: 'approve' }));
                                        }}
                                        className="px-3 py-1.5 text-sm font-medium rounded-md bg-green-600 text-white hover:bg-green-700"
                                    >
                                        {tMain('contactReplyApprove')}
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => {
                                            setPendingContactReplies(prev => prev.filter(x => x.replyId !== p.replyId));
                                            ws?.send(JSON.stringify({ type: 'contact_reply_decision', replyId: p.replyId, decision: 'reject' }));
                                        }}
                                        className="px-3 py-1.5 text-sm font-medium rounded-md bg-gray-200 text-gray-800 hover:bg-gray-300"
                                    >
                                        {tMain('contactReplyReject')}
                                    </button>
                                </div>
                            </div>
                        );
                    })}
                    {pendingContactReplies.length > 3 && (
                        <span className="text-sm text-amber-800">+{pendingContactReplies.length - 3} more</span>
                    )}
                </div>
            )}
            {pendingSpeakerConfirms.length > 0 && (
                /* Centered floating card (user decision: mid-chat, not a
                   top-left banner). pointer-events-none wrapper keeps the
                   chat usable behind it - answering is optional (the
                   messenger fallback may already have it). */
                <div className="fixed inset-0 z-50 flex flex-col items-center justify-center gap-3 px-4 pointer-events-none">
                    {pendingSpeakerConfirms.map((p) => (
                        <div key={p.confirmId} className="pointer-events-auto flex flex-col gap-2.5 bg-white dark:bg-[#1f1f1f] rounded-2xl border border-black/10 dark:border-white/10 p-5 shadow-2xl w-full max-w-md">
                            <p className="text-sm font-medium text-gray-900 dark:text-gray-100">{tMain('speakerConfirmTitle')}</p>
                            <p className="text-xs text-gray-600 dark:text-gray-400">{p.question}</p>
                            {p.audioPath && (
                                <audio controls preload="none" className="h-8 w-64 max-w-full"
                                    src={`${getApiBase()}/api/file?path=${encodeURIComponent(p.audioPath)}`} />
                            )}
                            <div className="flex items-center gap-2 flex-wrap">
                                <button type="button"
                                    onClick={() => {
                                        setPendingSpeakerConfirms(prev => prev.filter(x => x.confirmId !== p.confirmId));
                                        ws?.send(JSON.stringify({ type: 'speaker_confirm_reply', confirmId: p.confirmId, answer: 'yes' }));
                                    }}
                                    className="px-3 py-1.5 text-sm font-medium rounded-md bg-green-600 text-white hover:bg-green-700">
                                    {tMain('speakerConfirmYes')}
                                </button>
                                <button type="button"
                                    onClick={() => {
                                        setPendingSpeakerConfirms(prev => prev.filter(x => x.confirmId !== p.confirmId));
                                        ws?.send(JSON.stringify({ type: 'speaker_confirm_reply', confirmId: p.confirmId, answer: 'no' }));
                                    }}
                                    className="px-3 py-1.5 text-sm font-medium rounded-md bg-gray-200 dark:bg-gray-700 text-gray-800 dark:text-gray-200 hover:bg-gray-300 dark:hover:bg-gray-600">
                                    {tMain('speakerConfirmNo')}
                                </button>
                                {!p.nameOpen ? (
                                    <button type="button"
                                        onClick={() => setPendingSpeakerConfirms(prev => prev.map(x =>
                                            x.confirmId === p.confirmId ? { ...x, nameOpen: true } : x))}
                                        className="px-3 py-1.5 text-sm font-medium rounded-md bg-gray-200 dark:bg-gray-700 text-gray-800 dark:text-gray-200 hover:bg-gray-300 dark:hover:bg-gray-600">
                                        {tMain('speakerConfirmNamed')}
                                    </button>
                                ) : (
                                    <span className="flex items-center gap-1.5">
                                        <input type="text" autoFocus maxLength={32}
                                            placeholder={tMain('speakerConfirmNamePlaceholder')}
                                            value={p.name || ''}
                                            onChange={(e) => setPendingSpeakerConfirms(prev => prev.map(x =>
                                                x.confirmId === p.confirmId ? { ...x, name: e.target.value } : x))}
                                            className="w-32 px-2 py-1.5 text-sm rounded-md border border-gray-300 dark:border-gray-600 bg-white dark:bg-[#181818] text-gray-800 dark:text-gray-200" />
                                        <button type="button" disabled={!(p.name || '').trim()}
                                            onClick={() => {
                                                setPendingSpeakerConfirms(prev => prev.filter(x => x.confirmId !== p.confirmId));
                                                ws?.send(JSON.stringify({
                                                    type: 'speaker_confirm_reply', confirmId: p.confirmId,
                                                    answer: 'no', name: (p.name || '').trim(),
                                                }));
                                            }}
                                            className="px-3 py-1.5 text-sm font-medium rounded-md bg-gray-800 dark:bg-amber-600 text-white hover:bg-gray-700 dark:hover:bg-amber-500 disabled:opacity-50">
                                            {tMain('speakerConfirmSave')}
                                        </button>
                                    </span>
                                )}
                            </div>
                            <p className="text-[11px] text-gray-400 dark:text-gray-500">{tMain('speakerConfirmHint')}</p>
                        </div>
                    ))}
                </div>
            )}
            {/* Mobile drawer scrim — tap outside to dismiss (desktop never renders it) */}
            {drawerOpen && (
                <div className="md:hidden fixed inset-0 z-[45] bg-black/40" onClick={() => setDrawerOpen(false)} aria-hidden />
            )}
            <div className="flex-1 flex min-h-0 overflow-hidden">
                {/* The sidebar's LANE. It is 64px wide and never changes, so the chat
                    column beside it keeps one width: the aside itself is absolute
                    within this lane and its hover expansion floats OVER the chat
                    instead of pushing it. As a flex item it grew from 64 to 288px on
                    every hover, and the whole conversation slid 224px sideways with
                    it. The lane also keeps the right dock's percentage widths honest -
                    they resolve against the row that starts after this element, and
                    that row must not change width when a pointer crosses the sidebar.
                    Zero-width below md, where the aside is a fixed drawer instead. */}
                <div className="relative shrink-0 md:w-16 max-md:w-0">
                <aside
                    data-editing={editingId && editingWhere === 'sidebar' ? 'true' : undefined}
                    className={cn(
                    "group flex flex-col min-h-0 h-full bg-white border-r border-gray-200 transition-[width,transform] duration-300 shadow-lg dark:shadow-none overflow-hidden",
                    // While renaming a chat, pin the sidebar open (it only expands on hover otherwise)
                    // so the rename input never collapses out from under the user. The data-editing
                    // attribute reveals the labels via group-data-[editing=true]:opacity-100.
                    // z-50 on desktop, because the expanded panel now overlays the chat
                    // column and has to clear the composer's own gradient bar (z-40).
                    "md:absolute md:inset-y-0 md:left-0",
                    editingId && editingWhere === 'sidebar' ? "md:w-72 md:z-50" : "md:w-16 md:hover:w-72 md:z-50",
                    "max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:w-72 max-md:z-50 max-md:shadow-2xl",
                    drawerOpen ? "max-md:translate-x-0" : "max-md:-translate-x-full"
                )}>

                    {/* App Header / Logo */}
                    <div className="h-16 flex items-center px-4 gap-3 shrink-0">
                        <div className="w-[38px] h-[38px] rounded-lg overflow-hidden shrink-0 -ml-[5.5px]">
                            <img src="/logo.png" alt="VAF" className="w-full h-full object-cover" />
                        </div>
                        <span className="font-bold text-gray-800 whitespace-nowrap opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity delay-100 duration-300 overflow-hidden">{tMain('veylloAgenticFramework')}</span>
                    </div>

                    {/* Session list: outer box overflow-hidden = fixed height, inner box scrolls */}
                    <div className="flex-1 min-h-0 relative overflow-hidden">
                        <div
                            ref={sidebarListRef}
                            className="absolute inset-0 overflow-y-auto overflow-x-hidden p-2 pt-0 space-y-1 scrollbar-hide"
                            style={{ WebkitOverflowScrolling: 'touch' }}
                        >
                            {/* New Chat Button */}
                            <div
                                onClick={() => { setDrawerOpen(false); ws?.send(JSON.stringify({ type: 'new_session' })); }}
                                className="flex items-center gap-3 p-2 pl-3.5 max-md:py-3 rounded-lg cursor-pointer hover:bg-gray-100 text-gray-600 hover:text-gray-900 transition-colors"
                            >
                                <Plus size={16} className="shrink-0" />
                                <span className="text-sm font-medium whitespace-nowrap opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity duration-200">New Chat</span>
                            </div>

                            {/* Rows in the session row's own chrome until the first list arrives:
                                the icon square shows in the collapsed rail, the title bar fades
                                in with the sidebar like a real title. */}
                            {!sessionsLoaded && (
                                <Skeleton className="space-y-1">
                                    <SkeletonRows count={6} widths={[70, 55, 80, 62, 48, 74]} lead="w-4 h-4"
                                        rowClassName="p-2 pl-3.5 h-9 max-md:min-h-[44px] rounded-lg"
                                        textClassName="opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity"
                                        barClassName="h-3" />
                                </Skeleton>
                            )}

                            {/* The Veyllo App room, pinned at the very top while a Veyllo App is
                                paired: the app's symbol and its name, a dot while a device is
                                connected, the count of new lines. Not a conversation and not an
                                agent room - it opens the room view in its Veyllo App mode, and it
                                has neither a rename nor a bin. */}
                            {sessions.filter(isAppRoom).map(s => {
                                const open = roomView?.room.roomId === APP_ROOM_ID;
                                const dot = showUnreadDot(s.unread, open);
                                return (
                                /* Sticky: the row stays at the top of the list however far it
                                   scrolls, on the list's own surface tone so the rows passing
                                   under it do not show through. A button, so the keyboard
                                   reaches it like any other control. */
                                <div key={s.id} className="sticky top-0 z-10 -mx-2 px-2"
                                    style={{ background: 'rgb(var(--chat-fog))' }}>
                                <button type="button" data-app-room="veyllo_app"
                                    onClick={() => { setDrawerOpen(false); openAppRoom(); }}
                                    className={cn("w-full text-left flex items-center gap-3 p-2 pl-3.5 max-md:min-h-[44px] rounded-lg cursor-pointer group/item relative focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-400",
                                        open ? 'bg-transparent' : 'hover:bg-gray-100')}>
                                    {open && (
                                        <div className="absolute left-1 top-1/2 -translate-y-1/2 w-1 h-1 bg-black rounded-full opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity" />
                                    )}
                                    {dot && (
                                        <div data-app-room-unread className="absolute right-2 top-1/2 -translate-y-1/2 w-2 h-2 bg-red-500 rounded-full animate-pulse" />
                                    )}
                                    <span className="relative shrink-0" title={tMain('appRoomRowTitle')}>
                                        <Smartphone size={16} className={cn("shrink-0",
                                            open ? "text-gray-900" : "text-gray-400")} />
                                        {s.appRoom?.connected && (
                                            <span className="absolute -right-0.5 -bottom-0.5 w-1.5 h-1.5 rounded-full bg-emerald-500 ring-1 ring-white dark:ring-[#181818]" />
                                        )}
                                    </span>
                                    <div className="flex-1 flex justify-between items-center opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity min-w-0 pr-1">
                                        <span className={cn("truncate text-sm transition-colors",
                                            open ? "font-medium text-gray-900" : "text-gray-600")}>
                                            {APP_ROOM_TITLE}
                                        </span>
                                        {dot && (
                                            <span className="text-[10px] text-gray-400 tabular-nums shrink-0 pl-2 pr-3">{s.unread}</span>
                                        )}
                                    </div>
                                </button>
                                </div>
                                );
                            })}

                            {sessions.filter(s => !isAppRoom(s)).map(s => isRoom(s) ? (
                                /* An agent room. It gets its own row rather than a
                                   variant of the chat row below, because almost
                                   everything a chat row offers is wrong here: a room
                                   cannot be renamed, cannot be deleted from a sidebar
                                   while other agents are in it, and above all must not
                                   be switched to as a session. */
                                <div key={s.id} data-room-id={s.roomId}
                                    onClick={() => {
                                        setDrawerOpen(false);
                                        pendingRoomOpenRef.current = s.roomId ?? null;
                                        // The skeleton stands in immediately; the transcript
                                        // replaces it when it arrives.
                                        if (roomView?.room.roomId !== s.roomId) {
                                            setRoomOpening({ roomId: s.roomId ?? '', name: s.title || '' });
                                        }
                                        ws?.send(JSON.stringify({ type: 'open_room', room_id: s.roomId }));
                                    }}
                                    className={cn("flex items-center gap-3 p-2 pl-3.5 max-md:min-h-[44px] rounded-lg cursor-pointer group/item relative",
                                        roomView?.room.roomId === s.roomId ? 'bg-transparent' : 'hover:bg-gray-100')}>

                                    {/* The open room IS the active row. Leaving the mark on the chat
                                        underneath told the user they were somewhere they had left. */}
                                    {roomView?.room.roomId === s.roomId && (
                                        <div className="absolute left-1 top-1/2 -translate-y-1/2 w-1 h-1 bg-black rounded-full opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity" />
                                    )}

                                    {(s.unread || 0) > 0 && roomView?.room.roomId !== s.roomId && (
                                        <div className="absolute right-2 top-1/2 -translate-y-1/2 w-2 h-2 bg-red-500 rounded-full animate-pulse" />
                                    )}

                                    <span title={`Agent room${s.closed ? ' (closed)' : ''}`}>
                                        <Users size={16} className={cn("shrink-0",
                                            s.closed ? "text-gray-300"
                                                : roomView?.room.roomId === s.roomId ? "text-gray-900"
                                                    : "text-gray-400")} />
                                    </span>

                                    <div className="flex-1 flex justify-between items-center opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity min-w-0 pr-1">
                                        {editingId === s.id && editingWhere === 'sidebar' ? (
                                            <RenameInput
                                                value={editName}
                                                onChange={setEditName}
                                                onCommit={submitRename}
                                                onCancel={() => setEditingId(null)}
                                            />
                                        ) : (
                                            <span className={cn("truncate text-sm transition-colors",
                                                s.closed ? "text-gray-400 line-through"
                                                    : roomView?.room.roomId === s.roomId ? "font-medium text-gray-900"
                                                        : "text-gray-600")}>
                                                {s.title}
                                            </span>
                                        )}
                                        <div className="flex items-center gap-1.5 shrink-0 pl-2">
                                            {s.invited ? (
                                                /* The door. A count would promise a room the
                                                   person is not in yet; the badge says what the
                                                   click will actually open. */
                                                <span className="text-[10px] px-1.5 py-0.5 rounded-full border bg-amber-50 text-amber-700 border-amber-200 dark:bg-[#292114] dark:text-amber-400 dark:border-[#564529]">
                                                    {tMain('roomInviteBadge')}
                                                </span>
                                            ) : (
                                            <span className="text-[10px] text-gray-400 tabular-nums">
                                                {s.members ?? 0}
                                                {(s.unread || 0) > 0 ? ` · ${s.unread}` : ''}
                                            </span>
                                            )}
                                            {/* Where a conversation has a bin, a room has a key.
                                                It is not the same act: a chat is DELETED, a room is
                                                CLOSED - it stays readable forever and only stops
                                                accepting writes, so the icon has to promise
                                                revoked access rather than removal. */}
                                            {/* The same pair a conversation has, doing the room's
                                                version of each: the pencil renames it, the bin ENDS
                                                it. Ending is not deleting - the transcript stays
                                                readable forever - but it is the act a person reaches
                                                for in that spot, and giving it a different icon made
                                                them hunt for it. */}
                                            {!s.closed && !s.invited && (
                                                <div className="flex items-center gap-1.5 opacity-0 group-hover/item:opacity-100 max-md:opacity-100 transition-opacity">
                                                    <Edit2 size={12} className="text-gray-400 hover:text-gray-900"
                                                        onClick={(e) => { e.stopPropagation(); startEditing(s, 'sidebar'); }} />
                                                    <Trash2 size={12} className="text-gray-400 hover:text-red-600"
                                                        onClick={(e) => { e.stopPropagation(); setRoomToClose(s); }} />
                                                </div>
                                            )}
                                        </div>
                                    </div>
                                </div>
                            ) : (
                                <div key={s.id} data-session-id={s.id} onClick={() => { setDrawerOpen(false); handleSessionSwitch(s.id); }}
                                    className={cn("flex items-center gap-3 p-2 pl-3.5 max-md:min-h-[44px] rounded-lg cursor-pointer group/item relative", currentSessionId === s.id && !roomView ? 'bg-transparent' : 'hover:bg-gray-100')}>

                                    {/* Active Indicator (Dot) — only while the sidebar is expanded, so the
                                        collapsed rail keeps the active bubble aligned with the inactive ones
                                        (the active state is still conveyed by the darker icon colour). */}
                                    {currentSessionId === s.id && !roomView && (
                                        <div className="absolute left-1 top-1/2 -translate-y-1/2 w-1 h-1 bg-black rounded-full opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity" />
                                    )}

                                    {/* Unread message indicator — shown when agent sent a message while session was not open */}
                                    {unreadSessions.has(s.id) && currentSessionId !== s.id && (
                                        <div className="absolute right-2 top-1/2 -translate-y-1/2 w-2 h-2 bg-red-500 rounded-full animate-pulse" />
                                    )}

                                    {(s as Session).source === 'thinking' ? (
                                        <span title="Thinking mode">
                                            <Brain size={16} className={cn("shrink-0", currentSessionId === s.id && !roomView ? "text-gray-900" : "text-gray-400")} />
                                        </span>
                                    ) : (
                                        <MessageSquare size={16} className={cn("shrink-0", currentSessionId === s.id && !roomView ? "text-gray-900" : "text-gray-400")} />
                                    )}

                                    <div className="flex-1 flex justify-between items-center opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity min-w-0 pr-1">
                                        {editingId === s.id && editingWhere === 'sidebar' ? (
                                            <RenameInput
                                                value={editName}
                                                onChange={setEditName}
                                                onCommit={submitRename}
                                                onCancel={() => setEditingId(null)}
                                            />
                                        ) : (
                                            <span className={cn("truncate text-sm transition-colors", currentSessionId === s.id && !roomView ? "font-medium text-gray-900" : "text-gray-600")}>
                                                {chatLabel(s.title)}
                                            </span>
                                        )}

                                        {/* Action Icons (Hover Only) */}
                                        <div className="flex items-center gap-1.5 opacity-0 group-hover/item:opacity-100 max-md:opacity-100 transition-opacity">
                                            {!(editingId && editingWhere === 'sidebar') && (
                                                <>
                                                    <Edit2 size={12} className="text-gray-400 hover:text-gray-900" onClick={(e) => { e.stopPropagation(); startEditing(s, 'sidebar'); }} />
                                                    <Trash2 size={12} className="text-gray-400 hover:text-red-600" onClick={(e) => {
                                                        e.stopPropagation();
                                                        const isThinking = (s as { source?: string }).source === 'thinking';
                                                        // An empty chat still goes without a dialog - asking about it is
                                                        // friction with no decision behind it, and "new chat, never used"
                                                        // is the one people delete most. What changed is WHO decides it
                                                        // is empty. This row cannot: its message count is a cached number
                                                        // that no chat turn refreshes, and its attachment list exists
                                                        // only for chats this browser has opened, so an unopened chat
                                                        // full of documents looked as empty as a new one. The server
                                                        // answers session_delete_result, and the dialog opens from there.
                                                        performChatDelete({ id: s.id, isThinking, archive: false });
                                                    }} />
                                                </>
                                            )}
                                        </div>
                                    </div>
                                </div>
                            ))}
                            <div className="h-28 shrink-0" aria-hidden />
                        </div>
                        {/* Fade: white fade (instead of gray), so the last visible chat fades out */}
                        <div
                            className="absolute bottom-0 left-0 right-0 h-28 pointer-events-none"
                            style={{
                                zIndex: 50,
                                background: 'linear-gradient(to top, rgb(var(--chat-fog)) 0%, rgb(var(--chat-fog) / 0.92) 35%, rgb(var(--chat-fog) / 0.5) 65%, transparent 100%)',
                            }}
                        />
                    </div>

                    {/* Status Footer: Automation, Notifications, Settings (Connection-Indikator im Main-Bereich links) */}
                    <div className="shrink-0 p-3 mt-auto mb-2 flex flex-col gap-1 w-full overflow-hidden">

                        <div
                            onClick={() => {
                                setIsAutomationPopupOpen(true);
                                ws?.send(JSON.stringify({ type: 'get_automations' }));
                                // If calendar is connected, ensure "Daily calendar check" exists so it appears in the list
                                fetch(`${getApiBase()}/api/calendar/ensure-daily-check-automation`, { method: 'POST', credentials: 'include' })
                                    .then((r) => r.json())
                                    .then((data) => { if (data?.ok && ws?.readyState === WebSocket.OPEN) ws?.send(JSON.stringify({ type: 'get_automations' })); })
                                    .catch(() => { });
                            }}
                            className="flex items-center gap-3 p-2 rounded-xl cursor-pointer hover:bg-gray-100 text-gray-500 hover:text-gray-900 group/automation transition-colors justify-start"
                            title={tNav('calendar')}
                        >
                            <div className="w-6 flex justify-center shrink-0">
                                <Calendar size={20} />
                            </div>
                            <span className="overflow-hidden opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity duration-200 font-medium whitespace-nowrap text-sm">{tNav('calendar')}</span>
                        </div>

                        <div
                            onClick={() => setIsInboxOpen(true)}
                            className="flex items-center gap-3 p-2 rounded-xl cursor-pointer hover:bg-gray-100 text-gray-500 hover:text-gray-900 group/inbox transition-colors justify-start"
                            title={tNav('inbox')}
                            data-agent-hint="nav-inbox"
                        >
                            <div className="w-6 flex justify-center shrink-0 relative">
                                <Inbox size={20} />
                                {inboxSummary.waits > 0 ? (
                                    <span className="absolute -top-1.5 -right-2 min-w-[16px] h-4 px-1 rounded-full bg-amber-500 text-white text-[10px] font-semibold grid place-items-center border-2 border-white leading-none">{inboxSummary.waits > 99 ? '99+' : inboxSummary.waits}</span>
                                ) : inboxSummary.unread > 0 ? (
                                    <span className="absolute -top-0.5 -right-0.5 w-2.5 h-2.5 bg-red-500 rounded-full border-2 border-white" />
                                ) : null}
                            </div>
                            <span className="overflow-hidden opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity duration-200 font-medium whitespace-nowrap text-sm">{tNav('inbox')}</span>
                        </div>

                        {currentUser?.role === 'admin' && (
                        <div
                            onClick={() => setIsNotificationsOpen(true)}
                            className="flex items-center gap-3 p-2 rounded-xl cursor-pointer hover:bg-gray-100 text-gray-500 hover:text-gray-900 group/notifications transition-colors justify-start"
                            title={tNav('notifications')}
                        >
                            <div className="w-6 flex justify-center shrink-0 relative">
                                <ScrollText size={20} />
                                {(chainAlert || securityUnseen) && (
                                    <span className="absolute -top-0.5 -right-0.5 w-2.5 h-2.5 bg-red-500 rounded-full border-2 border-white animate-pulse" />
                                )}
                            </div>
                            <span className="overflow-hidden opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity duration-200 font-medium whitespace-nowrap text-sm">{tNav('notifications')}</span>
                        </div>
                        )}

                        <div
                            onClick={() => {
                                setSettingsInitialTab(null);
                                setIsSettingsOpen(true);
                                // Fetch tools, workflows, and automations when opening settings
                                ws?.send(JSON.stringify({ type: 'get_tools' }));
                                ws?.send(JSON.stringify({ type: 'get_workflows' }));
                                ws?.send(JSON.stringify({ type: 'get_trusted_sources' }));
                                ws?.send(JSON.stringify({ type: 'get_automations' }));
                                // If calendar is connected, ensure "Daily calendar check" automation exists, then refresh list
                                fetch(`${getApiBase()}/api/calendar/ensure-daily-check-automation`, { method: 'POST', credentials: 'include' })
                                    .then((r) => r.json())
                                    .then((data) => { if (data?.ok && ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'get_automations' })); })
                                    .catch(() => { });
                            }}
                            className="flex items-center gap-3 p-2 rounded-xl cursor-pointer hover:bg-gray-100 text-gray-500 hover:text-gray-900 group/settings transition-colors justify-start"
                            title={tNav('settings')}
                            data-agent-hint="nav-settings"
                        >
                            <div className="w-6 flex justify-center shrink-0">
                                <Settings size={20} />
                            </div>
                            <span className="overflow-hidden opacity-0 group-hover:opacity-100 group-data-[editing=true]:opacity-100 max-md:opacity-100 transition-opacity duration-200 font-medium whitespace-nowrap text-sm">Settings</span>
                        </div>
                    </div>
                </aside>
                </div>

                {/* No row gap any more: with a panel open, the 5px divider between the
                    columns IS the whole spacing (a gap-4 on both sides of it added 37px
                    of dead air between chat and window - measured on screen). */}
                <div className="flex-1 flex overflow-hidden pr-[5px] transition-all duration-300 ease-out">
                    <div className="flex-1 flex flex-col relative bg-white overflow-hidden">
                        {/* The chat header. It IS the h-16 band the globe used to borrow: the
                            aside and this column are siblings of one flex row and start at the
                            same y, so this element and the sidebar's logo header are the same
                            height, and the chat name, the logo and the rail land on one optical
                            line. IN FLOW, not an overlay: the scroller below is flex-1 inside an
                            overflow-hidden column, so it simply gets 64px less height and every
                            scroll site in this file keeps working untouched - they all measure the
                            scroller, none of them the viewport. No border and the column's own
                            background: the separation is the fade below, not an edge. Hidden below
                            md, where the app's own top bar carries the name instead. */}
                        <div className="shrink-0 h-16 flex items-center gap-3 pl-6 pr-[12px] bg-white relative z-20 max-md:hidden">
                            {/* A room open: its identity stands here, where the conversation's
                                name stands, and the rail keeps its end of the row. The band's
                                height does not change for it - the same 64px the logo and the
                                rail already share - so the room's three lines (name, kind and
                                role, mission) are set tight inside it. */}
                            {roomView ? (
                                <RoomIdentity room={roomView.room} connected={isConnected}
                                    invitedNote={roomInvitedNote} appRoomLine={appRoomWords?.line}
                                    onMembers={() => { setRoomPanelTab('members'); setRoomMembersOpen(true); }}
                                    membersTitle={tMain('roomMembersTitle')} />
                            ) : (
                            <div className="min-w-0 flex-1">
                                {editingId === currentSessionId && editingWhere === 'header' ? (
                                    <RenameInput
                                        value={editName}
                                        onChange={setEditName}
                                        onCommit={submitRename}
                                        onCancel={() => setEditingId(null)}
                                        className="max-w-[28rem] text-sm"
                                    />
                                ) : currentChatTitle ? (
                                    // Clicking the name renames it, through the sidebar's own lane:
                                    // the same editingId, the same submitRename, the same command.
                                    <button
                                        type="button"
                                        onClick={() => {
                                            const s = sessions.find(x => x.id === currentSessionId);
                                            if (s) startEditing(s, 'header');
                                        }}
                                        title={tMain('chatHeaderRename')}
                                        className="max-w-full truncate text-sm font-medium text-gray-800 hover:text-gray-900 rounded px-1 -ml-1 hover:bg-gray-100 transition-colors"
                                    >
                                        {currentChatTitle}
                                    </button>
                                ) : null}
                            </div>
                            )}
                            {/* The rail, turned. It ran top to bottom on the column's right edge and
                                now runs left to right at the end of this header, read in the same
                                order: the browser globe, the picked specialists, the plus that adds
                                one. Every seat is one RAIL_STEP cell with its glyph centred, so
                                centre to centre is the same 33px for every pair whatever the glyph's
                                own size is, and the two hand-nudged right offsets the shared edge
                                needed are gone. The group is right-aligned and grows leftward, which
                                makes the plus a target that stays put instead of sliding as picks
                                arrive. */}
                            <div className="flex items-center shrink-0">
                                {/* The colours are one pair, not two: the folding palette maps
                                    gray-400 to a quiet mid tone on both themes, and gray-700 folds
                                    DARKER on light while it folds LIGHTER on dark, which is exactly
                                    the hover direction wanted on each theme. */}
                                <button
                                    type="button"
                                    onClick={toggleBrowserWindow}
                                    disabled={browserWindowBusy}
                                    aria-pressed={browserWindowOpen}
                                    aria-label={tMain('browserWindowAria')}
                                    title={browserWindowBusy
                                        ? tMain('browserWindowBusy')
                                        : browserWindowOpen ? tMain('closeBrowserWindow') : tMain('openBrowserWindow')}
                                    style={{ width: RAIL_STEP }}
                                    className={cn(
                                        "h-16 flex items-center justify-center shrink-0 transition-[color,transform] duration-150",
                                        // Open wears the hover state permanently, so the active mark
                                        // speaks the language the hover already taught: one step
                                        // brighter and larger.
                                        browserWindowBusy
                                            ? "text-gray-300 cursor-default"
                                            : browserWindowOpen
                                                ? "text-gray-900 scale-110"
                                                : "text-gray-400 hover:text-gray-700 hover:scale-110"
                                    )}
                                >
                                    <Globe size={20} />
                                </button>
                                {/* The hotbar itself: the picked specialists, between the globe and
                                    the plus. Clicking one opens THAT specialist's window, running or
                                    not, and clicking it again closes it - the same move the window's
                                    own close makes. */}
                                {visibleHotbarPicks.map((kind) => {
                                    const Icon = SUBAGENT_TRADE_ICON[kind];
                                    const cap = kind.charAt(0).toUpperCase() + kind.slice(1);
                                    const label = tMain(`subAgent${cap}Name` as never) as string;
                                    return (
                                        <button
                                            key={kind}
                                            type="button"
                                            onClick={() => toggleSubAgentWindow(kind)}
                                            aria-pressed={subAgentState.isOpen && subAgentState.agentKind === kind}
                                            aria-label={label}
                                            title={label}
                                            style={{ width: RAIL_STEP }}
                                            className={cn(
                                                "h-16 flex items-center justify-center shrink-0",
                                                "transition-[color,transform] duration-150",
                                                // Open wears the hover state permanently - the globe's
                                                // own rule, so the rail speaks one language: whichever
                                                // window is showing is the bright mark, the rest stay
                                                // quiet.
                                                subAgentState.isOpen && subAgentState.agentKind === kind
                                                    ? "text-gray-900 scale-110"
                                                    : "text-gray-400 hover:text-gray-700 hover:scale-110"
                                            )}
                                        >
                                            {/* 16px, the size the chat rows on the other side of the
                                                window already use, so a glyph means the same thing at
                                                the same size wherever it stands. The globe keeps 20:
                                                it is the rail's one primary mark. */}
                                            <Icon size={16} strokeWidth={2} />
                                        </button>
                                    );
                                })}
                                {/* Sub-agent palette opener: the last seat, deliberately one step
                                    quieter than the globe (smaller glyph, paler resting tone) so the
                                    rail keeps ONE primary mark. */}
                                <button
                                    type="button"
                                    onClick={() => setSubAgentPaletteOpen(true)}
                                    aria-haspopup="dialog"
                                    aria-expanded={subAgentPaletteOpen}
                                    aria-label={tMain('subAgentPaletteAria')}
                                    title={tMain('openSubAgentPalette')}
                                    style={{ width: RAIL_STEP }}
                                    className={cn(
                                        "h-16 flex items-center justify-center shrink-0",
                                        "transition-[color,transform] duration-150",
                                        subAgentPaletteOpen
                                            ? "text-gray-900 scale-110"
                                            : "text-gray-400 opacity-60 hover:text-gray-700 hover:opacity-100 hover:scale-110"
                                    )}
                                >
                                    <Plus size={16} strokeWidth={2.25} />
                                </button>
                            </div>
                        </div>
                        {/* Prompt navigator: one dash per recent prompt on the right edge,
                            hover opens the list, a click jumps to that message. Desktop only
                            (max-md:hidden) - on a touch screen a rail under the thumb eats the
                            scroll gesture, see MOBILE_UI.md. */}
                        {(() => {
                            // Addressed through filteredMessages, never through `messages`: a
                            // prompt the chat filters out (a thinking-mode preamble) has no
                            // bubble, so a row for it would be a dead target.
                            const trueIdxOf = new Map(messages.map((m, i) => [m, i] as const));
                            // Every user message, empty ones included: this is the same turn
                            // count visibleMessages cuts by, and the two must agree.
                            const turnIdxs = filteredMessages
                                .map((m, i) => (m.role === 'user' ? i : -1))
                                .filter(i => i >= 0);
                            const prompts = turnIdxs
                                .map((filtIdx, turnPos) => ({ m: filteredMessages[filtIdx], turnPos, trueIdx: trueIdxOf.get(filteredMessages[filtIdx]) ?? -1 }))
                                .filter(p => p.trueIdx >= 0 && String(p.m.content ?? '').trim());
                            if (prompts.length === 0) return null;
                            const MAX_DASHES = 9;
                            const displayed = prompts.slice(-MAX_DASHES);
                            const jump = (turnPos: number, trueIdx: number) => {
                                // A jump the person asked for ends a return hold: the rail sits
                                // outside the column, so its click is no touch of the scroller,
                                // and the hold would pull the view back to where it came back.
                                endReturnHold();
                                // Widen the virtual window first when this turn is not rendered.
                                // The window is cut by TURNS, not by messages: visibleMessages
                                // keeps the last MSG_TURNS + msgOffset user prompts, so what is
                                // needed here is a turn count. The arithmetic this replaces
                                // treated MSG_TURNS as a message count and revealed the entire
                                // history on most clicks.
                                const needed = turnIdxs.length - MSG_TURNS - turnPos;
                                if (needed > msgOffset) {
                                    // The bubble exists only after React has committed the wider
                                    // window, so the jump is parked for the effect that watches it.
                                    pendingJumpRef.current = trueIdx;
                                    setMsgOffset(needed);
                                    return;
                                }
                                scrollChatToMessage(trueIdx);
                            };
                            return (
                                // Outer wrapper is the hover target, wide enough to bridge the
                                // dashes and the gap to the popup.
                                <div className="group/promptnav absolute right-0 top-1/2 -translate-y-1/2 z-20 flex flex-row-reverse items-center max-md:hidden">
                                    {/* Dashes, always visible, on the right edge */}
                                    <div className="flex flex-col gap-3 items-end px-2 py-3">
                                        {displayed.map((p) => (
                                            <div
                                                key={p.trueIdx}
                                                className="w-[5px] h-[5px] rounded-full bg-gray-300 group-hover/promptnav:bg-gray-500 transition-colors duration-150"
                                            />
                                        ))}
                                    </div>
                                    {/* Popup, on hover; flex-col-reverse keeps the scroll at the bottom (newest last) */}
                                    <div className="opacity-0 pointer-events-none group-hover/promptnav:opacity-100 group-hover/promptnav:pointer-events-auto transition-opacity duration-150 mr-2">
                                        <div className="w-64 max-h-72 overflow-y-auto bg-white border border-gray-200 rounded-2xl shadow-xl flex flex-col-reverse">
                                            {[...prompts].reverse().map((p) => (
                                                <button
                                                    key={p.trueIdx}
                                                    type="button"
                                                    onClick={() => jump(p.turnPos, p.trueIdx)}
                                                    className="text-left px-4 py-3 text-xs text-gray-600 hover:bg-gray-50 hover:text-gray-900 truncate shrink-0 border-t border-gray-100 first:border-0 transition-colors duration-100"
                                                    title={String(p.m.content ?? '')}
                                                >
                                                    {String(p.m.content ?? '')}
                                                </button>
                                            ))}
                                        </div>
                                    </div>
                                </div>
                            );
                        })()}
                        {/* Text dissolves before it reaches the header instead of sliding under a
                            hard edge. The same four stops as the sidebar list's fade, flipped: the
                            tuned curve is what reads as fading to nothing, where a two-stop ramp
                            reads as a bar with a soft edge. A SIBLING of the scroller, never a
                            child, or it would scroll away with the content. Its endpoint is
                            --chat-fog, the surface tone this column and the sidebar share, so a
                            hardcoded white cannot glow across the top of a dark column. Painted for
                            a room too, now that the room's identity stands in the band above and
                            its transcript scrolls under this edge like a conversation's; not over
                            an empty chat or an empty room, where nothing is scrolling. */}
                        {(roomView ? roomView.messages.length > 0 : messages.length > 0) && (
                            <div
                                className="absolute top-16 left-0 right-0 h-10 pointer-events-none z-10 max-md:hidden"
                                style={{
                                    background: 'linear-gradient(to bottom, rgb(var(--chat-fog)) 0%, rgb(var(--chat-fog) / 0.92) 35%, rgb(var(--chat-fog) / 0.5) 65%, transparent 100%)',
                                }}
                            />
                        )}
                        <div className={cn("vaf-chat-col flex-1 overflow-y-auto p-6 max-md:p-3", voiceCallActive && "voice-call-hide-avatars")} ref={containerRef}>
                            {/* The conversation slides up to make room for the vote panel and
                                back down when it goes - a transition on the padding, so the
                                messages move with the panel instead of being hidden behind it.
                                Padding and not height: this column is what scrolls, and its
                                bottom is the only thing the docked composer overlaps. */}
                            <div className={cn(messagesAreaWidthClass,
                                "space-y-2 transition-[padding] duration-300 ease-out",
                                // The fade's own band, reserved so the first message can scroll
                                // clear of it instead of sitting permanently half erased. Not
                                // below md: there is no header band there, a room's sticky line
                                // starts the column itself.
                                "pt-10 max-md:pt-0")}
                                style={{ paddingBottom: `${128 + dockHeight}px` }}>
                                {/* An agent room, rendered INSIDE the ordinary chat area. The chat's own
                                    frame stays exactly as it is - sidebar, header, composer - and only
                                    the placing of the content changes, because a room differs from a
                                    conversation in one way only: it has several speakers. Two earlier
                                    attempts got this wrong by building a surface of their own, first a
                                    narrow dialog and then a full-screen layer that covered the sidebar. */}
                                {roomView ? (!roomView.room.invited ? (<>
                                    <RoomConversation view={roomView} onMembers={() => { setRoomPanelTab('members'); setRoomMembersOpen(true); }}
                                        appRoom={appRoomWords}
                                        closedNote={tMain('roomClosedNote')}
                                        membersTitle={tMain('roomMembersTitle')}
                                        timeFormat={userTimeFormat}
                                        onOpenWorker={() => { subAgentUserClosedRef.current = false; setSubAgentState(prev => ({ ...prev, isOpen: true })); }}
                                        liveWorker={roomLiveWorker}
                                        connected={isConnected}
                                        onReact={roomView.room.me && !roomView.room.closed && !appRoomWords ? (frameId, emoji) => {
                                            sendRoomWrite('react', roomView.room.roomId,
                                                { type: 'room_react', reply_to: frameId, emoji });
                                        } : undefined}
                                        pending={appRoomWords
                                            ? (appRoomSending.busy ? [{ key: 1, text: appRoomSending.text }] : [])
                                            : pendingRoomSays.filter(p => p.roomId === roomView.room.roomId)}
                                        pendingNote={tMain('roomSending')}
                                        recentSends={recentRoomSendsRef.current} />
                                    {/* The Veyllo App room: the drafts waiting in its two sessions (the
                                        person's chat and the app agent's requests) wait here, where the
                                        Veyllo App and its answers say they do. */}
                                    {appRoomWords && (
                                        /* The cards in the room's text column: the room has no
                                           avatar gutter of the chat's width, so the card's spacer
                                           goes and its inset is the room's (avatar 32 + gap 12). */
                                        <div data-app-room-drafts className="[&_.vaf-msg-row>div>div:first-child]:hidden [&_.vaf-msg-row>div>div:last-child]:pl-11 [&_.vaf-msg-row>div]:max-w-full">
                                        <UnplacedDrafts rows={appRoomDrafts} apiBase={getApiBase()}
                                            onChanged={() => { appRoomChatDrafts.reload(); appRoomAskDrafts.reload(); }}
                                            formatTime={draftTime} />
                                        </div>
                                    )}
                                </>) : (
                                    /* Invited, not in: the door where the transcript would be. */
                                    <RoomInvitationGate room={roomView.room} t={tMain} busy={roomInviteBusy}
                                        connected={isConnected} onAnswer={answerRoomInvite}
                                        onMembers={() => { setRoomPanelTab('members'); setRoomMembersOpen(true); }}
                                        membersTitle={tMain('roomMembersTitle')} />
                                )) : roomOpening ? (
                                    <LoadingIllusion kind="room" label={roomOpening.name} />
                                ) : (<>
                                {/* Reconnecting banner — shown when WebSocket is disconnected or reconnecting */}
                                {!isConnected && messages.length > 0 && (
                                    <div className="sticky top-0 z-10 flex items-center justify-center gap-2 py-2 px-4 mb-2 rounded-lg bg-yellow-500/10 border border-yellow-500/30 text-yellow-400 text-sm">
                                        <svg className="animate-spin h-3.5 w-3.5 shrink-0" viewBox="0 0 24 24" fill="none"><circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"/><path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8z"/></svg>
                                        <span>Verbindung wird wiederhergestellt…</span>
                                    </div>
                                )}
                                {/* Chat history is being fetched and nothing is cached yet → the
                                    skeleton of the conversation that is coming, not a blank area */}
                                {historyLoading && messages.length === 0 && (
                                    <LoadingIllusion kind="chat" />
                                )}
                                {/* Sub-Agent banner removed; reopen via tool cards or system log */}
                                {/* Empty state welcome is shown in the centered input block below */}

                                {/* Load earlier messages banner */}
                                {hiddenCount > 0 && (
                                    <button
                                        onClick={() => setMsgOffset(o => o + MSG_TURNS)}
                                        className="w-full py-2 px-4 mb-2 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-gray-400 hover:text-gray-200 transition-colors"
                                    >
                                        ↑ {hiddenCount} earlier message{hiddenCount !== 1 ? 's' : ''} — click to load more
                                    </button>
                                )}

                                {(() => {
                                    // Index of the most recent assistant message — only that one gets the avatar
                                    const lastBotTrueIndex = (() => {
                                        for (let k = messages.length - 1; k >= 0; k--) {
                                            if (messages[k].role === 'assistant') return k;
                                        }
                                        return -1;
                                    })();
                                    // Group each turn's tool rows under that turn's assistant, so they render as ONE
                                    // collapsible actions-timeline (thinking first, then the tools) instead of loose
                                    // rows. A "turn" is the span between user messages and is AGENTIC: it can hold
                                    // several assistant messages (think → tool → think → tool → … → answer). All of a
                                    // turn's thinking blocks + tools become ONE timeline, anchored on the turn's FIRST
                                    // assistant (stable while the turn streams, so nothing remounts), with the FINAL
                                    // answer rendered below. SAFE FALLBACK: a turn is grouped only if it has ≥1 tool and
                                    // no non-final assistant carries visible answer text (else we'd hide content) — any
                                    // other turn keeps today's per-row rendering.
                                    // bodyLead: the texts of earlier rounds that are answers too (an answer
                                    // the pending-task auto-continue followed), shown in the answer bubble
                                    // ahead of answerMsg's text (bodyAndSay).
                                    type TurnTl = { actions: { kind: 'think' | 'tool' | 'say'; msg: typeof visibleMessages[number] }[]; answerMsg: typeof visibleMessages[number]; bodyLead: string[] };
                                    const turnTimeline = new Map<number, TurnTl>(); // key: visibleMessages idx of the turn's first assistant (anchor)
                                    const consumedVmIdx = new Set<number>();        // tools + non-anchor assistants shown inside a timeline
                                    (() => {
                                        const vm = visibleMessages;
                                        const ans = (m: typeof vm[number]) => stripToolCallsJSON(parseContent(m.content).answer).trim();
                                        // A bubble nobody asked for (a nudge, a thinking note, an automation result)
                                        // arrives through `agent_message_append`, whose contract is "its own new bubble,
                                        // never merged" - it carries a `kind` and belongs to NO turn. It must stay out of
                                        // the grouping entirely: a turn is the span between user messages, so an
                                        // unanswered proactive message otherwise falls into the preceding agentic turn,
                                        // becomes its LAST assistant - and therefore the answer bubble - while the reply
                                        // the user had already read is folded away as a 'say' step in the collapsed rail.
                                        const isStandalone = (m: typeof vm[number]) => m.role === 'assistant' && !!m.kind;
                                        const flush = (s: number, e: number) => {
                                            const assistants: number[] = [];
                                            let toolCount = 0;
                                            for (let k = s; k < e; k++) {
                                                if (isStandalone(vm[k])) continue;
                                                if (vm[k].role === 'assistant') assistants.push(k);
                                                else if (vm[k].role === 'tool') toolCount++;
                                            }
                                            if (toolCount < 1 || assistants.length < 1) return;
                                            const anchor = assistants[0];
                                            const answerIdx = assistants[assistants.length - 1];
                                            // Intermediate assistant text — a conversational line BETWEEN tool calls (e.g.
                                            // "Lass mich nochmal genauer nachschauen.") — is rendered as a first-class 'say'
                                            // rail step, NOT a reason to abandon grouping. Only the FINAL assistant's answer
                                            // (answerIdx) becomes the answer bubble below; every earlier assistant's visible
                                            // text becomes a 'say' step in order, alongside its 'think' if present.
                                            // Which texts are the answer and which are 'say' steps: a turn shown
                                            // per generation round keeps an earlier round that answered in the
                                            // body (turnRounds.ts, bodyAndSay); without round fields every
                                            // earlier text is a 'say' step, as before.
                                            const split = bodyAndSay(
                                                assistants.map(k => ({ text: ans(vm[k]), roundAnswer: vm[k].roundAnswer })),
                                                assistants.length - 1);
                                            const sayIdx = new Set(split.say.map(p => assistants[p]));
                                            const actions: TurnTl['actions'] = [];
                                            for (let k = s; k < e; k++) {
                                                if (isStandalone(vm[k])) continue;
                                                if (vm[k].role === 'assistant') {
                                                    if ((parseContent(vm[k].content).thought ?? '').trim() !== '') actions.push({ kind: 'think', msg: vm[k] });
                                                    if (sayIdx.has(k)) actions.push({ kind: 'say', msg: vm[k] });
                                                } else if (vm[k].role === 'tool') {
                                                    actions.push({ kind: 'tool', msg: vm[k] });
                                                }
                                            }
                                            turnTimeline.set(anchor, { actions, answerMsg: vm[answerIdx],
                                                bodyLead: split.bodyLead.map(p => ans(vm[assistants[p]])) });
                                            for (let k = s; k < e; k++) {
                                                if (isStandalone(vm[k])) continue;   // renders as its own row, never inside the rail
                                                if (k !== anchor && (vm[k].role === 'tool' || vm[k].role === 'assistant')) consumedVmIdx.add(k);
                                            }
                                        };
                                        let segStart = 0;
                                        for (let k = 0; k < vm.length; k++) {
                                            if (vm[k].role === 'user' && k > segStart) { flush(segStart, k); segStart = k; }
                                        }
                                        flush(segStart, vm.length);
                                    })();
                                    return visibleMessages.map((msg, i) => {
                                        const trueIndex = messages.indexOf(msg);
                                        const prevMsg = i > 0 ? visibleMessages[i - 1] : null;
                                        // Day separators must compare only messages that actually RENDER.
                                        // System items render as null bubbles (see below), but a live system
                                        // step spliced into an older turn carries Date.now() - comparing
                                        // against it painted phantom "day ended / continued" pairs around an
                                        // invisible row (live incident 2026-07-22). Skip system rows on both
                                        // sides of the comparison.
                                        let prevRendered: (typeof visibleMessages)[number] | null = null;
                                        for (let p = i - 1; p >= 0; p--) {
                                            if (visibleMessages[p].role !== 'system') { prevRendered = visibleMessages[p]; break; }
                                        }
                                        const showDaySeparator = msg.role !== 'system' && prevRendered !== null && !isSameDay(prevRendered.timestamp, msg.timestamp);
                                        return (
                                            <Fragment key={trueIndex}>
                                                {showDaySeparator && prevRendered !== null && <DaySeparator endDate={prevRendered.timestamp} startDate={msg.timestamp} />}
                                                {/* Message content */}
                                                {(() => {
                                                    // Skip duplicate consecutive assistant messages (same visible answer) to avoid duplicated thinking + error text
                                                    if (msg.role === 'assistant' && prevMsg?.role === 'assistant') {
                                                        const prevAnswer = parseContent(prevMsg.content).answer.trim();
                                                        const currAnswer = parseContent(msg.content).answer.trim();
                                                        if (prevAnswer && currAnswer && prevAnswer === currAnswer) return null;
                                                    }
                                                    // Wake / system-activity message (e.g. a fired timer): render like an AGENT
                                                    // chat row — a timer-icon avatar (in the agent-avatar slot) + a speech bubble,
                                                    // but with an amber border (the same accent as the Action tag). Not a plain
                                                    // user/bot bubble. Sent as role="user" so it still creates a bubble boundary;
                                                    // matched here by kind, or by the lane's own prefix when reloaded: a fired
                                                    // timer ("⏰ Timer fired") or a finished background command ("⚙ Background
                                                    // command finished", vaf/core/processes.py). The prefix counts only for a
                                                    // message with no kind: a stored wake has none, while a message another
                                                    // agent wrote (kind "app_agent") is never drawn as a wake, whatever it says.
                                                    const _wakeContent = String(msg.content ?? '');
                                                    const _isProcessWake = msg.kind === 'process' || (!msg.kind && _wakeContent.startsWith('⚙ Background command finished'));
                                                    // A draft the person sent wakes the chat that stopped at it
                                                    // (vaf/core/outbound_hold.py); its first line names the addressee.
                                                    const _isDraftWake = msg.kind === 'draft' || (!msg.kind && _wakeContent.startsWith(DRAFT_WAKE_PREFIX));
                                                    // The user confirmed on the phone what a request of the Veyllo App's
                                                    // agent had parked (vaf/core/app_link/confirmations.py); its first line
                                                    // names what ran.
                                                    const _isConfirmWake = msg.kind === 'confirm' || (!msg.kind && _wakeContent.startsWith(CONFIRM_WAKE_PREFIX));
                                                    const _isWake = _isConfirmWake || _isProcessWake || _isDraftWake || msg.kind === 'timer' || (!msg.kind && _wakeContent.startsWith('⏰ Timer fired'));
                                                    if (_isWake) {
                                                        // Show only the user's note (timer) or the one-line outcome (process),
                                                        // not the internal "Act on it…" / "Continue with…" framing.
                                                        const _noteMatch = (_isProcessWake || _isDraftWake || _isConfirmWake) ? null : _wakeContent.match(/your note:\s*"([\s\S]*?)"/);
                                                        const _draftLine = _wakeContent.split('\n')[0];
                                                        const _wakeText = _isConfirmWake
                                                            ? (_draftLine.startsWith(CONFIRM_WAKE_PREFIX) ? _draftLine.slice(CONFIRM_WAKE_PREFIX.length) : _draftLine).trim()
                                                            : _isDraftWake
                                                            ? (_draftLine.startsWith(DRAFT_WAKE_PREFIX) ? _draftLine.slice(DRAFT_WAKE_PREFIX.length) : _draftLine).trim()
                                                            : _isProcessWake
                                                            ? _wakeContent.split('\n')[0].replace(/^⚙\s*/, '').trim()
                                                            : (_noteMatch ? _noteMatch[1] : _wakeContent.replace(/^⏰\s*/, '')).trim();
                                                        const WakeIcon = _isConfirmWake ? ShieldCheck : _isDraftWake ? Send : _isProcessWake ? Terminal : AlarmClock;
                                                        // Two states: ACTIVE (E) while the agent is still handling the timer — real (dark) agent
                                                        // avatar + amber clock BADGE + amber bubble ("look here"); DONE (J) once it has replied —
                                                        // neutral dim avatar, neutral bubble, amber only in the "TIMER" label (quietly marked,
                                                        // like a normal agent message).
                                                        const _afterWake = messages.slice(trueIndex + 1);
                                                        const _wakeDone = _afterWake.some(m => m.role === 'user')
                                                            || (_afterWake.some(m => m.role === 'assistant' && String(m.content ?? '').trim().length > 0) && !isGenerating);
                                                        return (
                                                            <div className={"flex gap-4 pt-4 vaf-msg-row"}>
                                                                <div className="w-full max-w-[85%] flex gap-4 items-start">
                                                                    {/* Avatar: the real agent avatar. ACTIVE → dark + amber clock badge; DONE → dim + no badge. */}
                                                                    <div className="relative shrink-0">
                                                                        <AgentAvatar mode="idle" dim={_wakeDone} />
                                                                        {!_wakeDone && (
                                                                            <span className="absolute -right-1.5 -bottom-1.5 flex h-[18px] w-[18px] items-center justify-center rounded-full border-2 border-white bg-amber-500 text-white shadow-sm">
                                                                                <WakeIcon className="h-2.5 w-2.5" />
                                                                            </span>
                                                                        )}
                                                                    </div>
                                                                    {/* Bubble + timestamp. ACTIVE → amber bubble; DONE → neutral bubble (amber stays only in the TIMER label). */}
                                                                    <div className="flex flex-col items-start min-w-0">
                                                                        <div className={cn(
                                                                            "rounded-2xl rounded-tl-none border px-5 py-3 text-[15px] leading-relaxed shadow-sm",
                                                                            _wakeDone ? "border-gray-200 bg-gray-50 text-gray-700" : "border-amber-300 bg-amber-50 text-amber-800"
                                                                        )}>
                                                                            <div className="mb-1 flex items-center gap-1.5 text-amber-500">
                                                                                <WakeIcon className="h-3.5 w-3.5" />
                                                                                <span className="text-[11px] font-semibold uppercase tracking-wide">{_isConfirmWake ? tMain('wakeConfirm') : _isDraftWake ? tMain('wakeDraft') : _isProcessWake ? tMain('wakeProcess') : tMain('wakeTimer')}</span>
                                                                            </div>
                                                                            <div className="chat-markdown"><ChatMarkdown>{_wakeText}</ChatMarkdown></div>
                                                                        </div>
                                                                        <div className="w-full mt-0.5 text-left">
                                                                            <span className="text-[10px] text-gray-400" title={new Date(msg.timestamp).toLocaleString('en-US', userTimeFormat ? { hour12: userTimeFormat === '12h' } : undefined)}>{formatMessageTime(msg.timestamp, userTimeFormat)}</span>
                                                                        </div>
                                                                    </div>
                                                                </div>
                                                            </div>
                                                        );
                                                    }
                                                    // System/Router/Step messages are NOT rendered as rows. The live setup/plan
                                                    // indicator (SetupLine, below the list) shows the current step in ONE stable,
                                                    // continuously-animating line; the full trace stays in the logs/terminal.
                                                    if (msg.role === 'system') return null;

                                                    // Consumed into its turn's grouped actions-timeline (a tool, or a non-anchor
                                                    // assistant whose thinking is shown in the rail) → don't render the loose row.
                                                    if (consumedVmIdx.has(i)) return null;

                                                    // API empty error: show as system log (no bot bubble) for consistency
                                                    const apiEmptyErrorText = 'API returned empty responses repeatedly. Please try again.';
                                                    const isApiEmptyError = msg.role === 'assistant' && msg.content && (
                                                        msg.content.includes(apiEmptyErrorText) ||
                                                        msg.content.replace(/^\[Error\]\s*/i, '').trim() === apiEmptyErrorText
                                                    );
                                                    if (isApiEmptyError) {
                                                        const prevWasSystemApiErr = i > 0 && visibleMessages[i - 1].role === 'system';
                                                        return (
                                                            <div key={`system-${trueIndex}`} className={cn("flex justify-center", prevWasSystemApiErr ? "pt-0" : "pt-4")}>
                                                                <SystemStep message={`System: ${apiEmptyErrorText}`} />
                                                            </div>
                                                        );
                                                    }

                                                    // Render Tool Messages (same width as ThinkingDetails / assistant bubble content)
                                                    if (msg.role === 'tool') {
                                                        const toolLower = (msg.toolName || '').toLowerCase();
                                                        const isSubAgentTool = /(?:^|[^a-z])(librarian|research|document|coding|browser)_agent(?:$|[^a-z])/.test(toolLower);
                                                        const prevWasSystem = i > 0 && visibleMessages[i - 1].role === 'system';
                                                        return (
                                                            <div className={cn("flex vaf-msg-row", trueIndex >= snapshotLenRef.current && "animate-in fade-in slide-in-from-bottom-2 duration-300", prevWasSystem ? "pt-0" : "pt-4")}>
                                                                <div className="w-full max-w-[85%] flex gap-4">
                                                                    <div className="w-9 shrink-0" aria-hidden />
                                                                    <div className="flex-1 min-w-0">
                                                                        <div className={cn("max-w-[95%] rounded-lg transition-[outline] duration-150", stopHovered && msg.toolStatus === 'running' ? "outline outline-2 outline-red-400/60" : "")}>
                                                                            <ToolMessage
                                                                                key={`tool-${trueIndex}`}
                                                                                id={msg.toolId || `tool-${trueIndex}`}
                                                                                name={msg.toolName || tMain('toolNameUnknown')}
                                                                                status={msg.toolStatus || 'completed'}
                                                                                result={msg.content}
                                                                                args={msg.toolArgs}
                                                                                startTime={msg.toolStartTime}
                                                                                endTime={msg.toolEndTime}
                                                                                onToggleScroll={preserveChatScroll}
                                                                                onToggle={isSubAgentTool ? (nextExpanded) => {
                                                                                    if (nextExpanded) {
                                                                                        openSubAgentWindow(true);
                                                                                    } else {
                                                                                        closeSubAgentWindow(true);
                                                                                    }
                                                                                } : undefined}
                                                                            />
                                                                        </div>
                                                                        {/* A draft this call parked, when its turn has no actions
                                                                            rail: right under the tool window, in its column. */}
                                                                        <TurnDrafts rows={draftsOfTools([msg])} indent={false}
                                                                            apiBase={getApiBase()} onChanged={chatDrafts.reload} formatTime={draftTime} />
                                                                    </div>
                                                                </div>
                                                            </div>
                                                        );
                                                    }

                                                    // Render Workflow Messages
                                                    if (msg.role === 'workflow') {
                                                        return (
                                                            <div key={`workflow-${trueIndex}`} className={"flex gap-4 pt-4 vaf-msg-row"}>
                                                                <div className={cn(
                                                                    "flex gap-4 max-w-[85%] w-full items-start rounded-xl transition-all duration-300",
                                                                    stopHovered && isWorkflowRunning && trueIndex === messages.length - 1
                                                                        ? "outline outline-2 outline-red-400/60 shadow-[0_0_12px_4px_rgba(239,68,68,0.15)]"
                                                                        : ""
                                                                )}>
                                                                    <AgentAvatar />
                                                                    <WorkflowChatElement
                                                                        workflowId={msg.workflowId || ""}
                                                                        name={msg.workflowName || "Workflow"}
                                                                        initialSteps={msg.initialSteps}
                                                                    />
                                                                </div>
                                                            </div>
                                                        );
                                                    }

                                                    const isBot = msg.role === 'assistant';
                                                    // Agentic turns group into ONE timeline anchored on the turn's FIRST assistant; the
                                                    // visible ANSWER + Action then come from the turn's FINAL assistant (answerMsg), while
                                                    // each step's thinking is shown per-dot in the rail. Non-grouped reads from itself.
                                                    const turnTl = isBot ? turnTimeline.get(i) : undefined;
                                                    const hasTimeline = !!turnTl;
                                                    const answerMsg = turnTl ? turnTl.answerMsg : msg;
                                                    const parsedSelf = parseContent(msg.content);
                                                    const parsedAns = hasTimeline ? parseContent(answerMsg.content) : parsedSelf;
                                                    // Chips of the WHOLE turn, not just the anchor's. A grouped turn renders
                                                    // one bubble but owns several assistant messages, and only the anchor is
                                                    // drawn - a file bound to the turn's final answer (the correct binding)
                                                    // was therefore dropped from the DOM entirely.
                                                    const turnChips = (() => {
                                                        if (!isBot) return [];
                                                        const owners = hasTimeline
                                                            ? [msg, ...turnTl!.actions.map(a => a.msg), answerMsg]
                                                            : [msg];
                                                        const seen = new Set<string>();
                                                        return owners.flatMap(o => o.downloadFiles || [])
                                                            .filter(f => !seen.has(f.path) && seen.add(f.path));
                                                    })();
                                                    const thought = parsedSelf.thought;
                                                    // An earlier round that answered stands in the body too, ahead of
                                                    // the last round's text (bodyLead; empty for every other turn).
                                                    const answer = hasTimeline && turnTl!.bodyLead.length > 0
                                                        ? [...turnTl!.bodyLead, parsedAns.answer].filter(t => t.trim() !== '').join('\n\n')
                                                        : parsedAns.answer;
                                                    const action = parsedAns.action;
                                                    const isThinkingComplete = parsedSelf.isThinkingComplete;
                                                    const isActionComplete = parsedAns.isActionComplete;
                                                    // Use trueIndex (position in full messages array) — visibleMessages may be a subset.
                                                    // For a grouped turn the answer streams into answerMsg (the turn's last assistant).
                                                    const answerTrueIndex = hasTimeline ? messages.indexOf(answerMsg) : trueIndex;
                                                    const isLastMessage = answerTrueIndex === messages.length - 1;
                                                    // Simple: thinking is done when the </think> tag is found (isThinkingComplete)
                                                    // For non-last messages, always treat as complete
                                                    const thinkingDone = trueIndex !== messages.length - 1 || isThinkingComplete;
                                                    const actionDone = !isLastMessage || isActionComplete;
                                                    // For user messages: don't show attachment content in bubble (strip --- FILE: ... --- blocks); keep chips from msg.files or parsed from content after reload
                                                    const attachmentStripped = !isBot ? stripAttachmentBlocks(msg.content) : null;
                                                    const displayAnswer = !isBot && attachmentStripped ? attachmentStripped.text : answer;
                                                    const displayFiles = !isBot && (msg.files?.length ? msg.files : (attachmentStripped?.fileNames.length ? attachmentStripped.fileNames.map(name => ({ name, mimeType: '' })) : undefined));

                                                    // A question the agent asked ended its turn (vaf/tools/ask_user.py): the
                                                    // answer ends in the options as a numbered list, which the buttons under
                                                    // the answer replace here (AskChoices).
                                                    const turnAsks = isBot && turnTl ? asksOf(turnTl.actions.filter(a => a.kind === 'tool').map(a => a.msg)) : [];
                                                    // Filter out tool_calls JSON from bot answers. A turn that stopped at a
                                                    // draft ends with one fixed sentence (vaf/core/outbound_hold.py); it
                                                    // shows as nothing, because the draft's card is that turn's answer.
                                                    const cleanAnswer = isBot ? (isDraftTurnEnd(answer) ? '' : withoutOptions(stripToolCallsJSON(answer), turnAsks)) : answer;
                                                    // Add top margin if following a system step
                                                    const prevWasSystem = i > 0 && visibleMessages[i - 1].role === 'system';
                                                    // Only show the speech bubble when there is visible content (avoid empty bubbles)
                                                    const hasBubbleContent = !isBot
                                                        ? !!(displayAnswer || (displayFiles && displayFiles.length > 0))
                                                        : !!((cleanAnswer && cleanAnswer.trim() !== '') || parseWorkflowAsync(answer));
                                                    // When there is nothing to show (no bubble, no thinking), don't render the row at all (no avatar, no timestamp, no empty space)
                                                    const hasVisibleContent = isBot
                                                        // grouped anchor always renders (it owns the turn's timeline); otherwise keep visible
                                                        // when there's a think tag at all (even after reload when thought may be empty)
                                                        ? (hasTimeline || hasBubbleContent || !!(thought && thought.trim() !== '') || !!(action && action.trim() !== '') || msg.content.includes('<think>'))
                                                        : hasBubbleContent;
                                                    if (!hasVisibleContent) return null;

                                                    // ── Per-turn actions-timeline (anchor = first assistant). Build the ordered rail items
                                                    //    (each step's thinking + each tool) + the collapse state. hasTimeline / answerMsg are
                                                    //    computed above; non-grouped messages keep the plain inline rendering.
                                                    const isLatestBot = isBot && (hasTimeline ? answerTrueIndex === lastBotTrueIndex : trueIndex === lastBotTrueIndex);
                                                    const liveThinking = hasTimeline
                                                        ? (answerMsg.content.includes('<think>') && !parsedAns.isThinkingComplete)
                                                        : (msg.content.includes('<think>') && !isThinkingComplete);
                                                    // Per-bubble override for proactive background messages: a thinking-run message
                                                    // plays `idea` ("found the solution"); a nudge ("are you there?") plays a rotating
                                                    // away scene (stable per bubble via its timestamp). Applies whether or not the row is
                                                    // latest — it dims via botAvatarDim like any other past bubble.
                                                    const kindAvatar: AvatarMode | null =
                                                        msg.kind === 'thinking' ? 'idea'
                                                            : msg.kind === 'nudge' ? awayModeFor(msg.timestamp)
                                                                : null;
                                                    const botAvatarMode: AvatarMode = kindAvatar ?? ((isLatestBot && !loading)
                                                        // delegate has TOP priority: while a sub-agent runs it stays stable, so tool-outcome
                                                        // flashes (agentReaction) can't interrupt it and make the sub-agent re-spawn mid-run.
                                                        // a tool with its own scene wins (incl. browser_agent → globe); other sub-agents → delegate.
                                                        ? (activeToolMode ? activeToolMode
                                                            : isSubAgentRunning ? 'delegate'
                                                            : agentReaction ? agentReaction
                                                            : gateRequest ? 'permission'
                                                            : !isGenerating ? 'idle'
                                                            : liveThinking ? 'thinking'
                                                            : 'talking')
                                                        : 'idle');
                                                    const botAvatarDim = !(isLatestBot && !loading);
                                                    // Expanded while the latest turn is still running; collapses only when generation
                                                    // ENDS (so an intermediate answer line mid-turn no longer folds the rail while the
                                                    // agent is still working) and for all history — a manual click overrides either way.
                                                    // A FINISHED turn must stay collapsed while a NEW prompt is pending, so it does not
                                                    // briefly re-expand on send: detect a `user` message that comes AFTER the latest bot
                                                    // turn (the just-sent prompt). During a live run no user message follows the latest
                                                    // bot output, so the running turn — and its thinking block, which lives inside this
                                                    // timeline — stay expanded for the whole run. We scan for a user message past
                                                    // lastBotTrueIndex rather than checking the literal tail role: on send a status/system
                                                    // message can be appended AFTER the user prompt, so the tail is not reliably `user`.
                                                    const userPromptPending = messages.some((m, i) => i > lastBotTrueIndex && m.role === 'user');
                                                    const timelineNaturalExpanded = isLatestBot && isGenerating && !userPromptPending;
                                                    const tlManual = timelineExpand.get(msg.timestamp);
                                                    const timelineExpanded = tlManual !== undefined ? tlManual : timelineNaturalExpanded;
                                                    // Check pictures (purpose "check") are not attachments: in their step while
                                                    // the timeline is open, one sideways strip for the turn while it is folded
                                                    // (or when no step on screen took them). Every other chip stays a chip.
                                                    const shotSplit = splitTurnFiles(
                                                        turnChips,
                                                        hasTimeline ? stepToolIds(turnTl!.actions) : [],
                                                        hasTimeline && timelineExpanded,
                                                    );
                                                    const timelineActions: TimelineAction[] = hasTimeline ? turnTl!.actions.map((act) => {
                                                        const m = act.msg;
                                                        const mIdx = messages.indexOf(m);
                                                        if (act.kind === 'think') {
                                                            const pc = parseContent(m.content);
                                                            const tdone = mIdx !== messages.length - 1 || pc.isThinkingComplete;
                                                            return {
                                                                key: `tl-think-${mIdx}`,
                                                                kind: 'think' as const,
                                                                state: (tdone ? 'done' : 'pending') as TimelineAction['state'],
                                                                node: <ThinkingDetails thought={pc.thought ?? ''} isComplete={tdone} durationKey={m.timestamp} />,
                                                            };
                                                        }
                                                        if (act.kind === 'say') {
                                                            // Intermediate spoken line (between tool calls). Reuse the bot markdown
                                                            // renderer in a lighter card than the final answer bubble so it reads as
                                                            // an in-flight aside, not the turn's conclusion. Always 'done' (already
                                                            // emitted) so it never steals the avatar's active dot from a running tool.
                                                            const sayText = stripToolCallsJSON(parseContent(m.content).answer);
                                                            return {
                                                                key: `tl-say-${mIdx}`,
                                                                kind: 'say' as const,
                                                                state: 'done' as TimelineAction['state'],
                                                                node: (
                                                                    <div className="max-w-[95%] rounded-2xl rounded-tl-none border border-gray-200 bg-white px-4 py-2 text-[14px] leading-relaxed text-gray-700 shadow-sm">
                                                                        <div className="chat-markdown"><ChatMarkdown>{sayText}</ChatMarkdown></div>
                                                                    </div>
                                                                ),
                                                            };
                                                        }
                                                        const tln = (m.toolName || '').toLowerCase();
                                                        const isSub = /(?:^|[^a-z])(librarian|research|document|coding|browser)_agent(?:$|[^a-z])/.test(tln);
                                                        const st = m.toolStatus || 'completed';
                                                        return {
                                                            key: `tl-tool-${mIdx}`,
                                                            kind: 'tool' as const,
                                                            state: (st === 'running' ? 'pending' : (st === 'error' || st === 'unknown') ? 'error' : 'done') as TimelineAction['state'],
                                                            node: (
                                                                <div className={cn("max-w-[95%] rounded-lg transition-[outline] duration-150", stopHovered && m.toolStatus === 'running' ? "outline outline-2 outline-red-400/60" : "")}>
                                                                    <ToolMessage
                                                                        id={m.toolId || `tool-${mIdx}`}
                                                                        name={m.toolName || tMain('toolNameUnknown')}
                                                                        status={m.toolStatus || 'completed'}
                                                                        result={m.content}
                                                                        args={m.toolArgs}
                                                                        startTime={m.toolStartTime}
                                                                        endTime={m.toolEndTime}
                                                                        onToggleScroll={preserveChatScroll}
                                                                        onToggle={isSub ? (nextExpanded: boolean) => { if (nextExpanded) openSubAgentWindow(true); else closeSubAgentWindow(true); } : undefined}
                                                                    />
                                                                    {stepShots(shotSplit.byStep, m.toolId).length > 0 && (
                                                                        <div className="mt-1.5">
                                                                            <ShotStrip shots={stepShots(shotSplit.byStep, m.toolId)} onOpen={openImageInViewer} />
                                                                        </div>
                                                                    )}
                                                                </div>
                                                            ),
                                                        };
                                                    }) : [];

                                                    const bubbleContent = (
                                                        <>
                                                            {isBot && thought && !hasTimeline && <div className="mb-3"><ThinkingDetails thought={thought} isComplete={thinkingDone} durationKey={msg.timestamp} /></div>}

                                                            {isBot && action && <ActionDetails action={action} isComplete={actionDone} />}

                                                            {/* The turn's check pictures as one sideways strip, between the work and the answer */}
                                                            {isBot && shotSplit.strip.length > 0 && (
                                                                <div className="mb-2 w-full min-w-0">
                                                                    <ShotStrip shots={shotSplit.strip} onOpen={openImageInViewer}
                                                                        label={tMain('workShotsLabel', { count: shotSplit.strip.length })} />
                                                                </div>
                                                            )}

                                                            {/* Show answer bubble only when there is content (never show empty speech bubble) */}
                                                            {hasBubbleContent && (
                                                                <div className="flex flex-col gap-3 w-full">
                                                                    {isBot && parseWorkflowAsync(answer) ? (() => {
                                                                        const wf = parseWorkflowAsync(answer)!;
                                                                        return (
                                                                            <>
                                                                                <WorkflowChatElement
                                                                                    workflowId={wf.workflowId}
                                                                                    name={wf.name}
                                                                                    initialSteps={4}
                                                                                />
                                                                                {wf.rest ? (
                                                                                    <div className="relative group flex items-end">
                                                                                        <div className="px-5 py-3 rounded-2xl shadow-sm text-[15px] leading-relaxed bg-white text-gray-800 rounded-tl-none border border-transparent">
                                                                                            <div className="chat-markdown"><ChatMarkdown>{wf.rest}</ChatMarkdown></div>
                                                                                        </div>
                                                                                        <button
                                                                                            onClick={(e) => {
                                                                                                e.stopPropagation();
                                                                                                if (playingMessageId === trueIndex) handleStopSpeech();
                                                                                                else handleSpeak(trueIndex, wf.rest);
                                                                                            }}
                                                                                            className="ml-2 mb-1 p-1.5 rounded-full hover:bg-gray-100 text-gray-400 hover:text-gray-600 transition-all opacity-40 hover:opacity-100 data-[active=true]:opacity-100 shrink-0"
                                                                                            data-active={playingMessageId === trueIndex || loadingMessageId === trueIndex}
                                                                                            title={playingMessageId === trueIndex ? "Stop Speaking" : "Read Aloud"}
                                                                                        >
                                                                                            {loadingMessageId === trueIndex ? <Loader2 size={14} className="animate-spin" /> : playingMessageId === trueIndex ? (
                                                                                                <div className="relative"><Volume2 size={14} className="text-gray-600" /><span className="absolute -inset-1 rounded-full bg-gray-400/20 animate-ping" /></div>
                                                                                            ) : <Volume2 size={14} />}
                                                                                        </button>
                                                                                    </div>
                                                                                ) : null}
                                                                            </>
                                                                        );
                                                                    })() : (
                                                                        <div className="relative group flex items-end">
                                                                            <div className={cn("px-5 py-3 rounded-2xl shadow-sm text-[15px] leading-relaxed",
                                                                                isBot ? "bg-white text-gray-800 rounded-tl-none border border-transparent" : "bg-gray-800 dark:bg-[#242424] text-white rounded-tr-none",
                                                                                // Voice-call delegation: the voice agent (not the
                                                                                // user) wrote this - red ring + soft STATIC glow
                                                                                // (never an animated shadow, GPU-leak rule).
                                                                                !isBot && msg.kind === 'voice_delegation' && "border border-red-500/60 shadow-[0_0_10px_2px_rgba(239,68,68,0.22)]",
                                                                                // A request the agent of the user's Veyllo App
                                                                                // wrote (not the user): a sky ring + soft STATIC glow.
                                                                                !isBot && msg.kind === 'app_agent' && "border border-sky-500/70 shadow-[0_0_10px_2px_rgba(14,165,233,0.22)]")}>
                                                                                {!isBot && displayAnswer.length > 1169 ? (
                                                                                    <>
                                                                                        <div className="chat-markdown">
                                                                                            <ChatMarkdown dark>{expandedMsgs.has(trueIndex) ? displayAnswer : displayAnswer.slice(0, 1169) + '…'}</ChatMarkdown>
                                                                                        </div>
                                                                                        <button
                                                                                            onClick={() => toggleMsgExpanded(trueIndex)}
                                                                                            className="mt-2 text-xs text-gray-400 hover:text-white transition-colors"
                                                                                        >
                                                                                            {expandedMsgs.has(trueIndex) ? '▲ Show less' : `▼ Show more (${displayAnswer.length.toLocaleString()} chars)`}
                                                                                        </button>
                                                                                    </>
                                                                                ) : isBot && cleanAnswer.length > BOT_COLLAPSE_THRESHOLD && messages.slice(trueIndex + 1).some(m => m.role === 'user') && !expandedBotMsgs.has(msg.timestamp) ? (
                                                                                    <>
                                                                                        <div className="chat-markdown">
                                                                                            <ChatMarkdown>{cleanAnswer.slice(0, BOT_COLLAPSED_PREVIEW) + '…'}</ChatMarkdown>
                                                                                        </div>
                                                                                        <button
                                                                                            onClick={() => setExpandedBotMsgs(prev => new Set(prev).add(msg.timestamp))}
                                                                                            className="mt-1 text-xs text-gray-400 hover:text-gray-700 transition-colors"
                                                                                        >
                                                                                            ▼ Show full response ({cleanAnswer.length.toLocaleString()} chars)
                                                                                        </button>
                                                                                    </>
                                                                                ) : (
                                                                                    <div className="chat-markdown"><ChatMarkdown dark={!isBot}>{isBot ? cleanAnswer : displayAnswer}</ChatMarkdown></div>
                                                                                )}
                                                                            </div>
                                                                            {/* Read aloud lives with the other actions on this reply, under
                                                                                the bubble next to the time, not floating beside it. */}
                                                                        </div>
                                                                    )}
                                                                    {/* User message: inline image thumbnails */}
                                                                    {!isBot && msg.images && msg.images.length > 0 && (
                                                                        <div className="flex gap-2 flex-wrap mt-1 justify-end">
                                                                            {msg.images.map((img, idx) => (
                                                                                <ChatImage key={`${idx}:${img.url.length}`} src={img.url} alt={img.name} />
                                                                            ))}
                                                                        </div>
                                                                    )}
                                                                    {/* User message: show attachment chips below the bubble (from msg.files or parsed from content after reload) */}
                                                                    {!isBot && displayFiles && displayFiles.length > 0 && (
                                                                        <div className="flex gap-2 flex-wrap mt-1 justify-end">
                                                                            {displayFiles.map((f, idx) => (
                                                                                <div key={idx} className="flex items-center gap-1.5 bg-gray-100 rounded-lg px-2.5 py-1 text-xs text-gray-600">
                                                                                    <Paperclip size={12} className="shrink-0 text-gray-400" />
                                                                                    <span className="truncate max-w-[140px]">{f.name}</span>
                                                                                </div>
                                                                            ))}
                                                                        </div>
                                                                    )}
                                                                    {/* Code Viewer chip — shown on user messages where a file was open */}
                                                                    {!isBot && msg.codeViewerFile && (
                                                                        <div className="flex justify-end mt-1">
                                                                            <button
                                                                                onClick={() => { if (isHtmlFile(msg.codeViewerFile!.path)) { setHtmlViewerState({ isOpen: true, filePath: msg.codeViewerFile!.path, title: msg.codeViewerFile!.name }); } else { setCodeViewerState(prev => ({ ...prev, isOpen: true, filePath: msg.codeViewerFile!.path, title: msg.codeViewerFile!.name })); } setShowSubAgentPanel(true); }}
                                                                                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-violet-50 border border-violet-200 text-violet-700 text-[11px] font-medium hover:bg-violet-100 transition-colors"
                                                                                title={msg.codeViewerFile.path}
                                                                            >
                                                                                <svg xmlns="http://www.w3.org/2000/svg" className="w-3 h-3 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>
                                                                                <span className="font-mono">{msg.codeViewerFile.name}</span>
                                                                                <span className="text-violet-400 font-normal">.{msg.codeViewerFile.ext} · {msg.codeViewerFile.lineCount}L</span>
                                                                            </button>
                                                                        </div>
                                                                    )}

                                                                    {/* User message: indicator that Document Viewer had attachments when this was sent (only when viewer is closed) */}
                                                                    {!isBot && !documentViewerState.isOpen && msg.sidebarDocs && msg.sidebarDocs.length > 0 && (
                                                                        <div className="flex gap-1.5 flex-wrap mt-1 justify-end items-center">
                                                                            <span className="text-[10px] text-gray-400">{tMain('attachmentsShort')}:</span>
                                                                            {msg.sidebarDocs.slice(0, 3).map((name, idx) => (
                                                                                <span
                                                                                    key={idx}
                                                                                    className="inline-flex items-center gap-1 bg-gray-100/80 rounded px-2 py-0.5 text-[10px] text-gray-500 truncate max-w-[120px]"
                                                                                    title={name}
                                                                                >
                                                                                    {name.length > 10 ? `${name.slice(0, 10)}…` : name}
                                                                                </span>
                                                                            ))}
                                                                            {msg.sidebarDocs.length > 3 && (
                                                                                <span className="text-[10px] text-gray-400">+{msg.sidebarDocs.length - 3}</span>
                                                                            )}
                                                                        </div>
                                                                    )}
                                                                </div>
                                                            )}

                                                            {/* Subtle timestamp below the bubble (messenger style);
                                                                voice-call delegations carry a "voice agent" tag left
                                                                of the time so the sender is obvious, and so does a
                                                                request of the Veyllo App's agent. */}
                                                            {(msg.role === 'user' || msg.role === 'assistant') && (
                                                                <div className={cn("w-full mt-0.5", isBot ? "text-left" : "text-right")}>
                                                                    {!isBot && msg.kind === 'voice_delegation' && (
                                                                        <span className="text-[10px] font-medium text-red-500/80 mr-1.5">{tMain('voiceAgentTag')}</span>
                                                                    )}
                                                                    {!isBot && msg.kind === 'app_agent' && (
                                                                        <span className="text-[10px] font-medium text-sky-600 dark:text-sky-400 mr-1.5">{tMain('appAgentTag')}</span>
                                                                    )}
                                                                    <span className="text-[10px] text-gray-400" title={new Date(msg.timestamp).toLocaleString('en-US', userTimeFormat ? { hour12: userTimeFormat === '12h' } : undefined)}>{formatMessageTime(msg.timestamp, userTimeFormat)}</span>
                                                                    {/* Actions on the answer itself, next to its time. `cleanAnswer` is the
                                                                        source, never msg.content (that carries the thinking block and the
                                                                        tool-call JSON) and never the rendered DOM (a long past reply shows
                                                                        only a 300-char preview). Always visible at low opacity rather than
                                                                        hover-revealed: touch has no hover, and the speaker button beside the
                                                                        bubble already sets that precedent. */}
                                                                    {/* Not on a workflow bubble: its text is the internal
                                                                        [WORKFLOW_ASYNC:...] marker the card is rendered from,
                                                                        so saving or copying it would hand over an id, not an
                                                                        answer. */}
                                                                    {isBot && cleanAnswer.trim() !== '' && !parseWorkflowAsync(answer) && (
                                                                        <span className="inline-flex items-center gap-0.5 align-middle">
                                                                            <button
                                                                                onClick={(e) => {
                                                                                    e.stopPropagation();
                                                                                    if (playingMessageId === trueIndex) handleStopSpeech();
                                                                                    else handleSpeak(trueIndex, cleanAnswer);
                                                                                }}
                                                                                className="ml-1 p-1 max-md:p-2 rounded-full text-gray-400 opacity-40 transition-all hover:bg-gray-100 hover:text-gray-600 hover:opacity-100 data-[active=true]:opacity-100"
                                                                                data-active={playingMessageId === trueIndex || loadingMessageId === trueIndex}
                                                                                title={playingMessageId === trueIndex ? tMain('msgActionSpeakStop') : tMain('msgActionSpeak')}
                                                                                aria-label={playingMessageId === trueIndex ? tMain('msgActionSpeakStop') : tMain('msgActionSpeak')}
                                                                            >
                                                                                {loadingMessageId === trueIndex ? (
                                                                                    <Loader2 size={12} className="animate-spin" />
                                                                                ) : playingMessageId === trueIndex ? (
                                                                                    <span className="relative flex">
                                                                                        <Volume2 size={12} className="text-gray-600" />
                                                                                        <span className="absolute -inset-1 rounded-full bg-gray-400/20 animate-ping" />
                                                                                    </span>
                                                                                ) : (
                                                                                    <Volume2 size={12} />
                                                                                )}
                                                                            </button>
                                                                            <button
                                                                                onClick={() => downloadText(cleanAnswer, replyFileName(msg.timestamp))}
                                                                                className="p-1 max-md:p-2 rounded-full text-gray-400 opacity-40 transition-all hover:bg-gray-100 hover:text-gray-600 hover:opacity-100"
                                                                                title={tMain('msgActionDownload')}
                                                                                aria-label={tMain('msgActionDownload')}
                                                                            >
                                                                                <Download size={12} />
                                                                            </button>
                                                                            <button
                                                                                onClick={async () => {
                                                                                    if (!await copyText(cleanAnswer)) return;
                                                                                    setCopiedMsgTs(msg.timestamp);
                                                                                    setTimeout(() => setCopiedMsgTs(cur => (cur === msg.timestamp ? null : cur)), 1400);
                                                                                }}
                                                                                className="p-1 max-md:p-2 rounded-full text-gray-400 opacity-40 transition-all hover:bg-gray-100 hover:text-gray-600 hover:opacity-100"
                                                                                title={copiedMsgTs === msg.timestamp ? tMain('msgActionCopied') : tMain('msgActionCopy')}
                                                                                aria-label={tMain('msgActionCopy')}
                                                                            >
                                                                                {copiedMsgTs === msg.timestamp
                                                                                    ? <Check size={12} className="text-emerald-500" />
                                                                                    : <Copy size={12} />}
                                                                            </button>
                                                                            {/* Ask again: only on the NEWEST reply, and only while the chat is
                                                                                idle. Regenerating an older reply would silently discard every
                                                                                exchange after it, because those were written in the context of
                                                                                the answer being replaced.
                                                                                Never on a bubble the agent produced on its own (a timer, a
                                                                                nudge, a thinking note): no question was asked for it, so
                                                                                "ask it again" would rewind an earlier, unrelated exchange. */}
                                                                            {isLastMessage && !isGenerating && !msg.kind && messages.some(m => m.role === 'user') && (
                                                                                <button
                                                                                    onClick={() => {
                                                                                        if (regenArmed !== msg.timestamp) {
                                                                                            setRegenArmed(msg.timestamp);
                                                                                            setTimeout(() => setRegenArmed(cur => (cur === msg.timestamp ? null : cur)), 3000);
                                                                                            return;
                                                                                        }
                                                                                        setRegenArmed(null);
                                                                                        ws?.send(JSON.stringify({ type: 'regenerate_last_reply', sessionId: currentSessionId }));
                                                                                    }}
                                                                                    className={cn(
                                                                                        "p-1 max-md:p-2 rounded-full transition-all hover:bg-gray-100 hover:text-gray-600",
                                                                                        regenArmed === msg.timestamp
                                                                                            ? "text-amber-600 opacity-100"
                                                                                            : "text-gray-400 opacity-40 hover:opacity-100"
                                                                                    )}
                                                                                    title={regenArmed === msg.timestamp ? tMain('msgActionRegenerateConfirm') : tMain('msgActionRegenerate')}
                                                                                    aria-label={tMain('msgActionRegenerate')}
                                                                                >
                                                                                    <RotateCcw size={12} />
                                                                                </button>
                                                                            )}
                                                                            {isLastMessage && regenArmed === msg.timestamp && (
                                                                                <span className="text-[10px] text-amber-600">{tMain('msgActionRegenerateConfirm')}</span>
                                                                            )}
                                                                            {isLastMessage && regenNotice && (
                                                                                <span className="text-[10px] text-gray-400">{regenNotice}</span>
                                                                            )}
                                                                        </span>
                                                                    )}
                                                                </div>
                                                            )}
                                                            {/* Show status steps below the active message if streaming */}
                                                            {loading && isBot && i === visibleMessages.length - 1 && statusMessage && /[a-zA-Z0-9]/.test(statusMessage) && (
                                                                <span className="text-[10px] text-gray-400 mt-1 ml-1 animate-in fade-in">{statusMessage}</span>
                                                            )}
                                                            {/* File chips: html → HtmlViewer, code → CodeViewer, others → download */}
                                                            {isBot && shotSplit.files.length > 0 && (
                                                                <div className="mt-2 flex flex-wrap gap-2">
                                                                    {shotSplit.files.map((f, fi) => (
                                                                        isImageFile(f.path) ? (
                                                                            <button
                                                                                key={fi}
                                                                                onClick={() => openImageInViewer(f.path, f.name)}
                                                                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-emerald-200 bg-emerald-50 text-emerald-700 text-xs font-medium hover:bg-emerald-100 transition-colors"
                                                                            >
                                                                                <svg xmlns="http://www.w3.org/2000/svg" className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>
                                                                                {f.name}
                                                                            </button>
                                                                        ) : isSpreadsheetFile(f.path) ? (
                                                                            // A workbook opens in the spreadsheet viewer; the arrow beside
                                                                            // it still downloads with one click, as every binary chip does.
                                                                            <span key={fi} className="inline-flex items-stretch rounded-full border border-green-200 bg-green-50 text-green-700 text-xs font-medium overflow-hidden">
                                                                                <button
                                                                                    type="button"
                                                                                    onClick={() => openSpreadsheetViewer(f.path, f.name)}
                                                                                    title={tSheet('openChip')}
                                                                                    className="inline-flex items-center gap-1.5 pl-3 pr-2 py-1.5 hover:bg-green-100 transition-colors"
                                                                                >
                                                                                    <FileSpreadsheet className="w-3.5 h-3.5 shrink-0" />
                                                                                    {f.name}
                                                                                </button>
                                                                                <button
                                                                                    type="button"
                                                                                    onClick={() => safeDownloadFile(f.path, f.name)}
                                                                                    title={tSheet('downloadChip', { name: f.name })}
                                                                                    aria-label={tSheet('downloadChip', { name: f.name })}
                                                                                    className="inline-flex items-center px-2 border-l border-green-200 hover:bg-green-100 transition-colors"
                                                                                >
                                                                                    <Download className="w-3.5 h-3.5" />
                                                                                </button>
                                                                            </span>
                                                                        ) : isHtmlFile(f.path) ? (
                                                                            <button
                                                                                key={fi}
                                                                                onClick={() => { setHtmlViewerState({ isOpen: true, filePath: f.path, title: f.name }); setShowSubAgentPanel(true); }}
                                                                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-orange-200 bg-orange-50 text-orange-700 text-xs font-medium hover:bg-orange-100 transition-colors"
                                                                            >
                                                                                <svg xmlns="http://www.w3.org/2000/svg" className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><polyline points="10 9 9 9 8 9"/></svg>
                                                                                {f.name}
                                                                            </button>
                                                                        ) : (isCodeFile(f.path) || isTextFile(f.path) || !f.name.includes('.')) ? (
                                                                            // Code, text, AND extension-less files open in the in-app viewer
                                                                            // (it fetches + shows errors). Extension-less was the live
                                                                            // dead-end: it fell through to a raw navigation link.
                                                                            <button
                                                                                key={fi}
                                                                                onClick={() => { setCodeViewerState({ isOpen: true, filePath: f.path, title: f.name }); setShowSubAgentPanel(true); }}
                                                                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-violet-200 bg-violet-50 text-violet-700 text-xs font-medium hover:bg-violet-100 transition-colors"
                                                                            >
                                                                                <svg xmlns="http://www.w3.org/2000/svg" className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>
                                                                                {f.name}
                                                                            </button>
                                                                        ) : (
                                                                            // Binary/other: safe blob download (a 403 shows a toast, never
                                                                            // a full-window navigation to raw JSON).
                                                                            <button
                                                                                key={fi}
                                                                                onClick={() => safeDownloadFile(f.path, f.name)}
                                                                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-blue-200 bg-blue-50 text-blue-700 text-xs font-medium hover:bg-blue-100 transition-colors"
                                                                            >
                                                                                <svg xmlns="http://www.w3.org/2000/svg" className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
                                                                                {f.name}
                                                                            </button>
                                                                        )
                                                                    ))}
                                                                </div>
                                                            )}
                                                        </>
                                                    );

                                                    return (
                                                        <div key={`bubble-${trueIndex}`} data-role={msg.role} data-msg-idx={trueIndex} className={cn("flex gap-4 pt-4", trueIndex >= snapshotLenRef.current && "animate-in fade-in slide-in-from-bottom-2 duration-300", isBot ? "vaf-msg-row" : "justify-end", prevWasSystem ? "pt-2" : "pt-4")}>
                                                            {isBot ? (
                                                                hasTimeline ? (
                                                                    <div className={cn(
                                                                        "w-full max-w-[85%] max-md:max-w-full rounded-2xl transition-all duration-300",
                                                                        isLatestBot && stopHovered && isGenerating
                                                                            ? "outline outline-2 outline-red-400/60 shadow-[0_0_12px_4px_rgba(239,68,68,0.15)]"
                                                                            : ""
                                                                    )}>
                                                                        <TurnActionsTimeline
                                                                            actions={timelineActions}
                                                                            avatarMode={botAvatarMode}
                                                                            avatarDim={botAvatarDim}
                                                                            isLive={isLatestBot && isGenerating}
                                                                            expanded={timelineExpanded}
                                                                            onToggle={() => setTimelineExpand(prev => {
                                                                                const next = new Map(prev);
                                                                                next.set(msg.timestamp, !timelineExpanded);
                                                                                return next;
                                                                            })}
                                                                        >
                                                                            {bubbleContent}
                                                                            {/* The drafts this turn's tool calls parked, under its answer,
                                                                                lined up with its tool windows (HeldSendCard.tsx). */}
                                                                            <TurnDrafts rows={draftsOfTools(turnTl!.actions.filter(a => a.kind === 'tool').map(a => a.msg))}
                                                                                apiBase={getApiBase()} onChanged={chatDrafts.reload} formatTime={draftTime} />
                                                                            {/* The options of a question this turn asked: a click is the
                                                                                person's next message. The reply that follows the turn
                                                                                marks which one was picked. */}
                                                                            {turnAsks.length > 0 && (() => {
                                                                                // A person's reply, not a wake turn (a timer, a finished command, a
                                                                                // sent draft carry a kind): those do not answer the question.
                                                                                const replyMsg = messages.slice(answerTrueIndex + 1).find(m => m.role === 'user' && !m.kind);
                                                                                return (
                                                                                    <AskChoices asks={turnAsks} reply={replyMsg ? String(replyMsg.content ?? '') : null}
                                                                                        canPick={!isGenerating && !loading}
                                                                                        onPick={opt => { void sendMessage(undefined, opt); }} />
                                                                                );
                                                                            })()}
                                                                        </TurnActionsTimeline>
                                                                    </div>
                                                                ) : (
                                                                <div className="w-full max-w-[85%] max-md:max-w-full flex gap-4 max-md:gap-2">
                                                                    <AgentAvatar mode={botAvatarMode} dim={botAvatarDim} />
                                                                    <div className={cn(
                                                                        "flex flex-col flex-1 min-w-0 shrink-0 items-start w-full rounded-2xl transition-all duration-300",
                                                                        isLatestBot && stopHovered && isGenerating
                                                                            ? "outline outline-2 outline-red-400/60 shadow-[0_0_12px_4px_rgba(239,68,68,0.15)]"
                                                                            : ""
                                                                    )}>
                                                                        {bubbleContent}
                                                                    </div>
                                                                </div>
                                                                )
                                                            ) : (
                                                                <div className={cn("flex flex-col", "max-w-[75%] items-end shrink-0")}>
                                                                    {bubbleContent}
                                                                </div>
                                                            )}
                                                        </div>
                                                    );
                                                })()}
                                            </Fragment>
                                        );
                                    });
                                })()}

                                {/* Live setup/plan indicator — one stable element for the whole setup/routing
                                    phase (loops continuously, only the text updates; system rows are suppressed
                                    above). Shown while the latest message is a system step during an active turn. */}
                                {!historyLoading && (loading || isGenerating) && visibleMessages[visibleMessages.length - 1]?.role === 'system' && (
                                    <div className={"flex gap-4 pt-4 vaf-msg-row"}>
                                        <div className="w-full max-w-[85%]">
                                            <SetupLine message={String(visibleMessages[visibleMessages.length - 1].content ?? '')} />
                                        </div>
                                    </div>
                                )}

                                {loading && messages.length > 0 && !(
                                    // Hide loading bubble when a tool is actively running (tool card shows spinner)
                                    (messages[messages.length - 1].role === 'tool' &&
                                    messages[messages.length - 1].toolStatus === 'running') ||
                                    // Or when last message is a system step (RAG, Router, Final tools, etc.) – no redundant avatar + dots row
                                    messages[messages.length - 1].role === 'system'
                                ) && (
                                    <div className={"flex gap-4 pt-4 vaf-msg-row"}>
                                        <div className="w-full max-w-[85%] flex gap-4">
                                            <AgentAvatar mode="plan" />
                                            <div className="flex flex-col gap-1">
                                                {activeToolName ? (
                                                    // Tool just finished / between tools: show tool name with spinner
                                                    <div className="bg-gray-100 px-4 py-2 rounded-2xl rounded-tl-none flex items-center gap-2 text-xs text-gray-500">
                                                        <Loader2 size={12} className="animate-spin shrink-0" />
                                                        <span className="capitalize">{activeToolName}</span>
                                                    </div>
                                                ) : (
                                                    // Thinking / between calls: bouncing dots
                                                    <div className="bg-gray-100 px-4 py-2 rounded-2xl rounded-tl-none w-fit flex gap-1 animate-pulse">
                                                        <span className="w-1.5 h-1.5 bg-gray-400 rounded-full animate-bounce"></span>
                                                        <span className="w-1.5 h-1.5 bg-gray-400 rounded-full animate-bounce delay-75"></span>
                                                        <span className="w-1.5 h-1.5 bg-gray-400 rounded-full animate-bounce delay-150"></span>
                                                    </div>
                                                )}
                                                {chatWaitLine ? (
                                                    <span role="status" aria-live="polite" className="text-[10px] text-gray-400 ml-2">{chatWaitLine}</span>
                                                ) : (statusMessage && /[a-zA-Z0-9]/.test(statusMessage) && <span className="text-[10px] text-gray-400 ml-2">{statusMessage}</span>)}
                                            </div>
                                        </div>
                                    </div>
                                )}

                                {/* Active Tools Panel Removed (Now Inline) */}

                                {/* A waiting draft whose turn is not on screen (its tool result has not
                                    arrived yet, or the turn is outside the loaded history) takes the chat's
                                    last row, where the card in a turn would be. Every other draft sits under
                                    the turn that wrote it. The component renders NOTHING when nothing is
                                    unplaced, which is why there is no wrapper here: a wrapper would be an
                                    empty padded row at the end of every conversation. */}
                                <UnplacedDrafts rows={unplacedDrafts} apiBase={getApiBase()} onChanged={chatDrafts.reload} formatTime={draftTime} />

                                </>)}
                                {/* The bottom anchor the autoscroll aims at. OUTSIDE the
                                    branch on purpose: it used to live in the chat's half, so
                                    with a room open there was nothing to scroll to and the
                                    conversation ran off the bottom of the screen. */}
                                <div ref={scrollRef} />
                            </div>
                        </div>

                        <div
                            className={cn(
                                "absolute left-0 right-0 w-full z-40 transition-all duration-500 ease-out max-md:pointer-events-none",
                                // `messages` is the CHAT's array and a room never fills it, so an
                                // open room must pin the composer to the bottom itself - measured
                                // live: a fresh empty chat plus a click into a room floated the
                                // input (and the welcome hero below) mid-screen over the
                                // transcript.
                                // While a history or a room is on its way it stands at the bottom too,
                                // where the conversation will put it, instead of floating mid-screen
                                // over the placeholder and then sinking.
                                messages.length === 0 && !roomView && !historyLoading && !roomOpening
                                    ? "top-1/2 -translate-y-1/2 bottom-auto max-md:top-[38%]"
                                    : "top-auto bottom-0 translate-y-0"
                            )}
                        >
                            <div className="bg-gradient-to-t from-white via-white to-transparent pt-10 pb-8 px-6 max-md:px-3 max-md:pt-6 max-md:pb-[max(1.5rem,calc(var(--safe-bottom)+0.75rem))] max-md:[&>*]:pointer-events-auto">
                                {messages.length === 0 && !roomView && !historyLoading && !roomOpening && (
                                    <div className={cn(chatWidthClass, "mb-4 text-center")}>
                                        <div className="flex justify-center mb-8 max-md:mb-4 origin-center scale-[1.8] max-md:scale-[1.35]">
                                            <AgentAvatar mode="idle" />
                                        </div>
                                        <h2 className="text-xl font-bold text-gray-800">
                                            <TypingTitle text={welcomeText} />
                                        </h2>
                                        <p className="text-gray-400 mt-1 text-sm">{tMain('startConversationOrWorkflow')}</p>
                                    </div>
                                )}
                                {/* The open votes, docked here rather than in the transcript: this
                                    is where a person's eyes already are, and the panel travels with
                                    the composer instead of scrolling away from it. The conversation
                                    above makes room for it (the padding below) rather than being
                                    covered by it. */}
                                <div ref={dockRef}>
                                {/* The Veyllo App room: why a line to the agent in the Veyllo App
                                    cannot go (an older Veyllo App, the lane off, no device), or why
                                    the last one did not. Above the box, where the person looks
                                    before and after sending. Inside the dock, so the transcript's padding
                                    makes room for it and it never covers the last card. */}
                                {appRoomWords && (appRoomError || roomView?.room.appRoom?.reason) && (
                                    <div className={cn(chatWidthClass, "mb-2 flex items-center gap-2")}>
                                        <div className="w-9 shrink-0" aria-hidden="true" />
                                        <div role="status" data-app-room-notice
                                            className="flex-1 min-w-0 text-xs px-3 py-2 rounded-xl border border-amber-200 bg-amber-50 text-amber-800 dark:border-[#564529] dark:bg-[#292114] dark:text-amber-300">
                                            {appRoomRefusal(appRoomError || roomView?.room.appRoom?.reason || '')}
                                        </div>
                                    </div>
                                )}
                                {/* An agent room's write refused as too many in a minute (`room_rate`):
                                    the same words and the same place as the Veyllo App room's notice. */}
                                {roomView && !appRoomWords && roomRateNotice === roomView.room.roomId && (
                                    <div className={cn(chatWidthClass, "mb-2 flex items-center gap-2")}>
                                        <div className="w-9 shrink-0" aria-hidden="true" />
                                        <div role="status" data-room-rate-notice
                                            className="flex-1 min-w-0 text-xs px-3 py-2 rounded-xl border border-amber-200 bg-amber-50 text-amber-800 dark:border-[#564529] dark:bg-[#292114] dark:text-amber-300">
                                            {tMain('appRoomRateLimited')}
                                        </div>
                                    </div>
                                )}

                                    {voteDockOpen && (
                                        <RoomVoteDock votes={voteDock.votes} leaving={voteDock.leaving}
                                            widthClass={chatWidthClass}
                                            onVote={(voteId, choice) => {
                                                sendRoomWrite('vote', roomViewRef.current?.room?.roomId ?? '',
                                                    { type: 'cast_room_vote', vote_id: voteId, choice });
                                            }} />
                                    )}
                                    {roomView && (
                                        <RoomWorkDock tasks={roomView.room?.tasks ?? []}
                                            widthClass={chatWidthClass}
                                            onOpen={() => {
                                            // The strip is a summary; the list behind it
                                            // is where the rest of the answer lives.
                                            setRoomPanelTab('history');
                                            setRoomMembersOpen(true);
                                            setRoomHistoryLoading(true);
                                            ws?.send(JSON.stringify({
                                                type: 'room_task_history',
                                                room_id: roomView.room.roomId,
                                            }));
                                        }} />
                                    )}
                                </div>
                                {/* The suggestions popup moved INTO the input row (anchored above
                                    the box where the '/' or '@' is being typed) - it used to be
                                    fixed to the screen's center, which put it nowhere near the
                                    text it completes once a sidebar shifted the input. */}

                                {/* Memory Learning Banner */}
                                {memoryLearning && (
                                    <div className={cn(chatWidthClass, "mb-2 flex items-center gap-2")}>
                                        {/* Spacer mirroring the input's w-9 stop-button slot, so the banner is
                                            centered on the message box rather than flush-left under the row. */}
                                        <div className="w-9 shrink-0" aria-hidden="true" />
                                        <div className="flex-1 min-w-0 flex justify-center">
                                            <div className={cn(
                                                "flex items-center gap-2 px-4 py-2 rounded-xl border shadow-sm transition-all animate-in fade-in slide-in-from-bottom-2",
                                                memoryLearning.active
                                                    ? "bg-violet-50 border-violet-300 text-violet-700"
                                                    : "bg-green-50 border-green-300 text-green-700"
                                            )}>
                                                {memoryLearning.active ? (
                                                    <div className="w-4 h-4 border-2 border-violet-500 border-t-transparent rounded-full animate-spin" />
                                                ) : (
                                                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
                                                    </svg>
                                                )}
                                                <span className="text-sm font-medium">{memoryLearning.message}</span>
                                            </div>
                                        </div>
                                    </div>
                                )}

                                {/* Document Learning Banner — batch N of M with a determinate bar
                                    (model_download markup) + Cancel; driven by learn_state frames. */}
                                {learnState && (
                                    <div className={cn(chatWidthClass, "mb-2 flex items-center gap-2")}>
                                        <div className="w-9 shrink-0" aria-hidden="true" />
                                        <div className="flex-1 min-w-0 flex justify-center">
                                            <div className={cn(
                                                "flex items-center gap-3 px-4 py-2 rounded-xl border shadow-sm transition-all animate-in fade-in slide-in-from-bottom-2 max-w-full",
                                                learnState.phase === 'learning'
                                                    ? "bg-violet-50 border-violet-300 text-violet-700"
                                                    : learnState.phase === 'done'
                                                        ? "bg-green-50 border-green-300 text-green-700"
                                                        : "bg-amber-50 border-amber-300 text-amber-700"
                                            )}>
                                                {learnState.phase === 'learning' ? (
                                                    <div className="w-4 h-4 shrink-0 border-2 border-violet-500 border-t-transparent rounded-full animate-spin" />
                                                ) : learnState.phase === 'done' ? (
                                                    <svg className="w-4 h-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
                                                    </svg>
                                                ) : (
                                                    <svg className="w-4 h-4 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v3m0 4h.01M4.93 19h14.14c1.54 0 2.5-1.67 1.73-3L13.73 5c-.77-1.33-2.69-1.33-3.46 0L3.2 16c-.77 1.33.19 3 1.73 3z" />
                                                    </svg>
                                                )}
                                                <span className="text-sm font-medium min-w-0 truncate">
                                                    {learnState.phase === 'learning'
                                                        ? tMain('learningDocument', { name: learnState.docName, batch: learnState.batch + 1 > learnState.batchesTotal ? learnState.batchesTotal : learnState.batch + 1, total: learnState.batchesTotal })
                                                        : learnState.phase === 'done'
                                                            ? tMain('learningComplete', { name: learnState.docName })
                                                            : tMain('learningEnded', { name: learnState.docName, phase: learnState.phase })}
                                                </span>
                                                {learnState.phase === 'learning' && learnState.batchesTotal > 0 && (
                                                    <div className="w-28 shrink-0 h-1.5 rounded-full bg-violet-200 overflow-hidden">
                                                        <div className="h-full bg-violet-600 transition-all"
                                                             style={{ width: `${Math.min(100, Math.round((learnState.batch / learnState.batchesTotal) * 100))}%` }} />
                                                    </div>
                                                )}
                                                {learnState.phase === 'learning' && learnTaskIdRef.current && (
                                                    <button
                                                        type="button"
                                                        onClick={() => {
                                                            if (ws && learnTaskIdRef.current) {
                                                                ws.send(JSON.stringify({
                                                                    type: 'learn_document_cancel',
                                                                    sessionId: currentSessionId,
                                                                    taskId: learnTaskIdRef.current,
                                                                }));
                                                            }
                                                        }}
                                                        className="shrink-0 text-xs font-medium text-violet-500 hover:text-violet-800 underline"
                                                    >
                                                        {tMain('cancel')}
                                                    </button>
                                                )}
                                                {learnState.phase !== 'learning' && (
                                                    <button
                                                        type="button"
                                                        onClick={() => setLearnState(null)}
                                                        className="shrink-0 text-xs text-current/60 hover:text-current"
                                                        aria-label="Dismiss"
                                                    >
                                                        ✕
                                                    </button>
                                                )}
                                            </div>
                                        </div>
                                    </div>
                                )}

                                {/* Attachment Indexing Banner — same UI as the Memory Learning banner,
                                    shown while the LLM indexes attached documents for retrieval. */}
                                {activeAttachmentIndexStatus && (
                                    <div className={cn(chatWidthClass, "mb-2 flex items-center gap-2")}>
                                        <div className="w-9 shrink-0" aria-hidden="true" />
                                        <div className="flex-1 min-w-0 flex justify-center">
                                            <div className={cn(
                                                "flex items-center gap-2 px-4 py-2 rounded-xl border shadow-sm transition-all animate-in fade-in slide-in-from-bottom-2",
                                                activeAttachmentIndexStatus === 'indexing'
                                                    ? "bg-amber-50 border-amber-300 text-amber-700"
                                                    : activeAttachmentIndexStatus === 'error'
                                                        ? "bg-red-50 border-red-300 text-red-700"
                                                        : "bg-green-50 border-green-300 text-green-700"
                                            )}>
                                                {activeAttachmentIndexStatus === 'indexing' ? (
                                                    <div className="w-4 h-4 border-2 border-amber-500 border-t-transparent rounded-full animate-spin" />
                                                ) : activeAttachmentIndexStatus === 'error' ? (
                                                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                                                    </svg>
                                                ) : (
                                                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
                                                    </svg>
                                                )}
                                                <span className="text-sm font-medium">
                                                    {activeAttachmentIndexStatus === 'indexing'
                                                        ? tMain('indexingAttachments', { count: activeAttachmentIndexCount || 1 })
                                                        : activeAttachmentIndexStatus === 'error'
                                                            ? tMain('indexingError')
                                                            : tMain('indexingComplete')}
                                                </span>
                                            </div>
                                        </div>
                                    </div>
                                )}

                                {/* File chips are now rendered inside the assistant message bubble (see msg.downloadFiles above) */}

                                {/* Model download progress (visible when downloading, e.g. after closing Settings) */}
                                {downloadModelStatus?.status === 'downloading' && (
                                    <div className={cn(chatWidthClass, "mb-2 flex items-center gap-2")}>
                                        {/* spacer mirroring the input's w-9 stop-button slot, so the banner lines up with the message box */}
                                        <div className="w-9 shrink-0" aria-hidden="true" />
                                        <div className="flex-1 min-w-0 flex items-center gap-3 px-4 py-2.5 rounded-xl border border-gray-200 bg-white shadow-sm">
                                            <div className="flex-1 min-w-0">
                                                <div className="flex items-center justify-between text-xs text-gray-600 mb-1">
                                                    <span className="truncate">{downloadModelStatus.repo_id ? `Downloading ${downloadModelStatus.repo_id}` : 'Downloading model…'}</span>
                                                    {downloadModelStatus.speed_str && <span className="shrink-0 ml-2">{downloadModelStatus.speed_str}</span>}
                                                </div>
                                                <div className="h-1.5 bg-gray-100 rounded-full overflow-hidden">
                                                    <div
                                                        className="h-full bg-gray-900 rounded-full transition-[width] duration-300"
                                                        style={{ width: `${downloadModelStatus.progress_pct ?? 0}%` }}
                                                    />
                                                </div>
                                            </div>
                                            {/* A download this page did not start (the automatic one, a vLLM
                                                model) is the machine's: only an admin's Cancel ends it. */}
                                            {currentUser?.role === 'admin' && (
                                                <button
                                                    type="button"
                                                    onClick={cancelModelDownload}
                                                    className="text-xs font-medium text-red-600 hover:text-red-700 shrink-0"
                                                >
                                                    Cancel
                                                </button>
                                            )}
                                        </div>
                                    </div>
                                )}

                                {/* Maintenance banner (machine-level jobs, e.g. the memory re-embed
                                    migration). Same markup family as the model download banner; no
                                    cancel: the job is resumable and finishing it is the safe state. */}
                                {maintenanceStatus && (
                                    <div className={cn(chatWidthClass, "mb-2 flex items-center gap-2")}>
                                        <div className="w-9 shrink-0" aria-hidden="true" />
                                        <div className="flex-1 min-w-0 flex items-center gap-3 px-4 py-2.5 rounded-xl border border-gray-200 bg-white shadow-sm">
                                            <div className="flex-1 min-w-0">
                                                <div className="flex items-center justify-between text-xs text-gray-600 mb-1">
                                                    {/* Two lines on a phone: the engine switch's phase is a sentence. */}
                                                    <span className="truncate max-md:whitespace-normal">
                                                        {maintenanceStatus.kind === 'vllm_engine'
                                                            // The engine switch (local_engine.apply): its phase is a code.
                                                            ? (maintenanceStatus.error
                                                                ? tMain('maintenanceVllmFailed')
                                                                : maintenanceStatus.active
                                                                    ? tMain('maintenanceVllmTitle', {
                                                                        phase: tLocalEngine.has(`phase.${maintenanceStatus.phase}`)
                                                                            ? tLocalEngine(`phase.${maintenanceStatus.phase}`)
                                                                            : maintenanceStatus.phase,
                                                                    })
                                                                    : tMain('maintenanceVllmDone'))
                                                            : maintenanceStatus.error
                                                                ? tMain('maintenanceFailed')
                                                                : maintenanceStatus.active
                                                                    ? (maintenanceStatus.kind === 'memory_reembed'
                                                                        ? tMain('maintenanceReembedTitle')
                                                                        : tMain('maintenanceGenericTitle'))
                                                                    : tMain('maintenanceDone')}
                                                    </span>
                                                    {maintenanceStatus.total > 0 && (
                                                        <span className="shrink-0 ml-2">{maintenanceStatus.done}/{maintenanceStatus.total}</span>
                                                    )}
                                                </div>
                                                <div className="h-1.5 bg-gray-100 rounded-full overflow-hidden">
                                                    <div
                                                        className={cn(
                                                            "h-full rounded-full transition-[width] duration-300",
                                                            // dark: literal app-white — the token remap turns
                                                            // bg-gray-900/bg-white both dark, so the fill would
                                                            // vanish on the dark track.
                                                            maintenanceStatus.error ? "bg-red-600" : "bg-gray-900 dark:bg-[#ececec]"
                                                        )}
                                                        style={{ width: `${maintenanceStatus.active ? (maintenanceStatus.pct ?? 0) : 100}%` }}
                                                    />
                                                </div>
                                                {/* Why an engine switch stopped (its failure code), and for an
                                                    admin the way to the section that has the whole result. */}
                                                {maintenanceStatus.kind === 'vllm_engine' && maintenanceStatus.error && !maintenanceStatus.active && (
                                                    <div className="mt-1 flex items-start justify-between gap-3 text-xs">
                                                        <span className="text-red-600 min-w-0" data-banner-reason>
                                                            {tLocalEngine.has(`banner.${maintenanceStatus.error}`)
                                                                ? tLocalEngine(`banner.${maintenanceStatus.error}`)
                                                                : tLocalEngine('banner.failed')}
                                                        </span>
                                                        {currentUser?.role === 'admin' && (
                                                            <button
                                                                type="button"
                                                                onClick={() => { setSettingsInitialTab('ai'); setIsSettingsOpen(true); }}
                                                                className="font-medium text-gray-700 hover:text-gray-900 underline-offset-2 hover:underline shrink-0"
                                                            >
                                                                {tLocalEngine('bannerDetails')}
                                                            </button>
                                                        )}
                                                    </div>
                                                )}
                                                {/* Not during an engine switch: llama.cpp keeps answering until
                                                    the switch is done, so there is nothing to wait for. */}
                                                {maintenanceStatus.active && maintenanceStatus.kind !== 'vllm_engine' && (
                                                    <div className="mt-1 text-xs font-medium text-amber-500">
                                                        {tMain('maintenanceWait')}
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    </div>
                                )}

                                {/* Token Stats (Clickable) + RAG Badge */}
                                <div className={cn(chatWidthClass, "mb-1 flex items-center gap-2 min-h-[16px]")}>
                                    {/* Mirror the input row geometry: the stop-button column (w-9) only exists
                                        while generating, so add the matching spacer ONLY then — otherwise the
                                        indicators sit flush-left, aligned with the (slot-less) input field. */}
                                    {(isGenerating || isWorkflowRunning || isSubAgentRunning || isStoppingGeneration || stopPulsing || isIndexing) && (
                                        <div className="w-9 shrink-0" />
                                    )}
                                    <div className="flex min-w-0 flex-1 items-baseline justify-end gap-2 px-2 max-md:flex-wrap max-md:gap-y-1">
                                    {/* Everything on this strip - the workspace folder, the retrieval
                                        sources, the token budget - belongs to the CONVERSATION. With a
                                        room open it described the chat hidden behind it, so the user
                                        read another chat's workspace and another chat's token count
                                        while typing into a room. A room says what it is instead. */}
                                    {roomView ? (appRoomWords ? (
                                        // The Veyllo App room has no shared folder: the strip only
                                        // says which room is open, in the chat's workspace chip's
                                        // look and place. Not clickable, so no pointer and no hover.
                                        <span className={cn(STRIP_CHIP, "mr-auto")} data-app-room-strip>
                                            <Smartphone size={10} className="shrink-0" />
                                            <span>{APP_ROOM_TITLE}</span>
                                        </span>
                                    ) : (
                                        // Clickable like the workspace chip it replaces: the room's
                                        // shared folder resolves through the SAME lane a chat's does
                                        // (the room id rides in the sessionId slot; the server knows
                                        // which one it is), so this opens the same browser window.
                                        <span
                                            className={cn(STRIP_CHIP, "mr-auto cursor-pointer dark:border-[#2a2a2a] hover:text-violet-600 hover:opacity-100 hover:bg-violet-50 hover:border-violet-200 transition-all")}
                                            title={tMain('roomWorkspaceTitle')}
                                            onClick={() => {
                                                workspaceSubpathRef.current = '';
                                                setWorkspaceNavHist([]);
                                                setWorkspaceView('folder');
                                                setIsWorkspaceModalOpen(true);
                                                refreshWorkspace(roomView.room.roomId, '');
                                            }}
                                        >
                                            <Folder size={10} className="shrink-0" />
                                            <span className="max-w-[220px] truncate">{roomView.room.title}</span>
                                            <span className="opacity-70">
                                                {`\u00b7 ${roomView.room.members ?? 0}`}
                                            </span>
                                        </span>
                                    )) : (<>
                                    {/* Workspace chip: leftmost element; mr-auto pushes RAG/tokens to the right edge.
                                        Always shown once this chat HAS a workspace folder, even an empty one - it is
                                        the "this chat has its own workspace" affordance, not a "you saved something"
                                        indicator. An empty workspace left behind (e.g. by a workflow's own
                                        scratch-file cleanup) does not linger forever: deleting the chat removes it
                                        too when it is still empty (vaf/core/session.py SessionManager.delete). */}
                                    {workspaceInfo?.path && (
                                        <span
                                            className={cn(
                                                STRIP_CHIP,
                                                "cursor-pointer hover:text-violet-600 hover:opacity-100 hover:bg-violet-50 hover:border-violet-200 transition-all",
                                                // mr-auto belongs on the LAST chip of the left group, not simply
                                                // on this one: the row is justify-end, so the auto margin is
                                                // what splits "left group" from the right-aligned rest. With the
                                                // browser chip present it carries it instead, or this chip would
                                                // push the browser chip over to the token gauge. The sub-agent
                                                // chip is the same case: it joins the left group, so whichever
                                                // of the two is showing takes the margin off this one.
                                                !subAgentState.interactive?.active && !subAgentWindowKind && "mr-auto"
                                            )}
                                            title={workspaceInfo.path}
                                            onClick={() => { setWorkspaceNavHist([]); setIsWorkspaceModalOpen(true); refreshWorkspace(); }}
                                        >
                                            <Folder size={10} className="shrink-0" />
                                            <span className="max-w-[160px] truncate">{workspaceInfo.name}</span>
                                        </span>
                                    )}
                                    {/* Interactive-browser chip: says the next message travels WITH browser
                                        context (current page, selection, screenshot). Right of the workspace
                                        folder, which keeps the leftmost slot. Not clickable - it is a status,
                                        and the window it describes is already open beside the chat. */}
                                    {subAgentState.interactive?.active && (
                                        <span
                                            className="mr-auto inline-flex items-center gap-1 text-[10px] font-mono text-sky-600 opacity-90 px-2 py-0.5 rounded border border-sky-200 bg-sky-50/60 leading-none select-none"
                                            title={tMain('browserContextChipTitle')}
                                        >
                                            <Globe size={10} className="shrink-0" />
                                            <span>Browser</span>
                                        </span>
                                    )}
                                    {/* Sub-agent chip: the same idea as the browser chip beside it -
                                        you have this specialist's window open, so your next message
                                        probably means it. Status only, not a button: the window it
                                        names is already there. The browser keeps its own chip because
                                        its context is richer (page, selection, screenshot). */}
                                    {subAgentWindowKind && (
                                        <span
                                            className={cn(
                                                "mr-auto inline-flex items-center gap-1 text-[10px] font-mono opacity-90 px-2 py-0.5 rounded border leading-none select-none",
                                                SUBAGENT_ACCENT[subAgentWindowKind].chip
                                            )}
                                            title={tMain('subAgentContextChipTitle', { agent: subAgentWindowLabel })}
                                        >
                                            {(() => {
                                                const Icon = SUBAGENT_TRADE_ICON[subAgentWindowKind];
                                                return <Icon size={10} className="shrink-0" />;
                                            })()}
                                            <span>{subAgentWindowLabel}</span>
                                        </span>
                                    )}
                                    {(ragResults?.sources?.length > 0 || crossChatHints.length > 0) && (
                                        <div ref={ragGroupRef} className="group relative inline-flex items-center pt-3">
                                            <span
                                                tabIndex={0}
                                                role="button"
                                                onClick={() => setRagSnipOpen((o) => !o)}
                                                className="text-[10px] font-mono text-gray-400 opacity-80 px-2 py-0.5 rounded cursor-help max-md:cursor-pointer border border-gray-200 bg-transparent leading-none outline-none focus:outline-none focus-visible:ring-1 focus-visible:ring-violet-300 group-hover:text-violet-600 group-hover:opacity-100 group-hover:bg-violet-50 group-hover:border-violet-200 group-focus-within:text-violet-600 group-focus-within:opacity-100 group-focus-within:bg-violet-50 group-focus-within:border-violet-200 transition-all"
                                                title="RAG snippets passed to model this turn"
                                            >
                                                {ragResults?.sources?.length > 0
                                                    ? tMain('ragHits', { count: ragResults.sources.length })
                                                    : tMain('crossChatHintsChip', { count: crossChatHints.length })}
                                            </span>
                                            <div className={cn("hidden group-hover:block group-focus-within:block absolute right-0 bottom-full mb-0 pb-2 z-[80] w-80 max-h-64 overflow-y-auto rounded-lg border border-gray-200 bg-white shadow-xl p-3 text-left max-md:!fixed max-md:!inset-x-2 max-md:!bottom-[88px] max-md:!top-auto max-md:!w-auto max-md:!max-h-[55vh]", ragSnipOpen && "max-md:!block")}>
                                                {ragResults?.sources?.length > 0 && (
                                                <div className="text-xs font-semibold text-gray-700 mb-2">{tMain('ragSnippetsThisTurn')}</div>
                                                )}
                                                <div className="space-y-2">
                                                    {[...(ragResults?.sources ?? [])].sort((a: { score?: number }, b: { score?: number }) => (b.score ?? 0) - (a.score ?? 0)).slice(0, 10).map((s: { text?: string; full_text?: string; score?: number; metadata?: { title?: string; source?: string; tags?: string[] } }, i: number) => {
                                                        const src = s.metadata?.source;
                                                        const title = s.metadata?.title;
                                                        const displayLabel = title
                                                            ? title.replace(/^Attachment:\s*/i, '').slice(0, 60)
                                                            : src
                                                                ? src.replace(/^memory\//, '')
                                                                : null;
                                                        const tags = s.metadata?.tags;
                                                        return (
                                                        <div key={i} className="text-xs text-gray-600 bg-gray-50 p-2 rounded border border-gray-100">
                                                            <div className="flex items-center justify-between gap-2 mb-1">
                                                                {displayLabel && (
                                                                    <span className="text-gray-400 truncate text-[10px] max-w-[180px]" title={title ?? src ?? ''}>{displayLabel}</span>
                                                                )}
                                                                {s.score !== undefined && <span className="text-violet-600 font-mono shrink-0 ml-auto">{(s.score * 100).toFixed(0)}%</span>}
                                                            </div>
                                                            {tags && tags.length > 0 && (
                                                                <div className="flex flex-wrap gap-1 mb-1">
                                                                    {tags.map((t, ti) => (
                                                                        <span key={ti} className="text-[10px] bg-violet-50 text-violet-600 border border-violet-200 px-1 py-0.5 rounded">#{t}</span>
                                                                    ))}
                                                                </div>
                                                            )}
                                                            <div className="line-clamp-3">{(s.full_text ?? s.text ?? '').slice(0, 300)}{((s.full_text ?? s.text ?? '').length > 300 ? '…' : '')}</div>
                                                        </div>
                                                        );
                                                    })}
                                                </div>
                                                {crossChatHints.length > 0 && (
                                                    <div className={cn(ragResults?.sources?.length > 0 && "mt-3 pt-3 border-t border-gray-100")}>
                                                        <div className="text-xs font-semibold text-gray-700 mb-2">{tMain('crossChatHintsTitle')}</div>
                                                        <div className="space-y-2">
                                                            {crossChatHints.map((h, i) => (
                                                                <div key={h.session_id ?? i} className="text-xs text-gray-600 bg-amber-50 p-2 rounded border border-amber-100">
                                                                    <div className="flex items-center justify-between gap-2 mb-1">
                                                                        <span className="text-gray-500 truncate text-[10px] max-w-[180px]" title={h.session_name ?? ''}>{h.session_name}</span>
                                                                        {h.age && <span className="text-gray-400 text-[10px] shrink-0 ml-auto">{h.age}</span>}
                                                                    </div>
                                                                    <div className="line-clamp-3">{h.text}</div>
                                                                </div>
                                                            ))}
                                                        </div>
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    )}
                                    </>)}
                                    {/* OUTSIDE the room/chat branch: the agent answering in a room is
                                        the same main agent with the same context window, so hiding its
                                        gauge there hid the one number that explains a slow or clipped
                                        reply. */}
                                    {contextStats && (
                                        <span
                                            className="text-[10px] sm:text-xs font-mono text-gray-400 opacity-80 select-none cursor-pointer hover:text-black hover:opacity-100 transition-all leading-none"
                                            onClick={() => setIsContextModalOpen(true)}
                                        >
                                            {tMain('tokens')}:
                                            <span className="mx-1 tracking-tighter">
                                                {"●".repeat(Math.min(10, Math.max(0, Math.round(contextStats.percent / 10))))}
                                                {"○".repeat(Math.max(0, 10 - Math.min(10, Math.max(0, Math.round(contextStats.percent / 10)))))}
                                            </span>
                                            {Math.round(contextStats.percent)}%<span className="max-md:hidden"> ({contextStats.tokens.toLocaleString()}/{contextStats.max_tokens.toLocaleString()})</span>
                                        </span>
                                    )}
                                    </div>
                                </div>

                                {/* Stop button left of message box — show when chat is loading, a workflow is running, or a sub-agent is active.
                                    Suppressed entirely during a live call: the composer IS the full-width
                                    call bar (its own mute/hangup controls), so reserving a 44px stop slot
                                    would make it narrower than the standard input with an empty gap on the
                                    left; hanging up ends everything, so no separate stop is needed here. */}
                                <div className={cn(chatWidthClass, "flex items-center relative")}>
                                    {/* The dictation's place in the speech queue, above the composer's
                                        right end where the spinning mic is. Here, not in the mic button:
                                        the form clips everything outside it (overflow-hidden), and a
                                        button's children are not announced as a live region. */}
                                    {isProcessingAudio && sttWaitText && (
                                        <div role="status"
                                            className="pointer-events-none absolute bottom-full right-0 mb-2 z-20 whitespace-nowrap max-md:whitespace-normal max-md:max-w-[calc(100vw-2rem)] rounded-lg border border-black/10 dark:border-white/10 bg-white dark:bg-[#1f1f1f] px-2 py-1 text-[11px] font-medium text-gray-600 dark:text-gray-300 shadow-sm">
                                            {sttWaitText}
                                        </div>
                                    )}
                                    {/* Suggestions popup, anchored to the input it completes. bottom-full
                                        grows it UPWARD from just above the box, so it sits where the '@'
                                        or '/' is being typed instead of floating mid-screen. */}
                                    {suggestionList.length > 0 && (
                                        <div className="absolute bottom-full left-0 mb-2 w-80 max-w-full bg-white rounded-xl shadow-2xl border border-gray-200 overflow-hidden z-[9999]">
                                            <div className="px-3 py-2 bg-gray-50 border-b border-gray-100 text-[10px] font-bold text-gray-400 uppercase tracking-wider flex justify-between">
                                                <span>{suggestionType === 'tool' ? tMain('tools') : suggestionType === 'member' ? tMain('suggestMembers') : tMain('workflows')}</span>
                                                <span className="text-gray-300">{tMain('navigateSelect')}</span>
                                            </div>
                                            <div className="max-h-64 overflow-y-auto" ref={suggestionListRef}>
                                                {suggestionList.map((item, idx) => (
                                                    <div
                                                        key={idx}
                                                        className={cn(
                                                            "px-4 py-3 cursor-pointer flex items-center gap-3 transition-colors border-b border-gray-50 last:border-0",
                                                            idx === selectedSuggestionIndex
                                                                ? "bg-gray-900 text-white dark:bg-[#3a3a3a] dark:text-white"
                                                                : "hover:bg-gray-100 text-gray-700"
                                                        )}
                                                        onClick={() => handleSuggestionClick(item)}
                                                        onMouseEnter={() => setSelectedSuggestionIndex(idx)}
                                                    >
                                                        <div className={cn(
                                                            "w-8 h-8 rounded-lg flex items-center justify-center shrink-0 transition-all duration-200",
                                                            suggestionType === 'tool' ? "bg-orange-100 text-orange-600" : "bg-gray-100 text-gray-600",
                                                            idx === selectedSuggestionIndex && (
                                                                suggestionType === 'tool'
                                                                    ? "shadow-[0_0_12px_rgba(249,115,22,0.5)] scale-105"
                                                                    : "shadow-[0_0_12px_rgba(59,130,246,0.5)] scale-105"
                                                            )
                                                        )}>
                                                            {suggestionType === 'tool' ? <Wrench size={16} /> : suggestionType === 'member' ? <Users size={16} /> : <Workflow size={16} />}
                                                        </div>
                                                        <div className="flex flex-col min-w-0">
                                                            <span className="text-sm font-medium truncate">{item.name || item.id}</span>
                                                            {item.description && <span className={cn("text-xs truncate", idx === selectedSuggestionIndex ? "text-gray-400" : "text-gray-400")}>{item.description}</span>}
                                                        </div>
                                                    </div>
                                                ))}
                                            </div>
                                        </div>
                                    )}
                                    {(isGenerating || isWorkflowRunning || isSubAgentRunning || isStoppingGeneration || stopPulsing || isIndexing) && !voiceCallActive && (
                                        <div className="w-9 mr-2 shrink-0 flex items-center justify-center">
                                        {(isGenerating || isWorkflowRunning || isSubAgentRunning || isStoppingGeneration || stopPulsing || isIndexing) && (
                                            <div className="relative flex items-center justify-center">
                                                {/* Hover aura — inline, only needs to surround the button itself */}
                                                {stopHovered && !stopPulsing && (
                                                    <span className="absolute inset-0 rounded-full pointer-events-none"
                                                        style={{ boxShadow: '0 0 0 6px rgba(239,68,68,0.28), 0 0 16px 8px rgba(239,68,68,0.15)', borderRadius: '50%' }} />
                                                )}
                                                <button
                                                    ref={stopBtnRef}
                                                    type="button"
                                                    onClick={stopGeneration}
                                                    disabled={isStoppingGeneration}
                                                    onMouseEnter={() => setStopHovered(true)}
                                                    onMouseLeave={() => setStopHovered(false)}
                                                    title={isStoppingGeneration ? tMain('stoppingGeneration') : tMain('stopGeneration')}
                                                    className={cn(
                                                        "relative z-10 p-2 rounded-full text-white text-sm font-medium transition-all shadow-md flex items-center justify-center animate-in fade-in slide-in-from-bottom-2",
                                                        isStoppingGeneration
                                                            ? "bg-red-500 cursor-wait"
                                                            : "bg-red-500 hover:bg-red-600"
                                                    )}
                                                >
                                                    {isStoppingGeneration ? (
                                                        <Loader2 size={12} className="animate-spin" />
                                                    ) : (
                                                        <Square size={12} fill="currentColor" />
                                                    )}
                                                </button>
                                            </div>
                                        )}
                                        </div>
                                    )}
                                    <form
                                        onSubmit={sendMessage}
                                        className={cn(
                                            "relative flex-1 min-w-0 flex items-end rounded-2xl border shadow-xl transition-all overflow-hidden",
                                            voiceCallActive && !voiceCallClosing
                                                ? "border-red-500/60 bg-[#fdecec] dark:bg-[#2a1a1a]"
                                                : "bg-white border-gray-200 focus-within:border-gray-400"
                                        )}
                                    >
                                        {voiceCallActive && <VoiceCallBar />}
                                        <input
                                            type="file"
                                            ref={fileInputRef}
                                            onChange={handleFileSelect}
                                            className="hidden"
                                            multiple
                                            accept={ACCEPT_ATTACHMENTS}
                                        />
                                        {/* The Veyllo App room carries text only, so it offers no
                                            attachment and no call. Both buttons stay in their places
                                            there, switched off and saying why, so the box is the chat's
                                            own box with two controls off. */}
                                        <button
                                            type="button"
                                            onClick={() => { if (!appRoomWords) fileInputRef.current?.click(); }}
                                            disabled={!!appRoomWords}
                                            tabIndex={appRoomWords ? -1 : undefined}
                                            className={cn(
                                                "shrink-0 ml-2 mb-1.5 h-10 w-10 flex items-center justify-center rounded-xl transition-colors",
                                                attachedImages.length > 0 ? "text-violet-600 hover:bg-violet-50" : documentViewerState.isOpen ? "text-blue-600 hover:bg-blue-50" : "text-gray-400 hover:text-gray-700 hover:bg-gray-100",
                                                appRoomWords && OFF_IN_APP_ROOM
                                            )}
                                            title={appRoomWords ? tMain('appRoomTextOnly') : tMain('attachmentsDocumentViewer')}
                                        >
                                            <Paperclip size={19} />
                                        </button>
                                        <div className="flex-1 relative flex flex-col min-w-0">
                                            {attachedImages.length > 0 && (
                                                <div className="flex flex-wrap gap-2 px-2 pt-2 pb-1 border-b border-gray-100">
                                                    {attachedImages.map((img) => (
                                                        <div key={img.id} className="relative group shrink-0">
                                                            {/* eslint-disable-next-line @next/next/no-img-element */}
                                                            <img
                                                                src={img.url}
                                                                alt={img.name}
                                                                className="h-16 w-16 object-cover rounded-lg border border-gray-200"
                                                                title={img.name}
                                                            />
                                                            <button
                                                                type="button"
                                                                onClick={() => setAttachedImages(prev => prev.filter(i => i.id !== img.id))}
                                                                className="absolute -top-1.5 -right-1.5 bg-gray-800 text-white rounded-full w-4 h-4 flex items-center justify-center text-[10px] opacity-0 group-hover:opacity-100 transition-opacity dark:bg-[#e6e6e6] dark:text-[#181818]"
                                                            >✕</button>
                                                        </div>
                                                    ))}
                                                </div>
                                            )}
                                            {imageViewerState.isOpen && imageMark && (
                                                <div className="flex flex-wrap items-center gap-1.5 px-2 pt-2 pb-1 border-b border-gray-100">
                                                    <span className="inline-flex items-center gap-1.5 rounded-full border border-yellow-300 bg-yellow-50 px-2.5 py-1 text-xs font-medium text-yellow-800">
                                                        <span className="h-2 w-2 rounded-sm bg-yellow-400" />
                                                        Markierung aktiv — deine Frage bezieht sich auf den markierten Bereich
                                                        <button
                                                            type="button"
                                                            onClick={clearImageMark}
                                                            className="ml-0.5 rounded-full px-1 leading-none text-yellow-700 hover:bg-yellow-200"
                                                            title="Clear marking"
                                                        >✕</button>
                                                    </span>
                                                </div>
                                            )}
                                            {insertedSelections.length > 0 && (
                                                <div className="flex flex-wrap items-center gap-1.5 px-2 pt-2 pb-1 border-b border-gray-100">
                                                    {insertedSelections.map((s, i) => (
                                                        <button
                                                            key={i}
                                                            type="button"
                                                            onClick={() => setInsertedSelections(prev => prev.filter((_, idx) => idx !== i))}
                                                            className={cn(
                                                                'max-w-[200px] truncate text-xs rounded px-2 py-0.5 transition-colors',
                                                                CHIP_BG_CLASSES[i % CHIP_BG_CLASSES.length],
                                                                'hover:bg-red-500 hover:text-white'
                                                            )}
                                                            title={`${s.text}\nKlicken zum Entfernen`}
                                                        >
                                                            &quot;{s.text.slice(0, 30)}{s.text.length > 30 ? '…' : ''}&quot;
                                                        </button>
                                                    ))}
                                                </div>
                                            )}
                                            <div className="relative flex items-end flex-1 min-h-0">
                                                {/* inline-autocomplete ghost: mirrors the input as transparent text so the
                                                    grey suggestion sits exactly at the cursor. Must wrap + scroll EXACTLY
                                                    like the textarea (pre-wrap/break-words + synced scrollTop), or on
                                                    multi-line input the suggestion drifts onto the wrong line. */}
                                                <div ref={ghostRef} className="absolute inset-0 py-4 px-1 pointer-events-none text-sm text-gray-400 whitespace-pre-wrap break-words overflow-hidden">
                                                    <span className="text-transparent">{input}</span>
                                                    {suggestion}
                                                </div>
                                                <textarea
                                                    ref={inputRef}
                                                    rows={1}
                                                    value={input}
                                                    onChange={handleInputChange}
                                                    onScroll={(e) => { if (ghostRef.current) ghostRef.current.scrollTop = e.currentTarget.scrollTop; }}
                                                    onKeyDown={handleKeyDown}
                                                    placeholder={isIndexing ? tMain('indexingAttachments', { count: activeAttachmentIndexCount || 1 }) : roomView?.room.invited ? tMain('roomInviteComposer') : input ? "" : appRoomWords ? tMain(placeholderKey(!!roomView?.room.appRoom?.canWrite), { handle: hintHandle(appRoomHandle) }) : "Ask anything..."}
                                                    className="w-full min-h-[2.5rem] max-md:min-h-[3.25rem] max-h-[12.5rem] py-4 px-1 bg-transparent border-none focus:ring-0 focus:outline-none text-sm relative z-10 resize-none overflow-y-auto"
                                                    // Chat-while-subagent-runs: never lock typing while a sub-agent is
                                                    // active — a lingering isGenerating (delegation turn / late events)
                                                    // must not freeze the input for the whole run.
                                                    disabled={(isGenerating && !isSubAgentRunning) || isIndexing}
                                                />
                                            </div>
                                        </div>
                                        <button
                                            type="button"
                                            onClick={isRecording ? stopRecording : startRecording}
                                            disabled={isProcessingAudio || (isGenerating && !isSubAgentRunning)}
                                            className={cn(
                                                "shrink-0 mb-1.5 mr-2 h-10 w-10 flex items-center justify-center rounded-xl transition-colors",
                                                isRecording ? "bg-red-500 text-white" :
                                                    isProcessingAudio ? "text-gray-400" :
                                                        "text-gray-500 hover:text-gray-900 hover:bg-gray-100 disabled:text-gray-300"
                                            )}
                                            style={{
                                                boxShadow: isRecording ? `0 0 0 ${Math.min(volume / 5, 15)}px rgba(239, 68, 68, 0.4)` : 'none',
                                                transition: 'box-shadow 0.05s ease-out'
                                            }}
                                            title={isRecording ? tMain('stopRecording')
                                                : (isProcessingAudio && sttWaitText) ? sttWaitText
                                                : isProcessingAudio ? tMain('processing') : tMain('voiceInput')}
                                        >
                                            {isProcessingAudio ? (
                                                <Loader2 size={18} className="animate-spin" />
                                            ) : isRecording ? (
                                                <MicOff size={18} />
                                            ) : (
                                                <Mic size={18} />
                                            )}
                                        </button>
                                        {/* Live-Call: the voice-agent first layer (bar morphs red, agent window top-left).
                                            Without a voice profile the first click OFFERS the guided enrollment
                                            (voice-gated delegation needs a profile); a skip is remembered.
                                            Switched off in the Veyllo App room: a call starts with the
                                            session of the chat behind the room and would talk into that
                                            conversation, not the room. */}
                                        <button
                                            type="button"
                                            onClick={() => {
                                                if (appRoomWords) return;
                                                if (!speakerProfile && !localStorage.getItem('vaf_voice_enroll_skipped')) {
                                                    setShowEnrollOffer(true);
                                                } else {
                                                    useVoiceCallStore.getState().start();
                                                }
                                            }}
                                            disabled={isRecording || isProcessingAudio || !!appRoomWords}
                                            tabIndex={appRoomWords ? -1 : undefined}
                                            className={cn(
                                                "shrink-0 mb-1.5 mr-2 h-10 w-10 flex items-center justify-center rounded-xl transition-colors text-gray-500 hover:text-gray-900 hover:bg-gray-100 disabled:text-gray-300",
                                                appRoomWords && OFF_IN_APP_ROOM
                                            )}
                                            title={appRoomWords ? tMain('appRoomNoCalls') : "Live-Call"}
                                        >
                                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
                                                <path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1 1 .4 2 .7 2.9a2 2 0 0 1-.5 2.1L8.1 9.9a16 16 0 0 0 6 6l1.2-1.2a2 2 0 0 1 2.1-.5c.9.3 1.9.6 2.9.7a2 2 0 0 1 1.7 2z" />
                                            </svg>
                                        </button>
                                        {/* Mobile-only Send button (40px square, primary) — desktop submits via Enter */}
                                        <button
                                            type="submit"
                                            disabled={(isGenerating && !isSubAgentRunning) || isIndexing || !input.trim()}
                                            aria-label="Send"
                                            className="shrink-0 mb-1.5 mr-2 h-10 w-10 hidden max-md:flex items-center justify-center rounded-xl bg-gray-900 text-white hover:bg-black disabled:bg-gray-200 disabled:text-gray-400 transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                        >
                                            <Send size={18} />
                                        </button>
                                    </form>
                                </div>
                            </div>
                        </div>
                    </div>
                    {/* Mobile: compact preview bar for the active agent window — tap to open it as a full-screen sheet */}
                    {anyDockPanelOpen && !subAgentSheetOpen && (
                        <button
                            type="button"
                            onClick={() => setSubAgentSheetOpen(true)}
                            className="lg:hidden fixed left-1/2 -translate-x-1/2 bottom-[92px] z-[55] flex items-center gap-2 max-w-[88%] pl-2 pr-2.5 py-1.5 rounded-full bg-gray-900 text-white shadow-lg active:bg-black dark:bg-[#e6e6e6] dark:text-[#181818] dark:shadow-none"
                        >
                            <span className="w-6 h-6 rounded-full bg-white/10 flex items-center justify-center shrink-0"><Bot size={14} /></span>
                            <span className="text-xs font-medium truncate">{subAgentState.agentName || 'Agent window'}{subAgentState.status ? ` · ${subAgentState.status}` : ''}</span>
                            <span className="text-[11px] font-semibold shrink-0 px-2 py-0.5 rounded-full bg-white/15">Open</span>
                        </button>
                    )}
                    {/* Drag handle between chat and the dock panel. A sibling of both inside
                        the same flex row, so dragging simply reassigns width between the
                        panel (fixed width) and the chat column (flex-1). Deliberately
                        INVISIBLE: the seam between the two columns is the whole handle (the
                        cursor announces it), a painted grip would only add furniture. The
                        5px layout width is also the entire chat-to-window spacing; the
                        invisible child widens the grab area over both neighbours without
                        costing a pixel of layout. Double-click gives the automatic widths
                        back. Desktop only - below lg the dock is a full-screen sheet and
                        there is nothing to share space with. */}
                    {anyDockPanelOpen && (
                        <div
                            role="separator"
                            aria-orientation="vertical"
                            title={tMain('dockResizeHint')}
                            className="hidden lg:block relative z-30 w-[5px] shrink-0 cursor-ew-resize select-none touch-none"
                            onPointerDown={onDockDividerDown}
                            onPointerMove={onDockDividerMove}
                            onPointerUp={onDockDividerUp}
                            onPointerCancel={onDockDividerUp}
                            onDoubleClick={resetDockWidth}
                        >
                            {/* z-30 on the parent is what makes the RIGHT half of this overhang
                                real: the panel is a later sibling and would otherwise win
                                hit-testing over it (measured: only the chat-side half worked). */}
                            <div className="absolute inset-y-0 -left-2 -right-2 cursor-ew-resize" />
                        </div>
                    )}
                    {/* Right Panel: CodeViewer, DocumentViewer, DocumentEditor, or SubAgentWindow (dock mode) */}
                    {showSubAgentPanel && (
                        <div
                            style={dockWidthPx != null ? { ['--vaf-dock-w' as string]: `${dockWidthPx}px` } : undefined}
                            className={cn(
                                "hidden lg:flex h-full items-stretch overflow-hidden",
                                // The width transition must not chase the pointer during a drag.
                                dockResizing ? "transition-none" : "transition-all duration-300 ease-out",
                                anyDockPanelOpen
                                    // Wide window ONLY while the SubAgentWindow itself renders a
                                    // custom view (coder/research data or a browser frame). The
                                    // viewers/editors take render priority over the SubAgentWindow,
                                    // so when one of them is open (e.g. the Document Editor after a
                                    // research run) the panel must drop back to the classic width.
                                    ? (dockWidthPx != null
                                        // User-chosen width: clamped in JS, so the CSS min/max
                                        // clamps stand down (they would fight the drag). The huge
                                        // max-w is NOT max-w-none, deliberately: `max-width: none`
                                        // cannot interpolate to the closed state's max-w-0, so the
                                        // used width snapped to zero at the start of every close
                                        // and the collapse played invisibly - one dock drag ever
                                        // (persisted in localStorage) killed the close animation
                                        // forever. A finite cap that never binds keeps the drag
                                        // free AND the transition real (measured in the sandbox
                                        // browser, 600px panel, 300ms ease-out: none was at 0px by
                                        // t=60ms; the finite cap eased 396/265/155/45px at
                                        // t=60/100/150/220ms).
                                        ? "lg:!w-[var(--vaf-dock-w)] min-w-0 max-w-[9999px] opacity-100"
                                        : ((subAgentState.coder || subAgentState.research || subAgentState.document || subAgentState.librarian || subAgentState.browserFrame || subAgentState.browser)
                                            && !anyViewerOpen
                                            ? "w-[72%] min-w-[760px] max-w-[1400px] opacity-100"
                                            : "w-[58%] min-w-[704px] max-w-[1000px] opacity-100"))
                                    : "w-0 min-w-0 max-w-0 opacity-0 pointer-events-none",
                                stopHovered && isSubAgentRunning
                                    ? "outline outline-2 outline-red-400/60 shadow-[0_0_16px_6px_rgba(239,68,68,0.12)]"
                                    : "",
                                // Mobile: full-screen sheet when opened via the mini-bar (overrides the hidden/zero-width dock)
                                subAgentSheetOpen
                                    ? "max-lg:!flex max-lg:fixed max-lg:inset-0 max-lg:z-[70] max-lg:!w-full max-lg:!max-w-none max-lg:!min-w-0 max-lg:!opacity-100 max-lg:!pointer-events-auto max-lg:h-[100dvh] max-lg:bg-white"
                                    : ""
                            )}
                            aria-hidden={!anyDockPanelOpen}
                        >
                            {/* Mobile sheet: back-to-chat button (the desktop dock has no such button) */}
                            {subAgentSheetOpen && (
                                <button
                                    type="button"
                                    onClick={() => setSubAgentSheetOpen(false)}
                                    aria-label="Back to chat"
                                    className="lg:hidden absolute top-2 left-2 z-[80] h-9 w-9 flex items-center justify-center rounded-full bg-white/90 shadow-md border border-gray-200 text-gray-700 active:bg-gray-100"
                                >
                                    <ChevronLeft size={20} />
                                </button>
                            )}
                            {imageViewerState.isOpen ? (
                                <ImageViewer
                                    isOpen={imageViewerState.isOpen}
                                    filePath={imageViewerState.filePath}
                                    title={imageViewerState.title}
                                    initialContent={imageViewerState.src}
                                    description={imageViewerState.description}
                                    descriptionLoading={imageViewerState.descLoading}
                                    onMark={setImageMark}
                                    clearMarkToken={markClearToken}
                                    onClose={() => { setImageViewerState(prev => ({ ...prev, isOpen: false })); setImageMark(null); }}
                                />
                            ) : htmlViewerState.isOpen ? (
                                <HtmlViewer
                                    isOpen={htmlViewerState.isOpen}
                                    filePath={htmlViewerState.filePath}
                                    title={htmlViewerState.title}
                                    initialContent={htmlViewerState.initialContent}
                                    onClose={() => setHtmlViewerState(prev => ({ ...prev, isOpen: false }))}
                                />
                            ) : codeViewerState.isOpen ? (
                                <CodeViewer
                                    isOpen={codeViewerState.isOpen}
                                    filePath={codeViewerState.filePath}
                                    title={codeViewerState.title}
                                    initialContent={codeViewerState.initialContent}
                                    liveRefresh={codeViewerState.liveRefresh ?? isGenerating}
                                    onClose={() => setCodeViewerState(prev => ({ ...prev, isOpen: false }))}
                                    onContentLoad={(content) => setCodeViewerState(prev => ({ ...prev, loadedContent: content }))}
                                    onRetarget={(path) => setCodeViewerState(prev => ({ ...prev, filePath: path, title: path.split(/[\\/]/).pop() || prev.title }))}
                                />
                            ) : spreadsheetViewerState.isOpen ? (
                                <SpreadsheetViewer
                                    key={`${spreadsheetViewerState.filePath}-${spreadsheetViewerState.nonce}`}
                                    variant="dock"
                                    filePath={spreadsheetViewerState.filePath}
                                    title={spreadsheetViewerState.title}
                                    reloadKey={spreadsheetViewerState.nonce}
                                    onDownload={safeDownloadFile}
                                    onClose={() => setSpreadsheetViewerState(prev => ({ ...prev, isOpen: false }))}
                                />
                            ) : documentViewerState.isOpen ? (
                                <DocumentViewer
                                    isOpen={documentViewerState.isOpen}
                                    onClose={handleDocumentViewerClose}
                                    title={tMain('documentViewerTitle')}
                                    mode="dock"
                                    documents={documentViewerState.documents}
                                    onAddFiles={handleDocumentViewerAddFiles}
                                    onRemoveDocument={handleDocumentViewerRemove}
                                    onInsertSelection={(text, range) => setInsertedSelections(prev => [...prev, { text, ...range }])}
                                    insertedSelectionsCount={insertedSelections.length}
                                    insertedSelections={insertedSelections}
                                    indexStatus={activeAttachmentIndexStatus}
                                    previewNotice={docPreviewNotice}
                                    onDownload={safeDownloadFile}
                                    canClose={!isIndexing}
                                    onLearnDocument={(name) => {
                                        if (ws && currentSessionId) {
                                            ws.send(JSON.stringify({
                                                type: 'learn_document_start',
                                                sessionId: currentSessionId,
                                                name,
                                            }));
                                            setLearnDocStates(prev => ({ ...prev, [name]: 'learning' }));
                                        }
                                    }}
                                    learnStates={learnDocStates}
                                    learnReady={!!(currentSessionId && attachmentIndexedDone[currentSessionId])}
                                />
                            ) : documentEditorState.isOpen ? (
                                <DocumentEditor
                                    key={`${currentSessionId ?? 'default'}-ed-${documentEditorState.filePath || 'nofile'}-${documentEditorState.loadNonce ?? 0}`}
                                    isOpen={documentEditorState.isOpen}
                                    onClose={() => setDocumentEditorState(prev => ({ ...prev, isOpen: false }))}
                                    filePath={documentEditorState.filePath}
                                    title={documentEditorState.title}
                                    initialContent={documentEditorState.content ?? ''}
                                    initialDocxModel={documentEditorState.docxModel ?? null}
                                    onContentChange={(content) => setDocumentEditorState(prev => ({ ...prev, content }))}
                                    onDocxModelChange={(docxModel) => setDocumentEditorState(prev => ({ ...prev, docxModel }))}
                                    initialFileInfo={documentEditorState.fileInfo ?? null}
                                    onFileInfo={(fileInfo) => setDocumentEditorState(prev => ({ ...prev, fileInfo }))}
                                    // A save went to the edit copy: the editor (and so the agent's
                                    // view of it) works on in the copy, with the draft as saved.
                                    onRetarget={(path, fileInfo) => setDocumentEditorState(prev => ({
                                        ...prev, filePath: path, title: path.split(/[\\/]/).pop() || prev.title,
                                        fileInfo, dirty: false, externalChange: false,
                                    }))}
                                    onOpenFile={(path) => setDocumentEditorState(prev => ({
                                        ...prev, filePath: path, title: path.split(/[\\/]/).pop() || prev.title,
                                        content: undefined, docxModel: null, fileInfo: null, dirty: false, externalChange: false,
                                        pendingFile: null,
                                        // The same path again still loads afresh: the editor's key
                                        // only changes with the nonce then.
                                        loadNonce: prev.filePath === path ? (prev.loadNonce ?? 0) + 1 : 0,
                                    }))}
                                    pendingFile={documentEditorState.pendingFile?.path ?? null}
                                    onOpenPending={() => setDocumentEditorState(prev => prev.pendingFile ? ({
                                        ...prev, filePath: prev.pendingFile.path, title: prev.pendingFile.title,
                                        content: undefined, docxModel: null, fileInfo: null, dirty: false, externalChange: false,
                                        pendingFile: null, loadNonce: 0,
                                    }) : prev)}
                                    onKeepDraft={() => setDocumentEditorState(prev => ({ ...prev, pendingFile: null }))}
                                    initialDirty={!!documentEditorState.dirty}
                                    onDirtyChange={(dirty) => setDocumentEditorState(prev => prev.dirty === dirty ? prev : ({ ...prev, dirty }))}
                                    externalChange={!!documentEditorState.externalChange}
                                    onExternalChangeHandled={() => setDocumentEditorState(prev => prev.externalChange ? ({ ...prev, externalChange: false }) : prev)}
                                    onInsertSelection={(text, range) => setInsertedSelections(prev => [...prev, { text, ...range }])}
                                    insertedSelectionsCount={insertedSelections.length}
                                    insertedSelections={insertedSelections}
                                    mode="dock"
                                />
                            ) : (
                                <SubAgentWindow
                                    isOpen={subAgentState.isOpen}
                                    mode="dock"
                                    onClose={() => {
                                        // closeSubAgentWindow(true) inside, not a bare isOpen=false:
                                        // the manual close must set the user-closed flag, or the very
                                        // next streamed event reopens the window - measured live in
                                        // a room run, where events never pause long enough to close.
                                        // The animated variant also delays the interactive-stream
                                        // stop (a no-op for every non-browser view) until the
                                        // slide-out has played.
                                        closeBrowserWindowAnimated();
                                    }}
                                    canClose={true}
                                    agentName={subAgentState.agentName}
                                    agentKind={subAgentState.agentKind}
                                    status={subAgentState.status}
                                    presence={subAgentState.presence}
                                    sessionId={currentSessionId}
                                    onIdleContext={handleSubAgentIdleContext}
                                    onOpenWorkspaceFile={openWorkspaceFileAt}
                                    currentFile={subAgentState.currentFile}
                                    codeContent={subAgentState.codeContent}
                                    artifactFile={subAgentState.artifactFile || subAgentState.currentFile}
                                    artifactCode={subAgentState.artifactCode || subAgentState.codeContent}
                                    artifactStatus={subAgentState.artifactStatus}
                                    onArtifactChange={handleArtifactChange}
                                    consoleLines={subAgentState.consoleLines}
                                    steps={subAgentState.steps}
                                    browserFrame={subAgentState.browserFrame}
                                    browserUrl={subAgentState.browserUrl}
                                    interactive={subAgentState.interactive}
                                    coder={subAgentState.coder}
                                    research={subAgentState.research}
                                    document={subAgentState.document}
                                    librarian={subAgentState.librarian}
                                    browser={subAgentState.browser}
                                />
                            )}
                        </div>
                    )}
                </div>
            </div>
            {/* Active Tools Panel Moved Inline. Only in the chat the run belongs to:
                the store is global, and A's runtime panel has no business over B. */}
            {workflowBelongsHere && <VAFWorkflowRuntime />}

            {/* Browser live view, tiled to the LEFT of the Workflow Runtime window (which is
                ~500px wide on lg) so the two visual windows sit side by side instead of overlapping. */}
            {workflowBelongsHere && workflowPanelOpen && !browserTileClosed && (
                <BrowserLiveTile
                    frame={subAgentState.browserFrame}
                    url={subAgentState.browserUrl}
                    agentName={subAgentState.agentName || 'Browser Agent'}
                    rightOffset={500}
                    onClose={() => setBrowserTileClosed(true)}
                />
            )}

            {/* Right-click selected text → copy + brief confirmation toast */}
            <CopyOnRightClick />

            {/* Stop-button ripple portal — rendered at document.body level to bypass all overflow:hidden parents */}
            {stopPulsing && stopBtnPos && typeof document !== 'undefined' && createPortal(
                <>
                    {[0, 1, 2].map(i => (
                        <span key={i} style={{
                            position: 'fixed',
                            left: stopBtnPos.x,
                            top: stopBtnPos.y,
                            width: 36, height: 36,
                            transform: 'translate(-50%, -50%)',
                            borderRadius: '50%',
                            backgroundColor: 'rgba(239,68,68,0.45)',
                            pointerEvents: 'none',
                            zIndex: 99999,
                            animation: 'stopRipple 1.1s ease-out infinite',
                            animationDelay: `${i * 0.37}s`,
                        }} />
                    ))}
                </>,
                document.body
            )}

            {/* Context Window Modal - Clean & Professional */}
            {isWorkspaceModalOpen && (workspaceView === 'index' || workspaceInfo?.path) && (
                <div className="fixed inset-0 bg-black/60 backdrop-blur-sm z-[100] flex items-center justify-center p-4 max-md:p-0 animate-in fade-in duration-200">
                    <div className="relative bg-white w-full max-w-[1320px] h-[90vh] rounded-2xl shadow-2xl overflow-hidden flex flex-col animate-in zoom-in-95 duration-200 border border-gray-200 max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0">
                        {/* Header */}
                        <div className="shrink-0 px-8 py-5 border-b border-gray-100 bg-gray-50/80 max-md:px-4">
                            <div className="flex items-center max-md:flex-wrap">
                                <h3 className="text-2xl font-bold text-gray-900 flex items-center gap-3 min-w-0 max-md:text-lg">
                                    <Folder className="text-gray-800 shrink-0" size={22} />
                                    {workspaceView === 'index' ? (
                                        <span className="truncate">My Workspaces</span>
                                    ) : (
                                        <>
                                            <span className="truncate">{workspaceInfo?.displayName || workspaceInfo?.name}</span>
                                            <span className="text-[10px] font-bold text-violet-700 bg-violet-100 px-2 py-0.5 rounded shrink-0">
                                                Chat Workspace
                                            </span>
                                        </>
                                    )}
                                </h3>
                                {workspaceView === 'index' && (
                                    <div className="relative ml-3 flex min-w-0 max-w-md flex-1 items-center max-md:order-last max-md:ml-0 max-md:mt-3 max-md:w-full max-md:max-w-none max-md:flex-none">
                                        {workspaceSearching
                                            ? <Loader2 size={14} className="pointer-events-none absolute left-3 animate-spin text-gray-400" />
                                            : <Search size={14} className="pointer-events-none absolute left-3 text-gray-400" />}
                                        <input
                                            value={workspaceSearch}
                                            onChange={e => setWorkspaceSearch(e.target.value)}
                                            placeholder="Search names and file contents…"
                                            className="w-full rounded-lg border border-gray-200 bg-white py-2 pl-8 pr-8 text-sm font-normal text-gray-800 placeholder:text-gray-400 focus:border-violet-300 focus:outline-none"
                                        />
                                        {workspaceSearch && (
                                            <button onClick={() => setWorkspaceSearch('')} className="absolute right-2 rounded p-1 text-gray-400 hover:text-gray-700" title="Clear search"><X size={14} /></button>
                                        )}
                                    </div>
                                )}
                                <button
                                    onClick={closeWorkspaceModal}
                                    className="ml-auto shrink-0 p-2 hover:bg-gray-200 rounded-full transition-colors text-gray-400 hover:text-gray-700"
                                >
                                    <span className="sr-only">Close</span>
                                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>
                                </button>
                            </div>
                        </div>

                        {/* Explorer toolbar: Back / Up / address bar / refresh / upload (folder view only) */}
                        {workspaceView === 'folder' && workspaceInfo?.path && (
                        <div className="shrink-0 flex items-center gap-2 border-b border-gray-100 bg-white px-6 py-2.5">
                            <button
                                onClick={() => {
                                    if (workspaceNavHist.length === 0 && !workspaceInfo?.subpath) {
                                        // Leaving the folder pane is a navigation like any other: the
                                        // draft row and the menu belong to the folder behind it.
                                        setWorkspaceNewFolder(null);
                                        setWorkspaceMenu(null);
                                        setWorkspaceView('index');
                                        refreshAllWorkspaces();
                                    }
                                    else { workspaceGoBack(); }
                                }}
                                className="rounded-lg p-2 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800"
                                title={workspaceNavHist.length === 0 && !workspaceInfo?.subpath ? 'All workspaces' : 'Back'}
                            >
                                <ArrowLeft size={16} />
                            </button>
                            {/* Address bar */}
                            <div className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden rounded-lg border border-gray-200 bg-gray-50/60 px-3 py-1.5 font-mono text-xs text-gray-500">
                                <Folder size={12} className="shrink-0 text-amber-400" />
                                <button
                                    onClick={() => navigateWorkspace('')}
                                    className={cn('shrink-0 rounded px-1 py-0.5 hover:bg-violet-100 hover:text-violet-700', !workspaceInfo.subpath && 'font-semibold text-gray-700')}
                                >
                                    {workspaceInfo.name}
                                </button>
                                {workspaceInfo.subpath.split('/').filter(Boolean).map((seg, i, segs) => (
                                    <Fragment key={i}>
                                        <ChevronRight size={11} className="shrink-0 text-gray-300" />
                                        <button
                                            onClick={() => navigateWorkspace(segs.slice(0, i + 1).join('/'))}
                                            className={cn('truncate rounded px-1 py-0.5 hover:bg-violet-100 hover:text-violet-700', i === segs.length - 1 && 'font-semibold text-gray-700')}
                                        >
                                            {seg}
                                        </button>
                                    </Fragment>
                                ))}
                            </div>
                            <span className="shrink-0 text-[11px] text-gray-300">
                                {workspaceInfo.dirs.length + workspaceInfo.files.length} {workspaceInfo.dirs.length + workspaceInfo.files.length === 1 ? 'item' : 'items'}
                            </span>
                            <button
                                onClick={() => refreshWorkspace()}
                                className="rounded-lg p-2 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800"
                                title="Refresh"
                            >
                                <RefreshCw size={15} />
                            </button>
                            <button
                                onClick={() => workspaceFileInputRef.current?.click()}
                                disabled={workspaceUploading}
                                className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-gray-900 px-3 py-2 text-xs font-semibold text-white transition-colors hover:bg-gray-700 disabled:opacity-50 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                            >
                                {workspaceUploading ? <Loader2 size={13} className="animate-spin" /> : <Upload size={13} />}
                                {workspaceUploading ? 'Uploading…' : 'Upload'}
                            </button>
                        </div>
                        )}

                        {/* Central index: ALL of this user's workspaces (live + orphaned), incl. those from deleted chats */}
                        {workspaceView === 'index' && (
                            <div className="vaf-scroll relative min-h-0 flex-1 overflow-y-auto px-4 py-3">
                                <div className="flex items-center justify-between px-3 pb-1">
                                    <span className="text-[11px] text-gray-300">
                                        {workspaceSearch.trim()
                                            ? `${visibleWorkspaces.length} of ${allWorkspaces.length} ${allWorkspaces.length === 1 ? 'workspace' : 'workspaces'}`
                                            : `${allWorkspaces.length} ${allWorkspaces.length === 1 ? 'workspace' : 'workspaces'}`}
                                    </span>
                                    <div className="flex items-center gap-1">
                                        <button onClick={() => setShowWorkspaceLegend(v => !v)} className={cn("rounded-lg p-2 transition-colors hover:bg-gray-100 hover:text-gray-800", showWorkspaceLegend ? "bg-gray-100 text-gray-800" : "text-gray-500")} title="What do the colors mean?"><Info size={15} /></button>
                                        <button onClick={() => refreshAllWorkspaces()} className="rounded-lg p-2 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800" title="Refresh"><RefreshCw size={15} /></button>
                                    </div>
                                </div>
                                {showWorkspaceLegend && (
                                    <div className="mx-3 mb-1 space-y-1.5 rounded-xl border border-gray-200 bg-gray-50 px-3 py-2.5 text-[11px] leading-relaxed text-gray-600">
                                        <div className="flex items-center gap-2"><Folder size={16} strokeWidth={1} className="shrink-0 text-amber-400" fill="#fde68a" /><span>Workspace of an active chat. Its name is the chat&apos;s title (or a name you set via Rename).</span></div>
                                        <div className="flex items-center gap-2"><Folder size={16} strokeWidth={1} className="shrink-0 text-gray-300" fill="#f3f4f6" /><span>Files kept from a deleted chat (<span className="rounded bg-amber-100 px-1 py-px text-[9px] font-bold text-amber-700">chat deleted</span>). Deleting a chat never deletes its files. These sort to the end.</span></div>
                                        <div className="flex items-center gap-2"><span className="ml-[3px] mr-[3px] h-2.5 w-2.5 shrink-0 rounded-full bg-emerald-500 ring-2 ring-white" /><span>The chat you have open right now.</span></div>
                                        <div className="text-gray-400">Rename changes only the display name. Delete removes the folder and all its files permanently.</div>
                                    </div>
                                )}
                                <div className="grid content-start gap-1 p-2 [grid-template-columns:repeat(auto-fill,minmax(150px,1fr))]">
                                    {visibleWorkspaces.map(w => (
                                        <div
                                            key={w.sessionId}
                                            role="button"
                                            tabIndex={0}
                                            onClick={() => openWorkspace(w.sessionId)}
                                            onKeyDown={(e) => { if (e.key === 'Enter') openWorkspace(w.sessionId); }}
                                            className={cn(
                                                "group relative flex cursor-pointer flex-col items-center gap-1 rounded-xl border px-2 py-3 text-center transition-colors",
                                                w.sessionId === currentSessionId
                                                    ? "border-emerald-300 bg-emerald-50/50"
                                                    : "border-transparent hover:border-violet-100 hover:bg-violet-50/60"
                                            )}
                                            title={w.sessionId === currentSessionId ? `${w.displayName} — current chat` : w.displayName}
                                        >
                                            {w.sessionId === currentSessionId && (
                                                <span
                                                    className="absolute left-1.5 top-1.5 z-10 h-2.5 w-2.5 rounded-full bg-emerald-500 ring-2 ring-white"
                                                    title="Current chat"
                                                />
                                            )}
                                            <div className="absolute right-1.5 top-1.5 flex gap-1 opacity-0 transition-opacity group-hover:opacity-100">
                                                <button onClick={(e) => { e.stopPropagation(); renameWorkspace(w.sessionId, w.displayName); }} className="rounded-full bg-white p-1.5 text-gray-400 shadow-sm hover:bg-violet-100 hover:text-violet-600" title="Rename"><Edit2 size={13} /></button>
                                                <button onClick={(e) => { e.stopPropagation(); setWorkspaceDeleteTarget({ name: w.displayName, isDir: true, items: w.fileCount + w.folderCount, kind: 'workspace', sessionId: w.sessionId }); }} className="rounded-full bg-white p-1.5 text-gray-400 shadow-sm hover:bg-red-100 hover:text-red-600" title="Delete workspace"><Trash2 size={13} /></button>
                                            </div>
                                            <Folder size={44} strokeWidth={1} className={w.orphan ? 'text-gray-300' : 'text-amber-400'} fill={w.orphan ? '#f3f4f6' : '#fde68a'} />
                                            <span className="line-clamp-2 w-full break-words text-xs font-medium leading-tight text-gray-800">{w.displayName}</span>
                                            {w.orphan && <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[9px] font-bold text-amber-700">chat deleted</span>}
                                            <span className="text-[10px] text-gray-300">
                                                {(() => {
                                                    const parts: string[] = [];
                                                    if (w.fileCount) parts.push(`${w.fileCount} ${w.fileCount === 1 ? 'file' : 'files'}`);
                                                    if (w.folderCount) parts.push(`${w.folderCount} ${w.folderCount === 1 ? 'folder' : 'folders'}`);
                                                    return parts.length ? parts.join(' · ') : 'empty';
                                                })()}
                                            </span>
                                            {workspaceSearchHits?.[w.sessionId] && (
                                                <div className="w-full space-y-0.5">
                                                    {workspaceSearchHits[w.sessionId].files.slice(0, 2).map(f => (
                                                        <div key={f.path} className="truncate rounded bg-violet-50 px-1 py-0.5 text-[9px] text-violet-700" title={f.snippet ? `${f.path} - "${f.snippet}"` : f.path}>{f.path}</div>
                                                    ))}
                                                    {(workspaceSearchHits[w.sessionId].files.length > 2 || workspaceSearchHits[w.sessionId].truncated) && (
                                                        <div className="text-[9px] text-gray-400">
                                                            {workspaceSearchHits[w.sessionId].files.length > 2 ? `+${workspaceSearchHits[w.sessionId].files.length - 2} more` : 'more matches'}
                                                        </div>
                                                    )}
                                                </div>
                                            )}
                                        </div>
                                    ))}
                                    {allWorkspaces.length > 0 && visibleWorkspaces.length === 0 && (
                                        <div className="col-span-full flex h-48 items-center justify-center text-sm text-gray-300">
                                            {workspaceSearching ? 'Searching…' : `No matches for "${workspaceSearch.trim()}".`}
                                        </div>
                                    )}
                                    {allWorkspaces.length === 0 && (
                                        <div className="col-span-full flex h-48 items-center justify-center text-sm text-gray-300">No workspaces yet.</div>
                                    )}
                                </div>
                            </div>
                        )}

                        {/* File browser (folders + files, scoped to the chat folder) */}
                        {workspaceView === 'folder' && workspaceInfo?.path && (
                        <div
                            ref={workspaceBrowserRef}
                            className={cn(
                                "vaf-scroll relative min-h-0 flex-1 overflow-y-auto px-4 py-3 transition-colors",
                                workspaceDragOver && "bg-violet-50/60"
                            )}
                            onContextMenu={(e) => openWorkspaceMenu(e, null)}
                            onDragOver={(e) => { e.preventDefault(); setWorkspaceDragOver(true); }}
                            onDragLeave={() => setWorkspaceDragOver(false)}
                            onDrop={(e) => {
                                e.preventDefault();
                                setWorkspaceDragOver(false);
                                const dropped = Array.from(e.dataTransfer.files || []);
                                if (dropped.length) uploadWorkspaceFiles(dropped);
                            }}
                        >
                            {workspaceDragOver && (
                                <div className="pointer-events-none absolute inset-3 z-10 flex items-center justify-center rounded-xl border-2 border-dashed border-violet-300 bg-violet-50/80 text-sm font-semibold text-violet-600">
                                    Drop files to upload into {workspaceInfo.subpath ? workspaceInfo.subpath.split('/').pop() : workspaceInfo.name}
                                </div>
                            )}
                            {/* Explorer-style icon grid */}
                            <div className="grid content-start gap-1 p-2 [grid-template-columns:repeat(auto-fill,minmax(130px,1fr))]">
                                {workspaceNewFolder && (
                                    <div className="flex flex-col items-center gap-1 rounded-xl border border-dashed border-violet-200 bg-violet-50/40 px-2 py-3 text-center">
                                        <Folder size={44} strokeWidth={1} className="text-amber-300" fill="#fef3c7" />
                                        <input
                                            autoFocus
                                            value={workspaceNewFolder.value}
                                            onChange={(ev) => setWorkspaceNewFolder({ value: ev.target.value, error: null })}
                                            // Escape is not handled here: it is level 102 of the
                                            // window's ladder, which answers before this input ever
                                            // sees the press. A branch here would read live and be dead.
                                            onKeyDown={(ev) => { if (ev.key === 'Enter') createWorkspaceFolder(); }}
                                            placeholder="New folder"
                                            className="w-full rounded border border-violet-200 bg-white px-1 py-0.5 text-center text-xs font-medium text-gray-800 outline-none placeholder:text-gray-300 focus:border-violet-400"
                                        />
                                        {workspaceNewFolder.error
                                            ? <span className="w-full break-words text-[10px] leading-tight text-red-500">{workspaceNewFolder.error}</span>
                                            : <span className="text-[10px] text-gray-300">Enter creates it, Esc cancels</span>}
                                    </div>
                                )}
                                {workspaceInfo.dirs.map(d => (
                                    <div
                                        key={`dir-${d.name}`}
                                        role="button"
                                        tabIndex={0}
                                        onClick={() => navigateWorkspace(workspaceInfo.subpath ? `${workspaceInfo.subpath}/${d.name}` : d.name)}
                                        onKeyDown={(e) => { if (e.key === 'Enter') navigateWorkspace(workspaceInfo.subpath ? `${workspaceInfo.subpath}/${d.name}` : d.name); }}
                                        onContextMenu={(e) => openWorkspaceMenu(e, d.name)}
                                        className="group relative flex cursor-pointer flex-col items-center gap-1 rounded-xl border border-transparent px-2 py-3 text-center transition-colors hover:border-violet-100 hover:bg-violet-50/60"
                                        title={`${d.name} (${d.items} ${d.items === 1 ? 'item' : 'items'})`}
                                    >
                                        <button
                                            onClick={(e) => { e.stopPropagation(); setWorkspaceDeleteTarget({ name: d.name, isDir: true, items: d.items }); }}
                                            className="absolute right-1.5 top-1.5 rounded-full bg-white p-1.5 text-gray-400 opacity-0 shadow-sm transition-opacity hover:bg-red-100 hover:text-red-600 group-hover:opacity-100"
                                            title={`Delete folder ${d.name}`}
                                        >
                                            <Trash2 size={13} />
                                        </button>
                                        <Folder size={44} strokeWidth={1} className="text-amber-400" fill="#fde68a" />
                                        <span className="line-clamp-2 w-full break-all text-xs font-medium leading-tight text-gray-800">{d.name}</span>
                                        <span className="text-[10px] text-gray-300">{d.items} {d.items === 1 ? 'item' : 'items'}</span>
                                    </div>
                                ))}
                                {workspaceInfo.files.map(f => {
                                    const fileUrl = `${getApiBase()}/api/file?path=${encodeURIComponent(`${workspaceInfo.path}${workspaceInfo.subpath ? `/${workspaceInfo.subpath}` : ''}/${f.name}`)}`;
                                    return (
                                        <div
                                            key={`file-${f.name}`}
                                            role="button"
                                            tabIndex={0}
                                            draggable
                                            onClick={() => openWorkspaceFile(f.name)}
                                            onKeyDown={(e) => { if (e.key === 'Enter') openWorkspaceFile(f.name); }}
                                            onDragStart={(e) => {
                                                // Drag out of the browser (Chromium: DownloadURL)
                                                const abs = fileUrl.startsWith('http') ? fileUrl : `${window.location.origin}${fileUrl}`;
                                                e.dataTransfer.setData('DownloadURL', `application/octet-stream:${f.name}:${abs}`);
                                                e.dataTransfer.setData('text/uri-list', abs);
                                            }}
                                            className="group relative flex cursor-pointer flex-col items-center gap-1 rounded-xl border border-transparent px-2 py-3 text-center transition-colors hover:border-violet-100 hover:bg-violet-50/60"
                                            title={`${f.name} — ${f.modified}`}
                                        >
                                            <div className="absolute right-1.5 top-1.5 flex gap-1 opacity-0 transition-opacity group-hover:opacity-100">
                                                <a
                                                    href={fileUrl}
                                                    download={f.name}
                                                    onClick={(e) => {
                                                        e.stopPropagation();
                                                        // Desktop window: use the native Save-As bridge
                                                        // (QtWebEngine's own download path is brittle).
                                                        // Browser: let the <a download> proceed.
                                                        const api = (window as unknown as { pywebview?: { api?: { save_file_as?: (p: string) => Promise<unknown> } } }).pywebview?.api;
                                                        if (api?.save_file_as) {
                                                            e.preventDefault();
                                                            api.save_file_as(workspaceFileAbsPath(f.name));
                                                        }
                                                    }}
                                                    className="rounded-full bg-white p-1.5 text-gray-400 shadow-sm hover:bg-violet-100 hover:text-violet-700"
                                                    title={`Download ${f.name}`}
                                                >
                                                    <Download size={13} />
                                                </a>
                                                <button
                                                    onClick={(e) => { e.stopPropagation(); setWorkspaceDeleteTarget({ name: f.name, isDir: false }); }}
                                                    className="rounded-full bg-white p-1.5 text-gray-400 shadow-sm hover:bg-red-100 hover:text-red-600"
                                                    title={`Delete ${f.name}`}
                                                >
                                                    <Trash2 size={13} />
                                                </button>
                                            </div>
                                            <FileText size={44} strokeWidth={1} className="text-gray-400" fill="#f9fafb" />
                                            <span className="line-clamp-2 w-full break-all font-mono text-xs leading-tight text-gray-800">{f.name}</span>
                                            <span className="text-[10px] text-gray-300">{f.size >= 1024 ? `${(f.size / 1024).toFixed(1)} KB` : `${f.size} B`}</span>
                                        </div>
                                    );
                                })}
                                {workspaceInfo.dirs.length === 0 && workspaceInfo.files.length === 0 && !workspaceNewFolder && (
                                    <div className="col-span-full flex h-48 items-center justify-center text-sm text-gray-300">
                                        This folder is empty - drop files here to upload, or right-click for a new folder.
                                    </div>
                                )}
                            </div>
                            {workspaceMenu && (
                                <div
                                    className="absolute z-30 w-[200px] rounded-lg border border-gray-200 bg-white py-1 shadow-xl"
                                    style={{ left: workspaceMenu.x, top: workspaceMenu.y }}
                                    onMouseDown={(ev) => ev.stopPropagation()}
                                    // Sealed like the mousedown half: preventDefault alone does not stop
                                    // the event reaching the pane's own handler, which would re-anchor the
                                    // menu under the cursor and drop the folder it was opened for.
                                    onContextMenu={(ev) => { ev.preventDefault(); ev.stopPropagation(); }}
                                >
                                    {workspaceMenu.dirName && (
                                        <>
                                            <button
                                                onClick={() => navigateWorkspace(workspaceInfo.subpath ? `${workspaceInfo.subpath}/${workspaceMenu.dirName}` : workspaceMenu.dirName!)}
                                                className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs text-gray-700 hover:bg-gray-50"
                                            >
                                                <FolderOpen size={12} className="text-gray-400" />
                                                Open folder
                                            </button>
                                            <button
                                                onClick={() => {
                                                    const d = workspaceInfo.dirs.find(x => x.name === workspaceMenu.dirName);
                                                    setWorkspaceDeleteTarget({ name: workspaceMenu.dirName!, isDir: true, items: d?.items });
                                                    setWorkspaceMenu(null);
                                                }}
                                                className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs text-gray-700 hover:bg-gray-50"
                                            >
                                                <Trash2 size={12} className="text-gray-400" />
                                                Delete folder…
                                            </button>
                                        </>
                                    )}
                                    <button
                                        onClick={() => { setWorkspaceNewFolder({ value: '', error: null }); setWorkspaceMenu(null); }}
                                        className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs text-gray-700 hover:bg-gray-50"
                                    >
                                        <FolderPlus size={12} className="text-gray-400" />
                                        New folder…
                                    </button>
                                    <button
                                        onClick={() => { setWorkspaceMenu(null); workspaceFileInputRef.current?.click(); }}
                                        className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs text-gray-700 hover:bg-gray-50"
                                    >
                                        <Upload size={12} className="text-gray-400" />
                                        Upload files…
                                    </button>
                                </div>
                            )}
                        </div>
                        )}

                        {/* Delete confirmation dialog */}
                        {workspaceDeleteTarget && (
                            <div className="absolute inset-0 z-20 flex items-center justify-center bg-black/30 backdrop-blur-[2px] animate-in fade-in duration-150">
                                <div className="w-full max-w-sm rounded-2xl border border-gray-200 bg-white p-5 shadow-2xl animate-in zoom-in-95 duration-150">
                                    <div className="flex items-start gap-3">
                                        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-red-100 text-red-600">
                                            <Trash2 size={16} />
                                        </div>
                                        <div className="min-w-0">
                                            <div className="text-sm font-bold text-gray-900">
                                                Delete {workspaceDeleteTarget.kind === 'workspace' ? 'workspace' : workspaceDeleteTarget.isDir ? 'folder' : 'file'}?
                                            </div>
                                            <p className="mt-1 text-xs leading-relaxed text-gray-500">
                                                <span className="font-mono font-semibold text-gray-700">{workspaceDeleteTarget.name}</span>
                                                {workspaceDeleteTarget.isDir
                                                    ? ` and everything inside it (${workspaceDeleteTarget.items ?? 0} ${(workspaceDeleteTarget.items ?? 0) === 1 ? 'item' : 'items'}) will be permanently deleted.`
                                                    : ' will be permanently deleted.'}
                                                {' '}This cannot be undone.
                                            </p>
                                        </div>
                                    </div>
                                    <div className="mt-4 flex justify-end gap-2">
                                        <button
                                            onClick={() => setWorkspaceDeleteTarget(null)}
                                            disabled={workspaceDeleting}
                                            className="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-semibold text-gray-600 transition-colors hover:bg-gray-50 disabled:opacity-50"
                                        >
                                            Cancel
                                        </button>
                                        <button
                                            onClick={deleteWorkspaceEntry}
                                            disabled={workspaceDeleting}
                                            className="inline-flex items-center gap-1.5 rounded-lg bg-red-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-700 disabled:opacity-50"
                                        >
                                            {workspaceDeleting ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
                                            {workspaceDeleting ? 'Deleting…' : 'Delete'}
                                        </button>
                                    </div>
                                </div>
                            </div>
                        )}

                        {/* Footer hint */}
                        <div className="shrink-0 border-t border-gray-100 bg-gray-50/60 px-8 py-2.5">
                            <p className="text-xs text-gray-400">
                                Drag files in to upload, drag files out to save them — the agent sees everything here instantly.
                            </p>
                            <input
                                ref={workspaceFileInputRef}
                                type="file"
                                multiple
                                className="hidden"
                                onChange={(e) => {
                                    const files = Array.from(e.target.files || []);
                                    if (files.length) uploadWorkspaceFiles(files);
                                    e.target.value = '';
                                }}
                            />
                        </div>
                    </div>
                </div>
            )}

            {isContextModalOpen && contextStats && (
                <div className="fixed inset-0 bg-black/60 backdrop-blur-sm z-[100] flex items-center justify-center p-4 max-md:p-0 animate-in fade-in duration-200">
                    <div className="bg-white w-full max-w-[1320px] min-h-[720px] max-h-[90vh] rounded-2xl shadow-2xl overflow-hidden flex flex-col animate-in zoom-in-95 duration-200 border border-gray-200 max-md:max-w-none max-md:min-h-0 max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0">
                        {/* Header */}
                        <div className="shrink-0 px-8 py-6 border-b border-gray-100 bg-gray-50/80 max-md:px-4 max-md:py-4">
                            <div className="flex justify-between items-start">
                                <div>
                                    <div className="flex items-center gap-4 max-md:flex-wrap max-md:gap-2">
                                        <h3 className="text-2xl font-bold text-gray-900 flex items-center gap-2 max-md:text-xl">
                                            <Activity className="text-gray-800" />
                                            Context Window
                                        </h3>
                                        <div className="flex items-center gap-2 px-3 py-1 bg-white rounded-lg border border-gray-200 shadow-sm self-center">
                                            <span className="text-xs font-mono font-bold text-gray-700">{contextStats.tokens.toLocaleString()} / {contextStats.max_tokens.toLocaleString()} {tMain('tokens')}</span>
                                            <span className="text-[10px] font-bold text-violet-700 bg-violet-100 px-1.5 py-0.5 rounded">{contextStats.percent}%</span>
                                            <span className="w-px h-3 bg-gray-200 mx-1"></span>
                                            <span className="text-xs font-medium text-gray-500">{contextStats.message_count} messages</span>
                                        </div>
                                        {/* Memory Learning Badge */}
                                        {contextStats.user_turn_count !== undefined && (
                                            <div className="flex items-center gap-2 px-3 py-1 bg-violet-50 rounded-lg border border-violet-200 shadow-sm self-center" title="Memory Learning: After every 15 messages, VAF analyzes the conversation and stores important facts to long-term memory">
                                                <span className="text-xs font-medium text-violet-700">{tMain('memoryLearning')}:</span>
                                                <div className="flex items-center gap-1">
                                                    <div className="h-1.5 w-16 bg-violet-200 rounded-full overflow-hidden">
                                                        <div
                                                            className="h-full bg-violet-500 transition-all duration-300"
                                                            style={{ width: `${((contextStats.user_turn_count % (contextStats.compaction_interval || 15)) / (contextStats.compaction_interval || 15)) * 100}%` }}
                                                        />
                                                    </div>
                                                    <span className="text-xs font-mono font-bold text-violet-600">
                                                        {contextStats.user_turn_count % (contextStats.compaction_interval || 15)}/{contextStats.compaction_interval || 15}
                                                    </span>
                                                </div>
                                            </div>
                                        )}
                                        {/* The context bar says what this conversation is
                                            carrying; Usage says what it has cost so far.
                                            Reaching the second from the first saves the
                                            trip through Settings, which is where the
                                            question actually arises. */}
                                        <button
                                            type="button"
                                            onClick={() => {
                                                // Close this one first: it sits above the settings
                                                // dialog, so opening Usage behind it looked like the
                                                // button had done nothing.
                                                setIsContextModalOpen(false);
                                                setSettingsInitialTab('usage');
                                                setIsSettingsOpen(true);
                                            }}
                                            className="flex items-center gap-1.5 px-3 py-1 rounded-lg border border-gray-200 text-xs font-medium text-gray-600 hover:bg-gray-50 self-center transition-colors"
                                            title={tMain('usageButtonTitle')}
                                        >
                                            <Activity className="w-3.5 h-3.5" /> {tMain('usageButton')}
                                        </button>
                                    </div>
                                    <p className="text-sm text-gray-500 mt-1">
                                        How your context window is being used
                                    </p>
                                </div>
                                <button
                                    onClick={() => setIsContextModalOpen(false)}
                                    className="p-2 hover:bg-gray-200 rounded-full transition-colors text-gray-400 hover:text-gray-700"
                                >
                                    <span className="sr-only">Close</span>
                                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>
                                </button>
                            </div>
                        </div>

                        {/* Diagram area with legend */}
                        <div className="flex px-8 py-6 flex-1 min-h-0 gap-6 max-md:flex-col max-md:px-4 max-md:py-4 max-md:gap-4 max-md:overflow-y-auto">
                            {/* Legend - Left side with token count and percentage */}
                            <div className="shrink-0 w-52 flex flex-col justify-start gap-3 text-sm max-md:w-full">
                                <div className="flex items-start gap-2">
                                    <div className="w-3 h-3 rounded-sm bg-gray-800 mt-1 shrink-0"></div>
                                    <div className="min-w-0">
                                        <div className="font-semibold text-gray-700">System Prompt</div>
                                        <div className="text-xs text-gray-500">Instructions, persona, rules</div>
                                        {contextBreakdown && (
                                        <div className="text-xs font-mono text-gray-600 mt-0.5">{Math.round(contextBreakdown.systemEst).toLocaleString()} {tMain('tokens')} · {contextBreakdown.pctOfCapSystem.toFixed(1)}%</div>
                                        )}
                                    </div>
                                </div>
                                <div className="flex items-start gap-2">
                                    <div className="w-3 h-3 rounded-sm bg-violet-400 mt-1 shrink-0" title="Lilac"></div>
                                    <div className="min-w-0">
                                        <div className="font-semibold text-gray-700">Tool Schemas</div>
                                        <div className="text-xs text-gray-500">Available functions & params</div>
                                        {contextBreakdown && (
                                        <div className="text-xs font-mono text-gray-600 mt-0.5">{Math.round(contextBreakdown.toolsEst).toLocaleString()} {tMain('tokens')} · {contextBreakdown.pctOfCapTools.toFixed(1)}%</div>
                                        )}
                                    </div>
                                </div>
                                <div className="flex items-start gap-2">
                                    <div className="w-3 h-3 rounded-sm bg-violet-600 mt-1 shrink-0" title="Violet"></div>
                                    <div className="min-w-0">
                                        <div className="font-semibold text-gray-700">{tMain('conversation')}</div>
                                        <div className="text-xs text-gray-500">Chat history & tool results</div>
                                        {contextBreakdown && (
                                        <div className="text-xs font-mono text-gray-600 mt-0.5">{Math.round(contextBreakdown.historyEst).toLocaleString()} {tMain('tokens')} · {contextBreakdown.pctOfCapHistory.toFixed(1)}%</div>
                                        )}
                                    </div>
                                </div>
                                <div className="border-t border-gray-200 my-2"></div>
                                <div className="flex items-start gap-2">
                                    <div className="w-3 h-3 rounded-sm bg-gradient-to-b from-gray-700 to-violet-600 mt-1 shrink-0"></div>
                                    <div>
                                        <div className="font-semibold text-gray-700">Used</div>
                                        <div className="text-xs text-gray-500">{tMain('totalContextConsumed')}</div>
                                    </div>
                                </div>
                                <div className="flex items-start gap-2">
                                    <div className="w-3 h-3 rounded-sm bg-gray-200 mt-1 shrink-0"></div>
                                    <div>
                                        <div className="font-semibold text-gray-400">Free</div>
                                        <div className="text-xs text-gray-400">{tMain('remainingCapacity')}</div>
                                    </div>
                                </div>
                                {/* Memory Learning Info */}
                                {contextStats.user_turn_count !== undefined && (
                                    <>
                                        <div className="border-t border-violet-200 my-2"></div>
                                        <div className="flex items-start gap-2">
                                            <div className="w-3 h-3 rounded-sm bg-violet-600 mt-1 shrink-0"></div>
                                            <div>
                                                <div className="font-semibold text-violet-700">{tMain('memoryLearning')}</div>
                                                <div className="text-xs text-gray-500">
                                                    Every {contextStats.compaction_interval || 15} messages, VAF analyzes the chat and stores important facts to long-term memory.
                                                </div>
                                                <div className="text-xs text-violet-600 font-mono mt-1">
                                                    Next save in {(contextStats.compaction_interval || 15) - (contextStats.user_turn_count % (contextStats.compaction_interval || 15))} messages
                                                </div>
                                            </div>
                                        </div>
                                    </>
                                )}
                            </div>

                            {/* Diagram - Center (uses contextBreakdown) */}
                            <div className="flex-1 flex flex-col min-h-0 max-md:flex-none max-md:min-h-[300px]">
                                {contextBreakdown && (() => {
                                    const { totalCap, used, systemEst, toolsEst, historyEst } = contextBreakdown;
                                    const freeEst = totalCap - used;

                                    // 2. Layout Configuration
                                    const w = 800;
                                    const h = 500;
                                    const pad = 20;
                                    const nodeW = 20;
                                    const leftX = pad;
                                    const rightX = w - pad - nodeW;
                                    const gap = 30;

                                    // 3. Scale Factor (map tokens to pixels)
                                    const totalAvailableH = h - (pad * 2);
                                    const scale = totalAvailableH / totalCap;

                                    // 4. Calculate Node Heights & Positions
                                    const hSystem = Math.max(2, systemEst * scale);
                                    const hTools = Math.max(2, toolsEst * scale);
                                    const hHistory = Math.max(2, historyEst * scale);

                                    // Center the source group vertically
                                    const totalLeftH = hSystem + hTools + hHistory + (2 * gap);
                                    let currentY = (h - totalLeftH) / 2;

                                    const ySystem = currentY;
                                    currentY += hSystem + gap;
                                    const yTools = currentY;  // Renamed from yRag
                                    currentY += hTools + gap;
                                    const yHistory = currentY;

                                    // Right Nodes (Target) - Stacked without gaps (it's one memory block)
                                    const hUsed = used * scale;
                                    const hFree = freeEst * scale;
                                    const totalRightH = hUsed + hFree;
                                    const yRightStart = (h - totalRightH) / 2;

                                    const yUsed = yRightStart;
                                    const yFree = yUsed + hUsed;

                                    // Target Offsets for Flow (where the ribbon lands on the right bar)
                                    // They stack up exactly on the right side
                                    const yTargetSystem = yUsed;
                                    const yTargetRag = yTargetSystem + hSystem; // Simplified: usually calculated by exact proportion
                                    // Recalculate target heights based on exact left heights to ensure perfect alignment
                                    // Actually, 'used' on right might slightly differ from sum(left) due to estimates.
                                    // For visual coherence, we force the Right Used Bar to match the sum of inputs visually here.

                                    // Better approach for flow:
                                    // Map Left Height -> Target Height directly

                                    // 5. Path Generator (Bezier Ribbon) - Non-interactive
                                    const makeRibbon = (yLeft: number, hLeft: number, yRight: number, color: string) => {
                                        const c1x = leftX + nodeW + 150;
                                        const c2x = rightX - 150;

                                        const p1 = `M ${leftX + nodeW} ${yLeft}`;
                                        const c1 = `C ${c1x} ${yLeft}, ${c2x} ${yRight}, ${rightX} ${yRight}`;
                                        const l1 = `L ${rightX} ${yRight + hLeft}`;
                                        const c2 = `C ${c2x} ${yRight + hLeft}, ${c1x} ${yLeft + hLeft}, ${leftX + nodeW} ${yLeft + hLeft}`;
                                        const z = `Z`;

                                        return (
                                            <path
                                                d={`${p1} ${c1} ${l1} ${c2} ${z}`}
                                                fill={color}
                                                opacity={0.35}
                                                className="transition-all duration-300"
                                            />
                                        );
                                    };

                                    // Node renderer - Non-interactive
                                    const makeNode = (x: number, y: number, w: number, h: number, color: string, label: string, sub: string) => {
                                        return (
                                            <g>
                                                <rect x={x} y={y} width={w} height={h} fill={color} rx="4" />
                                                {h > 15 && (
                                                    <>
                                                        <text x={x + 25} y={y + (h / 2) + 4} className="text-[11px] font-bold fill-gray-700 uppercase">{label}</text>
                                                        <text x={x + 25} y={y + (h / 2) + 18} className="text-[10px] fill-gray-500">{sub}</text>
                                                    </>
                                                )}
                                            </g>
                                        );
                                    };

                                    return (
                                        <div className="w-full bg-gray-50 rounded-xl border border-gray-200 overflow-hidden relative flex-1 min-h-[300px] flex flex-col">
                                            <svg viewBox={`0 0 ${w} ${h}`} className="w-full flex-1 select-none">
                                                <defs>
                                                    <linearGradient id="gradUsed" x1="0%" y1="0%" x2="0%" y2="100%">
                                                        <stop offset="0%" stopColor="#1f2937" />
                                                        <stop offset="50%" stopColor="#a78bfa" />
                                                        <stop offset="100%" stopColor="#7c3aed" />
                                                    </linearGradient>
                                                </defs>

                                                {/* --- RIBBONS (Flows): Gold, Lilac, Violet --- */}
                                                <g>
                                                    {makeRibbon(ySystem, hSystem, yUsed, "#1f2937")}
                                                    {makeRibbon(yTools, hTools, yUsed + hSystem, "#a78bfa")}
                                                    {makeRibbon(yHistory, hHistory, yUsed + hSystem + hTools, "#7c3aed")}
                                                </g>

                                                {/* --- LEFT: Source Components --- */}
                                                {makeNode(leftX, ySystem, nodeW, hSystem, "#1f2937", "System Prompt", `${Math.round(systemEst).toLocaleString()} tokens`)}
                                                {makeNode(leftX, yTools, nodeW, hTools, "#a78bfa", "Tool Schemas", `${Math.round(toolsEst).toLocaleString()} tokens`)}
                                                {makeNode(leftX, yHistory, nodeW, hHistory, "#7c3aed", tMain('conversation'), `${Math.round(historyEst).toLocaleString()} ${tMain('tokens')}`)}

                                                {/* --- RIGHT: Context Usage --- */}
                                                <g>
                                                    <rect x={rightX} y={yUsed} width={nodeW} height={hUsed} fill="url(#gradUsed)" rx="4" />
                                                    <rect x={rightX} y={yFree} width={nodeW} height={hFree} fill="#e5e7eb" rx="4" />

                                                    <text x={rightX - 10} y={yUsed + (hUsed / 2)} textAnchor="end" className="text-[12px] font-bold fill-gray-700">Used</text>
                                                    <text x={rightX - 10} y={yUsed + (hUsed / 2) + 16} textAnchor="end" className="text-[11px] fill-gray-500">{used.toLocaleString()} tokens ({contextStats.percent}%)</text>

                                                    <text x={rightX - 10} y={yFree + (hFree / 2)} textAnchor="end" className="text-[12px] font-bold fill-gray-400">Free</text>
                                                    <text x={rightX - 10} y={yFree + (hFree / 2) + 16} textAnchor="end" className="text-[11px] fill-gray-400">{Math.round(freeEst).toLocaleString()} tokens</text>
                                                </g>
                                            </svg>
                                        </div>
                                    );
                                })()}
                            </div>

                            {/* Brain — same flat style as left legend, no extra box */}
                            <div className="shrink-0 w-52 flex flex-col gap-3 text-sm border-l border-gray-100 pl-4 overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden max-md:w-full max-md:border-l-0 max-md:border-t max-md:pl-0 max-md:pt-3 max-md:overflow-visible">
                                <div className="text-[10px] font-bold text-gray-400 uppercase tracking-widest border-b border-gray-100 pb-1">🧠 Agent Brain</div>

                                {/* Goal */}
                                {brainData?.intent && (
                                    <div className="flex flex-col gap-1">
                                        <div className="text-[10px] font-semibold text-gray-400 uppercase tracking-wider">Goal</div>
                                        <div className="text-xs text-gray-700 leading-relaxed min-h-[1rem] max-h-24 overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
                                            {brainData.intent}
                                        </div>
                                    </div>
                                )}

                                {/* Plan */}
                                {brainData && brainData.plan.length > 0 && (
                                    <div className="flex flex-col gap-1">
                                        <div className="text-[10px] font-semibold text-gray-400 uppercase tracking-wider">Plan</div>
                                        <div className="flex flex-col gap-0.5 min-h-[1rem] max-h-40 overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
                                            {brainData.plan.map((step, i) => (
                                                <div key={i} className="flex items-start gap-1.5 text-xs text-gray-700">
                                                    <span className="shrink-0 font-mono text-[10px] text-gray-400 mt-0.5">{i + 1}.</span>
                                                    <span className="leading-relaxed">{step}</span>
                                                </div>
                                            ))}
                                        </div>
                                    </div>
                                )}

                                {/* Notes */}
                                {brainData && brainData.notes.length > 0 && (
                                    <div className="flex flex-col gap-1">
                                        <div className="text-[10px] font-semibold text-gray-400 uppercase tracking-wider">Notes</div>
                                        <div className="flex flex-col gap-0.5 min-h-[1rem] max-h-32 overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
                                            {brainData.notes.map((n, i) => (
                                                <div key={i} className="flex items-start gap-1.5 text-xs text-gray-600">
                                                    <span className="shrink-0 text-gray-300 mt-0.5">·</span>
                                                    <span className="leading-relaxed">{n}</span>
                                                </div>
                                            ))}
                                        </div>
                                    </div>
                                )}

                                {/* Team */}
                                {brainData && brainData.agents.length > 0 && (
                                    <div className="flex flex-col gap-1">
                                        <div className="text-[10px] font-semibold text-gray-400 uppercase tracking-wider">Team</div>
                                        <div className="flex flex-col gap-1.5 min-h-[1rem] max-h-32 overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
                                            {brainData.agents.map((a, i) => {
                                                const dot = a.status === 'running' ? 'bg-emerald-500 animate-pulse'
                                                    : a.status === 'failed' ? 'bg-red-500'
                                                    : a.status === 'needs_clarification' ? 'bg-amber-400 animate-pulse'
                                                    : 'bg-gray-400';
                                                return (
                                                    <div key={i} className="flex items-start gap-1.5">
                                                        <span className={cn('shrink-0 mt-1 h-1.5 w-1.5 rounded-full', dot)} />
                                                        <div className="min-w-0">
                                                            <div className="text-[11px] font-semibold text-gray-800 truncate">{a.agent_type.replace(/_/g, ' ')}</div>
                                                            {a.task && <div className="text-[10px] text-gray-500 truncate">{a.task}</div>}
                                                            {a.question && <div className="text-[10px] text-amber-600 truncate">❓ {a.question}</div>}
                                                        </div>
                                                    </div>
                                                );
                                            })}
                                        </div>
                                    </div>
                                )}

                                {!brainData && <div className="text-xs text-gray-400 italic">Loading…</div>}
                                {brainData && !brainData.intent && brainData.plan.length === 0 && brainData.notes.length === 0 && brainData.agents.length === 0 && (
                                    <div className="text-xs text-gray-400 italic">Nothing active</div>
                                )}
                            </div>

                            {/* Tasks — same flat style, own column */}
                            <div className="shrink-0 w-44 flex flex-col gap-3 text-sm border-l border-gray-100 pl-4 overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
                                <div className="text-[10px] font-bold text-gray-400 uppercase tracking-widest border-b border-gray-100 pb-1">✅ Tasks</div>
                                {brainData && brainData.tasks.length > 0 ? (
                                    <div className="flex flex-col gap-1 min-h-[1rem] max-h-full overflow-y-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
                                        {brainData.tasks.map((t, i) => (
                                            <div key={i} className="flex items-start gap-1.5 text-xs">
                                                <span className={cn('shrink-0 mt-0.5 leading-none', t.status === 'done' ? 'text-emerald-500' : 'text-amber-400')}>
                                                    {t.status === 'done' ? '✓' : '○'}
                                                </span>
                                                <span className={cn('leading-relaxed', t.status === 'done' ? 'text-gray-400 line-through' : 'text-gray-700')}>
                                                    {t.text}
                                                </span>
                                            </div>
                                        ))}
                                    </div>
                                ) : (
                                    brainData && <div className="text-xs text-gray-400 italic">No tasks</div>
                                )}
                            </div>
                        </div>

                    </div>
                </div>
            )}

            {/* Model download toast (success / error) */}
            {downloadToast.show && (
                <div className="fixed bottom-8 left-1/2 -translate-x-1/2 z-[85] animate-in fade-in slide-in-from-bottom-4 duration-300 max-md:w-[calc(100vw-2rem)] max-md:max-w-none">
                    <div className={cn(
                        "px-4 py-3 rounded-xl shadow-lg border text-sm font-medium",
                        downloadToast.notice ? "bg-white border-gray-200 text-gray-800"
                            : downloadToast.success ? "bg-green-50 border-green-200 text-green-800" : "bg-red-50 border-red-200 text-red-800"
                    )}>
                        {downloadToast.message}
                    </div>
                </div>
            )}

            {/* ── Sub-agent palette ──────────────────────────────────────────
                The specialists the agent can hand work to, opened by the plus
                below the globe. Sized like the memory graph modal on purpose:
                the app's two "browse everything" surfaces should feel like one
                surface. The strip under the header explains what picking one
                does, as a sequence rather than a sentence - three stages light
                up in turn (opacity only, so it costs no repaint work). */}
            {subAgentPaletteOpen && (
                <div
                    className="fixed inset-0 z-[85] flex items-center justify-center p-4 max-md:p-0"
                    onClick={() => setSubAgentPaletteOpen(false)}
                    role="dialog"
                    aria-modal="true"
                    aria-label={tMain('subAgentPaletteAria')}
                >
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[95vw] h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header (DESIGN: modal header, gray palette) */}
                        <div className="flex items-center justify-between p-6 border-b border-gray-200 shrink-0 bg-gray-50 z-10 max-md:p-4 max-md:gap-2">
                            <div className="flex items-center gap-3 min-w-0">
                                {/* dark:bg override like the memory modal's badge: gray-900 is a
                                    deliberate dark-in-light surface, so on the dark theme it would
                                    sit dark-on-dark and read as an empty square. */}
                                <div className="w-10 h-10 rounded-xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center shrink-0 max-md:w-9 max-md:h-9">
                                    <Bot size={20} className="text-white" />
                                </div>
                                <div className="min-w-0">
                                    <h2 className="text-xl font-bold text-gray-900 max-md:text-base truncate">{tMain('subAgentPaletteTitle')}</h2>
                                    <p className="text-sm text-gray-500 truncate">{tMain('subAgentPaletteSubtitle')}</p>
                                </div>
                            </div>
                            <div className="flex items-center gap-1 shrink-0">
                                {/* The explanation, on demand: the card shows itself once
                                    and this brings it back. Hidden where the card is. */}
                                <button
                                    type="button"
                                    onClick={() => (subAgentHelpOpen ? closeSubAgentHelp() : openSubAgentHelpByHand())}
                                    aria-pressed={subAgentHelpOpen}
                                    aria-label={tMain('subAgentPaletteHelp')}
                                    title={tMain('subAgentPaletteHelp')}
                                    className={cn(
                                        'p-2 rounded-lg transition-colors max-md:hidden',
                                        subAgentHelpOpen
                                            ? 'bg-gray-100 text-gray-700'
                                            : 'text-gray-400 hover:text-gray-700 hover:bg-gray-100'
                                    )}
                                >
                                    <Info size={20} />
                                </button>
                                <button
                                    onClick={() => setSubAgentPaletteOpen(false)}
                                    className="p-2 rounded-lg text-gray-400 hover:text-gray-700 hover:bg-gray-100 transition-colors shrink-0"
                                    aria-label={tMain('subAgentPaletteClose')}
                                >
                                    <X size={20} />
                                </button>
                            </div>
                        </div>

                        <div className="relative flex min-h-0 flex-1">
                            {/* Search, then the specialists as tiles - the whole width now,
                                the explanation floats over it as a card. A click anywhere
                                on this side puts a visible card away. */}
                            <div
                                className="flex min-h-0 flex-1 flex-col p-6 max-md:p-4"
                                onClick={() => { if (subAgentHelpOpen) closeSubAgentHelp(); }}
                            >
                                {/* Small screens lose the drawing (it needs its own width, and
                                    the rail it explains is hidden there), so the sentence has
                                    to carry the explanation alone. */}
                                <p className="hidden max-md:block mb-3 text-xs leading-relaxed text-gray-500">
                                    {tMain('subAgentPaletteExplain')}
                                </p>
                                <div className="relative flex-none">
                                    <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
                                    <input
                                        type="text"
                                        value={subAgentQuery}
                                        onChange={(e) => setSubAgentQuery(e.target.value)}
                                        placeholder={tMain('subAgentPaletteSearch')}
                                        aria-label={tMain('subAgentPaletteSearch')}
                                        className="w-full rounded-xl border border-gray-200 bg-white py-2.5 pl-9 pr-9 text-sm text-gray-900 placeholder:text-gray-400 outline-none transition-colors focus:border-gray-400"
                                    />
                                    {subAgentQuery && (
                                        <button
                                            onClick={() => setSubAgentQuery('')}
                                            aria-label={tMain('subAgentPaletteSearch')}
                                            className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded-md p-1 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700"
                                        >
                                            <X size={14} />
                                        </button>
                                    )}
                                </div>

                                {(() => {
                                    const q = subAgentQuery.trim().toLowerCase();
                                    // Only what this account may actually run. `tools` is the
                                    // per-user list the server now filters by the account
                                    // allowlist, so a sub-agent the admin took away never
                                    // reaches this panel - offering it and refusing the click
                                    // afterwards would be worse than not offering it.
                                    const runnable = new Set(tools.map(t => t.name));
                                    const entries = HOTBAR_KINDS
                                        .filter(kind => runnable.has(SUBAGENT_TOOL_BY_KIND[kind]))
                                        .map(kind => {
                                        const cap = kind.charAt(0).toUpperCase() + kind.slice(1);
                                        return {
                                            kind,
                                            name: tMain(`subAgent${cap}Name` as never) as string,
                                            desc: tMain(`subAgent${cap}Desc` as never) as string,
                                            Icon: SUBAGENT_TRADE_ICON[kind],
                                        };
                                    });
                                    // Matching on the tool name too: someone who knows the agent
                                    // as "coding_agent" from the logs should find it by that.
                                    const shown = q
                                        ? entries.filter(e =>
                                            e.name.toLowerCase().includes(q) ||
                                            e.desc.toLowerCase().includes(q) ||
                                            SUBAGENT_TOOL_BY_KIND[e.kind].includes(q))
                                        : entries;
                                    if (!shown.length) {
                                        return (
                                            <p className="mt-6 text-center text-sm text-gray-400">
                                                {tMain('subAgentPaletteEmpty')}
                                            </p>
                                        );
                                    }
                                    return (
                                        <div className="mt-4 min-h-0 flex-1 overflow-y-auto pr-1">
                                            {/* Fixed tracks, not a column count: a tile is 352px wide on every
                                                screen and the row simply holds as many as fit, so a wide
                                                window shows more tiles instead of wider ones. Phones get
                                                the one full-width column. */}
                                            <div className="grid gap-3 [grid-template-columns:repeat(auto-fill,352px)] max-md:[grid-template-columns:1fr]">
                                                {shown.map(({ kind, name, desc, Icon }) => {
                                                    const picked = hotbarPicks.includes(kind);
                                                    return (
                                                        <button
                                                            key={kind}
                                                            type="button"
                                                            onClick={() => toggleHotbarPick(kind)}
                                                            aria-pressed={picked}
                                                            className={cn(
                                                                'relative flex items-start gap-3 overflow-hidden rounded-2xl border px-4 py-[18px] text-left transition-colors',
                                                                picked
                                                                    ? 'border-gray-400 bg-gray-50'
                                                                    : 'border-gray-200 bg-white hover:border-gray-300 hover:bg-gray-50'
                                                            )}
                                                        >
                                                            {picked && (
                                                                <Check size={15} strokeWidth={2.5}
                                                                    className="absolute right-3 top-3 z-10 text-gray-900" />
                                                            )}
                                                            <Icon
                                                                size={92}
                                                                strokeWidth={1.6}
                                                                aria-hidden="true"
                                                                style={{ color: 'rgb(var(--sfc-gray-200))' }}
                                                                className="pointer-events-none absolute -bottom-[18px] -right-[14px]"
                                                            />
                                                            {/* The agent itself - no frame around it, the way it
                                                                appears everywhere else - wearing the tool of this
                                                                trade. `lite` drops the heavier idle animation:
                                                                several of these are on screen at once. */}
                                                            <span className="relative z-10 flex-none h-[56px] w-[56px]">
                                                                {/* The specialist wears its own accent: the BODY takes the
                                                                    trade's colour, the eye stays white, so the agent is
                                                                    still the same creature and you can tell which one it
                                                                    is before reading the name. The colour is not repeated
                                                                    here - the wrapper carries the accent class this tile
                                                                    already uses for its badge and the tint reads it as
                                                                    `currentColor`, so the dark theme re-points both at
                                                                    once and there is no second list to keep in step.
                                                                    The CODER keeps the plain body on purpose, for the
                                                                    reason SUBAGENT_ACCENT states: its window is a code
                                                                    editor, black and white like the tools it imitates. */}
                                                                <span className={cn('block origin-top-left scale-[1.556]',
                                                                    kind !== 'coder' && SUBAGENT_ACCENT[kind].icon)}>
                                                                    <AgentAvatar mode="idle" lite noScene
                                                                        tint={kind === 'coder' ? undefined
                                                                            : { body: 'currentColor', ...SPECIALIST_SKIN }} />
                                                                </span>
                                                                <span className={cn(
                                                                    'absolute -bottom-1.5 -right-1.5 flex h-[27px] w-[27px] items-center justify-center rounded-full border-[1.5px] border-gray-300 bg-white',
                                                                    SUBAGENT_ACCENT[kind].icon
                                                                )}>
                                                                    <Icon size={15} strokeWidth={2.4} />
                                                                </span>
                                                            </span>

                                                            <span className="relative z-10 min-w-0 flex-1">
                                                                <span className="block text-base font-bold leading-tight text-gray-900">{name}</span>
                                                                <span className="mt-1.5 block text-xs leading-relaxed text-gray-500">{desc}</span>
                                                            </span>
                                                        </button>
                                                    );
                                                })}
                                            </div>
                                        </div>
                                    );
                                })()}
                            </div>

                            {/* The explanation as a CARD over the tiles, top right, where the
                                rail it explains sits in the real window - one step darker
                                than the surface under it (gray-50 folds BELOW white in dark).
                                It shows itself on the first visit and leaves after
                                HOTBAR_HELP_AUTO_MS, the thin bar under it counting that
                                down; the info button in the header brings it back. What
                                picking one does, drawn rather than listed: the pointer opens
                                the hotbar, picks a tile, and the pick takes its seat in the
                                rail beside the globe - then the same in reverse. Styles and
                                the shared 12s timeline: globals.css. */}
                            {subAgentHelpOpen && (
                            <div
                                className="absolute right-6 top-6 z-20 w-[520px] max-w-[calc(100%-3rem)] rounded-2xl border border-gray-200 bg-gray-50 shadow-2xl flex flex-col gap-4 px-6 pt-4 pb-6 animate-in fade-in zoom-in-95 duration-200 max-md:hidden"
                                role="note"
                                aria-label={tMain('subAgentPaletteHelp')}
                                onClick={(e) => e.stopPropagation()}
                            >
                                <div className="flex items-center justify-between">
                                    <span className="text-sm font-semibold text-gray-900">{tMain('subAgentPaletteHelp')}</span>
                                    <button
                                        type="button"
                                        onClick={closeSubAgentHelp}
                                        aria-label={tMain('subAgentPaletteHelpClose')}
                                        className="rounded-lg p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700"
                                    >
                                        <X size={16} />
                                    </button>
                                </div>
                                {/* Order matters: the window and its rail icons first, the
                                    panel last, so the panel that opens sits OVER the icons
                                    the way the real one does. */}
                                <div className="vaf-hb-demo h-[380px] flex-none" aria-hidden="true">
                                    <div className="vaf-hb-window-blur" />
                                    <div className="vaf-hb-window" />
                                    <div className="vaf-hb-dot vaf-hb-globe"><Globe size={24} strokeWidth={2.2} /></div>
                                    <div className="vaf-hb-dot vaf-hb-slot"><Code2 size={24} strokeWidth={2.4} /></div>
                                    <div className="vaf-hb-dot vaf-hb-plus"><Plus size={20} strokeWidth={2.4} /></div>
                                    <div className="vaf-hb-popup">
                                        <div className="vaf-hb-tile"><span className="vaf-hb-pick" /></div>
                                        <div className="vaf-hb-tile" />
                                        <div className="vaf-hb-tile" />
                                        <div className="vaf-hb-tile" />
                                        <div className="vaf-hb-tile" />
                                        <div className="vaf-hb-tile" />
                                    </div>
                                    <div className="vaf-hb-cursor">
                                        <span className="vaf-hb-ring" />
                                        <MousePointer2 size={22} className="fill-current" />
                                    </div>
                                </div>
                                <p className="mx-auto max-w-[380px] flex-none text-center text-xs leading-relaxed text-gray-500">
                                    {tMain('subAgentPaletteExplain')}
                                </p>
                                {/* The time the card gives itself, as a bar running out. Its
                                    duration is the timer's own constant, set inline, so the
                                    stylesheet cannot hold a second number. */}
                                {subAgentHelpAuto && (
                                    <div
                                        className="vaf-hb-help-bar"
                                        style={{ animationDuration: `${HOTBAR_HELP_AUTO_MS}ms` }}
                                        aria-hidden="true"
                                    />
                                )}
                            </div>
                            )}
                        </div>
                    </div>
                </div>
            )}

            {/* Changing model overlay (API ↔ Local): show ~5s then reload */}
            {showChangingModelOverlay && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60 backdrop-blur-sm cursor-wait" />
                    <div className="relative bg-white rounded-2xl shadow-2xl p-8 flex flex-col items-center gap-4 animate-in fade-in zoom-in-95 duration-300">
                        <div className="relative">
                            <div className="w-16 h-16 border-4 border-gray-100 border-t-gray-900 rounded-full animate-spin" />
                            <div className="absolute inset-0 flex items-center justify-center">
                                <Loader2 size={24} className="text-gray-900" />
                            </div>
                        </div>
                        <div className="text-center">
                            <h3 className="text-lg font-bold text-gray-900">Changing model</h3>
                            <p className="text-sm text-gray-500 mt-1">Switching provider and updating model…</p>
                        </div>
                    </div>
                </div>
            )}

            <VoiceCallLayer
                ws={ws}
                sessionId={currentSessionId}
                mainBusy={isGenerating || isWorkflowRunning || isSubAgentRunning || loading}
                onLocalMessage={(role, content, kind) => {
                    setMessages(prev => [...prev, { role, content, timestamp: Date.now(), kind }]);
                }}
            />
            <VoiceEnrollmentCall
                open={voiceCallOpen}
                ws={ws}
                displayName={currentUser?.username || 'Ich'}
                onClose={(saved) => {
                    setVoiceCallOpen(false);
                    if (saved) ws?.send(JSON.stringify({ type: 'speaker_profile_get' }));
                    if (enrollThenCallRef.current) {
                        // Enrollment was offered from the call button: on
                        // success go straight into the call the user wanted;
                        // on abort just return to the chat (no Settings).
                        enrollThenCallRef.current = false;
                        if (saved) useVoiceCallStore.getState().start();
                    } else {
                        setIsSettingsOpen(true);
                    }
                }}
            />
            {showEnrollOffer && (
                <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm"
                    onClick={() => setShowEnrollOffer(false)}>
                    <div className="w-[420px] max-w-[calc(100vw-2rem)] rounded-2xl border border-black/10 dark:border-white/10 bg-white dark:bg-[#1f1f1f] shadow-2xl p-5"
                        onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center gap-3 mb-2">
                            <AgentAvatar mode="permission" />
                            <p className="text-sm font-semibold text-gray-800 dark:text-gray-200">{tMain('voiceEnrollOfferTitle')}</p>
                        </div>
                        <p className="text-sm text-gray-600 dark:text-gray-400">{tMain('voiceEnrollOfferText')}</p>
                        <div className="flex items-center justify-end gap-2 mt-4">
                            <button type="button"
                                onClick={() => {
                                    localStorage.setItem('vaf_voice_enroll_skipped', '1');
                                    setShowEnrollOffer(false);
                                    useVoiceCallStore.getState().start();
                                }}
                                className="px-3 py-2 text-sm font-medium rounded-lg text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-white/10">
                                {tMain('voiceEnrollOfferSkip')}
                            </button>
                            <button type="button"
                                onClick={() => {
                                    setShowEnrollOffer(false);
                                    enrollThenCallRef.current = true;
                                    setVoiceCallOpen(true);
                                }}
                                className="px-4 py-2 text-sm font-medium rounded-lg bg-gray-900 hover:bg-black text-white dark:bg-[#e6e6e6] dark:hover:bg-[#f5f5f5] dark:text-[#181818]">
                                {tMain('voiceEnrollOfferSetup')}
                            </button>
                        </div>
                    </div>
                </div>
            )}
            <SettingsModal
                isOpen={isSettingsOpen}
                onClose={handleSettingsClose}
                config={config}
                onSave={handleSaveConfig}
                speakerProfile={speakerProfile}
                onStartVoiceEnrollment={() => {
                    setIsSettingsOpen(false);
                    setVoiceCallOpen(true);
                }}
                onDeleteSpeakerProfile={() => ws?.send(JSON.stringify({ type: 'speaker_profile_delete' }))}
                onRefreshSpeakerProfile={() => ws?.send(JSON.stringify({ type: 'speaker_profile_get' }))}
                availableModels={availableModels}
                apiModels={apiModels}
                onFetchApiModels={fetchApiModels}
                onRefreshLocalModels={refreshLocalModels}
                onRequestModelPreview={requestModelPreview}
                onConfirmModelDownload={downloadModel}
                onCloseModelPreview={() => setModelPreviewData(null)}
                modelPreviewData={modelPreviewData}
                downloadModelStatus={downloadModelStatus}
                onCancelModelDownload={cancelModelDownload}
                tools={tools}
                onRefreshTools={() => ws?.send(JSON.stringify({ type: 'get_tools' }))}
                onCreateCustomTool={(name, code, sharedWith) => {
                    setIsCustomToolSaving(true);
                    setCustomToolBackendError(null);
                    ws?.send(JSON.stringify({ type: 'create_custom_tool', name, code, shared_with: sharedWith }));
                }}
                onUpdateCustomTool={(name, code, sharedWith) => {
                    setIsCustomToolSaving(true);
                    setCustomToolBackendError(null);
                    ws?.send(JSON.stringify({ type: 'update_custom_tool', name, code, shared_with: sharedWith }));
                }}
                onDeleteCustomTool={(name) => {
                    setIsCustomToolSaving(true);
                    setCustomToolBackendError(null);
                    ws?.send(JSON.stringify({ type: 'delete_custom_tool', name }));
                }}
                customToolUsers={customToolUsers}
                onGetCustomToolUsers={() => ws?.send(JSON.stringify({ type: 'get_custom_tool_users' }))}
                isCustomToolSaving={isCustomToolSaving}
                customToolBackendError={customToolBackendError}
                workflows={workflows}
                onCreateWorkflow={(data) => {
                    setIsWorkflowSaving(true);
                    setWorkflowBackendError(null);
                    ws?.send(JSON.stringify({ type: 'create_workflow', ...data }));
                }}
                onUpdateWorkflow={(data) => {
                    setIsWorkflowSaving(true);
                    setWorkflowBackendError(null);
                    ws?.send(JSON.stringify({ type: 'update_workflow', ...data }));
                }}
                onDeleteWorkflow={(id) => {
                    setIsWorkflowSaving(true);
                    setWorkflowBackendError(null);
                    ws?.send(JSON.stringify({ type: 'delete_workflow', workflow_id: id }));
                }}
                isWorkflowSaving={isWorkflowSaving}
                workflowBackendError={workflowBackendError}
                skills={skills}
                onCreateSkill={(data) => {
                    setIsSkillSaving(true);
                    setSkillBackendError(null);
                    ws?.send(JSON.stringify({ type: 'create_skill', ...data }));
                }}
                onUpdateSkill={(data) => {
                    setIsSkillSaving(true);
                    setSkillBackendError(null);
                    ws?.send(JSON.stringify({ type: 'update_skill', ...data }));
                }}
                onDeleteSkill={(id) => {
                    setIsSkillSaving(true);
                    setSkillBackendError(null);
                    ws?.send(JSON.stringify({ type: 'delete_skill', skill_id: id }));
                }}
                onUploadSkill={(filename, base64, override) => {
                    setIsSkillSaving(true);
                    setSkillBackendError(null);
                    ws?.send(JSON.stringify({ type: 'upload_skill', filename, data: base64, override }));
                }}
                isSkillSaving={isSkillSaving}
                skillBackendError={skillBackendError}
                skillSavedTick={skillSavedTick}
                mcpServers={mcpServers}
                onRefreshMcpServers={() => ws?.send(JSON.stringify({ type: 'get_mcp_servers' }))}
                onSaveMcpServer={(d) => { setIsMcpSaving(true); setMcpBackendError(null); ws?.send(JSON.stringify({ type: 'create_mcp_server', ...d })); }}
                onDeleteMcpServer={(name) => { setIsMcpSaving(true); setMcpBackendError(null); ws?.send(JSON.stringify({ type: 'delete_mcp_server', name })); }}
                isMcpSaving={isMcpSaving}
                mcpBackendError={mcpBackendError}
                onTestMcpServer={(cfg) => { setIsMcpTesting(true); setMcpTestResult(null); ws?.send(JSON.stringify({ type: 'test_mcp_server', ...cfg })); }}
                mcpTestResult={mcpTestResult}
                isMcpTesting={isMcpTesting}
                trustedSources={trustedSources}
                onAddTrustedSource={(categoryId, name, url) => ws?.send(JSON.stringify({ type: 'add_trusted_source', category_id: categoryId, name, url }))}
                onRemoveTrustedSource={(domain, is_custom) => ws?.send(JSON.stringify({ type: 'remove_trusted_source', domain, is_custom }))}
                onDeleteTrustedCategory={(categoryId) => ws?.send(JSON.stringify({ type: 'delete_trusted_category', category_id: categoryId }))}
                onRequestTrustedSources={() => { setTrustedSourcesError(null); ws?.send(JSON.stringify({ type: 'get_trusted_sources' })); }}
                onCreateTrustedCategory={(name) => ws?.send(JSON.stringify({ type: 'create_trusted_category', name }))}
                trustedSourcesError={trustedSourcesError}
                automations={automations}
                currentUser={currentUser}
                onLogout={() => {
                    forgetWorkflowState();
                    setSettingsInitialTab(null);
                    setIsSettingsOpen(false);
                    if (typeof window !== 'undefined') {
                        window.location.replace(`${window.location.origin}/login`);
                    } else {
                        router.replace('/login');
                    }
                }}
                apiBase={getApiBase()}
                initialTab={settingsInitialTab ?? undefined}
                initialChatJump={settingsChatJump}
                onChatJumpConsumed={() => setSettingsChatJump(null)}
                onOpenInbox={() => { handleSettingsClose(); setIsInboxOpen(true); }}
                onRefreshConfig={() => ws?.send(JSON.stringify({ type: 'get_config' }))}
                connectionLabel={connectionLabel}
                isConnected={isConnected}
                showIdleState={showIdleState}
                onReconnect={() => { if (!isConnected) { setStatus('connecting'); setReconnectAttempt((a) => a + 1); } }}
                onCreateAutomationSubmit={createAutomationSubmit as SettingsModalProps['onCreateAutomationSubmit']}
                onAutomationCreated={refreshAutomations}
                onDeleteAutomation={deleteAutomation}
                deletingAutomationId={deletingAutomationId}
                onDeleteAutomationAnimationEnd={onDeleteAutomationAnimationEnd}
                automationNotes={automationNotes}
                automationTodos={automationTodos}
                onSendPlannerMessage={(msg) => { if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg)); }}
                userTimeFormat={userTimeFormat}
                calendarVersion={calendarVersion}
                onOpenAutomationCalendar={() => { if (ws?.readyState === WebSocket.OPEN) { ws.send(JSON.stringify({ type: 'get_automation_notes' })); ws.send(JSON.stringify({ type: 'get_automation_todos' })); } }}
            />
            <InboxWindow
                isOpen={isInboxOpen}
                onClose={() => setIsInboxOpen(false)}
                version={inboxVersion}
                onOpenInChannel={(jump) => {
                    // The channel windows live inside Settings: open it on Connections with the jump.
                    setSettingsChatJump(jump);
                    setSettingsInitialTab('connections');
                    setIsSettingsOpen(true);
                }}
                onOpenInbound={() => {
                    // Same road as a chat jump: the Inbound window lives inside Settings too.
                    setSettingsChatJump({ channel: 'front_office' });
                    setSettingsInitialTab('connections');
                    setIsSettingsOpen(true);
                }}
                onOpenRoom={(roomId, name) => {
                    pendingRoomOpenRef.current = roomId;
                    if (roomView?.room.roomId !== roomId) setRoomOpening({ roomId, name });
                    ws?.send(JSON.stringify({ type: 'open_room', room_id: roomId }));
                }}
            />
            <AutomationCalendarModal
                isOpen={isAutomationPopupOpen}
                onClose={() => setIsAutomationPopupOpen(false)}
                currentUser={currentUser}
                automations={automations}
                automationNotes={automationNotes}
                automationTodos={automationTodos}
                onSendPlannerMessage={(msg) => { if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg)); }}
                userTimeFormat={userTimeFormat}
                onSubmitCreateAutomation={createAutomationSubmit}
                onAutomationCreated={refreshAutomations}
                calendarVersion={calendarVersion}
                onEditAutomation={(auto) => setEditingAutomationFromCalendar({
                    id: auto.id,
                    name: auto.name,
                    prompt: auto.prompt ?? auto.description ?? '',
                    frequency: auto.frequency,
                    time: auto.time,
                    weekday: auto.weekday ?? undefined,
                    day: auto.day ?? undefined,
                })}
            />
            <NotificationsModal
                isOpen={isNotificationsOpen}
                onClose={() => setIsNotificationsOpen(false)}
                notifications={notifications}
                onFetchComplete={setNotifications}
                userTimeFormat={userTimeFormat}
                currentUser={currentUser}
                onSecuritySeen={(ts) => {
                    setSecuritySeenTs(ts);
                    try { localStorage.setItem('vaf_logs_seen_ts', ts); } catch { /* private mode */ }
                }}
            />
            <AnnouncementModal
                isOpen={announcement !== null}
                onClose={handleAnnouncementClose}
                variant={announcement === 'changelog' ? 'changelog' : 'intro'}
                versionDisplay={formatVersion(rawVersion).display}
                channel={formatVersion(rawVersion).channel}
                entry={announcement === 'changelog' ? latestEntry() : null}
            />
            {editingAutomationFromCalendar && (
                <CreateAutomationPopup
                    isOpen={true}
                    onClose={() => setEditingAutomationFromCalendar(null)}
                    initialDate={new Date()}
                    initialHour={(() => { const p = (editingAutomationFromCalendar.time || '06:00').split(':'); return Math.max(0, Math.min(23, parseInt(p[0], 10) || 0)); })()}
                    initialMinute={(() => { const p = (editingAutomationFromCalendar.time || '06:00').split(':'); return Math.max(0, Math.min(59, parseInt(p[1], 10) || 0)); })()}
                    editTask={editingAutomationFromCalendar}
                    onCreated={() => { setEditingAutomationFromCalendar(null); refreshAutomations(); }}
                    onSubmit={createAutomationSubmit}
                    onDelete={(taskId) => { deleteAutomation(taskId); setEditingAutomationFromCalendar(null); refreshAutomations(); }}
                />
            )}
            {/* The room's own panel: what it is, when it was opened, and everybody in
                it with their role, what that role may send, what they say they are, and
                when they were last heard from. Sized like Settings because it holds the
                same sort of content - the first version was a narrow list that answered
                none of those questions and looked like a tooltip that had got away. */}
            {roomMembersOpen && roomView && (
                <div className="fixed inset-0 z-[85] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60" onClick={() => setRoomMembersOpen(false)} />
                    <div className={cn(
                        "relative bg-white dark:bg-[#181818] rounded-2xl shadow-2xl w-full flex flex-col border border-gray-200 dark:border-[#2a2a2a] overflow-hidden transition-[max-width,height] duration-300",
                        roomPanelTab === 'history' ? "max-w-7xl h-[90vh]" : "max-w-3xl h-[80vh]")}>

                        <div className="flex items-center gap-3 px-6 py-4 border-b border-gray-200 dark:border-[#2a2a2a] shrink-0">
                            <div className="w-9 h-9 rounded-xl bg-gray-900 dark:bg-[#e6e6e6] flex items-center justify-center shrink-0">
                                <Users className="w-5 h-5 text-white dark:text-[#181818]" />
                            </div>
                            <div className="min-w-0 flex-1">
                                <div className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6] truncate">
                                    {roomView.room.title}
                                </div>
                                <div className="text-xs text-gray-500 dark:text-[#8a8a8a] truncate">
                                    {tMain('roomMembersTitle')}
                                </div>
                            </div>
                            <button onClick={() => setRoomMembersOpen(false)}
                                className="p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-[#242424] text-gray-400 shrink-0">
                                <X size={16} />
                            </button>
                        </div>

                        {/* Two questions, two tabs. "Who is in this room" and "who is on
                            what" are different questions, and answering the second one
                            inside the member list would bury it under everybody who has
                            nothing running. Same tab shape the sub-agent window uses. */}
                        <div className="flex items-end gap-1 px-6 pt-2 border-b border-gray-200 dark:border-[#2a2a2a] shrink-0">
                            {([['members', tMain('roomTabMembers')] as const,
                               ...(roomView.room.canInvite && !roomView.room.closed
                                   ? [['invite', tMain('roomTabInvite')] as const] : []),
                               ['history', tMain('roomTabTasks')] as const]).map(([key, label]) => (
                                <button key={key} type="button" role="tab"
                                    aria-selected={roomPanelTab === key}
                                    onClick={() => {
                                        setRoomPanelTab(key);
                                        // One door instead of two: the tab that used to
                                        // list work per member IS the record now, and it
                                        // fetches when it is opened rather than riding in
                                        // the payload polled every three seconds.
                                        if (key === 'history') {
                                            setRoomHistoryLoading(true);
                                            ws?.send(JSON.stringify({
                                                type: 'room_task_history',
                                                room_id: roomView.room.roomId,
                                            }));
                                        }
                                        if (key === 'invite') requestRoomInviteCandidates();
                                    }}
                                    className={cn(
                                        "flex-none rounded-t-lg border border-b-0 px-3 py-1.5 text-[12px]",
                                        roomPanelTab === key
                                            ? "border-gray-200 dark:border-[#2f2f2f] bg-gray-50 dark:bg-[#202020] font-semibold text-gray-900 dark:text-[#e6e6e6]"
                                            : "border-transparent text-gray-400 hover:text-gray-700 dark:hover:text-[#c8c8c8]")}>
                                    {label}
                                </button>
                            ))}
                        </div>

                        <div className={cn("flex-1 min-h-0",
                            // The record scrolls in its two columns, so the body around
                            // them must not: an outer scroller swallows the inner ones
                            // and moves the detail whenever the list is dragged.
                            roomPanelTab === 'history' ? "overflow-hidden flex flex-col"
                                                       : "overflow-y-auto")}>
                            {/* What the room IS. A group chat's panel that answered only
                                "who" left the reader without the two things they ask
                                next: what kind of room this is, and since when. */}
                            <div className="px-6 py-4 border-b border-gray-200 dark:border-[#2a2a2a] grid grid-cols-2 md:grid-cols-5 gap-4">
                                {[
                                    [tMain('roomInfoKind'), roomView.room.roomKind || '-'],
                                    [tMain('roomInfoYou'), roomView.room.role || '-'],
                                    [tMain('roomInfoMembers'), String(roomView.room.members ?? 0)],
                                    [tMain('roomInfoCreated'), roomView.room.createdAt
                                        ? new Date(roomView.room.createdAt * 1000).toLocaleString()
                                        : '-'],
                                ].map(([label, value]) => (
                                    <div key={label} className="min-w-0">
                                        <div className="text-[10px] uppercase tracking-wide text-gray-400">{label}</div>
                                        <div className="text-sm text-gray-900 dark:text-[#e6e6e6] truncate">{value}</div>
                                    </div>
                                ))}
                                {/* The record's way in, standing with the other facts about
                                    the room rather than as a third tab: how much this room
                                    has done IS one of those facts, and a tab would have put
                                    it beside "who is here" as if it were a third view of
                                    the same thing. Opening it widens the panel, because a
                                    record is read in two columns and a member list is not. */}
                                {/* A figure among the room's figures. It was a button
                                    for a while and that made two doors to one room -
                                    the tab beside it is the way in now, and a fact does
                                    not need to be clickable to be worth stating. */}
                                <div className="min-w-0">
                                    <div className="text-[10px] uppercase tracking-wide text-gray-400">
                                        {tMain('roomInfoTasks')}
                                    </div>
                                    <div className="text-sm text-gray-900 dark:text-[#e6e6e6] truncate">
                                        {roomHistory.length || (roomView.room.tasks?.length ?? 0)}
                                    </div>
                                </div>
                            </div>
                            {roomView.room.closed && (
                                <div className="px-6 py-2 text-xs text-gray-400 border-b border-gray-200 dark:border-[#2a2a2a]">
                                    {tMain('roomClosedNote')}
                                </div>
                            )}
                            {roomPanelTab === 'history' && (
                                <RoomTaskHistory rows={roomHistory}
                                    loading={roomHistoryLoading}
                                    timeFormat={userTimeFormat} />
                            )}
                            {roomPanelTab === 'invite' && (
                                <RoomInvitePanel view={roomView.room} t={tMain}
                                    candidates={roomInviteCandidates}
                                    filter={roomInviteFilter} setFilter={setRoomInviteFilter}
                                    name={roomInviteName} setName={setRoomInviteName}
                                    agentName={roomInviteAgentName} setAgentName={setRoomInviteAgentName}
                                    ttl={roomInviteTtl} setTtl={setRoomInviteTtl}
                                    text={roomInvitationText} clearText={() => setRoomInvitationText(null)}
                                    copied={roomInviteCopied}
                                    now={roomInviteNow}
                                    timeFormat={userTimeFormat}
                                    onInvite={(account) => {
                                        wsSocketRef.current?.send(JSON.stringify({
                                            type: 'invite_account', room_id: roomView.room.roomId, account }));
                                        setRoomInviteName('');
                                        // The panel repaints from the transcript reply; the
                                        // candidate list is asked for again, because a row just
                                        // changed from "open" to "invited".
                                        window.setTimeout(requestRoomInviteCandidates, 400);
                                    }}
                                    onRevoke={(id) => {
                                        wsSocketRef.current?.send(JSON.stringify({
                                            type: 'revoke_room_invite', room_id: roomView.room.roomId, invitation_id: id }));
                                        if (roomInvitationText?.id === id) setRoomInvitationText(null);
                                        window.setTimeout(requestRoomInviteCandidates, 400);
                                    }}
                                    onShowText={(id) => wsSocketRef.current?.send(JSON.stringify({
                                        type: 'room_invitation_text', room_id: roomView.room.roomId, invitation_id: id }))}
                                    onGenerate={(display, ttl) => wsSocketRef.current?.send(JSON.stringify({
                                        type: 'room_invite_agent', room_id: roomView.room.roomId, display, ttl }))}
                                    onCopy={async (briefing) => {
                                        const ok = await copyText(briefing);
                                        setRoomInviteCopied(!!ok);
                                        window.setTimeout(() => setRoomInviteCopied(false), 2000);
                                    }} />
                            )}
                            {roomPanelTab === 'members' && (<>

                            {/* How far YOUR agent may act on this room's messages. The
                                mode is the user's standing decision (never a frame's),
                                and this is its one control surface: until it existed,
                                "autonomous" was real in the framework and unreachable
                                for the person it belongs to. */}
                            {!!roomView.room.agentPeer && !roomView.room.closed && (
                                <div className="px-6 py-4 border-b border-gray-200 dark:border-[#2a2a2a]">
                                    <div className="text-[10px] uppercase tracking-wide text-gray-400 mb-2">
                                        {tMain('roomAgentModeTitle')}
                                    </div>
                                    <div className="flex items-center gap-2">
                                        {(['observe', 'assist', 'autonomous'] as const).map(mode => (
                                            <button key={mode}
                                                onClick={() => {
                                                    wsSocketRef.current?.send(JSON.stringify({
                                                        type: 'set_room_agent_mode',
                                                        room_id: roomView.room.roomId, mode,
                                                    }));
                                                    wsSocketRef.current?.send(JSON.stringify({
                                                        type: 'open_room', room_id: roomView.room.roomId,
                                                    }));
                                                }}
                                                className={cn(
                                                    "px-3 py-1.5 rounded-lg text-xs font-medium border transition-all",
                                                    roomView.room.agentMode === mode
                                                        ? "bg-gray-900 text-white border-gray-900 dark:bg-[#e6e6e6] dark:text-[#181818] dark:border-[#e6e6e6]"
                                                        : "border-gray-200 text-gray-500 hover:bg-gray-50 dark:border-[#2a2a2a] dark:hover:bg-[#242424]")}>
                                                {tMain(mode === 'observe' ? 'roomModeObserve'
                                                    : mode === 'assist' ? 'roomModeAssist' : 'roomModeAutonomous')}
                                            </button>
                                        ))}
                                    </div>
                                    {/* The hint follows the STORED mode, not the click: it
                                        describes what is actually in force, so it can never
                                        promise a state the server did not accept. */}
                                    <p className="text-[11px] text-gray-400 mt-2">
                                        {tMain(roomView.room.agentMode === 'observe' ? 'roomModeObserveHint'
                                            : roomView.room.agentMode === 'autonomous' ? 'roomModeAutonomousHint'
                                                : 'roomModeAssistHint')}
                                    </p>
                                </div>
                            )}

                            <div className="p-3 space-y-1">
                                {(roomView.room.members_list || []).map(m => (
                                    <div key={m.peer} className="flex items-start gap-3 p-3 rounded-xl hover:bg-gray-50 dark:hover:bg-[#242424]">
                                        <div className={cn(
                                            "w-9 h-9 rounded-full shrink-0 flex items-center justify-center text-xs font-medium",
                                            m.peer === roomView.room.me
                                                ? "bg-gray-900 text-white dark:bg-[#e6e6e6] dark:text-[#181818]"
                                                : "bg-gray-200 text-gray-700 dark:bg-[#2a2a2a] dark:text-[#c8c8c8]")}>
                                            {(m.label || '?').slice(0, 2)}
                                        </div>
                                        <div className="min-w-0 flex-1">
                                            <div className="flex items-center gap-2 flex-wrap">
                                                <span className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6]">{m.label}</span>
                                                <span title={tMain(`roomRole_${m.role}` as never)}
                                                    className="text-[10px] px-1.5 py-0.5 rounded-full bg-gray-100 text-gray-600 dark:bg-[#242424] dark:text-[#c8c8c8]">
                                                    {tMain(`roomRole_${m.role}` as never)}
                                                </span>
                                                {m.protected && (
                                                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-amber-100 text-amber-700 dark:bg-[#2a2418] dark:text-amber-300">
                                                        {tMain('roomInfoHostBadge')}
                                                    </span>
                                                )}
                                                {m.peer === roomView.room.me && (
                                                    <span className="text-[10px] text-gray-400">{tMain('roomInfoYouBadge')}</span>
                                                )}
                                                {/* WHO this member is, and whose. The room derives
                                                    it by recomputing the handle from an account it
                                                    admits, so it is the one thing here a member
                                                    cannot write about itself. A guest that named no
                                                    account carries no badge rather than a guess. */}
                                                {(m.kind === 'human' || m.kind === 'agent') && (
                                                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-gray-100 text-gray-600 dark:bg-[#242424] dark:text-[#c8c8c8]">
                                                        {m.kind === 'human' ? tMain('roomKindHuman') : tMain('roomKindAgent')}
                                                        {m.partnerLabel
                                                            ? ` · ${tMain('roomPairedWith', { who: m.partnerLabel })}`
                                                            : ''}
                                                    </span>
                                                )}
                                            </div>
                                            {/* What this agent says it is good for. A room is
                                                agents deciding who to ask, and a name alone is
                                                nothing to decide on. Shown as self-description:
                                                it grants nothing and a card naming a role changes
                                                no role. */}
                                            <div className="text-xs text-gray-500 dark:text-[#8a8a8a] mt-1">
                                                {m.card?.skills || tMain('roomNoSelfDescription')}
                                            </div>
                                            {m.card?.kind && (
                                                <div className="text-[11px] text-gray-400 mt-0.5">
                                                    {m.card.kind}{m.card.model ? ` \u00b7 ${m.card.model}` : ''}
                                                </div>
                                            )}
                                            {/* Read off the same table the room enforces, so it
                                                cannot promise something that would be refused. */}
                                            <div className="flex flex-wrap gap-1 mt-1.5">
                                                {(m.can || []).map(ability => (
                                                    <span key={ability} className="text-[10px] px-1.5 py-0.5 rounded bg-gray-50 text-gray-500 border border-gray-200 dark:bg-transparent dark:border-[#2a2a2a] dark:text-[#8a8a8a]">
                                                        {ability}
                                                    </span>
                                                ))}
                                            </div>
                                            <div className="text-[11px] text-gray-400 mt-1">
                                                {/* Said as WHEN rather than as "not responding":
                                                    nobody heartbeats a file-only room, so the bare
                                                    flag reads as a fault where none exists. */}
                                                {m.lease
                                                    ? `${tMain('roomInfoLastSeen')}${tCommon('labelSeparator')}${new Date(m.lease * 1000).toLocaleString()}`
                                                    : tMain('roomInfoNeverSeen')}
                                            </div>
                                        </div>
                                        {roomView.room.canManage && !m.protected && m.peer !== roomView.room.me && !roomView.room.closed && (
                                            <button title={tMain('roomKickTitle')}
                                                onClick={() => setPeerToKick({ peer: m.peer, label: m.label })}
                                                className="shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-gray-500 hover:text-red-600 hover:bg-red-50 dark:hover:bg-[#2a2a2a] border border-gray-200 dark:border-[#2a2a2a] transition-colors">
                                                <UserMinus size={13} />
                                                {tMain('roomKickConfirm')}
                                            </button>
                                        )}
                                    </div>
                                ))}
                            </div>
                            </>)}
                        </div>
                    </div>
                </div>
            )}

            {/* Removing one agent. Its own confirmation, and deliberately not the same
                sentence as ending the room: one takes a participant out, the other takes
                everybody out, and a dialog that blurred them would be answered by habit. */}
            {peerToKick && roomView && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60" onClick={() => setPeerToKick(null)} />
                    <div className="relative bg-white dark:bg-[#181818] rounded-2xl shadow-2xl w-full max-w-md border border-gray-200 dark:border-[#2a2a2a] p-6">
                        <div className="flex items-center gap-3 mb-3">
                            <div className="w-9 h-9 rounded-xl bg-red-500/10 flex items-center justify-center shrink-0">
                                <UserMinus className="w-5 h-5 text-red-500" />
                            </div>
                            <div className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6] truncate">
                                {tMain('roomKickTitle')} {peerToKick.label}
                            </div>
                        </div>
                        <p className="text-sm text-gray-600 dark:text-[#8a8a8a] mb-5">{tMain('roomKickBody')}</p>
                        <div className="flex gap-2">
                            <button onClick={() => setPeerToKick(null)}
                                className="flex-1 px-4 py-2 rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-sm text-gray-700 dark:text-[#c8c8c8] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors">
                                {tMain('roomCloseCancel')}
                            </button>
                            <button onClick={() => {
                                ws?.send(JSON.stringify({ type: 'kick_peer', room_id: roomView.room.roomId, peer: peerToKick.peer }));
                                setPeerToKick(null);
                            }}
                                className="flex-1 px-4 py-2 rounded-lg bg-red-600 hover:bg-red-700 text-white text-sm font-medium transition-colors">
                                {tMain('roomKickConfirm')}
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {/* Renaming a room. The topic is a property of the room, not something
                somebody said, so it changes the manifest and never becomes a message. */}
            {roomToRename && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60" onClick={() => setRoomToRename(null)} />
                    <div className="relative bg-white dark:bg-[#181818] rounded-2xl shadow-2xl w-full max-w-md border border-gray-200 dark:border-[#2a2a2a] p-6">
                        <div className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6] mb-4">
                            {tMain('roomRenameTitle')}
                        </div>
                        <input
                            autoFocus
                            value={roomTitleDraft}
                            onChange={e => setRoomTitleDraft(e.target.value)}
                            onKeyDown={e => { if (e.key === 'Escape') setRoomToRename(null); }}
                            className="w-full px-3 py-2 mb-5 rounded-lg border border-gray-200 dark:border-[#2a2a2a] bg-transparent text-sm text-gray-900 dark:text-[#e6e6e6] focus:outline-none focus:border-gray-400"
                        />
                        <div className="flex gap-2">
                            <button onClick={() => setRoomToRename(null)}
                                className="flex-1 px-4 py-2 rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-sm text-gray-700 dark:text-[#c8c8c8] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors">
                                {tMain('roomCloseCancel')}
                            </button>
                            <button onClick={() => {
                                const title = roomTitleDraft.trim();
                                if (title) ws?.send(JSON.stringify({ type: 'rename_room', room_id: roomToRename.roomId, title }));
                                setRoomToRename(null);
                            }}
                                className="flex-1 px-4 py-2 rounded-lg bg-gray-900 dark:bg-[#e6e6e6] dark:text-[#181818] text-white text-sm font-medium transition-colors">
                                {tMain('roomRenameSave')}
                            </button>
                        </div>
                    </div>
                </div>
            )}
            {/* Closing a room. A dialog IS right here, unlike for reading one: this is a
                decision, it cannot be undone, and it takes access away from agents that
                are not in front of this screen to object. */}
            {roomToClose && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60" onClick={() => setRoomToClose(null)} />
                    <div className="relative bg-white dark:bg-[#181818] rounded-2xl shadow-2xl w-full max-w-md border border-gray-200 dark:border-[#2a2a2a] p-6">
                        <div className="flex items-center gap-3 mb-3">
                            <div className="w-9 h-9 rounded-xl bg-red-500/10 flex items-center justify-center shrink-0">
                                <Trash2 className="w-5 h-5 text-red-500" />
                            </div>
                            <div className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6]">
                                {tMain('roomCloseTitle')}
                            </div>
                        </div>
                        <p className="text-sm text-gray-600 dark:text-[#8a8a8a] mb-5">
                            {tMain('roomCloseBody')}
                        </p>
                        <div className="flex gap-2">
                            <button
                                onClick={() => setRoomToClose(null)}
                                className="flex-1 px-4 py-2 rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-sm text-gray-700 dark:text-[#c8c8c8] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors"
                            >
                                {tMain('roomCloseCancel')}
                            </button>
                            <button
                                disabled={deleteArmedIn > 0}
                                onClick={() => {
                                    ws?.send(JSON.stringify({ type: 'delete_room', room_id: roomToClose.roomId }));
                                    setRoomToClose(null);
                                }}
                                className="flex-1 px-4 py-2 rounded-lg bg-red-600 hover:bg-red-700 disabled:bg-red-600/40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                            >
                                <span className="inline-flex items-center justify-center gap-2">
                                    {deleteArmedIn > 0
                                        ? (<><Lock className="w-4 h-4" />{deleteArmedIn}</>)
                                        : (<><Unlock className="w-4 h-4" />{tMain('roomCloseConfirm')}</>)}
                                </span>
                            </button>
                        </div>
                    </div>
                </div>
            )}
            {/* Deleting a chat. Same shape as the room dialog above, for the same
                reason: it cannot be undone, and here it also takes the chat's
                attachments with it - which the reader cannot be expected to
                remember, so they are listed rather than summarized. */}
            {chatToDelete && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60" onClick={() => setChatToDelete(null)} />
                    <div className="relative bg-white dark:bg-[#181818] rounded-2xl shadow-2xl w-full max-w-md border border-gray-200 dark:border-[#2a2a2a] p-6">
                        <div className="flex items-center gap-3 mb-3">
                            <div className="w-9 h-9 rounded-xl bg-red-500/10 flex items-center justify-center shrink-0">
                                <Trash2 className="w-5 h-5 text-red-500" />
                            </div>
                            <div className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6]">
                                {tMain('chatDeleteTitle')}
                            </div>
                        </div>
                        <p className="text-sm text-gray-600 dark:text-[#8a8a8a] mb-3">
                            {tMain('chatDeleteBody', { title: chatToDelete.title })}
                        </p>
                        {(() => {
                            // Only chats OPENED in this browser session have their document
                            // list here (`sidebar_documents_restored` arrives on load), so an
                            // empty list means "not known", never "none". That is why the
                            // sentence above already warns about attachments unconditionally
                            // and this block is extra detail rather than the only mention.
                            const docs = (sessionViewerState[chatToDelete.id]?.documents || []);
                            if (!docs.length) return null;
                            return (
                                <div className="mb-4 rounded-xl border border-gray-200 dark:border-[#2a2a2a] p-3">
                                    <div className="text-xs font-medium text-gray-700 dark:text-[#c8c8c8] mb-2">
                                        {tMain('chatDeleteDocs', { count: docs.length })}
                                    </div>
                                    <ul className="space-y-1 max-h-32 overflow-y-auto">
                                        {docs.map((d, i) => (
                                            <li key={`${d.name}-${i}`} className="text-xs text-gray-500 dark:text-[#8a8a8a] truncate">
                                                {d.name}
                                            </li>
                                        ))}
                                    </ul>
                                </div>
                            );
                        })()}
                        <label className="flex items-start gap-2 mb-4 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={archiveOnDelete}
                                onChange={(e) => setArchiveOnDelete(e.target.checked)}
                                className="mt-0.5 accent-gray-900 dark:accent-[#d9d9d9]"
                            />
                            <span className="text-xs text-gray-600 dark:text-[#8a8a8a]">
                                {tMain('chatDeleteArchive')}
                            </span>
                        </label>
                        <div className="flex gap-2">
                            <button
                                onClick={() => setChatToDelete(null)}
                                className="flex-1 px-4 py-2 rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-sm text-gray-700 dark:text-[#c8c8c8] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors"
                            >
                                {tMain('roomCloseCancel')}
                            </button>
                            <button
                                disabled={deleteArmedIn > 0}
                                onClick={() => { performChatDelete({ ...chatToDelete, archive: archiveOnDelete, confirmed: true }); setChatToDelete(null); }}
                                className="flex-1 px-4 py-2 rounded-lg bg-red-600 hover:bg-red-700 disabled:bg-red-600/40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                            >
                                <span className="inline-flex items-center justify-center gap-2">
                                    {deleteArmedIn > 0
                                        ? (<><Lock className="w-4 h-4" />{deleteArmedIn}</>)
                                        : (<><Unlock className="w-4 h-4" />{tMain('chatDeleteConfirm')}</>)}
                                </span>
                            </button>
                        </div>
                    </div>
                </div>
            )}
            {/* Trust Gate Dialog — shown when agent needs confirmation for a risky tool */}
            {gateRequest && (
                <div className="fixed inset-0 z-[80] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60" />
                    <div className="relative bg-white rounded-2xl shadow-2xl w-full max-w-md border border-gray-200 animate-in fade-in zoom-in-95 duration-200">
                        {/* Header */}
                        <div className="flex items-center gap-3 p-5 border-b border-gray-200 bg-amber-50 rounded-t-2xl">
                            <div className="w-9 h-9 rounded-xl bg-amber-500 flex items-center justify-center shrink-0">
                                <svg className="w-5 h-5 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v2m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z" />
                                </svg>
                            </div>
                            <div>
                                <p className="font-semibold text-gray-900 text-sm">{tMain('gateTitle')}</p>
                                <p className="text-xs text-amber-700">{tMain('gateSubtitle')}</p>
                            </div>
                        </div>
                        {/* Body */}
                        <div className="p-5 space-y-3">
                            <div className="flex items-center gap-2">
                                <span className="text-xs font-medium text-gray-500 uppercase tracking-wide">{tMain('gateTool')}</span>
                                <code className="text-sm font-mono bg-gray-100 px-2 py-0.5 rounded text-gray-900">{gateRequest.tool}</code>
                            </div>
                            {gateRequest.args_preview && (
                                <div>
                                    <p className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-1">{tMain('gateArguments')}</p>
                                    <pre className="text-xs font-mono bg-gray-50 border border-gray-200 rounded-lg p-3 whitespace-pre-wrap break-all max-h-32 overflow-y-auto text-gray-800">{gateRequest.args_preview}</pre>
                                    {/* What the preview had to change, so the dialog cannot
                                        quietly differ from what will execute. */}
                                    {(gateRequest.args_preview_neutralized || gateRequest.args_preview_redacted || gateRequest.args_preview_truncated) ? (
                                        <p className="text-[11px] text-amber-600 mt-1">
                                            {[
                                                gateRequest.args_preview_neutralized ? tMain('gateHiddenChars', { count: gateRequest.args_preview_neutralized }) : null,
                                                gateRequest.args_preview_redacted ? tMain('gateSecretsRedacted', { count: gateRequest.args_preview_redacted }) : null,
                                                gateRequest.args_preview_truncated ? tMain('gateTruncated') : null,
                                            ].filter(Boolean).join(' - ')}
                                        </p>
                                    ) : null}
                                    {gateRequest.command_categories?.length ? (
                                        <p className="text-[11px] text-gray-500 mt-1">
                                            {tMain('gateCommandIs', { categories: gateRequest.command_categories.join(', ').replace(/_/g, ' ') })}
                                        </p>
                                    ) : null}
                                </div>
                            )}
                            {gateRequest.reason && (
                                <p className="text-xs text-gray-500">{gateRequest.reason}</p>
                            )}
                        </div>
                        {/* Actions */}
                        <div className="grid grid-cols-2 gap-2 p-5 pt-0">
                            <button
                                onClick={() => answerGate('cancel')}
                                className="px-4 py-2 rounded-lg border border-gray-200 text-gray-600 text-sm font-medium hover:bg-gray-100 transition-colors"
                            >
                                {tCommon('cancel')}
                            </button>
                            <button
                                onClick={() => answerGate('allow_once')}
                                className="px-4 py-2 rounded-lg bg-amber-500 hover:bg-amber-600 text-white text-sm font-medium transition-colors"
                            >
                                {tMain('gateAllowOnce')}
                            </button>
                            {gateRequest.offer_standing !== false && (<>
                            <button
                                onClick={() => answerGate('allow_chat')}
                                title={tMain('gateAllowChatHint')}
                                className="px-4 py-2 rounded-lg border border-amber-300 bg-amber-50 hover:bg-amber-100 text-amber-800 text-sm font-medium transition-colors"
                            >
                                {tMain('gateAllowChat')}
                            </button>
                            <button
                                onClick={() => answerGate('allow_always')}
                                title={gateRequest.always_trusts_folder === false ? tMain('gateAllowAlwaysToolHint') : tMain('gateAllowAlwaysHint')}
                                className="px-4 py-2 rounded-lg bg-gray-900 hover:bg-gray-800 text-white text-sm font-medium transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                            >
                                {tMain('gateAllowAlways')}
                            </button>
                            </>)}
                        </div>
                    </div>
                </div>
            )}
        </main>
    );
}

export default function VAFDashboard() {
    return (
        <Suspense fallback={<AppShellSkeleton />}>
            <VAFDashboardContent />
        </Suspense>
    );
}
