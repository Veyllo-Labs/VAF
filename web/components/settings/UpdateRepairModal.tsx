'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
    AlertTriangle, Boxes, Check, Copy, ExternalLink, Loader2, RefreshCw, Server, Wrench, X, XCircle,
} from 'lucide-react';
import { useTranslations } from 'next-intl';
import { Background, Controls, Position, useEdgesState, useNodesState } from 'reactflow';
import 'reactflow/dist/style.css';

import { copyText } from '@/lib/clipboard';
import { getApiBase } from '@/lib/utils';
import { compareVersions, formatVersion, fullVersion } from '@/lib/version';
import { useThemeStore } from '@/lib/themeStore';
import { failureSentence, updateWaitIsOver } from '@/lib/updateWait';

const ReactFlow = lazy(() => import('reactflow').then((mod) => ({ default: mod.default })));

// ─── Types (tolerant: the backend may grow fields, an old one may lack them) ──

export interface ServiceRow {
    name: string;
    service_key: string;
    required: boolean;
    exists: boolean | null;
    running: boolean;
    health?: string | null;
    configured_port?: number | null;
    port_mismatch?: boolean;
    probe_ok?: boolean | null;
    starting?: boolean;
    starting_seconds_left?: number;
    state?: string;
    reason?: string;
    /** False for a service the inference profile leaves out (state "off"). */
    needed?: boolean;
}

/** The sandbox environments (vaf/core/service_health.py derive_sandbox_status). Not a
 *  compose service: VAF starts them itself, on demand, one set per person, so none
 *  existing is the normal state and never an issue to repair. */
export interface SandboxRow {
    state: 'ok' | 'idle' | 'unknown' | string;
    environments?: number | null;
    running?: number | null;
    image_built?: boolean | null;
    reason?: string;
}

/** The per-user browser pool (vaf/core/service_health.py derive_browser_pool_status).
 *  Not a compose service either: the pool starts one browser per person on demand and
 *  stops it when idle, and a full pool sends people to the shared browser, so this row
 *  is never an issue to repair. */
export interface BrowserPoolRow {
    state: 'ok' | 'idle' | 'off' | 'unknown' | string;
    mode?: 'auto' | 'fixed' | 'off' | string | null;
    running?: number | null;
    ceiling?: number | null;
    room?: number | null;
    free_mb?: number | null;
    reason?: string;
}

/** The local engine (vaf/core/local_engine.py status_row): llama.cpp or vLLM, and its server.
 *  Not a container and never an issue to repair: the repair cannot install an engine. Amber
 *  when vLLM is chosen but not installed or not supported here, which is changed under AI &
 *  Model. */
export interface LocalEngineRow {
    engine: 'llama' | 'vllm' | string;
    state: 'ok' | 'loading' | 'idle' | 'degraded' | 'off' | 'unknown' | string;
    code: string;
    params?: Record<string, string>;
    text: string;
    version?: string;
    model?: string;
}

interface ServicesSnapshot {
    docker: { available: boolean; reason?: string; detail?: string };
    stack_root?: string | null;
    /** The Linux host's IP forwarding switch: every container's internet access
     *  hangs on it, and a container restart cannot fix it. forwarding_ok is null
     *  where the question does not arise (macOS, Windows). */
    host?: { ip_forward?: number | null; forwarding_ok?: boolean | null; reason?: string };
    services: ServiceRow[];
    sandbox?: SandboxRow | null;
    browser_pool?: BrowserPoolRow | null;
    local_engine?: LocalEngineRow | null;
    /** Something is inside its own start window: repairing it now would only
     *  restart a container that is already on its way up. */
    starting?: boolean;
    starting_seconds_left?: number;
}

interface RepairStep {
    step: string;
    action?: string;
    ok: boolean;
    message?: string;
}

/** How the last update run ended, as `GET /api/system/update` reports it
 *  (written by the updater at every exit; see vaf/core/update_check.py). */
interface UpdateResult {
    outcome: 'succeeded' | 'rolled_back' | 'recover_needed' | 'failed';
    from_version?: string;
    target_version?: string;
    finished_at?: string;
    error?: string | null;
    /** Why the files did not arrive, when that is the reason (lib/updateWait.ts). */
    error_code?: string | null;
    /** Commands a person has to type to finish; missing in the file of an older version. */
    by_hand?: ByHand | null;
}

interface ByHand {
    reason: string;
    commands: string[];
    folder: string;
    /** The commands work in PowerShell, not in cmd.exe. */
    powershell?: boolean;
    /** The commands help only once the cause in `reason` is gone. */
    solve_first?: boolean;
}

/** Where the update side of the dialog is. The waiting state is the interesting
 *  one: the server it is talking to answers while it downloads and checks the
 *  new version, and is then gone on purpose until the new one is up. The
 *  server that serves this page is the backend itself, so its /api/version is
 *  the one voice that says when the new version is back (the pages answer with
 *  a loading screen until the new web interface is built). */
type UpdatePhase =
    | { kind: 'idle' }
    | { kind: 'checking' }
    | { kind: 'upToDate' }
    | { kind: 'available'; latest: string; releaseUrl?: string }
    | { kind: 'confirm'; latest: string; releaseUrl?: string }
    | { kind: 'applying'; latest: string }
    | { kind: 'waiting'; from: string; to: string; startedAt: number; serverStartedAt?: string | null; freshAfterMs?: number }
    | { kind: 'done'; to: string }
    | { kind: 'failed'; from: string; to: string; outcome: UpdateResult['outcome']; error?: string | null; errorCode?: string | null; byHand?: ByHand | null }
    | { kind: 'timeout'; from: string; to: string; serverStartedAt?: string | null; freshAfterMs?: number };

export interface UpdateRepairModalProps {
    currentUser?: { role?: string } | null;
    onClose: () => void;
}

// Status colors are deliberately identical in both themes: they carry meaning,
// not styling (docs/web-ui/DARKMODE.md protects semantic status colors).
const COLOR = {
    ok: '#22c55e',
    degraded: '#f59e0b',
    down: '#ef4444',
    idle: '#9ca3af',
};

type Health = 'ok' | 'degraded' | 'down' | 'idle';

/** One service's traffic light. A container that RUNS but does not answer is
 *  amber, not green: "running" was never the question. */
export function healthOf(svc: ServiceRow): Health {
    if (svc.state === 'unknown') return 'idle';
    // Left out by the inference profile: grey, never a fault, never an issue to repair.
    if (svc.state === 'off') return 'idle';
    // Before the existence checks: the stack start has not reached it yet (still building
    // or about to run it), which is on its way up and not broken.
    if (svc.starting) return 'degraded';
    if (svc.exists === false || svc.exists === null) return svc.required ? 'down' : 'idle';
    if (!svc.running) return svc.required ? 'down' : 'idle';
    if (svc.port_mismatch) return 'degraded';
    if (svc.probe_ok === false) return svc.required ? 'down' : 'degraded';
    if (svc.health && !['healthy', 'none', ''].includes(svc.health)) return 'degraded';
    return 'ok';
}

