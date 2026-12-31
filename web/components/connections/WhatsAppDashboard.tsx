'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
//
// The WhatsApp window on the shared channel shell. The linked account is the
// agent's own number; each chat's badge says who it is to the agent (owner /
// contact / read-only, the lane's own answer through vaf/core/inbox.chat_mode),
// and the settings hold the agent number, the owner's registered number, who else
// may write, the reply window and the activity chart. Where the agent does NOT answer (a read-only
// sender, or the whole channel with inbound_to_agent off) the person answers
// themselves: a compose box under the chat sends from the agent's number, and the
// Composer on the right drafts into that box (the mail window's assistant on the
// shared lane, never sending anything itself).

import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useTranslations } from 'next-intl';
import { Phone, UserPlus, Trash2, AlertTriangle, BookUser, Sparkles, Loader2 } from 'lucide-react';
import ConfirmDialog from '@/components/ui/ConfirmDialog';
import { Switch, switchWord } from '@/components/ui/Switch';
import { cn } from '@/lib/utils';
import { accountLines, codedText } from '@/lib/apiRefusal';
import { latestGate } from '@/lib/latestOnly';
import { restartNoticeResolved } from '@/lib/whatsappRestartNotice';
import MessagesChart from './MessagesChart';
import ChannelDashboardShell, { BADGE_CLS, BTN, BTN_PRIMARY, FIELD, INPUT, SFC_CHROME, SFC_FILL, ComposeBox, KvRow, SettingsCard, ShellChat, fmtUntil } from './ChannelDashboardShell';

const api = (path: string) => path.startsWith('/') ? path : `/${path}`;

/** Size a textarea to its content: one line at minimum, `maxRows` lines at most, and
 *  beyond that it scrolls (the bar itself is hidden by `scrollbar-hide` in FIELD).
 *  scrollHeight excludes the border while the border-box height includes it, so the
 *  border is added back: without it the field is two pixels short and shows a
 *  scrollbar beside a single line of text. */
function growField(el: HTMLTextAreaElement | null, maxRows: number) {
    if (!el) return;
    const cs = getComputedStyle(el);
    const border = parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth);
    const padding = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
    const line = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.2;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight + border, line * maxRows + padding + border)}px`;
}

// The bridge's answer to a start: one line per account, scrolling when there are many.
const START_REPORT = 'max-h-[30vh] overflow-y-auto whitespace-pre-line break-words [overflow-wrap:anywhere] text-red-600';
const QUIET_BTN = 'text-xs text-gray-500 hover:text-gray-900 disabled:opacity-40 disabled:hover:text-gray-500';

export interface WhatsAppDashboardProps {
    isOpen: boolean;
    onClose: () => void;
    config: any;
    onConfigChange: (key: string, value: any) => void;
    onOpenSetupWizard?: () => void;
    onOpenContacts?: () => void;
    /** Chat to open on arrival (a jump from the contact book or the inbox); null leaves the selection alone. */
    initialChatId?: string | null;
    /** With a jump: run the Composer's draft for that chat (the inbox's "write a draft"), so the person watches it land. */
    initialDraft?: boolean;
}

interface WhatsAppSession {
    chat_id: string;
    phone_number: string;
    name?: string | null;
    session_id?: string;
    type: string;
    last_ts: number;
    message_count: number;
    needs_assign?: boolean;
    display_name?: string | null;
    resolved_e164?: string | null;
    contact_id?: string | null;
    /** What the owner decided about this person: allowed on every channel, denied everywhere,
     *  or null when nobody has decided and the channel switch answers for them. */
    contact_access?: 'allowed' | 'denied' | null;
    /** Does the agent answer this person on WhatsApp right now, and why: the decision above
     *  folded with this channel's Inbound switch by `contacts_store.assistant_reach`. The
     *  switch shows `assistant_answers`; the reason is the line the window explains it with. */
    assistant_answers?: boolean;
    assistant_reason?: 'contact_allowed' | 'contact_denied' | 'front_office_open' | 'not_paired' | string;
    contact_name?: string | null;
    /** When a conversation the agent started still counts as live. It decides nothing about
     *  who is answered (the badge does that); the window shows it and nothing else. */
    reply_window_until?: number | null;
    last_preview?: string;
    unread?: number;
    waits?: boolean;
    waits_reason?: string;
    answered_by_agent?: boolean;
    done?: boolean;
    store_chat_ids?: string[];
}

interface DashboardData {
    linked: boolean;
    sessions: WhatsAppSession[];
    stats_4h: Array<{ bucket_ts: number; count: number }>;
    linked_phone: string | null;
    reply_window_hours?: number;
    inbound_to_agent: boolean;
    owner_numbers: Array<{ phone_number: string; vaf_username?: string | null }>;
    /** Whether this account may register a number for another account by user name (an admin):
     *  the server's own check, so the card shows the name field exactly where it is accepted. */
    may_register_for_others: boolean;
    front_office_contacts: Array<{ name: string | null; phone_number: string }>;
    connected: boolean;
    running: boolean;
    /** An admin's view: {account: its own process runs} over the accounts that are linked and
     *  switched on; null for everybody else. */
    running_by_account: Record<string, boolean> | null;
    enabled: boolean;
    log_path: string | null;
    composer_enabled: boolean;
}

/** What the Composer read, so the panel can say so rather than imply it saw everything. */
interface ComposerMeta { included: number; total: number; truncated: boolean; dropped: number; own_included: number }
/** One exchange with the Composer. Assistant turns hold the draft they produced,
 *  replayed on the next request so a follow-up refines rather than restarts. */
interface ComposerTurn { role: 'user' | 'assistant'; content: string }
/** What a chat's compose box and Composer held when the person switched away. */
interface ComposeStash { composeText: string; turns: ComposerTurn[]; meta: ComposerMeta | null; instruction: string; beforeAssist: string | null }

export default function WhatsAppDashboard({ isOpen, onClose, config, onConfigChange, onOpenSetupWizard, onOpenContacts, initialChatId, initialDraft }: WhatsAppDashboardProps) {
    const t = useTranslations('settings.whatsappDashboard');
    // The reach hints live with the contact book, which is where the full sentence is read;
    // this window borrows them for the switch's title rather than keeping a second wording.
    const tc = useTranslations('settings.contactsDashboard');
    const tcm = useTranslations('common');
    // The words for the server's answers, by their code.
    const ta = useTranslations('settings.whatsappAnswers');
    const [data, setData] = useState<DashboardData | null>(null);
    const [loading, setLoading] = useState(false);
    const [loadFailed, setLoadFailed] = useState(false);
    const [selectedChatId, setSelectedChatId] = useState<string | null>(null);
    const [showSettings, setShowSettings] = useState(false);
    const [ownerAddPhone, setOwnerAddPhone] = useState('');
    const [ownerAddUsername, setOwnerAddUsername] = useState('');
    const [ownerAddError, setOwnerAddError] = useState<string | null>(null);
    const [restarting, setRestarting] = useState(false);
    const [relinking, setRelinking] = useState(false);
    // Closing the window drops the setup a re-link still under way would open.
    const openings = useRef(latestGate());
    useEffect(() => {
        const gate = openings.current;
        return () => { gate.begin(); };
    }, [isOpen]);
    const [restartError, setRestartError] = useState<string | null>(null);
    // An admin's restart that skipped accounts: shown outside the stopped banner, which the
    // refresh after the restart may hide, until the next restart or until every account it
    // names runs again (`restartNoticeNames`, checked against `running_by_account`).
    const [restartNotice, setRestartNotice] = useState<string | null>(null);
    const [restartNoticeNames, setRestartNoticeNames] = useState<string[]>([]);
    // Dashboard reads are numbered as they START (`fetchSeqRef`); the data shown is from read
    // `dataSeq`, and an older read that answers after a newer one is not shown. The restart
    // notice may clear only on data from a read that started after the restart answered
    // (`restartLoadSeq`, the count then): a read already under way during the restart, or the
    // map kept from before it when the read after it failed, says nothing about the restart.
    const fetchSeqRef = useRef(0);
    const appliedSeqRef = useRef(0);
    const [dataSeq, setDataSeq] = useState(0);
    const [restartLoadSeq, setRestartLoadSeq] = useState(0);
    // Why Refresh could not sync or start: shown in the banner over the conversation, which is
    // drawn whether or not a chat is selected; cleared when Refresh is pressed again.
    const [refreshError, setRefreshError] = useState<string | null>(null);
    const [assignPhone, setAssignPhone] = useState('');
    const [note, setNote] = useState<string | null>(null);
    const [addingContact, setAddingContact] = useState(false);
    const [reachConfirm, setReachConfirm] = useState<WhatsAppSession | null>(null);
    const [windowInput, setWindowInput] = useState('');
    const [windowMsg, setWindowMsg] = useState<string | null>(null);
    const [olderBusy, setOlderBusy] = useState(false);
    const [namesBusy, setNamesBusy] = useState(false);
    const [namesMsg, setNamesMsg] = useState<string | null>(null);
    const [historyVersion, setHistoryVersion] = useState(0);
    // The compose box under the chat and the Composer beside it. `beforeAssist` backs
    // the Undo button, so one click always restores exactly what the person had typed.
    const [composeText, setComposeText] = useState('');
    // The chat a send is running for (null: none). Keyed by chat rather than a flag,
    // so a send still in flight for the chat left behind does not grey out the box of
    // the chat arrived at.
    const [sendingFor, setSendingFor] = useState<string | null>(null);
    const [sendError, setSendError] = useState<string | null>(null);
    const [assistBusy, setAssistBusy] = useState(false);
    const [assistNote, setAssistNote] = useState('');
    const [assistInstruction, setAssistInstruction] = useState('');
    const [beforeAssist, setBeforeAssist] = useState<string | null>(null);
    const [assistMeta, setAssistMeta] = useState<ComposerMeta | null>(null);
    const [turns, setTurns] = useState<ComposerTurn[]>([]);
    const abortRef = useRef<AbortController | null>(null);
    const chatEndRef = useRef<HTMLDivElement>(null);
    const composeRef = useRef<HTMLTextAreaElement>(null);
    const instructionRef = useRef<HTMLTextAreaElement>(null);
    // The Composer exchange of every chat visited while the window is open, keyed by
    // chat. Kept in the window's memory only: restoring it on a chat switch is a state
    // swap, no request leaves the browser until the person clicks Draft or Send.
    const composeStashRef = useRef<Map<string, ComposeStash>>(new Map());
    // The chat the live state belongs to, readable from inside a run that started
    // earlier: a draft or a send is bound to the chat it started for, and when that
    // chat is no longer the selected one its outcome goes into that chat's stash
    // instead of into whichever chat is on screen now.
    const selectedRef = useRef<string | null>(null);
    useEffect(() => { selectedRef.current = selectedChatId; }, [selectedChatId]);
    useEffect(() => { chatEndRef.current?.scrollIntoView({ block: 'end' }); }, [turns, assistBusy]);
    // Both text fields start one line high and grow with their content, like a
    // messenger's input: a two-line box under a chat reads as a form, not a chat.
    useEffect(() => { growField(composeRef.current, 3); }, [composeText]);
    useEffect(() => { growField(instructionRef.current, 3); }, [assistInstruction]);
    // The jump id waiting to be checked against the loaded sessions. A ref, consumed once,
    // so the check runs on the load that follows the jump and not on every later refresh
    // (a refresh would otherwise yank the selection back to the first chat).
    const jumpPendingRef = useRef<string | null>(null);

    // `quiet`: a background re-check (the restart notice's), which shows no loading state, no
    // load failure, and leaves the reply window field alone while somebody may be typing in it.
    const fetchDashboard = useCallback(async (opts?: { quiet?: boolean }) => {
        const quiet = opts?.quiet === true;
        const seq = ++fetchSeqRef.current;
        if (!quiet) {
            setLoading(true);
            setLoadFailed(false);
        }
        try {
            const res = await fetch(api('api/whatsapp/dashboard'), { credentials: 'include' });
            const json = await res.json();
            if (!res.ok) { if (!quiet) setLoadFailed(true); return; }
            // A newer read's answer is shown already: this older one does not replace it.
            if (seq < appliedSeqRef.current) return;
            appliedSeqRef.current = seq;
            const sessions: WhatsAppSession[] = Array.isArray(json?.sessions) ? json.sessions : [];
            setData({
                linked: json?.linked === true,
                sessions,
                stats_4h: Array.isArray(json?.stats_4h) ? json.stats_4h : [],
                linked_phone: json?.linked_phone || null,
                reply_window_hours: typeof json?.reply_window_hours === 'number' ? json.reply_window_hours : undefined,
                inbound_to_agent: json?.inbound_to_agent !== false,
                owner_numbers: Array.isArray(json?.owner_numbers) ? json.owner_numbers : [],
                may_register_for_others: json?.may_register_for_others === true,
                front_office_contacts: Array.isArray(json?.front_office_contacts) ? json.front_office_contacts : [],
                connected: json?.connected === true,
                running: json?.running === true,
                running_by_account: json?.running_by_account && typeof json.running_by_account === 'object' ? json.running_by_account : null,
                enabled: json?.enabled === true,
                log_path: json?.log_path || null,
                composer_enabled: json?.composer_enabled !== false,
            });
            setDataSeq(seq);
            if (!quiet && typeof json?.reply_window_hours === 'number') setWindowInput(String(json.reply_window_hours));
            setSelectedChatId(prev => prev ?? (sessions[0]?.chat_id ?? null));
            const pendingJump = jumpPendingRef.current;
            if (pendingJump) {
                jumpPendingRef.current = null;
                if (!sessions.some(s => s.chat_id === pendingJump)) {
                    setSelectedChatId(sessions[0]?.chat_id ?? null);
                    setNote(t('jumpChatNotFound'));
                }
            }
        } catch {
            if (!quiet) setLoadFailed(true);
        } finally {
            if (!quiet) setLoading(false);
        }
    }, [t]);

    useEffect(() => {
        // Closing runs this effect before the parent clears the jump; a closed window must
        // neither re-arm the pending id nor move the selection.
        if (!isOpen) { jumpPendingRef.current = null; return; }
        if (!initialChatId) return;
        jumpPendingRef.current = initialChatId;
        // A jump from the contact book bypasses the list's onSelect, so the compose
        // stash has to change hands here too, or the old chat's draft would travel along.
        if (initialChatId !== selectedChatId) switchCompose(selectedChatId, initialChatId);
        setSelectedChatId(initialChatId);
    }, [initialChatId, isOpen]); // eslint-disable-line react-hooks/exhaustive-deps

    // A draft jump is a pending intent: the Composer's draft runs once for the jumped-to
    // chat, as soon as that chat is selected and its column is on screen (the column mounts
    // with the dashboard data), and never again on a refetch. The run goes through a ref,
    // because runComposer is defined further down with the state it reads.
    const draftPendingRef = useRef<string | null>(null);
    const runDraftRef = useRef<((chatId: string) => boolean) | null>(null);
    useEffect(() => {
        if (!isOpen) { draftPendingRef.current = null; return; }
        if (initialDraft && initialChatId) draftPendingRef.current = initialChatId;
    }, [initialDraft, initialChatId, isOpen]);
    useEffect(() => {
        const pending = draftPendingRef.current;
        if (!isOpen || !pending || pending !== selectedChatId || !instructionRef.current) return;
        if (runDraftRef.current?.(pending)) draftPendingRef.current = null;
    }, [isOpen, data, selectedChatId, initialDraft, initialChatId, assistBusy]);

    useEffect(() => { if (isOpen) fetchDashboard(); }, [isOpen, config?.whatsapp_config, fetchDashboard]);

    // The restart notice goes away by itself once every account it names runs again (or is
    // no longer linked and switched on); while it stands and the window is open, the
    // dashboard is re-read quietly every minute to find out.
    useEffect(() => {
        if (restartNotice && restartNoticeResolved(restartNoticeNames, data?.running_by_account ?? null, dataSeq, restartLoadSeq)) {
            setRestartNotice(null);
            setRestartNoticeNames([]);
        }
    }, [data, dataSeq, restartLoadSeq, restartNotice, restartNoticeNames]);
    useEffect(() => {
        if (!isOpen || !restartNotice) return;
        const timer = setInterval(() => { fetchDashboard({ quiet: true }); }, 60000);
        return () => clearInterval(timer);
    }, [isOpen, restartNotice, fetchDashboard]);

    // This account's own connection, switched on: the switch route starts it (and nobody
    // else's); with the switch already on it changes no switch.
    const startOwn = () => fetch(api('api/whatsapp/switch'), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: true }),
        credentials: 'include',
    });

    const handleRefresh = async () => {
        setRefreshError(null);
        await fetchDashboard();
        try {
            const res = await fetch(api('api/whatsapp/dashboard'), { credentials: 'include' });
            const json = await res.json();
            if (!res.ok) return;
            if (json.connected) {
                const sync = await fetch(api('api/whatsapp/sync-chats'), { method: 'POST', credentials: 'include' });
                if (!sync.ok) setRefreshError(codedText(ta, await sync.json().catch(() => null), t('refreshFailed')));
                await fetchDashboard();
            } else if (!json.running && json.enabled) {
                const start = await startOwn();
                if (!start.ok) setRefreshError(codedText(ta, await start.json().catch(() => null), t('refreshFailed')));
                await new Promise(r => setTimeout(r, 2000));
                await fetchDashboard();
            }
        } catch {
            setRefreshError(t('refreshFailed'));
        }
    };

    // The stopped banner's Start: this account's own WhatsApp, switch on first. The gear's
    // Restart stays `handleRestartBridge`, which for an admin restarts every account's.
    const handleStartOwn = async () => {
        setRestarting(true);
        setRestartError(null);
        try {
            const res = await startOwn();
            if (!res.ok) setRestartError(codedText(ta, await res.json().catch(() => null), t('startFailed')));
            else {
                // Running again: an earlier Refresh refusal no longer applies.
                setRefreshError(null);
                if (config?.whatsapp_config?.enabled !== true) onConfigChange('whatsapp_config', { ...(config?.whatsapp_config || {}), enabled: true });
            }
            await fetchDashboard();
        } catch {
            setRestartError(t('startFailed'));
        } finally {
            setRestarting(false);
        }
    };

    const saveWhatsAppConfig = async (patch: Record<string, unknown>) => {
        const wc = config?.whatsapp_config || {};
        const next = { ...wc, ...patch };
        const res = await fetch(api('api/config'), {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ whatsapp_config: next }),
            credentials: 'include',
        });
        if (!res.ok) throw new Error(String(res.status));
        onConfigChange('whatsapp_config', next);
    };

    const handleRestartBridge = async () => {
        setRestarting(true);
        setRestartError(null);
        setRestartNotice(null);
        setRestartNoticeNames([]);
        try {
            await saveWhatsAppConfig({ enabled: true });
            const res = await fetch(api('api/whatsapp/restart'), { method: 'POST', credentials: 'include' });
            const json = await res.json().catch(() => null);
            if (!res.ok) { setRestartError(codedText(ta, json, t('startFailed'))); return; }
            // Only a read that starts from here on can tell whether the restart's accounts run.
            setRestartLoadSeq(fetchSeqRef.current);
            setRefreshError(null);
            await new Promise(r => setTimeout(r, 3000));
            await fetchDashboard();
            // An admin's restart that skipped an account whose previous process has not ended.
            const notStarted: string[] = Array.isArray(json?.not_started) ? json.not_started : [];
            // One whose process could not be started at all: one line each, with its reason.
            const refusedNames: string[] = Array.isArray(json?.refused) ? json.refused : [];
            const lines = accountLines(ta, json?.refused_accounts, t('startFailed'));
            if (notStarted.length) lines.unshift(t('restartNotForAccounts', { names: notStarted.join(', ') }));
            // An older server names them in `message` alone.
            if (refusedNames.length && !json?.refused_accounts) lines.splice(0, lines.length, String(json.message));
            if (lines.length) {
                setRestartNotice(lines.join('\n'));
                setRestartNoticeNames([...notStarted, ...refusedNames]);
            }
        } catch {
            setRestartError(t('startFailed'));
        } finally {
            setRestarting(false);
        }
    };

    const handleRelink = async () => {
        const opening = openings.current.peek();
        setRelinking(true);
        setRestartError(null);
        let refused: string | null = null;
        try {
            const res = await fetch(api('api/whatsapp/qr/reset'), { method: 'POST', credentials: 'include' });
            if (!res.ok) refused = codedText(ta, await res.json().catch(() => null), t('relinkFailed'));
        } catch {
            refused = t('relinkFailed');
        } finally {
            setRelinking(false);
        }
        if (refused !== null) {
            // The setup would start on a login that is still there. The window stays, and is read
            // again: the reset may have stopped the connection before it was refused.
            setRestartError(refused);
            fetchDashboard();
            return;
        }
        if (!openings.current.isLatest(opening)) { fetchDashboard(); return; }
        onClose();
        onOpenSetupWizard?.();
    };

    // A draft for another account must not outlive the right to name one: with the name field
    // gone, Register would send that account's number as the caller's own.
    const dropForeignDraft = useCallback(() => {
        setOwnerAddPhone('');
        setOwnerAddUsername('');
        setOwnerAddError(t('ownerDraftCleared'));
    }, [t]);
    useEffect(() => {
        if (data && !data.may_register_for_others && ownerAddUsername.trim()) dropForeignDraft();
    }, [data, ownerAddUsername, dropForeignDraft]);

    const handleOwnerAdd = async () => {
        const raw = ownerAddPhone.trim().replace(/\s/g, '');
        if (!raw) return;
        if (!data?.may_register_for_others && ownerAddUsername.trim()) {
            dropForeignDraft();
            return;
        }
        const phone = raw.startsWith('+') ? raw : `+${raw}`;
        const forName = data?.may_register_for_others ? ownerAddUsername.trim() : '';
        setOwnerAddError(null);
        try {
            const res = await fetch(api('api/whatsapp/whitelist/add'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ phone_number: phone, vaf_username: forName || undefined }),
            });
            if (!res.ok) {
                setOwnerAddError(codedText(ta, await res.json().catch(() => null), t('registerFailed')));
                return;
            }
            setOwnerAddPhone('');
            setOwnerAddUsername('');
            fetchDashboard();
        } catch {
            setOwnerAddError(t('registerFailed'));
        }
    };

    const handleOwnerRemove = async (phone_number: string) => {
        setOwnerAddError(null);
        try {
            const res = await fetch(api('api/whatsapp/whitelist/remove'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ phone_number }),
            });
            if (!res.ok) {
                setOwnerAddError(codedText(ta, await res.json().catch(() => null), t('removeFailed')));
                return;
            }
            fetchDashboard();
        } catch {
            setOwnerAddError(t('removeFailed'));
        }
    };

    const handleAssign = async (chatId: string) => {
        const raw = assignPhone.trim().replace(/\s/g, '');
        if (!raw) return;
        setNote(null);
        try {
            const res = await fetch(api('api/whatsapp/lid-assign'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ lid_jid: chatId, phone_number: raw.startsWith('+') ? raw : `+${raw}` }),
            });
            if (!res.ok) {
                setNote(codedText(ta, await res.json().catch(() => null), t('assignFailed')));
                return;
            }
            setAssignPhone('');
            setSelectedChatId(null);
            fetchDashboard();
        } catch {
            setNote(t('assignFailed'));
        }
    };

    const handleAddAsContact = async (s: WhatsAppSession) => {
        const phone = s.resolved_e164 || s.phone_number || s.chat_id;
        if (!phone || phone.includes('@')) return;
        setAddingContact(true);
        setNote(null);
        try {
            const res = await fetch(api('api/contacts'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                // The record only, with no decision on it: whether the agent answers this
                // person is the control next to this button, and adding somebody to the book
                // is not the same as handing them a pass that outlives the channel switch.
                body: JSON.stringify({
                    name: (s.display_name || s.name || phone).trim(),
                    whatsapp_phone: phone,
                }),
            });
            if (!res.ok) {
                const err = await res.json().catch(() => ({}));
                setNote(err?.detail || t('addContactFailed'));
                return;
            }
            fetchDashboard();
        } catch {
            setNote(t('addContactFailed'));
        } finally {
            setAddingContact(false);
        }
    };

    const handleSetAccess = async (s: WhatsAppSession, access: 'allowed' | 'denied') => {
        if (!s.contact_id) return;
        setAddingContact(true);
        setNote(null);
        try {
            const res = await fetch(api(`api/contacts/${encodeURIComponent(s.contact_id)}`), {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ assistant_access: access }),
            });
            if (!res.ok) { setNote(t('addContactFailed')); return; }
            fetchDashboard();
        } catch {
            setNote(t('addContactFailed'));
        } finally {
            setAddingContact(false);
        }
    };

    const handleLoadOlder = async (chatId: string) => {
        setOlderBusy(true);
        setNote(null);
        try {
            const res = await fetch(api('api/whatsapp/chat-messages/older'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ chat_id: chatId, count: 50 }),
            });
            const json = await res.json().catch(() => ({}));
            if (!res.ok) { setNote(codedText(ta, json, t('loadOlderFailed'))); return; }
            const loaded = Number(json?.loaded || 0);
            setNote(loaded > 0 ? t('loadedOlder', { count: loaded }) : json?.no_cursor ? t('olderNeedsMessage') : t('noOlder'));
            if (loaded > 0) setHistoryVersion(v => v + 1);
        } catch {
            setNote(t('loadOlderFailed'));
        } finally {
            setOlderBusy(false);
        }
    };

    const handleReloadNames = async () => {
        setNamesBusy(true);
        setNamesMsg(null);
        try {
            const res = await fetch(api('api/whatsapp/contacts/resync'), { method: 'POST', credentials: 'include' });
            const json = await res.json().catch(() => ({}));
            setNamesMsg(res.ok ? t('reloadNamesDone') : codedText(ta, json, t('reloadNamesFailed')));
            if (res.ok) setTimeout(() => fetchDashboard(), 3000);
        } catch {
            setNamesMsg(t('reloadNamesFailed'));
        } finally {
            setNamesBusy(false);
        }
    };

    const handleSaveWindow = async () => {
        const hours = Number(windowInput);
        if (!Number.isFinite(hours) || hours < 0) { setWindowMsg(t('saveFailed')); return; }
        try {
            await saveWhatsAppConfig({ reply_window_hours: hours });
            setWindowMsg(t('saved'));
            fetchDashboard();
        } catch {
            setWindowMsg(t('saveFailed'));
        }
    };

    const handleToggleInbound = async () => {
        if (!data) return;
        try {
            await saveWhatsAppConfig({ inbound_to_agent: !data.inbound_to_agent });
            fetchDashboard();
        } catch {
            setWindowMsg(t('saveFailed'));
        }
    };

    /** A draft typed for one chat must never be sent to another, but it must not be
     *  lost either: on a switch the leaving chat's box and exchange go into the stash
     *  under its id, and the arriving chat gets its own back (or a clean slate). A
     *  generation still running for the leaving chat is stopped; its partial draft
     *  stays in that chat's stash. */
    const switchCompose = (from: string | null, to: string | null) => {
        selectedRef.current = to;
        abortRef.current?.abort();
        if (from) {
            composeStashRef.current.set(from, {
                composeText, turns, meta: assistMeta, instruction: assistInstruction, beforeAssist,
            });
        }
        const next = (to && composeStashRef.current.get(to)) || null;
        setComposeText(next?.composeText ?? '');
        setTurns(next?.turns ?? []);
        setAssistMeta(next?.meta ?? null);
        setAssistInstruction(next?.instruction ?? '');
        setBeforeAssist(next?.beforeAssist ?? null);
        setSendError(null);
        setAssistNote('');
    };
    useEffect(() => {
        // Closing the window ends the day's exchanges: nothing is kept across opens.
        if (!isOpen) composeStashRef.current.clear();
    }, [isOpen]);
    /** Merge an outcome into a chat's stash: the chat a run started for is no longer
     *  on screen, so its result must land where that chat will find it. */
    const stashUpdate = (chatId: string, patch: Partial<ComposeStash>) => {
        const cur = composeStashRef.current.get(chatId)
            || { composeText: '', turns: [], meta: null, instruction: '', beforeAssist: null };
        composeStashRef.current.set(chatId, { ...cur, ...patch });
    };

    /** The person writes here only where the agent does not: a read-only sender, or the
     *  whole channel with inbound_to_agent off. Owner and contact chats are the agent's to
     *  answer, and an unassigned LID has no address to send to. */
    const canCompose = (s: WhatsAppSession) =>
        !s.needs_assign && (data?.inbound_to_agent === false || s.type === 'unknown');

    const handleSend = async (s: WhatsAppSession) => {
        const text = composeText.trim();
        if (!text) return;
        const runChat = s.chat_id;
        const live = () => selectedRef.current === runChat;
        setSendingFor(runChat);
        setSendError(null);
        try {
            const res = await fetch(api('api/whatsapp/send'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ chat_id: runChat, text }),
            });
            const json = await res.json().catch(() => ({}));
            if (!res.ok) {
                if (live()) setSendError(codedText(ta, json, t('sendFailed')));
                return;
            }
            // Sent: the box of THAT chat empties, wherever that chat is now.
            if (live()) {
                setComposeText('');
                setBeforeAssist(null);
                setHistoryVersion(v => v + 1);
            } else {
                stashUpdate(runChat, { composeText: '', beforeAssist: null });
            }
            fetchDashboard();
        } catch {
            if (live()) setSendError(t('sendFailed'));
        } finally {
            setSendingFor(cur => (cur === runChat ? null : cur));
        }
    };

    const runComposer = useCallback(async (s: WhatsAppSession, mode: 'draft' | 'rewrite') => {
        const runChat = s.chat_id;
        const live = () => selectedRef.current === runChat;
        const said = assistInstruction.trim();
        // The conversation sent to the server is what happened BEFORE this turn;
        // the current instruction travels separately as the operator turn.
        const priorTurns = turns.map(x => ({ role: x.role, content: x.content }));
        setTurns(x => [...x, { role: 'user', content: said || (mode === 'draft' ? '\u2726' : '\u21bb') }]);
        setAssistInstruction('');
        setBeforeAssist(composeText);
        setAssistBusy(true);
        setAssistNote('');
        setAssistMeta(null);
        let produced = '';
        const ctrl = new AbortController();
        abortRef.current = ctrl;
        try {
            const res = await fetch(api('api/whatsapp/composer'), {
                method: 'POST', credentials: 'include', signal: ctrl.signal,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    chat_id: s.chat_id, mode, instruction: said,
                    draft: mode === 'rewrite' ? composeText : '',
                    turns: priorTurns, chat_label: s.display_name || s.name || s.phone_number || '',
                }),
            });
            if (!res.ok || !res.body) { setAssistNote(t('composer.failed')); return; }
            // SSE: each data frame carries the FULL text so far (see the route),
            // so we replace rather than append and never show a partial <think>.
            const reader = res.body.getReader();
            const dec = new TextDecoder();
            let buf = '';
            for (;;) {
                const { done, value } = await reader.read();
                if (done) break;
                buf += dec.decode(value, { stream: true });
                const frames = buf.split('\n\n');
                buf = frames.pop() || '';
                for (const frame of frames) {
                    if (!live()) continue;   // the chat changed under this run: nothing of it reaches the screen
                    if (frame.startsWith('event: notice')) {
                        // Why nothing is happening yet: a cold local model maps from disk.
                        setAssistNote(t('composer.localLoading'));
                        continue;
                    }
                    if (frame.startsWith('event: error')) {
                        const l = frame.split('\n').find(x => x.startsWith('data: '));
                        let code = 'failed';
                        try { code = JSON.parse(l ? l.slice(6) : '""') || 'failed'; } catch { /* keep default */ }
                        setAssistNote(t(code === 'local_unavailable' ? 'composer.localUnavailable'
                            : code === 'local_loading' ? 'composer.localLoading'
                            : code === 'reasoning_only' ? 'composer.reasoningOnly' : 'composer.failed'));
                        continue;
                    }
                    const line = frame.split('\n').find(l => l.startsWith('data: '));
                    if (!line) continue;
                    if (frame.startsWith('event: meta')) {
                        try { setAssistMeta(JSON.parse(line.slice(6))); } catch { /* ignore */ }
                        continue;
                    }
                    if (frame.startsWith('event: end')) continue;
                    try {
                        const text = JSON.parse(line.slice(6));
                        if (typeof text === 'string') {
                            setAssistNote('');       // tokens arrive: the wait is over
                            produced = text;
                            setComposeText(text);
                        }
                    } catch { /* partial frame: the next read completes it */ }
                }
            }
        } catch (e) {
            if ((e as Error)?.name !== 'AbortError' && live()) setAssistNote(t('composer.failed'));
        } finally {
            // The assistant's turn IS the draft: replaying it lets the next
            // instruction ("shorter") refine what it just wrote instead of
            // starting over from the chat. When the chat changed meanwhile, the
            // draft and its turn belong to the chat the run started for, so they go
            // into that chat's stash (a switch stops the stream, and what had
            // arrived by then is that chat's partial draft).
            if (produced) {
                if (live()) {
                    setTurns(x => [...x, { role: 'assistant', content: produced }]);
                } else {
                    const cur = composeStashRef.current.get(runChat);
                    stashUpdate(runChat, { composeText: produced,
                        turns: [...(cur?.turns ?? []), { role: 'assistant', content: produced }] });
                }
            }
            setAssistBusy(false);
            if (abortRef.current === ctrl) abortRef.current = null;
        }
    }, [composeText, assistInstruction, turns, t]);

    // The draft jump's second half: the chat is on screen with its Composer column, so the
    // draft can start. False when the chat is not one the person writes in (nothing to draft).
    runDraftRef.current = (chatId: string) => {
        const s = (data?.sessions || []).find(x => x.chat_id === chatId);
        if (!s || !canCompose(s) || data?.composer_enabled === false || assistBusy) return false;
        void runComposer(s, 'draft');
        return true;
    };

    const badgeFor = (s: WhatsAppSession) => {
        if (s.needs_assign) return { label: t('badgeAssign'), cls: BADGE_CLS.assign };
        if (s.type === 'owner') return { label: t('badgeOwner'), cls: BADGE_CLS.owner };
        if (s.type === 'contact') return { label: t('badgeContact'), cls: BADGE_CLS.contact };
        return { label: t('badgeReadOnly'), cls: BADGE_CLS.readOnly };
    };

    const sublineFor = (s: WhatsAppSession) => {
        const phone = (s.resolved_e164 || s.phone_number || '');
        const prefix = phone && !phone.includes('@') ? `${phone} · ` : '';
        if (s.needs_assign) return t('subAssign');
        if (s.type === 'owner') return prefix + t('subOwner');
        if (s.type === 'contact') return prefix + t('subContact');
        // The reply window, and only as information: it says how long a conversation the AGENT
        // started counts as live, never who is answered. That is the badge's job, and the line
        // that used to promise "replies answered until ..." here was the display half of the
        // door this round removed.
        if (s.reply_window_until) return prefix + t('subConversation', { until: fmtUntil(s.reply_window_until) });
        return prefix + t('subReadOnly');
    };

    const footerFor = (s: WhatsAppSession) => {
        if (s.type === 'owner') return t('footOwner');
        if (s.type === 'contact') return t('footFrontOffice');
        return t('footReadOnly');
    };

    const sessionsById = useMemo(() => new Map((data?.sessions || []).map(s => [s.chat_id, s])), [data]);

    const chats: ShellChat[] = useMemo(() => (data?.sessions || []).map(s => ({
        id: s.chat_id,
        historyKey: s.chat_id,
        label: s.display_name || s.name || s.phone_number || t('unknownChat'),
        avatarUrl: (s.resolved_e164 || s.chat_id).startsWith('+') ? api(`api/whatsapp/avatar?chat_id=${encodeURIComponent(s.resolved_e164 || s.chat_id)}`) : null,
        preview: s.last_preview || '',
        ts: s.last_ts,
        badge: badgeFor(s),
        subline: sublineFor(s),
        footer: footerFor(s),
        unread: s.unread,
        waits: s.waits,
        waitsReason: s.waits_reason,
        answeredByAgent: s.answered_by_agent,
        done: s.done,
        markIds: s.store_chat_ids,
    })), [data, t]); // eslint-disable-line react-hooks/exhaustive-deps

    const stateText = data?.connected ? t('stateConnected') : data?.running ? t('stateRunning') : t('stateStopped');
    const dot = data?.connected ? 'green' : data?.running ? 'amber' : 'gray';

    // Also while switched off with the process still up (it stops on the next stop or restart).
    const stoppedBanner = data && (!data.running || !data.enabled) ? (
        <div className="px-5 py-2 bg-amber-50 border-b border-amber-200 text-amber-600 text-[13px] flex items-center gap-2 flex-wrap">
            <AlertTriangle className="w-4 h-4 flex-shrink-0" />
            {/* `running` is this account's own connection, and nothing in the payload says a
                session expired: a linked account whose switch is off is told so, one whose
                switch is on gets the neutral sentence that names both ways out. */}
            {/* A floor for the text, so the buttons wrap below it instead of squeezing it. */}
            <span className="flex-1 min-w-[14rem]">{!data.linked ? t('bridgeNotStartedDesc') : !data.enabled ? t('switchedOffDesc') : t('connectionNotRunningDesc')}</span>
            {restartError && <span role="alert" className={`flex-1 min-w-[14rem] ${START_REPORT}`}>{restartError}</span>}
            <button type="button" onClick={handleStartOwn} disabled={restarting || relinking}
                className="px-2 py-1 rounded-md border border-amber-200 hover:bg-amber-100 disabled:opacity-50">{restarting ? t('starting') : t('startBridge')}</button>
            {data.linked && <button type="button" onClick={handleRelink} disabled={restarting || relinking}
                className="px-2 py-1 rounded-md hover:bg-amber-100 disabled:opacity-50">{relinking ? t('relinking') : t('relinkOpensSetup')}</button>}
        </div>
    ) : null;
    // Outside the stopped banner: a restart that brought the admin's own connection up hides
    // that banner, while the accounts it skipped still need the line.
    const banner = stoppedBanner || restartNotice || refreshError ? (
        <>
            {refreshError && (
                <div role="alert" className="px-5 py-2 bg-amber-50 border-b border-amber-200 text-[13px] flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5 text-amber-600" />
                    <span className="flex-1 min-w-0 break-words [overflow-wrap:anywhere] text-red-600">{refreshError}</span>
                </div>
            )}
            {stoppedBanner}
            {restartNotice && (
                <div className="px-5 py-2 bg-amber-50 border-b border-amber-200 text-[13px] flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5 text-amber-600" />
                    <span className={`flex-1 min-w-0 ${START_REPORT}`}>{restartNotice}</span>
                </div>
            )}
        </>
    ) : null;

    const conversationExtra = (chat: ShellChat) => {
        const s = sessionsById.get(chat.id);
        if (!s) return null;
        const phone = s.resolved_e164 || s.phone_number || '';
        // Any number the book does not know yet, whatever the agent may do there: the record
        // comes first, the decision is the control beside it.
        const canAddContact = !s.needs_assign && !s.contact_id && s.type !== 'owner' && !!phone && !phone.includes('@');
        // A contact-book record gets the decision control, whatever the decision is; the
        // owner's own number never does.
        const hasBookRecord = !s.needs_assign && !!s.contact_id && s.type !== 'owner';
        // Fail-closed like the contact book: a row from before the verdict existed promises
        // nothing, an explicit decision still stands.
        const answers = typeof s.assistant_answers === 'boolean'
            ? s.assistant_answers : s.contact_access === 'allowed';
        const reason = String(s.assistant_reason || (s.contact_access === 'allowed' ? 'contact_allowed'
            : s.contact_access === 'denied' ? 'contact_denied' : 'not_paired'));
        const reachHint = reason === 'contact_allowed' ? tc('reachHintOn')
            : reason === 'contact_denied' ? tc('reachHintOff')
                : reason === 'front_office_open' ? tc('reachHintUndecided')
                    : tc('reachHintUndecidedDoorClosed');
        return (
            <>
                {s.needs_assign && (
                    <div className="flex items-center gap-2">
                        <input type="tel" value={assignPhone} onChange={e => setAssignPhone(e.target.value)} placeholder={t('numberPlaceholder')} className={cn('w-44', INPUT)} />
                        <button type="button" onClick={() => handleAssign(s.chat_id)} disabled={!assignPhone.trim()} className={BTN_PRIMARY}>{t('assign')}</button>
                    </div>
                )}
                {canAddContact && (
                    <button type="button" onClick={() => handleAddAsContact(s)} disabled={addingContact} className={cn('flex items-center gap-1.5', BTN)}>
                        <UserPlus className="w-4 h-4" />{t('addAsContact')}
                    </button>
                )}
                {hasBookRecord && (
                    <>
                        <span className="text-xs text-gray-500 flex items-center gap-1.5" title={s.contact_name || undefined}>
                            <BookUser className="w-4 h-4" />{t('inContacts')}
                        </span>
                        {/* One question, two answers, the same switch the contact book shows:
                            it says whether the agent answers this person right now, which an
                            open Inbound can decide without anybody having said anything about
                            them. The reason rides along as the title, because this header is a
                            strip and the sentence belongs in the contact book. Switching off
                            writes a refusal, not "no decision", or the switch would spring back
                            while the channel stands open. */}
                        <div className="flex items-center gap-2 text-xs text-gray-800" title={reachHint}>
                            <span>{t('allowReach')}</span>
                            {/* The same pair as the contact book: the knob points at the word
                                that holds, so a single trailing word cannot be read as what
                                pressing the switch would do. */}
                            <span className={switchWord(!answers)}>{tcm('no')}</span>
                            <Switch on={answers} disabled={addingContact} label={t('allowReach')}
                                onClick={() => answers ? handleSetAccess(s, 'denied') : setReachConfirm(s)} />
                            <span className={switchWord(answers)}>{tcm('yes')}</span>
                        </div>
                    </>
                )}
            </>
        );
    };

    const conversationTop = (chat: ShellChat) => {
        const s = sessionsById.get(chat.id);
        if (!s || s.needs_assign) return null;
        return (
            <button type="button" onClick={() => handleLoadOlder(s.chat_id)} disabled={olderBusy}
                className={cn('text-[11px] text-gray-500', SFC_CHROME, 'hover:text-gray-900 px-2.5 py-0.5 rounded-full disabled:opacity-50')}>
                {olderBusy ? t('loadingOlder') : t('loadOlder')}
            </button>
        );
    };

    const composeBar = (chat: ShellChat) => {
        const s = sessionsById.get(chat.id);
        if (!s || !canCompose(s)) return null;
        const sending = sendingFor === s.chat_id;
        return (
            <ComposeBox fieldRef={composeRef} value={composeText} onChange={setComposeText} onSend={() => handleSend(s)}
                sending={sending} placeholder={t('composePlaceholder')} sendTitle={sending ? t('sending') : t('send')} error={sendError} />
        );
    };

    const aside = (chat: ShellChat) => {
        const s = sessionsById.get(chat.id);
        if (!s || !canCompose(s) || data?.composer_enabled === false) return null;
        return (
            <div className="p-4 flex flex-col gap-3 flex-1 min-h-0">
                <div className="flex items-center gap-2 text-[13px] font-semibold shrink-0">
                    <Sparkles className="w-4 h-4 text-[#25a244]" />{t('composer.panelTitle')}
                    {turns.length > 0 && !assistBusy && (
                        <button type="button" onClick={() => { setTurns([]); setAssistMeta(null); }}
                            className="ml-auto text-[11px] font-normal text-gray-400 hover:text-gray-900">
                            {t('composer.newChat')}
                        </button>
                    )}
                </div>

                {/* The exchange. Assistant turns are a short result line, not the draft
                    text: the draft is already in the compose box in full. */}
                <div className="flex-1 min-h-[6rem] overflow-y-auto space-y-2 pr-0.5">
                    {turns.length === 0 && !assistBusy && (
                        <p className="text-gray-400 text-xs leading-relaxed">{t('composer.panelHint')}</p>
                    )}
                    {turns.map((turn, i) => turn.role === 'user' ? (
                        <div key={i} className="ml-6 px-3 py-1.5 rounded-lg bg-gray-200 text-sm break-words">{turn.content}</div>
                    ) : (
                        <div key={i} className={cn('mr-6 px-3 py-1.5 rounded-lg', SFC_FILL, 'border border-gray-200 text-xs text-gray-500 leading-relaxed')}>
                            {t('composer.inserted')}
                        </div>
                    ))}
                    {assistBusy && (
                        <div className={cn('mr-6 px-3 py-1.5 rounded-lg', SFC_FILL, 'border border-gray-200 text-xs text-gray-500 flex items-center gap-1.5')}>
                            <Loader2 className="w-3 h-3 animate-spin" />{t('composer.working')}
                        </div>
                    )}
                    {assistNote && <div className="text-amber-600 text-xs leading-relaxed">{assistNote}</div>}
                    {assistMeta && !assistNote && !assistBusy && (
                        <div className="text-gray-400 text-[11px] leading-relaxed">
                            {t('composer.readCount', { used: assistMeta.included, total: assistMeta.total })}
                            {(assistMeta.truncated || assistMeta.dropped > 0) && <> {t('composer.shortened')}</>}
                            {/* Whether it had a sample of the person's own writing at all.
                                Without one it falls back to a neutral register, and the
                                person should know that rather than wonder why it sounds off. */}
                            <> {assistMeta.own_included > 0
                                ? t('composer.matchedYourTone', { n: assistMeta.own_included })
                                : t('composer.noToneSample')}</>
                        </div>
                    )}
                    <div ref={chatEndRef} />
                </div>

                {/* One primary action, the rest quiet: the column is narrow, and two
                    labelled buttons side by side broke into four lines of text. */}
                <div className="shrink-0 space-y-2">
                    <textarea ref={instructionRef} value={assistInstruction} onChange={e => setAssistInstruction(e.target.value)}
                        onKeyDown={e => {
                            if (e.key === 'Enter' && !e.shiftKey && !assistBusy) {
                                e.preventDefault();
                                runComposer(s, 'draft');
                            }
                        }}
                        placeholder={turns.length ? t('composer.followUp') : t('composer.instruction')}
                        disabled={assistBusy} rows={1}
                        className={cn(FIELD, 'w-full')} />
                    {assistBusy ? (
                        <button type="button" onClick={() => abortRef.current?.abort()}
                            className={cn(BTN, 'w-full flex items-center justify-center gap-1.5')}>
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />{t('composer.stop')}
                        </button>
                    ) : (
                        <button type="button" onClick={() => runComposer(s, 'draft')}
                            className="w-full px-3 py-2 rounded-xl text-sm font-medium bg-[#25a244] text-white hover:bg-[#2db54e] flex items-center justify-center gap-1.5">
                            <Sparkles className="w-4 h-4" />{t('composer.draft')}
                        </button>
                    )}
                    {!assistBusy && (composeText.trim() || (beforeAssist !== null && beforeAssist !== composeText)) && (
                        <div className="flex items-center justify-between gap-3 px-1">
                            <button type="button" onClick={() => runComposer(s, 'rewrite')} disabled={!composeText.trim()} className={QUIET_BTN}>
                                {t('composer.rewrite')}
                            </button>
                            {beforeAssist !== null && beforeAssist !== composeText && (
                                <button type="button" onClick={() => { setComposeText(beforeAssist); setBeforeAssist(null); }} className={QUIET_BTN}>
                                    {t('composer.undo')}
                                </button>
                            )}
                        </div>
                    )}
                </div>
            </div>
        );
    };

    const settingsContent = (
        <>
            <SettingsCard title={t('cardAgentTitle')} desc={t('cardAgentDesc')}>
                <KvRow
                    left={<><span className={cn('w-2 h-2 rounded-full shrink-0', dot === 'green' ? 'bg-[#3fbf5f]' : dot === 'amber' ? 'bg-[#e0a030]' : 'bg-gray-400')} />{data?.linked_phone || t('notLinked')}</>}
                    right={stateText}
                />
                <div className="flex gap-2 flex-wrap">
                    <button type="button" onClick={handleRestartBridge} disabled={restarting || relinking} className={BTN}>{restarting ? t('restarting') : t('restartBridge')}</button>
                    <button type="button" onClick={handleRelink} disabled={restarting || relinking} className={BTN}>{relinking ? t('relinking') : t('relink')}</button>
                    <button type="button" onClick={handleReloadNames} disabled={namesBusy || !data?.connected} className={BTN}>{namesBusy ? t('reloadingNames') : t('reloadNames')}</button>
                </div>
                {restartError && <p role="alert" className={`mt-2 text-xs ${START_REPORT}`}>{restartError}</p>}
                {/* The settings overlay covers the banner, so this is the one copy in sight there. */}
                {restartNotice && <p className={`mt-2 text-xs ${START_REPORT}`}>{restartNotice}</p>}
                {namesMsg && <p className="mt-2 text-xs text-gray-500">{namesMsg}</p>}
            </SettingsCard>

            <SettingsCard title={t('cardOwnerTitle')} desc={t('cardOwnerDesc')}>
                {(data?.owner_numbers || []).map((e, i) => (
                    <KvRow key={i} left={e.phone_number} right={<>
                        {e.vaf_username && <span className="max-w-[7rem] truncate" title={e.vaf_username}>{e.vaf_username}</span>}
                        <button type="button" title={t('remove')} onClick={() => { if (confirm(t('removeOwnerConfirm'))) handleOwnerRemove(e.phone_number); }}
                            className="p-1 rounded hover:bg-red-100 text-gray-500 hover:text-red-600"><Trash2 className="w-3.5 h-3.5" /></button>
                    </>} />
                ))}
                {(!data?.owner_numbers || data.owner_numbers.length === 0) && <p className="text-[12.5px] text-gray-500 mb-2">{t('ownerNone')}</p>}
                <div className="flex gap-2 flex-wrap">
                    <input type="tel" placeholder={t('numberPlaceholder')} value={ownerAddPhone} onChange={e => setOwnerAddPhone(e.target.value)} className={cn('flex-1 min-w-[10rem]', INPUT)} />
                    {data?.may_register_for_others && (
                        <input type="text" placeholder={t('ownerUserPlaceholder')} value={ownerAddUsername} onChange={e => setOwnerAddUsername(e.target.value)} className={cn('flex-1 min-w-[10rem]', INPUT)} />
                    )}
                    <button type="button" onClick={handleOwnerAdd} disabled={!ownerAddPhone.trim()} className={BTN_PRIMARY}>{t('register')}</button>
                </div>
                {ownerAddError && <p className="mt-2 text-xs text-red-600 break-words">{ownerAddError}</p>}
            </SettingsCard>

            <SettingsCard title={t('cardWhoTitle')} desc={t('cardWhoDesc')}>
                {(data?.front_office_contacts || []).map((c, i) => (
                    <KvRow key={i} left={c.name || c.phone_number} right={c.name ? c.phone_number : undefined} />
                ))}
                {(!data?.front_office_contacts || data.front_office_contacts.length === 0) && <p className="text-[12.5px] text-gray-500 mb-2">{t('noFoContacts')}</p>}
                {onOpenContacts && <button type="button" onClick={onOpenContacts} className="text-[13px] text-blue-600 hover:underline">{t('manageContacts')}</button>}
            </SettingsCard>

            <SettingsCard title={t('cardWindowTitle')} desc={t('cardWindowDesc')}>
                <div className="flex gap-2 items-center flex-wrap">
                    <input type="number" min={0} value={windowInput} onChange={e => { setWindowInput(e.target.value); setWindowMsg(null); }} className={cn('w-24', INPUT)} />
                    <span className="text-sm text-gray-500">{t('hours')}</span>
                    <button type="button" onClick={handleSaveWindow} className={BTN}>{t('save')}</button>
                    {windowMsg && <span className="text-xs text-gray-500">{windowMsg}</span>}
                </div>
                <p className="text-[12.5px] text-gray-500 mt-3">
                    {data?.inbound_to_agent === false ? t('inboundOff') : t('inboundOn')}{' · '}
                    <button type="button" onClick={handleToggleInbound} className="text-blue-600 hover:underline">{data?.inbound_to_agent === false ? t('switchOn') : t('switchOff')}</button>
                </p>
            </SettingsCard>

            <SettingsCard title={t('cardActivityTitle')} full>
                <MessagesChart buckets={data?.stats_4h ?? []} chartId="whatsapp-messages-chart" />
                {data?.log_path && <p className="text-[12px] text-gray-500 mt-2">{t('logLabel')} <code className={cn(SFC_FILL, 'px-1 rounded')}>{data.log_path}</code></p>}
            </SettingsCard>
        </>
    );

    return (
        <>
        <ChannelDashboardShell
            isOpen={isOpen}
            onClose={onClose}
            icon={<Phone className="w-4 h-4 text-white" />}
            iconClass="bg-[#25a244]"
            title={t('title')}
            subtitle={<>{t('agentNumber')} <span className="text-gray-800">{data?.linked_phone || t('notLinked')}</span></>}
            dot={dot}
            dotTitle={stateText}
            chats={chats}
            loading={loading}
            loadFailed={loadFailed}
            onRefresh={handleRefresh}
            historyUrl={(cid) => `api/whatsapp/chat-messages?chat_id=${encodeURIComponent(cid)}`}
            historyVersion={historyVersion}
            selectedId={selectedChatId}
            onSelect={(id) => { if (id !== selectedChatId) switchCompose(selectedChatId, id); setSelectedChatId(id); setNote(null); }}
            banner={banner}
            conversationExtra={conversationExtra}
            conversationTop={conversationTop}
            composeBar={composeBar}
            aside={aside}
            channel="whatsapp"
            conversationNote={note}
            settingsTitle={t('settingsTitle')}
            settingsContent={settingsContent}
            settingsOpen={showSettings}
            onSettingsOpenChange={setShowSettings}
        />
        <ConfirmDialog
            open={reachConfirm !== null}
            title={t('allowReachConfirmTitle')}
            body={t('allowReachConfirmBody', { name: reachConfirm?.contact_name || reachConfirm?.display_name || reachConfirm?.phone_number || '' })}
            confirmLabel={t('allowReachConfirmYes')}
            cancelLabel={t('allowReachConfirmNo')}
            onConfirm={() => { const s = reachConfirm; setReachConfirm(null); if (s) handleSetAccess(s, 'allowed'); }}
            onCancel={() => setReachConfirm(null)}
            zIndexClass="z-[60]"
            escapeLevel={53}
        />
        </>
    );
}