const SESSION_PENDING = 'vaf_update_pending';
const SESSION_DONE = 'vaf_update_done';
/** Consecutive unanswered repair polls before the dialog stops waiting (about 30s). */
const REPAIR_POLL_MISS_LIMIT = 20;

function readSession(key: string): any {
    try {
        const raw = sessionStorage.getItem(key);
        return raw ? JSON.parse(raw) : null;
    } catch {
        return null;
    }
}

function writeSession(key: string, value: any): void {
    try {
        sessionStorage.setItem(key, JSON.stringify(value));
    } catch {
        /* private mode: the resume convenience is lost, nothing else */
    }
}

function clearSession(key: string): void {
    try {
        sessionStorage.removeItem(key);
    } catch {
        /* nothing to clean up */
    }
}

function mmss(seconds: number): string {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
}

export default function UpdateRepairModal({ currentUser, onClose }: UpdateRepairModalProps) {
    const tM = useTranslations('modals.updateRepair');
    const tEngine = useTranslations('localEngine');
    const tCommon = useTranslations('common');
    const isDark = useThemeStore((st: any) => st.theme) === 'dark';
    const isAdmin = currentUser?.role === 'admin';

    const [version, setVersion] = useState<string | null>(null);
    const [checkedAt, setCheckedAt] = useState<string | null>(null);
    const [canApply, setCanApply] = useState(true);
    const [applyReason, setApplyReason] = useState('');
    const [unfinished, setUnfinished] = useState(false);
    const [phase, setPhase] = useState<UpdatePhase>({ kind: 'idle' });
    const [updateError, setUpdateError] = useState<string | null>(null);
    const [justUpdatedTo, setJustUpdatedTo] = useState<string | null>(null);
    const [elapsed, setElapsed] = useState(0);
    // Which of the commands to type was copied last.
    const [copied, setCopied] = useState<number | null>(null);

    const [services, setServices] = useState<ServicesSnapshot | null>(null);
    const servicesStarting = Boolean(services?.starting);
    const [servicesError, setServicesError] = useState<string | null>(null);
    const [repairBusy, setRepairBusy] = useState(false);
    const [repairSteps, setRepairSteps] = useState<RepairStep[] | null>(null);
    const [repairError, setRepairError] = useState<string | null>(null);
    const [repairOk, setRepairOk] = useState<boolean | null>(null);
    // The containers the last repair run was about: what was not green when it started.
    // Their edges turn amber while it runs, and red afterwards for any that is still not
    // green. Read through a ref by runRepair, so the callback stays stable across polls.
    const [repairTargets, setRepairTargets] = useState<string[] | null>(null);
    const issuesRef = useRef<ServiceRow[]>([]);

    const inFlight = useRef(false);
    // Set when the dialog goes away, so the repair poll below stops instead of
    // running on against a component nobody is looking at any more.
    const closed = useRef(false);
    const phaseRef = useRef<UpdatePhase>(phase);
    phaseRef.current = phase;

    useEffect(() => {
        closed.current = false;
        return () => { closed.current = true; };
    }, []);

    const api = (path: string) => `${getApiBase()}${path}`;

    // ─── services ────────────────────────────────────────────────────────────

    const loadServices = useCallback(async () => {
        if (inFlight.current) return;
        inFlight.current = true;
        try {
            const res = await fetch(api('/api/system/services'), { credentials: 'include' });
            if (!res.ok) {
                const d = await res.json().catch(() => null);
                setServicesError(String(d?.detail ?? `HTTP ${res.status}`));
            } else {
                setServices(await res.json());
                setServicesError(null);
            }
        } catch (e: any) {
            setServicesError(String(e?.message ?? e));
        } finally {
            inFlight.current = false;
        }
    }, []);

    const pollRepair = useCallback(async () => {
        // The run outlives any single request, so its state is fetched rather
        // than awaited: a container engine start can take minutes. Two exits
        // besides success, because without them the Repair button would stay
        // disabled for the life of the page: the dialog closing, and a server
        // that has stopped answering entirely.
        let misses = 0;
        for (;;) {
            await new Promise((r) => setTimeout(r, 1500));
            if (closed.current) return;
            let state: any = null;
            try {
                const res = await fetch(api('/api/system/services/repair'), { credentials: 'include' });
                if (res.ok) state = await res.json();
            } catch {
                /* the repair may restart docker under us; keep watching */
            }
            if (!state) {
                misses += 1;
                if (misses >= REPAIR_POLL_MISS_LIMIT) {
                    setRepairError('lost contact with the server while repairing');
                    return;
                }
                continue;
            }
            misses = 0;
            setRepairSteps(state.steps ?? []);
            if (!state.running) {
                if (state.error) setRepairError(String(state.error));
                setRepairOk(Boolean(state.result?.ok));
                return;
            }
        }
    }, []);

    const runRepair = useCallback(async () => {
        setRepairTargets(issuesRef.current.map((s) => s.service_key));
        setRepairBusy(true);
        setRepairError(null);
        setRepairSteps([]);
        setRepairOk(null);
        try {
            const res = await fetch(api('/api/system/services/repair'), {
                method: 'POST',
                credentials: 'include',
            });
            if (!res.ok) {
                const d = await res.json().catch(() => null);
                setRepairError(String(d?.detail ?? `HTTP ${res.status}`));
                return;
            }
            await pollRepair();
        } catch (e: any) {
            setRepairError(String(e?.message ?? e));
        } finally {
            setRepairBusy(false);
            loadServices();
        }
    }, [loadServices, pollRepair]);

    // ─── update ──────────────────────────────────────────────────────────────

    const loadUpdateState = useCallback(async () => {
        try {
            const res = await fetch(api('/api/system/update'), { credentials: 'include' });
            if (!res.ok) return;
            const data = await res.json();
            setVersion(data.current ?? null);
            setCheckedAt(data.cache?.checked_at ?? null);
            setCanApply(Boolean(data.can_apply));
            setApplyReason(String(data.reason ?? ''));
            setUnfinished(Boolean(data.last_update));
        } catch {
            /* the dialog still works without it; the version card just stays empty */
        }
    }, []);

    const checkForUpdates = useCallback(async () => {
        setPhase({ kind: 'checking' });
        setUpdateError(null);
        try {
            const res = await fetch(api('/api/system/update/check'), {
                method: 'POST',
                credentials: 'include',
            });
            const data = await res.json().catch(() => null);
            if (!res.ok) {
                setUpdateError(tM('checkFailed', { message: String(data?.detail ?? `HTTP ${res.status}`) }));
                setPhase({ kind: 'idle' });
                return;
            }
            if (data?.checked_at) setCheckedAt(String(data.checked_at));
            if (typeof data?.can_apply === 'boolean') setCanApply(data.can_apply);
            if (data?.reason) setApplyReason(String(data.reason));
            if (!data?.latest) {
                setUpdateError(tM('checkFailed', { message: String(data?.message ?? '') }));
                setPhase({ kind: 'idle' });
                return;
            }
            setPhase(data.relevant
                ? { kind: 'available', latest: String(data.latest), releaseUrl: data.release_url }
                : { kind: 'upToDate' });
        } catch (e: any) {
            setUpdateError(tM('checkFailed', { message: String(e?.message ?? e) }));
            setPhase({ kind: 'idle' });
        }
    }, []);

    const applyUpdate = useCallback(async (latest: string) => {
        const from = version ?? '';
        setUpdateError(null);
        setPhase({ kind: 'applying', latest });
        // Written BEFORE the request: the server may stop before it answers,
        // and this is what lets the waiting screen come back after a reload.
        writeSession(SESSION_PENDING, { from, to: latest, startedAt: Date.now() });
        try {
            const res = await fetch(api('/api/system/update/apply'), {
                method: 'POST',
                credentials: 'include',
            });
            if (!res.ok) {
                const d = await res.json().catch(() => null);
                clearSession(SESSION_PENDING);
                setUpdateError(d?.code === 'update_running' ? tM('applyAlreadyRunning')
                    : tM('applyFailed', { message: String(d?.detail ?? `HTTP ${res.status}`) }));
                setPhase({ kind: 'available', latest });
                return;
            }
            // The server's own clock for this run: the updater stamps its
            // outcome file with the same clock, so this is what separates THIS
            // run's outcome from a stale one, with no client clock involved.
            const d = await res.json().catch(() => null);
            const serverStartedAt = d?.started_at ? String(d.started_at) : null;
            const now = Date.now();
            writeSession(SESSION_PENDING, { from, to: latest, startedAt: now, serverStartedAt });
            setPhase({ kind: 'waiting', from, to: latest, startedAt: now, serverStartedAt, freshAfterMs: now });
        } catch {
            // A network-level failure here is ambiguous and the safe reading is
            // "it started": the update stops this very server, so the answer can
            // legitimately never arrive. Waiting shows the truth either way.
            const now = Date.now();
            setPhase({ kind: 'waiting', from, to: latest, startedAt: now, serverStartedAt: null, freshAfterMs: now });
        }
    }, [version]);

    // ─── lifecycle ───────────────────────────────────────────────────────────

    useEffect(() => {
        let cancelled = false;
        (async () => {
            const done = readSession(SESSION_DONE);
            if (done?.to) {
                setJustUpdatedTo(String(done.to));
                clearSession(SESSION_DONE);
            }
            let current: string | null = null;
            try {
                const res = await fetch(api('/api/version'), { credentials: 'include' });
                if (res.ok) current = String((await res.json()).version ?? '');
            } catch {
                /* the poll below reports it if the server is really gone */
            }
            if (cancelled) return;
            if (current) setVersion(current);
            await loadUpdateState();
            if (cancelled) return;

            // An update was running when this dialog was last closed: pick the
            // waiting screen back up instead of showing a stale idle state.
            const pending = readSession(SESSION_PENDING);
            if (pending?.to) {
                const from = String(pending.from ?? '');
                if (current && from && compareVersions(current, from) > 0) {
                    clearSession(SESSION_PENDING);
                    setPhase({ kind: 'done', to: current });
                } else {
                    const resumedStartedAt = Number(pending.startedAt) || Date.now();
                    setPhase({
                        kind: 'waiting',
                        from,
                        to: String(pending.to),
                        startedAt: resumedStartedAt,
                        serverStartedAt: pending.serverStartedAt ? String(pending.serverStartedAt) : null,
                        freshAfterMs: Number(pending.freshAfterMs) || resumedStartedAt,
                    });
                }
            }
        })();
        return () => { cancelled = true; };
    }, [loadUpdateState]);

    useEffect(() => {
        loadServices();
        // Faster while the stack is coming up: the wait is being counted down on
        // screen, and a ten second tick would make it jump in tens.
        const id = setInterval(() => {
            const kind = phaseRef.current.kind;
            if (kind === 'applying' || kind === 'waiting' || kind === 'done' || kind === 'failed' || kind === 'timeout') return;
            if (repairBusy) return;
            loadServices();
        }, servicesStarting ? 3000 : 10000);
        return () => clearInterval(id);
    }, [loadServices, repairBusy, servicesStarting]);

    useEffect(() => {
        if (phase.kind !== 'waiting') return;
        const { from, to, startedAt, serverStartedAt } = phase;
        // The client-clock reference for "is this outcome from OUR run": the
        // FIRST click's time, carried across a timeout's "keep waiting" (which
        // restarts startedAt so the time limits begin again).
        const freshAfterMs = phase.freshAfterMs ?? startedAt;
        let stopped = false;
        let resultTick = 0;
        let lastAnswerAt = Date.now();

        const fetchVersion = async (base: string, withCredentials: boolean): Promise<string | null> => {
            const controller = new AbortController();
            const abort = setTimeout(() => controller.abort(), 2000);
            try {
                const res = await fetch(`${base}/api/version`, {
                    ...(withCredentials ? { credentials: 'include' as const } : {}),
                    cache: 'no-store',
                    signal: controller.signal,
                });
                if (!res.ok) return null;
                const v = String((await res.json()).version ?? '');
                return v || null;
            } catch {
                return null;    /* expected while the server is down */
            } finally {
                clearTimeout(abort);
            }
        };

        // Accept an outcome only when it is from THIS run. Both timestamps are
        // the server's clock (POST /update/apply returned started_at); without
        // it, fall back to the client clock with a generous skew allowance.
        const isFreshResult = (r: any): r is UpdateResult => {
            if (!r?.outcome || !r?.finished_at) return false;
            const fin = Date.parse(String(r.finished_at));
            if (!Number.isFinite(fin)) return false;
            if (serverStartedAt) {
                const started = Date.parse(serverStartedAt);
                if (Number.isFinite(started)) return fin >= started - 10_000;
            }
            return fin >= freshAfterMs - 60_000;
        };

        const tick = async () => {
            if (stopped) return;
            setElapsed(Math.floor((Date.now() - startedAt) / 1000));

            const sameOrigin = await fetchVersion(api(''), true);
            if (stopped) return;
            if (sameOrigin) {
                lastAnswerAt = Date.now();
                // Any version above the one we left is the new one: finished.
                if (from && compareVersions(sameOrigin, from) > 0) {
                    clearSession(SESSION_PENDING);
                    writeSession(SESSION_DONE, { to: sameOrigin });
                    setPhase({ kind: 'done', to: sameOrigin });
                    return;
                }
                // The OLD version is answering, so the outcome file is readable
                // now (authenticated, same-origin).
                // A fresh non-success outcome is the failure this dialog used to
                // sit out until the timeout; no fresh outcome means the updater
                // still downloads and checks, or has not stopped the service yet
                // - keep waiting.
                resultTick += 1;
                if (resultTick % 2 === 1) {
                    try {
                        const res = await fetch(api('/api/system/update'), {
                            credentials: 'include',
                            cache: 'no-store',
                        });
                        if (res.ok) {
                            const data = await res.json();
                            const r = data?.last_result;
                            if (!stopped && isFreshResult(r) && r.outcome !== 'succeeded') {
                                clearSession(SESSION_PENDING);
                                setPhase({ kind: 'failed', from, to, outcome: r.outcome, error: r.error ?? null, errorCode: r.error_code ?? null, byHand: r.by_hand?.commands?.length ? r.by_hand : null });
                                loadUpdateState();
                                return;
                            }
                        }
                    } catch {
                        /* the server may drop again mid-restart; keep waiting */
                    }
                }
            }
            // After the questions above, so a dialog opened again long after the
            // run ended shows how it ended and not that it takes long.
            if (!stopped && updateWaitIsOver(Date.now(), startedAt, lastAnswerAt)) {
                // Drop the resume record with the phase. Kept, it would replay a
                // long-expired startedAt on every reopen and every reload, so the
                // dialog would show this timeout screen - and hide the repair half
                // behind its overlay - for the rest of the browser session.
                clearSession(SESSION_PENDING);
                setPhase({ kind: 'timeout', from, to, serverStartedAt, freshAfterMs });
            }
        };
        const id = setInterval(tick, 2500);
        tick();
        return () => { stopped = true; clearInterval(id); };
    }, [phase, loadUpdateState]);

    useEffect(() => {
        if (phase.kind !== 'done') return;
        const id = setTimeout(() => window.location.reload(), 3000);
        return () => clearTimeout(id);
    }, [phase]);

    // ─── the node graph ──────────────────────────────────────────────────────

    const [nodes, setNodes, onNodesChange] = useNodesState([]);
    const [edges, setEdges, onEdgesChange] = useEdgesState([]);

    // Memoised because it feeds the node-graph effect's dependency list. A bare
    // `services?.services ?? []` hands that effect a new array identity on every
    // render, and its empty branch sets fresh [] node/edge state, which renders
    // again: an unbounded loop for as long as `services` is null, which is
    // exactly the state while the server is restarting during an update.
    const rows = useMemo(() => services?.services ?? [], [services]);
    const sandbox = services?.sandbox ?? null;
    const browserPool = services?.browser_pool ?? null;
    const localEngine = services?.local_engine ?? null;
    const issues = useMemo(() => rows.filter((s) => s.state !== 'off' && healthOf(s) !== 'ok'), [rows]);
    issuesRef.current = issues;
    // The host's forwarding switch is a finding of its own, above the containers:
    // with it off they all run and none can reach the internet.
    const hostForwardingOff = services?.host?.forwarding_ok === false;
    // While the stack is inside its own start window there is nothing to repair
    // yet: the containers are already on their way up, and a repair would only
    // restart them and begin the wait again. The countdown is the container's
    // own start period (30s for the database, 120s for the speech services), so
    // it is right for each of them rather than one invented number for all.
    const starting = Boolean(services?.starting);
    const startingLeft = Math.max(0, Number(services?.starting_seconds_left ?? 0));
    const failureKey = phase.kind === 'failed' ? failureSentence(phase.errorCode) : null;
    const overlayActive = ['applying', 'waiting', 'done', 'failed', 'timeout'].includes(phase.kind);
    const repairFinished = repairOk !== null || repairError !== null;

    // The repair button: under the VAF hub in the graph, in the panel that replaces the
    // graph while Docker is unreachable (repair starts it), and in the bottom bar on a
    // phone, where the graph is too small to tap a button inside it.
    const repairButton = useCallback((extra: string) => (
        <button
            onClick={runRepair}
            disabled={repairBusy || overlayActive || starting}
            title={starting ? tM('startingHint') : undefined}
            className={`h-9 px-4 rounded-lg text-sm font-medium transition-colors flex items-center gap-2 whitespace-nowrap disabled:opacity-50 ${
                issues.length && !starting
                    ? 'bg-amber-500 hover:bg-amber-600 text-white'
                    : 'border border-gray-200 bg-white hover:bg-gray-50 text-gray-700'
            } ${extra}`}
        >
            {repairBusy ? (
                <><Loader2 size={14} className="animate-spin" /> {tM('repairRunning')}</>
            ) : starting ? (
                <><Loader2 size={14} className="animate-spin" />
                    {startingLeft > 0
                        ? tM('startingWaitSeconds', { n: startingLeft })
                        : tM('startingWait')}</>
            ) : (
                <><Wrench size={14} /> {tM('repair')}</>
            )}
        </button>
    ), [runRepair, repairBusy, overlayActive, starting, startingLeft, issues.length, tM]);

    const statusLabel = useCallback((svc: ServiceRow): string => {
        const h = healthOf(svc);
        if (svc.state === 'unknown') return tM('statusUnknown');
        if (svc.state === 'off') return tM('statusOff');
        if (svc.starting && !svc.running) return tM('startingWait');
        if (svc.exists === false) return tM('statusAbsent');
        if (!svc.running) return tM('statusDown');
        if (svc.port_mismatch) return tM('portMismatch');
        if (h === 'degraded') return tM('statusDegraded');
        if (h === 'down') return tM('statusDegraded');
        return tM('statusOk');
    }, [tM]);

    useEffect(() => {
        if (!rows.length) {
            setNodes([]);
            setEdges([]);
            return;
        }
        const ROW = 96;
        // The hub sits at the middle of the column on the right: the services, then
        // the sandbox and the personal browsers when the snapshot carries them.
        const sideNodes = (sandbox ? 1 : 0) + (browserPool ? 1 : 0) + (localEngine ? 1 : 0);
        const height = (rows.length + sideNodes - 1) * ROW;
        const hub = {
            id: 'vaf',
            type: 'input',
            position: { x: 0, y: height / 2 },
            sourcePosition: Position.Right,
            draggable: false,
            style: { border: 'none', background: 'transparent', width: 'auto' },
            data: {
                label: (
                    <div className="relative">
                        <div className="px-4 py-3 rounded-xl bg-white border border-gray-200 shadow-sm flex items-center gap-3">
                            <div className="w-9 h-9 rounded-lg bg-gray-900 dark:bg-[#2e2e2e] text-white flex items-center justify-center">
                                <Server size={16} />
                            </div>
                            <div className="text-left">
                                <div className="text-sm font-semibold text-gray-800">{tM('hubNode')}</div>
                                <div className="text-[10px] text-gray-500">{formatVersion(version).display}</div>
                            </div>
                        </div>
                        {/* pointer-events-auto: React Flow switches pointer events off on a node
                            that can be neither selected nor dragged, and the button inherited it
                            (measured: the pane took the click). */}
                        <div className="nodrag nopan pointer-events-auto absolute left-1/2 -translate-x-1/2 top-full mt-3 max-md:hidden">
                            {repairButton('shadow-sm')}
                        </div>
                    </div>
                ),
            },
        };
        const serviceNodes = rows.map((svc, i) => {
            const color = COLOR[healthOf(svc)];
            return {
                id: `svc-${svc.service_key}`,
                type: 'output',
                position: { x: 380, y: i * ROW },
                targetPosition: Position.Left,
                draggable: false,
                style: { border: 'none', background: 'transparent', width: 'auto' },
                data: {
                    label: (
                        <div
                            className="px-3 py-2 rounded-xl bg-white border border-gray-200 shadow-sm min-w-[210px] text-left"
                            style={{ borderLeft: `4px solid ${color}` }}
                        >
                            <div className="flex items-center gap-2">
                                <span className="w-2 h-2 rounded-full shrink-0" style={{ background: color }} />
                                <span className="text-sm font-medium text-gray-800 truncate">{svc.name}</span>
                            </div>
                            <div className="text-[10px] text-gray-500 mt-0.5">
                                {statusLabel(svc)}
                                {svc.configured_port ? <span className="font-mono"> :{svc.configured_port}</span> : null}
                            </div>
                        </div>
                    ),
                },
            };
        });
        // The sandbox environments below the services: green while one runs, grey
        // otherwise. Grey is their normal state (none created yet, or all stopped), so
        // it never joins the issues list and a repair has nothing to start for it.
        const sandboxHealth: Health = sandbox?.state === 'ok' ? 'ok' : 'idle';
        const sandboxNodes = sandbox ? [{
            id: 'sandbox',
            type: 'output',
            position: { x: 380, y: rows.length * ROW },
            targetPosition: Position.Left,
            draggable: false,
            style: { border: 'none', background: 'transparent', width: 'auto' },
            data: {
                label: (
                    <div
                        className="px-3 py-2 rounded-xl bg-white border border-gray-200 shadow-sm min-w-[210px] text-left"
                        style={{ borderLeft: `4px solid ${COLOR[sandboxHealth]}` }}
                    >
                        <div className="flex items-center gap-2">
                            <span className="w-2 h-2 rounded-full shrink-0" style={{ background: COLOR[sandboxHealth] }} />
                            <span className="text-sm font-medium text-gray-800 truncate">{tM('sandboxNode')}</span>
                            <span className="text-[10px] text-gray-400 font-mono">vaf-env-*</span>
                        </div>
                        <div className="text-[10px] text-gray-500 mt-0.5">
                            {sandbox.state === 'unknown' || sandbox.environments == null
                                ? tM('statusUnknown')
                                : sandbox.environments === 0
                                    ? tM('sandboxNone')
                                    : tM('sandboxCounts', {
                                        running: Number(sandbox.running ?? 0),
                                        stopped: Math.max(0, sandbox.environments - Number(sandbox.running ?? 0)),
                                    })}
                        </div>
                        {sandbox.image_built === false && (
                            <div className="text-[10px] text-gray-400 mt-0.5">{tM('sandboxNoImage')}</div>
                        )}
                    </div>
                ),
            },
        }] : [];
        // The personal browsers below the sandbox, drawn the same way: green while one
        // runs, grey otherwise, never an issue (a full pool shares the fallback browser).
        const poolHealth: Health = browserPool?.state === 'ok' ? 'ok' : 'idle';
        const poolNodes = browserPool ? [{
            id: 'browser-pool',
            type: 'output',
            position: { x: 380, y: (rows.length + (sandbox ? 1 : 0)) * ROW },
            targetPosition: Position.Left,
            draggable: false,
            style: { border: 'none', background: 'transparent', width: 'auto' },
            data: {
                label: (
                    <div
                        className="px-3 py-2 rounded-xl bg-white border border-gray-200 shadow-sm min-w-[210px] text-left"
                        style={{ borderLeft: `4px solid ${COLOR[poolHealth]}` }}
                    >
                        <div className="flex items-center gap-2">
                            <span className="w-2 h-2 rounded-full shrink-0" style={{ background: COLOR[poolHealth] }} />
                            <span className="text-sm font-medium text-gray-800 truncate">{tM('browserPoolNode')}</span>
                            <span className="text-[10px] text-gray-400 font-mono">vaf-browser-u-*</span>
                        </div>
                        <div className="text-[10px] text-gray-500 mt-0.5">
                            {browserPool.state === 'off'
                                ? tM('browserPoolOff')
                                : browserPool.state === 'unknown' || browserPool.running == null
                                    ? tM('statusUnknown')
                                    : tM('browserPoolCounts', {
                                        running: Number(browserPool.running ?? 0),
                                        room: Math.max(0, Number(browserPool.room ?? 0)),
                                    })}
                        </div>
                    </div>
                ),
            },
        }] : [];
        // The local engine below the personal browsers: green while its server runs, amber when
        // vLLM is chosen but cannot run (changed under AI & Model, not by a repair), grey
        // otherwise. Never in the issues list: the repair cannot install an engine.
        const engineHealth: Health = localEngine?.state === 'ok' ? 'ok'
            : localEngine?.state === 'degraded' ? 'degraded' : 'idle';
        const engineText = localEngine
            ? (localEngine.code && tEngine.has(`status.${localEngine.code}`)
                ? tEngine(`status.${localEngine.code}`, { version: '', model: '', ...(localEngine.params || {}) })
                : localEngine.text)
            : '';
        const engineNodes = localEngine ? [{
            id: 'local-engine',
            type: 'output',
            position: { x: 380, y: (rows.length + (sandbox ? 1 : 0) + (browserPool ? 1 : 0)) * ROW },
            targetPosition: Position.Left,
            draggable: false,
            style: { border: 'none', background: 'transparent', width: 'auto' },
            data: {
                label: (
                    <div
                        className="px-3 py-2 rounded-xl bg-white border border-gray-200 shadow-sm min-w-[210px] max-w-[280px] text-left"
                        style={{ borderLeft: `4px solid ${COLOR[engineHealth]}` }}
                    >
                        <div className="flex items-center gap-2">
                            <span className="w-2 h-2 rounded-full shrink-0" style={{ background: COLOR[engineHealth] }} />
                            <span className="text-sm font-medium text-gray-800 truncate">{tEngine('node')}</span>
                            <span className="text-[10px] text-gray-400 font-mono">{localEngine.engine === 'vllm' ? 'vLLM' : 'llama.cpp'}</span>
                        </div>
                        <div className="text-[10px] text-gray-500 mt-0.5">{engineText}</div>
                        {localEngine.engine === 'vllm' && localEngine.model && localEngine.state !== 'degraded' && (
                            <div className="text-[10px] text-gray-400 font-mono mt-0.5 truncate">{localEngine.model}</div>
                        )}
                        {engineHealth === 'degraded' && (
                            <div className="text-[10px] text-amber-700 mt-0.5">{tEngine('nodeChange')}</div>
                        )}
                    </div>
                ),
            },
        }] : [];
        setNodes([hub, ...serviceNodes, ...sandboxNodes, ...poolNodes, ...engineNodes] as any);
        const targets = new Set(repairTargets ?? []);
        setEdges([...rows.map((svc) => {
            const h = healthOf(svc);
            const target = targets.has(svc.service_key);
            // Red only for what the repair left broken: one it started and that is still
            // inside its start window is on its way up and keeps its amber.
            const stroke = target && repairBusy ? COLOR.degraded
                : target && repairFinished && h !== 'ok' && !svc.starting ? COLOR.down
                    : COLOR[h];
            return {
                id: `e-${svc.service_key}`,
                source: 'vaf',
                target: `svc-${svc.service_key}`,
                // While a repair runs: the edges it is about move, or all of them when
                // nothing was broken and the run is a check of everything.
                animated: repairBusy && (target || targets.size === 0),
                style: {
                    stroke,
                    strokeWidth: target ? 2 : 1.5,
                    opacity: target ? 0.9 : 0.6,
                    ...(h === 'ok' && stroke === COLOR.ok ? {} : { strokeDasharray: '4 4' }),
                },
            };
        }), ...(sandbox ? [{
            id: 'e-sandbox',
            source: 'vaf',
            target: 'sandbox',
            style: {
                stroke: COLOR[sandboxHealth],
                strokeWidth: 1.5,
                opacity: 0.6,
                ...(sandboxHealth === 'ok' ? {} : { strokeDasharray: '4 4' }),
            },
        }] : []), ...(browserPool ? [{
            id: 'e-browser-pool',
            source: 'vaf',
            target: 'browser-pool',
            style: {
                stroke: COLOR[poolHealth],
                strokeWidth: 1.5,
                opacity: 0.6,
                ...(poolHealth === 'ok' ? {} : { strokeDasharray: '4 4' }),
            },
        }] : []), ...(localEngine ? [{
            id: 'e-local-engine',
            source: 'vaf',
            target: 'local-engine',
            style: {
                stroke: COLOR[engineHealth],
                strokeWidth: 1.5,
                opacity: 0.6,
                ...(engineHealth === 'ok' ? {} : { strokeDasharray: '4 4' }),
            },
        }] : [])] as any);
    }, [rows, sandbox, browserPool, localEngine, repairBusy, repairTargets, repairFinished, repairButton, version, statusLabel, tM, tEngine, setNodes, setEdges]);

    // ─── render ──────────────────────────────────────────────────────────────

    const versionInfo = formatVersion(version);

    return (
        <div className="fixed inset-0 z-[80] flex items-center justify-center p-4 max-md:p-0" onClick={onClose}>
            <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
            <div
                className="relative bg-white w-full max-w-[90vw] h-[70vh] min-h-[480px] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:min-h-0 max-md:rounded-none max-md:border-0"
                onClick={(e) => e.stopPropagation()}
            >
                {/* Header */}
                <div className="h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-white z-10 max-md:h-auto max-md:px-4 max-md:py-3">
                    <div className="flex items-center gap-4 min-w-0">
                        <div className="w-12 h-12 rounded-xl bg-gray-100 text-gray-700 flex items-center justify-center shadow-sm shrink-0 max-md:w-10 max-md:h-10 max-md:shadow-none">
                            <Wrench size={24} />
                        </div>
                        <div className="min-w-0">
                            <h2 className="text-2xl font-bold text-gray-800 truncate max-md:text-lg">{tM('title')}</h2>
                            <p className="text-sm text-gray-500 truncate max-md:text-xs">{tM('subtitle')}</p>
                        </div>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                        <button
                            onClick={() => loadServices()}
                            disabled={repairBusy || overlayActive}
                            className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors disabled:opacity-40 max-md:hidden"
                            title={tCommon('refresh')}
                        >
                            <RefreshCw size={18} />
                        </button>
                        <button
                            onClick={onClose}
                            className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors"
                        >
                            <X size={24} />
                        </button>
                    </div>
                </div>

                {!isAdmin ? (
                    <div className="flex-1 flex items-center justify-center text-sm text-gray-500">
                        {tM('adminOnly')}
                    </div>
                ) : (
                    <div className="flex-1 flex overflow-hidden relative max-md:flex-col max-md:overflow-y-auto">
                        {/* ── LEFT: version and update ── */}
                        <div className="w-[340px] shrink-0 border-r border-gray-100 flex flex-col p-6 gap-4 overflow-y-auto max-md:w-full max-md:border-r-0 max-md:border-b max-md:p-4">
                            {justUpdatedTo && (
                                <div className="flex items-start gap-2 p-3 rounded-lg bg-green-50 border border-green-100 text-xs text-green-700">
                                    <Check size={14} className="mt-0.5 shrink-0" />
                                    <span>{tM('updateFinished', { version: fullVersion(justUpdatedTo) })}</span>
                                </div>
                            )}

                            <div className="p-4 rounded-xl bg-gray-50/70 border border-gray-100">
                                <div className="text-xs text-gray-500">{tM('installedVersion')}</div>
                                <div className="flex items-baseline gap-2 mt-1">
                                    <span className="text-2xl font-bold text-gray-800">{versionInfo.display || '...'}</span>
                                    {versionInfo.channel && (
                                        <span className="px-2 py-0.5 rounded-full text-[10px] font-medium bg-gray-200 text-gray-600">
                                            {versionInfo.channel}
                                        </span>
                                    )}
                                </div>
                                {version && <div className="text-xs text-gray-400 font-mono mt-1">{version}</div>}
                            </div>

                            <div className="text-xs text-gray-500">
                                {checkedAt
                                    ? tM('lastChecked', { time: new Date(checkedAt).toLocaleString() })
                                    : tM('neverChecked')}
                            </div>

                            {unfinished && (
                                <div className="flex items-start gap-2 p-3 rounded-lg bg-amber-50 border border-amber-100 text-xs text-amber-700">
                                    <AlertTriangle size={14} className="mt-0.5 shrink-0" />
                                    <span>{tM('unfinishedUpdate')}</span>
                                </div>
                            )}

                            {phase.kind === 'upToDate' && (
                                <div className="flex items-center gap-2 text-sm text-green-600">
                                    <Check size={16} /> {tM('upToDate')}
                                </div>
                            )}

                            {(phase.kind === 'available' || phase.kind === 'confirm') && (
                                <div className="p-4 rounded-xl border border-gray-200 bg-white space-y-3">
                                    <div className="text-sm font-semibold text-gray-800">{tM('updateAvailable')}</div>
                                    <div className="text-sm text-gray-600">
                                        {tM('newVersion', { version: fullVersion(phase.latest) })}
                                    </div>
                                    {phase.releaseUrl && (
                                        <a
                                            href={phase.releaseUrl}
                                            target="_blank"
                                            rel="noreferrer"
                                            className="inline-flex items-center gap-1 text-xs text-blue-600 hover:underline"
                                        >
                                            {tM('releaseNotes')} <ExternalLink size={11} />
                                        </a>
                                    )}
                                    {canApply ? (
                                        <div className="flex items-start gap-2 p-2.5 rounded-lg bg-amber-50 border border-amber-100 text-xs text-amber-700">
                                            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
                                            <span>{tM('restartNotice')}</span>
                                        </div>
                                    ) : (
                                        <div className="text-xs text-gray-500">
                                            {tM('cannotUpdateHere')}
                                            {applyReason && <span className="block mt-1 text-gray-400">{applyReason}</span>}
                                        </div>
                                    )}
                                    {/* The primary action sits with the card it acts on. Pinned to the
                                        foot of the column (mt-auto below), "Update now" stood a full
                                        screen under the version, notes and warning it belongs to; the
                                        empty space between them was taller than the card. Only "Check
                                        for updates" stays at the foot: it is the action for the case
                                        that there is no update card at all. */}
                                    {canApply && phase.kind === 'available' && (
                                        <button
                                            onClick={() => setPhase({ kind: 'confirm', latest: phase.latest, releaseUrl: phase.releaseUrl })}
                                            className="w-full h-10 px-4 rounded-lg bg-gray-900 text-white hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none text-sm font-medium transition-colors"
                                        >
                                            {tM('updateNow')}
                                        </button>
                                    )}
                                    {canApply && phase.kind === 'confirm' && (
                                        <div className="flex flex-col gap-2">
                                            <button
                                                onClick={() => applyUpdate(phase.latest)}
                                                className="w-full h-10 px-4 rounded-lg bg-gray-900 text-white hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none text-sm font-medium transition-colors"
                                            >
                                                {tM('confirmUpdate')}
                                            </button>
                                            <button
                                                onClick={() => setPhase({ kind: 'available', latest: phase.latest, releaseUrl: phase.releaseUrl })}
                                                className="text-xs text-gray-500 hover:text-gray-700"
                                            >
                                                {tCommon('cancel')}
                                            </button>
                                        </div>
                                    )}
                                </div>
                            )}

                            {updateError && <div className="text-xs text-red-600">{updateError}</div>}

                            <div className="mt-auto pt-2 flex flex-col gap-2">
                                <button
                                    onClick={checkForUpdates}
                                    disabled={phase.kind === 'checking' || overlayActive}
                                    className="h-10 px-4 rounded-lg border border-gray-200 bg-white hover:bg-gray-50 text-sm font-medium text-gray-700 transition-colors disabled:opacity-50 flex items-center justify-center gap-2"
                                >
                                    {phase.kind === 'checking' ? (
                                        <><Loader2 size={14} className="animate-spin" /> {tM('checking')}</>
                                    ) : (
                                        <><RefreshCw size={14} /> {tM('checkForUpdates')}</>
                                    )}
                                </button>
                            </div>
                        </div>

                        {/* ── RIGHT: the services as a node graph ── */}
                        <div className="flex-1 flex flex-col overflow-hidden bg-gray-50 max-md:min-h-[60vh] max-md:shrink-0">
                            <div className="flex-1 relative overflow-hidden">
                                {servicesError ? (
                                    <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 p-8 text-center">
                                        <XCircle size={28} className="text-red-400" />
                                        <p className="text-sm text-red-600">{tM('loadFailed', { message: servicesError })}</p>
                                        <button
                                            onClick={() => loadServices()}
                                            className="h-9 px-4 rounded-lg border border-gray-200 bg-white hover:bg-gray-50 text-sm text-gray-700"
                                        >
                                            {tM('retry')}
                                        </button>
                                    </div>
                                ) : services && !services.docker.available ? (
                                    <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 p-8 text-center">
                                        <Boxes size={32} className="text-gray-400" />
                                        <p className="text-sm text-gray-500 max-w-sm">{tM('dockerUnavailable')}</p>
                                        {services.docker.detail && (
                                            <p className="text-xs text-gray-400 font-mono max-w-md truncate">{services.docker.detail}</p>
                                        )}
                                        {repairButton('')}
                                    </div>
                                ) : (
                                    <Suspense fallback={<div className="absolute inset-0 flex items-center justify-center"><Loader2 size={20} className="animate-spin text-gray-400" /></div>}>
                                        <ReactFlow
                                            className="vaf-netmap"
                                            nodes={nodes}
                                            edges={edges}
                                            onNodesChange={onNodesChange}
                                            onEdgesChange={onEdgesChange}
                                            fitView
                                            fitViewOptions={{ padding: 0.2 }}
                                            minZoom={0.05}
                                            maxZoom={4}
                                            nodesDraggable={false}
                                            nodesConnectable={false}
                                            elementsSelectable={false}
                                            proOptions={{ hideAttribution: true }}
                                        >
                                            <Background color={isDark ? '#2f2f2f' : '#e5e7eb'} gap={20} />
                                            <Controls
                                                position="bottom-right"
                                                showInteractive={false}
                                                className="bg-white border border-gray-200 shadow-sm text-gray-500 rounded-lg overflow-hidden"
                                            />
                                        </ReactFlow>
                                    </Suspense>
                                )}
                            </div>

                            {/* Issues + repair */}
                            <div className="shrink-0 border-t border-gray-100 bg-white p-4 max-h-[45%] overflow-y-auto">
                                <div className="flex items-center justify-between gap-4">
                                    <span className="text-xs font-bold text-gray-500 uppercase tracking-wide">
                                        {issues.length ? `${tM('issues')} (${issues.length})` : tM('services')}
                                    </span>
                                    {repairButton('md:hidden')}
                                </div>

                                <div className="mt-3 space-y-1.5">
                                    {starting && (
                                        <div className="flex items-start gap-2 p-2.5 rounded-lg bg-amber-50 border border-amber-100 text-xs text-amber-700">
                                            <Loader2 size={13} className="mt-0.5 shrink-0 animate-spin" />
                                            <span>
                                                {startingLeft > 0
                                                    ? tM('startingBannerSeconds', { n: startingLeft })
                                                    : tM('startingBanner')}
                                            </span>
                                        </div>
                                    )}
                                    {issues.length === 0 && rows.length > 0 && !hostForwardingOff && (
                                        <div className="flex items-center gap-2 text-xs text-green-600">
                                            <Check size={13} /> {tM('noIssues')}
                                        </div>
                                    )}
                                    {hostForwardingOff && (
                                        <div className="flex items-start gap-2 text-xs">
                                            <span className="w-2 h-2 rounded-full mt-1 shrink-0" style={{ background: COLOR.down }} />
                                            <span className="font-medium text-gray-700 shrink-0">host</span>
                                            <span className="text-gray-500">{services?.host?.reason}</span>
                                        </div>
                                    )}
                                    {issues.map((svc) => (
                                        <div key={svc.service_key} className="flex items-start gap-2 text-xs">
                                            <span
                                                className="w-2 h-2 rounded-full mt-1 shrink-0"
                                                style={{ background: COLOR[healthOf(svc)] }}
                                            />
                                            <span className="font-medium text-gray-700 shrink-0">{svc.name}</span>
                                            <span className="text-gray-500">{svc.reason || statusLabel(svc)}</span>
                                        </div>
                                    ))}
                                </div>

                                {repairSteps && repairSteps.length > 0 && (
                                    <div className="mt-4 pt-3 border-t border-gray-100">
                                        <div className="text-xs font-bold text-gray-500 uppercase tracking-wide mb-2">
                                            {tM('repairReport')}
                                        </div>
                                        <div className="space-y-1.5">
                                            {repairSteps.map((step, i) => (
                                                <div key={`${step.step}-${i}`} className="flex items-start gap-2 text-xs">
                                                    {step.ok
                                                        ? <Check size={13} className="text-green-600 mt-0.5 shrink-0" />
                                                        : <XCircle size={13} className="text-red-500 mt-0.5 shrink-0" />}
                                                    <span className="font-medium text-gray-700 shrink-0">{step.step}</span>
                                                    <span className="text-gray-500">{step.message}</span>
                                                </div>
                                            ))}
                                        </div>
                                        {repairOk !== null && !repairBusy && (
                                            <div className={`mt-2 text-xs ${repairOk ? 'text-green-600' : 'text-amber-600'}`}>
                                                {repairOk ? tM('repairDone') : tM('repairIncomplete')}
                                            </div>
                                        )}
                                    </div>
                                )}
                                {repairError && (
                                    <div className="mt-2 text-xs text-red-600">{tM('repairFailed', { message: repairError })}</div>
                                )}
                            </div>
                        </div>

                        {/* ── the update overlay: the server is away on purpose ── */}
                        {overlayActive && (
                            <div className="absolute inset-0 z-20 bg-white/95 backdrop-blur-sm flex flex-col items-center gap-3 p-8 text-center overflow-y-auto [&>*]:shrink-0 before:content-[''] before:mt-auto after:content-[''] after:mb-auto">
                                {phase.kind === 'applying' && (
                                    <>
                                        <Loader2 size={28} className="animate-spin text-gray-400" />
                                        <p className="text-sm text-gray-600">{tM('applying')}</p>
                                    </>
                                )}
                                {phase.kind === 'waiting' && (
                                    <>
                                        <Loader2 size={28} className="animate-spin text-gray-400" />
                                        <h3 className="text-lg font-semibold text-gray-800">
                                            {tM('waitingTitle', {
                                                from: fullVersion(phase.from),
                                                to: fullVersion(phase.to),
                                            })}
                                        </h3>
                                        <p className="text-sm text-gray-600 max-w-md">{tM('waitingBody')}</p>
                                        <p className="text-xs text-gray-400 font-mono">{tM('waitingElapsed', { time: mmss(elapsed) })}</p>
                                        <p className="text-xs text-gray-400">{tM('waitingKeepOpen')}</p>
                                    </>
                                )}
                                {phase.kind === 'done' && (
                                    <>
                                        <Check size={32} className="text-green-500" />
                                        <h3 className="text-lg font-semibold text-gray-800">{tM('doneTitle')}</h3>
                                        <p className="text-sm text-gray-600">
                                            {tM('doneBody', { version: fullVersion(phase.to) })}
                                        </p>
                                        <button
                                            onClick={() => window.location.reload()}
                                            className="h-10 px-5 rounded-lg bg-gray-900 text-white hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none text-sm font-medium"
                                        >
                                            {tM('reloadNow')}
                                        </button>
                                    </>
                                )}
                                {phase.kind === 'failed' && (
                                    <>
                                        <XCircle size={30} className="text-red-500" />
                                        <h3 className="text-lg font-semibold text-gray-800">{tM('failedTitle')}</h3>
                                        <p className="text-sm text-gray-600 max-w-md">
                                            {phase.outcome === 'rolled_back'
                                                ? tM(phase.byHand ? 'failedRolledBackIncomplete' : 'failedRolledBack', {
                                                    from: fullVersion(phase.from),
                                                    to: fullVersion(phase.to),
                                                })
                                                : phase.outcome === 'recover_needed'
                                                    ? tM('failedRecover', { to: fullVersion(phase.to) })
                                                    : tM('failedNotStarted')}
                                        </p>
                                        {phase.byHand ? (
                                            <>
                                                <p className="text-xs text-gray-500 font-mono max-w-xl break-words whitespace-pre-line">{phase.byHand.reason}</p>
                                                <div className="w-full max-w-xl text-left space-y-2">
                                                    {phase.byHand.solve_first && <p className="text-sm text-gray-600">{tM('failedCommandsFirst')}</p>}
                                                    <p className="text-sm text-gray-600">{tM('failedCommandsLead')}</p>
                                                    <p className="text-xs text-gray-500 break-words">{tM('failedCommandsFolder', { folder: phase.byHand.folder })}</p>
                                                    <ol className="space-y-2">
                                                        {phase.byHand.commands.map((command, i) => (
                                                            <li key={i} className="flex items-start gap-2 p-2 rounded-lg border border-gray-200 bg-gray-50 text-xs text-gray-800">
                                                                <span className="py-1 text-gray-500 select-none">{i + 1}.</span>
                                                                <pre className="flex-1 min-w-0 py-1 font-mono whitespace-pre-wrap break-all select-text">{command}</pre>
                                                                <button
                                                                    type="button"
                                                                    onClick={() => void copyText(command).then((ok) => setCopied(ok ? i : null))}
                                                                    title={tCommon(copied === i ? 'copied' : 'copy')}
                                                                    aria-label={tCommon(copied === i ? 'copied' : 'copy')}
                                                                    className="p-1.5 rounded-md text-gray-500 hover:text-gray-900 hover:bg-gray-100"
                                                                >
                                                                    {copied === i ? <Check className="w-3.5 h-3.5 text-green-500" /> : <Copy className="w-3.5 h-3.5" />}
                                                                </button>
                                                            </li>
                                                        ))}
                                                    </ol>
                                                    {phase.byHand.powershell && (
                                                        <p className="text-xs text-gray-500">{tM('failedCommandsPowershell')}</p>
                                                    )}
                                                </div>
                                            </>
                                        ) : failureKey ? (
                                            <p className="text-sm text-gray-600 max-w-md">{tM(failureKey)}</p>
                                        ) : phase.error && (
                                            <p className="text-xs text-gray-500 font-mono max-w-md break-words whitespace-pre-line">{phase.error}</p>
                                        )}
                                        <p className="text-xs text-gray-400">{tM('failedLogHint')}</p>
                                        <button
                                            onClick={() => { setPhase({ kind: 'idle' }); loadUpdateState(); loadServices(); }}
                                            className="h-10 px-5 rounded-lg bg-gray-900 text-white hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none text-sm font-medium"
                                        >
                                            {tCommon('close')}
                                        </button>
                                    </>
                                )}
                                {phase.kind === 'timeout' && (
                                    <>
                                        <AlertTriangle size={30} className="text-amber-500" />
                                        <h3 className="text-lg font-semibold text-gray-800">{tM('timeoutTitle')}</h3>
                                        <p className="text-sm text-gray-600 max-w-md">{tM('timeoutBody')}</p>
                                        <div className="flex items-center gap-2">
                                            <button
                                                onClick={() => {
                                                    const wait = {
                                                        from: phase.from,
                                                        to: phase.to,
                                                        startedAt: Date.now(),
                                                        serverStartedAt: phase.serverStartedAt ?? null,
                                                        freshAfterMs: phase.freshAfterMs,
                                                    };
                                                    // Closed and opened again, the dialog goes on with this wait.
                                                    writeSession(SESSION_PENDING, wait);
                                                    setPhase({ kind: 'waiting', ...wait });
                                                }}
                                                className="h-10 px-4 rounded-lg border border-gray-200 bg-white hover:bg-gray-50 text-sm text-gray-700"
                                            >
                                                {tM('keepWaiting')}
                                            </button>
                                            <button
                                                onClick={() => window.location.reload()}
                                                className="h-10 px-4 rounded-lg bg-gray-900 text-white hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none text-sm font-medium"
                                            >
                                                {tM('reloadNow')}
                                            </button>
                                        </div>
                                    </>
                                )}
                            </div>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
}
