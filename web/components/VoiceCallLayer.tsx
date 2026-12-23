'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useCallback, useEffect, useRef } from 'react';
import { MicOff } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { toWav16k } from '@/lib/wav';
import { AgentAvatar } from '@/components/AgentAvatar';
import { useVoiceCallStore } from '@/lib/voiceCallStore';
import { voiceCallAudio } from '@/lib/voiceCallAudio';
import { useLocaleStore } from '@/lib/localeStore';
import type { ServerFrame } from '@/lib/wsProtocol';

// ── Live-call controller + agent window ──
// The voice-agent FIRST LAYER (user-approved design): hands-free mic loop
// (VAD auto-stop) -> WS voice_call_turn -> spoken reply; real work is
// delegated by the backend to the main agent, whose finished replies arrive
// as normal chat messages and are spoken during the call. This component
// owns all audio/WS logic and renders the agent WINDOW (top-left, canonical
// dot + status slot); the bar UI lives in VoiceCallBar and shares state via
// the voiceCallStore.

interface Props {
    ws: WebSocket | null;
    sessionId: string | null;
    /** ANY main-lane work running (chat generation, workflow, sub-agent):
     *  on the exclusive single local model, voice turns must pause then -
     *  not only for voice-delegated tasks (a workflow generation was
     *  swap-interrupted live). */
    mainBusy?: boolean;
    onLocalMessage: (role: 'user' | 'assistant', content: string, kind?: string) => void;
}

const MAX_UTTER_MS = 20000;
// 1100, down from 1500: the listen analyser no longer smooths (see listenLoop - the
// default 0.8 smoothing added ~80 ms of decay lag on top of the timer) and the level
// is measured on the speech band instead of broadband, so the silence decision fires
// on a cleaner signal. Below ~1100 an energy timer starts cutting people off inside
// natural mid-sentence thinking pauses (600-1000 ms) - going lower is the semantic
// turn-end model's job (server-side endpointing), not this constant's.
// Mirrored by vaf/core/voice_vad.py _SILENCE_MS; a CI guard keeps the two in sync.
const SILENCE_MS = 1100;
// VAD noise gate: level (mean frequency energy) must exceed the USER-SET
// gate (store.gateLevel, call-bar threshold marker, persisted; old fixed
// value 20). Everything below is ignored - not spoken over, not recorded.
const MIN_SPEECH_MS = 350;    // noise gate: a click is 1-2 voiced frames, real words accumulate
const UNMUTE_GRACE_MS = 400;  // swallow the click/pop of the unmute toggle itself
// Barge-in (interrupt the SPEAKING agent - Phase 3, 8a stop-and-listen). The
// mic is opened with echoCancellation, so the agent's own TTS is cancelled from
// the mic input and full-duplex is possible. During playback a watcher listens
// for the user: sustained voiced energy above the gate PLUS a margin (browser
// AEC is imperfect - the margin rejects residual echo) cuts the agent off and
// hands control straight back to listening. Tunables - if the agent talks over
// you, lower these; if it trips on its own voice, raise BARGE_MARGIN. Onset loss
// is bounded by BARGE_SUSTAIN_MS (the user keeps talking; the rest is captured).
const BARGE_MARGIN = 8;         // extra level above the VAD gate to count as a real interruption
const BARGE_SUSTAIN_MS = 280;   // sustained voiced time before the agent is cut off

export function VoiceCallLayer({ ws, sessionId, onLocalMessage, mainBusy = false }: Props) {
    // Ref mirror: the recorder/turn closures are long-lived and must read
    // the CURRENT busy state, not the value at closure creation.
    const mainBusyRef = useRef(mainBusy);
    useEffect(() => { mainBusyRef.current = mainBusy; }, [mainBusy]);
    const t = useTranslations('voiceCall');
    const locale = useLocaleStore((s) => s.locale);
    const store = useVoiceCallStore();
    const active = store.active;

    const stopFlag = useRef(false);
    const streamRef = useRef<MediaStream | null>(null);
    const recorderRef = useRef<MediaRecorder | null>(null);
    const timeouts = useRef<ReturnType<typeof setTimeout>[]>([]);
    const agentAudioRef = useRef<HTMLAudioElement | null>(null);
    const agentCtxRef = useRef<AudioContext | null>(null);
    const agentRafRef = useRef<number>(0);
    // Barge-in watcher: a mic analyser that runs ONLY while the agent speaks, to
    // catch the user interrupting (Phase 3, 8a). Its own context so it never
    // fights the per-utterance listen-loop context or the agent pulse analyser.
    const bargeCtxRef = useRef<AudioContext | null>(null);
    // Full teardown of the CURRENTLY live agent playback: its barge watcher, its
    // pulse RAF loop and its Blob object URL. Kept in a ref so a SUPERSEDING
    // playback - or call teardown - can release the previous one even when its
    // audio was preempted via pause() and so never ran its own done(): the result
    // readout does exactly that. Without it each overlap orphans a RAF loop + a
    // mic/analyser node + an object URL on the shared contexts (and a stale barge
    // watcher could still fire a spurious resume mid-playback). This app has a
    // documented QtWebEngine GPU-leak history, so at most one playback is ever live.
    const playbackTeardownRef = useRef<() => void>(() => { /* noop */ });
    const eyePulseRef = useRef<HTMLSpanElement | null>(null);
    const pendingTts = useRef<((b64: string | null) => void) | null>(null);
    // Dedup for server-delivered speech: the same result can arrive via
    // message_complete AND agent_message_append; never speak it twice in a row.
    const lastSpokenRef = useRef<{ text: string; at: number }>({ text: '', at: 0 });
    const mutedRef = useRef(false);
    mutedRef.current = store.muted;
    const graceUntilRef = useRef(0);
    const discardNextRef = useRef(false);
    // While a delegated result is being synthesized/spoken the listen loop is
    // HELD: the mic must not run while the agent reads the result, or the next
    // turn would transcribe the agent's own voice.
    const holdLoopRef = useRef(false);
    // The call is PINNED to the session it started in: the sessionId prop
    // follows chat switches, but turns, delegations and the result callback
    // belong to the origin chat (live incident: switching chats mid-call
    // routed the call into the newly opened chat).
    const callSessionRef = useRef<string | null>(null);
    // The turns of the call's chat that left the queue (true: dropped before they ran): the
    // reply that names a delegated task is sent once its voice is ready, and by then the task
    // can be over. Bounded, newest last.
    const leftTurnsRef = useRef<Map<string, boolean>>(new Map());
    // The call still has to say that its task was dropped: said after what is being read out,
    // whichever reading that is by then (a result can take the reply's place).
    const dropDueRef = useRef(false);
    // A voice is playing right now, not only on its way: `holdLoopRef` means either.
    const readingRef = useRef(false);
    const goOnRef = useRef<(delay: number) => void>(() => { /* set below */ });
    // Server-side semantic endpointing (opt-in, voice_call_started.server_endpoint):
    // an AudioWorklet taps the mic as 16 kHz PCM chunks so the server can PROPOSE the
    // turn end from prosody. serverEndpointRef arms the lane; endpointStopRef holds
    // the CURRENT listen loop's stop() so a voice_turn_end push triggers exactly the
    // code path the silence timer would - same stop, different trigger. The timer
    // stays live as the fallback (a lost chunk stream must never strand a turn).
    const serverEndpointRef = useRef(false);
    const endpointStopRef = useRef<(() => void) | null>(null);
    const pcmCtxRef = useRef<AudioContext | null>(null);
    const pcmSendRef = useRef(false);   // gate: only stream while the listen loop runs

    // Start the PCM tap once per call (idempotent). Chunks flow only while
    // pcmSendRef is true AND the mic is not muted/in the unmute grace window -
    // the server must never read "silence" off a muted track and end a turn.
    const ensurePcmTap = useCallback(async () => {
        if (!serverEndpointRef.current || pcmCtxRef.current || !streamRef.current) return;
        try {
            const ctx = new AudioContext();
            pcmCtxRef.current = ctx;
            await ctx.audioWorklet.addModule('/pcm-tap.worklet.js');
            const src = ctx.createMediaStreamSource(streamRef.current);
            const tap = new AudioWorkletNode(ctx, 'vaf-pcm-tap');
            src.connect(tap);
            tap.port.onmessage = (e: MessageEvent<ArrayBuffer>) => {
                if (!pcmSendRef.current || mutedRef.current
                    || performance.now() < graceUntilRef.current) return;
                const bytes = new Uint8Array(e.data);
                let bin = '';
                for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
                ws?.send(JSON.stringify({ type: 'voice_call_chunk', pcm: btoa(bin) }));
            };
        } catch {
            // No worklet, no server endpointing - the local timer carries the call.
            try { pcmCtxRef.current?.close(); } catch { /* noop */ }
            pcmCtxRef.current = null;
            serverEndpointRef.current = false;
        }
    }, [ws]);

    const later = useCallback((fn: () => void, ms: number) => {
        const id = setTimeout(fn, ms);
        timeouts.current.push(id);
        return id;
    }, []);

    const cleanup = useCallback(() => {
        stopFlag.current = true;
        timeouts.current.forEach(clearTimeout);
        timeouts.current = [];
        try { recorderRef.current?.state !== 'inactive' && recorderRef.current?.stop(); } catch { /* noop */ }
        recorderRef.current = null;
        streamRef.current?.getTracks().forEach(tr => tr.stop());
        voiceCallAudio.stream = null;
        streamRef.current = null;
        try { agentAudioRef.current?.pause(); } catch { /* noop */ }
        agentAudioRef.current = null;
        cancelAnimationFrame(agentRafRef.current);
        if (eyePulseRef.current) eyePulseRef.current.style.transform = 'scale(1)';
        try { agentCtxRef.current?.close(); } catch { /* noop */ }
        agentCtxRef.current = null;
        try { playbackTeardownRef.current(); } catch { /* noop */ }
        playbackTeardownRef.current = () => { /* noop */ };
        try { bargeCtxRef.current?.close(); } catch { /* noop */ }
        bargeCtxRef.current = null;
        try { pcmCtxRef.current?.close(); } catch { /* noop */ }
        pcmCtxRef.current = null;
        pcmSendRef.current = false;
        endpointStopRef.current = null;
        serverEndpointRef.current = false;
        pendingTts.current = null;
    }, []);

    const endCall = useCallback(() => {
        // Two-phase teardown: audio/WS stop IMMEDIATELY, the visuals play a
        // short exit animation (closing phase) before the layer unmounts -
        // window and ring animate out, and because `active` stays true until
        // stop(), the chat avatars fade back in only AFTER the window is gone.
        if (useVoiceCallStore.getState().closing) return;
        playEarcon('end');
        try { ws?.send(JSON.stringify({ type: 'voice_call_end' })); } catch { /* noop */ }
        cleanup();
        useVoiceCallStore.getState().set({ closing: true });
        setTimeout(() => useVoiceCallStore.getState().stop(), 380);
    }, [ws, cleanup]);

    // Bar -> controller: hangup intent
    useEffect(() => {
        if (active && store.hangupRequested) endCall();
    }, [active, store.hangupRequested, endCall]);

    // Phone-ring while the model loads ("dialing"): a soft 425 Hz tone every
    // 2.5 s until the lane comes alive - then the greeting takes over. Audio
    // only, no animated visuals (GPU rule).
    useEffect(() => {
        if (!active || !store.loadingModel) return;
        playEarcon('dial');
        const iv = setInterval(() => playEarcon('dial'), 2500);
        return () => clearInterval(iv);
    }, [active, store.loadingModel]);

    // Mute is REAL mute: the track goes silent, so the recorder cannot keep
    // capturing the room while muted. Toggling also invalidates the in-flight
    // utterance - buffered audio from the muted period must never ride into
    // the next turn - and unmuting opens a short grace window that swallows
    // the click/pop of the toggle itself.
    useEffect(() => {
        if (!active) return;
        streamRef.current?.getAudioTracks().forEach(tr => { tr.enabled = !store.muted; });
        if (!store.muted) graceUntilRef.current = performance.now() + UNMUTE_GRACE_MS;
        const rec = recorderRef.current;
        if (rec && rec.state === 'recording') {
            discardNextRef.current = true;
            try { rec.stop(); } catch { /* noop */ }
        }
        // The server-side endpointer's stream state no longer describes reality
        // after a mute toggle - tell it to start over (no-op when the lane is off).
        if (serverEndpointRef.current) {
            try { ws?.send(JSON.stringify({ type: 'voice_call_reset' })); } catch { /* noop */ }
        }
    }, [active, store.muted, ws]);

    // Call timer
    useEffect(() => {
        if (!active) return;
        const id = setInterval(() => useVoiceCallStore.getState().tick(), 1000);
        return () => clearInterval(id);
    }, [active]);

    // Barge-in watcher (Phase 3, 8a): while the agent speaks, watch the (AEC'd)
    // mic for the user interrupting. Sustained voiced energy above the gate PLUS a
    // margin (residual-echo guard) fires onBarge once. Returns a stop function.
    // Purely a level detector - it never records; the interrupted turn is captured
    // by the normal listen loop that resumes right after the agent is cut off.
    const watchForBargeIn = useCallback((onBarge: () => void) => {
        // The caller (playAgentAudio) has already torn down any prior playback via
        // playbackTeardownRef, so at most one watcher is ever live here.
        const stream = streamRef.current;
        if (!stream) return () => { /* noop */ };
        let raf = 0;
        let voiced = 0;
        let last = 0;
        let stopped = false;
        let src: MediaStreamAudioSourceNode | null = null;
        try {
            const ctx = bargeCtxRef.current ?? new AudioContext();
            bargeCtxRef.current = ctx;
            ctx.resume().catch(() => { /* noop */ });
            src = ctx.createMediaStreamSource(stream);
            const an = ctx.createAnalyser();
            an.fftSize = 256;
            src.connect(an);
            const buf = new Uint8Array(an.frequencyBinCount);
            const tick = () => {
                if (stopped || stopFlag.current) return;
                an.getByteFrequencyData(buf);
                const now = performance.now();
                const dt = last ? now - last : 0;
                last = now;
                // Muted or in the unmute grace window: never barge (same gates as
                // the listen loop). Otherwise require gate + margin, sustained.
                const level = (mutedRef.current || now < graceUntilRef.current)
                    ? 0 : buf.reduce((a, b) => a + b, 0) / buf.length;
                const gate = useVoiceCallStore.getState().gateLevel;
                if (level > gate + BARGE_MARGIN) {
                    voiced += dt;
                    if (voiced >= BARGE_SUSTAIN_MS) { onBarge(); return; }
                } else {
                    voiced = 0;
                }
                raf = requestAnimationFrame(tick);
            };
            raf = requestAnimationFrame(tick);
        } catch {
            return () => { /* noop */ };
        }
        return () => {
            stopped = true;
            cancelAnimationFrame(raf);
            try { src?.disconnect(); } catch { /* noop */ }
        };
    }, []);

    // Play a base64 WAV with the eye following the amplitude; resolves via onDone.
    const playAgentAudio = useCallback((b64: string, onDone: () => void) => {
        // Supersede any still-live prior playback FULLY (its pulse RAF, barge
        // watcher and object URL) BEFORE creating this one's - a playback preempted
        // via pause() never runs its own done(), so each overlap would otherwise
        // orphan those on the shared contexts. Running it first also means the
        // prior pulse cancels the (still-current) shared RAF id before this one
        // overwrites it.
        playbackTeardownRef.current();
        try {
            const bytes = atob(b64);
            const arr = new Uint8Array(bytes.length);
            for (let i = 0; i < bytes.length; i++) arr[i] = bytes.charCodeAt(i);
            const url = URL.createObjectURL(new Blob([arr], { type: 'audio/wav' }));
            const audio = new Audio(url);
            agentAudioRef.current = audio;
            let stopPulse = () => { /* below */ };
            try {
                const ctx = agentCtxRef.current ?? new AudioContext();
                agentCtxRef.current = ctx;
                ctx.resume().catch(() => { /* noop */ });
                const src = ctx.createMediaElementSource(audio);
                const an = ctx.createAnalyser();
                an.fftSize = 256;
                src.connect(an);
                an.connect(ctx.destination);
                const data = new Uint8Array(an.frequencyBinCount);
                let smooth = 0;
                const pulse = () => {
                    an.getByteFrequencyData(data);
                    const lvl = data.reduce((a, b) => a + b, 0) / data.length / 255;
                    smooth = lvl > smooth ? smooth * 0.6 + lvl * 0.4 : smooth * 0.88 + lvl * 0.12;
                    if (eyePulseRef.current) {
                        eyePulseRef.current.style.transform = `scale(${(1 + smooth * 0.15).toFixed(3)})`;
                    }
                    agentRafRef.current = requestAnimationFrame(pulse);
                };
                agentRafRef.current = requestAnimationFrame(pulse);
                // Share the analyser: the call bar drives its gray bars from
                // the agent's REAL output level (same as the user side).
                voiceCallAudio.agentAnalyser = an;
                stopPulse = () => {
                    cancelAnimationFrame(agentRafRef.current);
                    if (eyePulseRef.current) eyePulseRef.current.style.transform = 'scale(1)';
                    if (voiceCallAudio.agentAnalyser === an) voiceCallAudio.agentAnalyser = null;
                };
            } catch { /* analyser optional */ }
            let finished = false;
            let stopBarge = () => { /* set below */ };
            // Idempotent teardown of THIS playback's resources (watcher + pulse +
            // URL), reachable both from done() and from a superseding playback.
            // Setting finished here (not only in done()) makes a later onended a
            // no-op even when this playback was superseded WITHOUT a pause() - so
            // a stale onended can never cancel a newer playback's pulse RAF or fire
            // a spurious resume, independent of how the caller supersedes.
            const teardown = () => {
                finished = true;
                stopBarge();
                stopPulse();
                URL.revokeObjectURL(url);
            };
            const done = () => {
                if (finished) return;   // barge + onended can both fire; run once
                finished = true;
                teardown();
                if (!stopFlag.current) onDone();
            };
            // Barge-in (8a stop-and-listen): the user talking over the agent cuts
            // it off mid-sentence and hands control straight back to listening
            // (done() -> onDone resumes the listen loop). A short "go ahead" cue
            // acknowledges the interruption.
            stopBarge = watchForBargeIn(() => {
                if (finished) return;
                try { audio.pause(); } catch { /* noop */ }
                playEarcon('accept');
                useVoiceCallStore.getState().set({
                    speaker: 'user', agentMode: 'listening', statusKey: 'listening',
                });
                done();
            });
            // This playback is now the live one: a later playback (or teardown)
            // releases it through here even if its audio is preempted via pause().
            playbackTeardownRef.current = teardown;
            audio.onplay = () => useVoiceCallStore.getState().set({
                speaker: 'agent', agentMode: 'talking', statusKey: 'speaking',
            });
            audio.onended = done;
            audio.onerror = done;
            audio.play().catch(done);
        } catch {
            onDone();
        }
    }, [watchForBargeIn]);

    // Hands-free listen loop: one utterance -> one voice_call_turn. One recorder at a time: a
    // timer that fires while something is being read out (holdLoopRef) starts none, because the
    // end of that reading restarts the loop, and a second timer finds the first one's recorder.
    const listenLoop = useCallback(() => {
        if (stopFlag.current || !streamRef.current) return;
        if (holdLoopRef.current || recorderRef.current?.state === 'recording') return;
        const st = useVoiceCallStore.getState();
        st.set({ speaker: null, agentMode: 'listening', statusKey: 'listening' });

        const stream = streamRef.current;
        const mime = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
            ? 'audio/webm;codecs=opus' : 'audio/ogg;codecs=opus';
        const recorder = new MediaRecorder(stream, { mimeType: mime });
        recorderRef.current = recorder;
        const chunks: BlobPart[] = [];
        recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };

        const ctx = new AudioContext();
        const src = ctx.createMediaStreamSource(stream);
        const analyser = ctx.createAnalyser();
        analyser.fftSize = 256;
        // No smoothing for the ENDPOINT detector: the analyser default (0.8) is meant
        // to keep a visual meter from flickering, but here it delays exactly the
        // falling edge the silence timer waits for (~80 ms of decay from speech level
        // to below the gate). The barge-in watcher keeps ITS default smoothing on
        // purpose - there it is the residual-echo guard.
        analyser.smoothingTimeConstant = 0;
        src.connect(analyser);
        const buf = new Uint8Array(analyser.frequencyBinCount);
        // Speech band, computed from the ACTUAL context rate (devices differ): with
        // fftSize 256 a bin is sampleRate/256 wide. The level is the MEAN OF THE BAND
        // (divide by the band's own bin count), not the band sum over all 128 bins.
        // The first build divided by 128 and the mic went completely deaf live: the
        // analyser bytes are dB-mapped magnitudes, so band-sum/128 read ~7x lower
        // than the old broadband mean and the user's persisted gate (default 20) was
        // never crossed again. The band MEAN sits at or slightly above the old
        // broadband mean for speech (out-of-band bins used to dilute it), so the
        // gate errs toward triggering - the safe direction - while mains hum (50 Hz,
        // below the band) and fan hiss stop counting.
        const binHz = ctx.sampleRate / analyser.fftSize;
        const bandLo = Math.max(1, Math.round(300 / binHz));
        const bandHi = Math.min(buf.length - 1, Math.round(3400 / binHz));
        const bandCount = Math.max(1, bandHi - bandLo + 1);
        let heardSpeech = false;
        let voicedMs = 0;
        let lastTick = 0;
        let silenceStart = 0;
        let rafId = 0;
        // Latency instrumentation: when the user last sounded voiced, and when the
        // endpoint decision fell. The deltas ride on voice_call_turn so the backend
        // log carries the WHOLE turn, including the part that happens in the browser
        // - without these two numbers the silence timer's cost is invisible.
        let lastVoicedAt = 0;
        let stopDecidedAt = 0;
        const tick = () => {
            if (stopFlag.current) { stop(); return; }
            analyser.getByteFrequencyData(buf);
            const now = performance.now();
            const dt = lastTick ? now - lastTick : 0;
            lastTick = now;
            const gated = mutedRef.current || now < graceUntilRef.current;
            let bandSum = 0;
            for (let i = bandLo; i <= bandHi; i++) bandSum += buf[i];
            const level = gated ? 0 : bandSum / bandCount;
            const gate = useVoiceCallStore.getState().gateLevel;
            // Only write the store on a REAL transition: this tick runs per
            // animation frame, and every zustand set() re-renders all
            // whole-store subscribers (call bar, agent window) - a set per
            // frame made the entire call UI re-render ~60x/s while speaking
            // (live report: "laggy, stutters when I talk").
            const prevSpeaker = useVoiceCallStore.getState().speaker;
            const nextSpeaker = level > gate ? 'user'
                : prevSpeaker === 'user' && heardSpeech ? 'user' : null;
            if (nextSpeaker !== prevSpeaker) {
                useVoiceCallStore.getState().set({ speaker: nextSpeaker });
            }
            if (level > gate) { heardSpeech = true; voicedMs += dt; silenceStart = 0; lastVoicedAt = now; }
            else if (heardSpeech) {
                if (!silenceStart) silenceStart = now;
                else if (now - silenceStart > SILENCE_MS) { stopDecidedAt = performance.now(); stop(); return; }
            }
            rafId = requestAnimationFrame(tick);
        };
        const maxId = setTimeout(() => stop(), MAX_UTTER_MS);
        timeouts.current.push(maxId);
        const stop = () => {
            cancelAnimationFrame(rafId);
            clearTimeout(maxId);
            pcmSendRef.current = false;          // this utterance's stream is over
            endpointStopRef.current = null;
            try { ctx.close(); } catch { /* noop */ }
            if (recorder.state !== 'inactive') recorder.stop();
        };
        // Server endpointing: expose THIS loop's stop so a voice_turn_end push can
        // trigger it, and open the chunk gate. The local silence timer above keeps
        // running - whichever fires first ends the turn, the other is a no-op
        // (stop() is idempotent via recorder.state).
        endpointStopRef.current = () => {
            if (heardSpeech && voicedMs >= MIN_SPEECH_MS) { stopDecidedAt = performance.now(); stop(); }
        };
        pcmSendRef.current = serverEndpointRef.current;
        void ensurePcmTap();

        recorder.onstop = async () => {
            if (stopFlag.current) return;
            // Mute toggled mid-utterance (or a result is about to be spoken):
            // the buffer is invalid, start fresh - unless the loop is held for
            // result playback, then playAgentAudio's onDone restarts it.
            if (discardNextRef.current) {
                discardNextRef.current = false;
                if (!holdLoopRef.current) later(listenLoop, 300);
                return;
            }
            // Noise gate: a click/pop arms heardSpeech for a frame or two but
            // never accumulates real voiced time - discard, keep listening.
            if (!heardSpeech || voicedMs < MIN_SPEECH_MS) { later(listenLoop, 400); return; }
            // Deaf (no live LLM) or temporarily mute (local time-sharing
            // while the main agent holds the one model): don't send turns
            // that can only fail/stall - the muted-mic state explains why.
            const stNow = useVoiceCallStore.getState();
            if (!stNow.voiceReady || (stNow.exclusive && (stNow.mainTask || mainBusyRef.current))) {
                later(listenLoop, 600); return;
            }
            // Utterance accepted for processing: give the user an audible "heard you"
            playEarcon('accept');
            // A new turn starts: a queue place or a busy line from the last one is over. A
            // text-only reply (textReply) stays until the next reply, so it can still be
            // read while the person answers it.
            useVoiceCallStore.getState().set({ speaker: null, agentMode: 'thinking', statusKey: 'thinking',
                wait: null, busyNotice: null });
            try {
                const blob = new Blob(chunks, { type: mime });
                const wav = await toWav16k(blob);
                const b64 = await blobToBase64(wav);
                const st2 = useVoiceCallStore.getState();
                const sendAt = performance.now();
                ws?.send(JSON.stringify({
                    type: 'voice_call_turn', audio: b64, format: 'wav',
                    sessionId: callSessionRef.current ?? sessionId,
                    main_busy: !!st2.mainTask || mainBusyRef.current,
                    pending_task: st2.mainTask || '',
                    // Browser-side latency, ms. endpoint_wait_ms is what the silence
                    // timer cost (last voiced frame -> stop decision); encode_ms is
                    // recorder flush + WAV decode + base64 (stop decision -> send).
                    // A MAX_UTTER_MS cap or a mute-stop has no decision point, then
                    // both fall back to 0 rather than lying.
                    timings: {
                        endpoint_wait_ms: (stopDecidedAt && lastVoicedAt && stopDecidedAt > lastVoicedAt)
                            ? Math.round(stopDecidedAt - lastVoicedAt) : 0,
                        encode_ms: stopDecidedAt ? Math.round(sendAt - stopDecidedAt) : 0,
                    },
                }));
                // reply handled in the WS effect below
            } catch {
                later(listenLoop, 600);
            }
        };
        recorder.start();
        rafId = requestAnimationFrame(tick);
    }, [ws, sessionId, later, ensurePcmTap]);

    // Read a voice out: the mic is held and what it recorded thrown away, so the agent never
    // transcribes its own voice, until this voice ends or another one takes its place.
    const doneReading = useCallback(() => {
        readingRef.current = false;
        holdLoopRef.current = false;
        goOnRef.current(300);
    }, []);
    const readOut = useCallback((b64: string) => {
        holdLoopRef.current = true;
        readingRef.current = true;
        const rec = recorderRef.current;
        if (rec && rec.state === 'recording') {
            discardNextRef.current = true;
            try { rec.stop(); } catch { /* noop */ }
        }
        playAgentAudio(b64, doneReading);
    }, [playAgentAudio, doneReading]);

    // Speak a server-delivered assistant message DURING a call: the delegated
    // result the user waited for, a fired timer, a reminder, an automation result -
    // anything the main agent surfaces on this session. Sanitized, deduped (the same
    // text can arrive via both message_complete and agent_message_append), and played
    // through the hold/TTS machinery so the agent never transcribes its own voice.
    // `again` is the line for the second attempt when the first got no voice: by default that a
    // result is there. Returns whether it speaks and so restarts the listen loop itself.
    const speakServerText = useCallback((raw: string, again?: string): boolean => {
        if (!ws) return false;
        const clean = String(raw || '');
        if (!clean.trim() || clean.startsWith('[ASYNC_ACK]')) return false;
        const text = sanitizeForSpeech(clean).slice(0, 1200);
        const spoken = text || t('resultReady');
        const now = performance.now();
        if (spoken === lastSpokenRef.current.text && now - lastSpokenRef.current.at < 8000) return false;
        lastSpokenRef.current = { text: spoken, at: now };
        holdLoopRef.current = true;
        const rec = recorderRef.current;
        if (rec && rec.state === 'recording') {
            discardNextRef.current = true;
            try { rec.stop(); } catch { /* noop */ }
        }
        // No voice came. What is still being read out keeps the hold: its own end goes on.
        const giveUp = () => {
            pendingTts.current = null;
            if (!readingRef.current) doneReading();
        };
        let retried = false;
        pendingTts.current = (b64) => {
            if (b64) {
                pendingTts.current = null;
                try { agentAudioRef.current?.pause(); } catch { /* noop */ }
                readOut(b64);
            } else if (!retried) {
                retried = true;
                try { ws.send(JSON.stringify({ type: 'voice_call_speak', text: again ?? t('resultReady') })); }
                catch { giveUp(); }
            } else {
                giveUp();
            }
        };
        try { ws.send(JSON.stringify({ type: 'voice_call_speak', text: spoken })); }
        catch { giveUp(); }
        return true;
    }, [ws, t, readOut, doneReading]);
    // The task this call handed over was dropped, or not taken up at all: the second attempt
    // says the same, never that a result is there.
    const speakTaskDropped = useCallback(
        () => speakServerText(t('taskDropped'), t('taskDropped')), [speakServerText, t]);
    // What the call does when nothing more is to be read out: say what is still due, else
    // listen. While something is read out, or its voice is on the way, the due sentence waits
    // for the end of that.
    const goOn = useCallback((delay: number) => {
        const due = dropDueRef.current && !holdLoopRef.current && !pendingTts.current;
        if (due) dropDueRef.current = false;
        if (!due || !speakTaskDropped()) later(listenLoop, delay);
    }, [speakTaskDropped, later, listenLoop]);
    goOnRef.current = goOn;

    // WS replies for the call
    useEffect(() => {
        if (!active || !ws) return;
        const handler = (ev: MessageEvent) => {
            let data: ServerFrame;
            try { data = JSON.parse(ev.data); } catch { return; }

            if (data.type === 'voice_call_wait') {
                // The fields are declared in vaf/harness/ws_protocol.py (SERVER_OWN_PAYLOAD_FIELDS);
                // tests/test_frame_payload_fields.py fails when one is not read here, except the
                // fields named in PAGE_UNREAD (tests/_page_frames.py).
                // This turn (stt) or its reply (tts) waits in a speech queue: show the
                // place; position 0 = the slot was granted, back to what the call was doing.
                const stW = useVoiceCallStore.getState();
                const position = Number(data.position) || 0;
                if (position > 0) {
                    stW.set({
                        statusKey: 'waiting',
                        wait: {
                            resource: data.resource === 'tts' ? 'tts' : 'stt',
                            position,
                            etaMs: typeof data.eta_ms === 'number' ? data.eta_ms : null,
                        },
                    });
                } else {
                    stW.set({ wait: null, statusKey: stW.agentMode === 'listening' ? 'listening' : 'thinking' });
                }
                return;
            }
            if (data.type === 'voice_call_reply') {
                const saysSomething = !data.greeting && !data.silent && !!String(data.reply || '').trim();
                if (saysSomething && (data.tts_busy || !data.audio)) {
                    // The reply was decided but has no voice: no TTS slot in time (tts_busy),
                    // or a synthesis that returned nothing. Either way the text is the only
                    // copy, so it becomes the caption instead of nothing. The status leaves
                    // 'waiting' here: a refused wait ends without the position-0 event.
                    useVoiceCallStore.getState().set({
                        statusKey: 'tts_busy', wait: null, textReply: String(data.reply || ''),
                    });
                } else if (saysSomething) {
                    // A spoken reply supersedes a text-only one; a silent turn says nothing,
                    // so the text stays readable.
                    useVoiceCallStore.getState().set({ textReply: null });
                }
                // Voice small talk stays OUT of the chat (user decision): the
                // conversation lives in audio. Only a DELEGATION appears, on
                // the right side, as the voice agent's message to the main
                // agent - that is what actually entered the session.
                const taskTurn = typeof data.delegatedTurnId === 'string' ? data.delegatedTurnId : '';
                const taskLeft = leftTurnsRef.current.get(taskTurn);
                if (taskLeft === true) dropDueRef.current = true;
                if (data.delegated) {
                    if (taskLeft === undefined) {
                        useVoiceCallStore.getState().set({ mainTask: data.delegated, mainTurnId: taskTurn });
                    }
                    // Bare task text: the red-bordered bubble + "voice agent"
                    // tag next to the timestamp identify the sender. Only
                    // render locally when the ORIGIN chat is on screen - the
                    // persisted message lands in the pinned session anyway.
                    if (!callSessionRef.current || callSessionRef.current === sessionId) {
                        onLocalMessage('user', data.delegated, 'voice_delegation');
                    }
                }
                if (data.audio) {
                    // The mic may be LIVE when unsolicited audio arrives (the
                    // greeting lands mid-listen); on a normal turn the recorder
                    // is already stopped.
                    readOut(data.audio);
                } else {
                    goOn(600);
                }
            }
            else if (data.type === 'voice_call_started') {
                // ok:false = no live LLM for the voice lane: the agent is
                // DEAF - show the muted-mic state instead of silently eating
                // the user's words. reason 'model_loading' = local model is
                // being loaded right now (the backend kicked the lazy load):
                // show a loading state and heal via the model_state push.
                // exclusive = local time-sharing: the voice agent goes
                // temporarily mute while the main agent holds the one model
                // (mainTask set).
                useVoiceCallStore.getState().set({
                    voiceReady: data.ok !== false,
                    exclusive: data.exclusive === true,
                    loadingModel: data.ok === false && data.reason === 'model_loading',
                });
                // Arm server-side endpointing only when the backend says the lane is
                // on (config-gated there). The tap itself starts with the next listen
                // loop; without this flag no PCM ever leaves the browser.
                serverEndpointRef.current = data.server_endpoint === true;
            }
            else if (data.type === 'voice_turn_end') {
                // The server's semantic endpointer says the speaker finished - trigger
                // exactly the stop() the silence timer would have reached ~SILENCE_MS
                // later. Guarded inside the ref: no live loop or too little voiced
                // audio, and the push is a no-op.
                endpointStopRef.current?.();
            }
            else if (data.type === 'model_state') {
                // Self-heal for the "call started before the local model was
                // loaded" case: once the model reports loaded, re-send
                // voice_call_start - the fresh voice_call_started {ok:true}
                // flips the store and the backend greets, so the call comes
                // alive without user action.
                const stM = useVoiceCallStore.getState();
                if (data.loaded === true && stM.active && !stM.voiceReady) {
                    try {
                        ws.send(JSON.stringify({
                            type: 'voice_call_start', ui_lang: locale,
                            sessionId: callSessionRef.current ?? sessionId }));
                    } catch { /* noop */ }
                }
            }
            else if (data.type === 'voice_call_error' && data.error === 'busy') {
                // A speech queue turned this turn away: say so, never go silent. The
                // spoken line when the server could voice it, else the busy cue; then
                // keep listening, as the reply path does.
                useVoiceCallStore.getState().set({
                    statusKey: 'busy', wait: null,
                    busyNotice: { kind: 'stt', text: typeof data.text === 'string' ? data.text : undefined },
                });
                if (data.audio) {
                    readOut(data.audio);
                } else {
                    playEarcon('busy');
                    later(listenLoop, 1500);
                }
            }
            else if (data.type === 'voice_call_error') {
                // busy_local without a known mainTask = a SUB-AGENT of this
                // session holds the one model (server-side belt): flip the
                // mute UI on so the user sees WHY the agent is not
                // listening. The result callback clears it as usual.
                if (data.error === 'busy_local' && !useVoiceCallStore.getState().mainTask) {
                    useVoiceCallStore.getState().set({ mainTask: t('backgroundWork'), mainTurnId: '' });
                }
                // no_speech and friends: just keep listening
                later(listenLoop, 500);
            }
            else if (data.type === 'speaker_enroll_tts') {
                pendingTts.current?.(data.audio || null);
            }
            else if (data.type === 'message_complete') {
                // ANY main-agent turn completion for THIS call's session is spoken:
                // the delegated result the user waited for AND anything that finishes
                // later while the call is open (a fired timer, a reminder, a background
                // task). The old gate required a pending delegation (mainTask), so a
                // timer that fired after its "timer set" ack had cleared mainTask was
                // silently dropped. Strictly scoped to the call's origin session so
                // another session's completion is never spoken; [ASYNC_ACK]/empty/think
                // are filtered in speakServerText; the pending-task belt is cleared
                // when its result arrives.
                if (!callSessionRef.current || String(data.sessionId || '') !== callSessionRef.current) return;
                // Another turn of the chat can end while the task still waits: only the task's own
                // end ends the waiting (any end, for a task whose turn is not known).
                const stE = useVoiceCallStore.getState();
                if (stE.mainTask && (!stE.mainTurnId || stE.mainTurnId === data.turnId)) stE.set({ mainTask: '', mainTurnId: '' });
                speakServerText(String(data.content || ''));
            }
            else if (data.type === 'turn_left_queue') {
                // The fields are declared in vaf/core/agent_events.py (VAF_EVENT_FIELDS).
                // The task this call handed over was taken out of the line before it ran: the
                // agent said it would do it, so it says that it will not. By the turn, because
                // another message of the chat can be dropped while the task runs. `dropped`
                // false is a turn that ended, which message_complete told; the waiting ends here
                // all the same when that end named no turn, or came before the reply did.
                if (!callSessionRef.current || String(data.sessionId || '') !== callSessionRef.current) return;
                const turnId = data.turnId ?? '';
                if (!turnId) return;
                leftTurnsRef.current.set(turnId, data.dropped === true);
                if (leftTurnsRef.current.size > 32) leftTurnsRef.current.delete(leftTurnsRef.current.keys().next().value as string);
                if (useVoiceCallStore.getState().mainTurnId !== turnId) return;
                useVoiceCallStore.getState().set({ mainTask: '', mainTurnId: '' });
                if (data.dropped === true) speakTaskDropped();
            }
            else if (data.type === 'agent_message_append' && data.role !== 'user') {
                // Proactive / automation / reminder messages appended to the session
                // (no live turn to attach to) are spoken too, so the agent reacts to
                // everything the main agent surfaces during a call. User-side bubbles
                // (e.g. a timer's own trigger note) are skipped; deduped against the
                // completion path so a result arriving via both is spoken once.
                if (!callSessionRef.current || String(data.sessionId || '') !== callSessionRef.current) return;
                speakServerText(String(data.content || ''));
            }
        };
        ws.addEventListener('message', handler);
        return () => ws.removeEventListener('message', handler);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [active, ws, listenLoop, readOut, speakServerText, speakTaskDropped, goOn]);

    // Call start / teardown
    useEffect(() => {
        if (!active) return;
        stopFlag.current = false;
        // A call that ended while something was read out left the loop held.
        holdLoopRef.current = false;
        pendingTts.current = null;
        dropDueRef.current = false;
        readingRef.current = false;
        (async () => {
            try {
                // echoCancellation is what makes barge-in possible: the browser
                // cancels the agent's own TTS from the mic input, so the mic can
                // stay live while the agent speaks without hearing itself (Phase 3).
                streamRef.current = await navigator.mediaDevices.getUserMedia({
                    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
                });
                // Hand the stream to the call bar: its waveform is a REAL
                // level meter on this stream (user decision - like the
                // recognition test, not an animation).
                voiceCallAudio.stream = streamRef.current;
                streamRef.current.getAudioTracks().forEach(
                    tr => { tr.enabled = !useVoiceCallStore.getState().muted; });
            } catch {
                endCall();
                return;
            }
            callSessionRef.current = sessionId;
            ws?.send(JSON.stringify({ type: 'voice_call_start', ui_lang: locale, sessionId }));
            playEarcon('start');
            later(listenLoop, 600);
        })();
        return () => cleanup();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [active]);

    if (!active) return null;

    const mm = String(Math.floor(store.seconds / 60)).padStart(2, '0');
    const ss = String(store.seconds % 60).padStart(2, '0');

    return (<>
        {/* In-call indicator: red inset ring around the whole surface with an
            INWARD glow. z-[45]: the input dock is z-40 with an opaque bottom
            gradient that swallowed the ring's bottom edge; modals (z-50) stay
            above. pointer-events-none, static shadow (only opacity animates -
            GPU-safe). Fades in on call start, out during the closing phase. */}
        <div className={`fixed inset-2 rounded-2xl border-[1.5px] border-red-500/40 shadow-[inset_0_0_48px_10px_rgba(220,38,38,0.16)] pointer-events-none z-[45] transition-opacity duration-300 animate-[voiceFadeIn_0.4s_ease] ${store.closing ? 'opacity-0' : 'opacity-100'}`} />
        {/* Agent window: equal 16px gap to the top edge and the collapsed rail
            (w-16); z-10 keeps it BELOW the session sidebar (z-20), so the
            expanding list slides over it by design. Animates in on call start
            and back out (reverse path) while the call is closing. */}
        <div className={`fixed top-4 left-20 z-10 w-[210px] min-h-[300px] max-h-[calc(100vh-2rem)] overflow-y-auto flex flex-col items-center rounded-2xl border border-black/10 dark:border-white/10 bg-white/90 dark:bg-[#1f1f1f]/90 backdrop-blur-lg shadow-2xl px-4 pt-3.5 pb-3.5 ${store.closing ? 'animate-[voiceWindowOut_0.35s_ease_forwards]' : 'animate-[voiceWindowIn_0.35s_ease]'}`}>
            <div className="self-start inline-flex items-center gap-1.5 text-[11px] font-bold font-mono text-red-600">
                <i className="w-1.5 h-1.5 rounded-full bg-red-600 animate-pulse" />
                {t('liveCall')}&nbsp;{mm}:{ss}
            </div>
            {/* deaf = no model at all; muteBusy = local time-sharing, the
                main agent currently holds the one model (temporary). */}
            <div className="my-auto py-6 relative">
                <div style={{ transform: 'scale(3)' }}>
                    {/* Canonical-avatar mode mapping (approved mockup states):
                        listening = slow organic morph+breathe -> 'waiting',
                        thinking  = fast morph+breathe        -> 'working',
                        talking   = agentAvatarTalk           -> 'talking'.
                        The literal 'listening'/'thinking' avatar modes are
                        ear/gaze EMOTES and look wrong as call states. */}
                    <AgentAvatar
                        mode={(!store.voiceReady || (store.exclusive && (store.mainTask || mainBusy))) ? 'waiting'
                            : store.agentMode === 'talking' ? 'talking'
                            : store.agentMode === 'thinking' ? 'working' : 'waiting'}
                        dim={!store.voiceReady || (store.exclusive && !!(store.mainTask || mainBusy))}
                        eyePulseRef={eyePulseRef} />
                </div>
                {((!store.voiceReady && !store.loadingModel) || (store.exclusive && (store.mainTask || mainBusy))) && (
                    <span className="absolute left-1/2 -translate-x-1/2 -bottom-4 flex h-7 w-7 items-center justify-center rounded-full bg-red-600 text-white shadow-md">
                        <MicOff size={15} strokeWidth={2.5} />
                    </span>
                )}
            </div>
            <div className="w-full mt-auto border-t border-black/10 dark:border-white/10 pt-2.5 flex flex-col gap-1">
                <div className="flex items-center gap-2 text-xs font-medium text-gray-700 dark:text-gray-300">
                    <i className={`w-[7px] h-[7px] rounded-full flex-none ${
                        !store.voiceReady ? (store.loadingModel ? 'bg-amber-500 animate-pulse' : 'bg-red-500')
                        : (store.exclusive && (store.mainTask || mainBusy)) ? 'bg-red-500'
                        : store.statusKey === 'listening' ? 'bg-green-500 animate-pulse'
                        : store.statusKey === 'speaking' ? 'bg-gray-100 animate-pulse'
                        : store.statusKey === 'thinking' ? 'bg-amber-500 animate-pulse'
                        : store.statusKey === 'waiting' ? 'bg-amber-500 animate-pulse'
                        : store.statusKey === 'busy' ? 'bg-red-500'
                        : store.statusKey === 'tts_busy' ? 'bg-amber-500'
                        : 'bg-gray-400'}`} />
                    <span>{!store.voiceReady
                        ? (store.loadingModel ? t('status_loading_model') : t('status_deaf'))
                        : (store.exclusive && (store.mainTask || mainBusy)) ? t('status_deaf_busy')
                        // 'waiting' needs its place: without one (a wait that ended in a
                        // refusal) the parametrised string is never asked for.
                        : store.statusKey === 'waiting'
                            ? (!store.wait ? t('status_thinking')
                                : store.wait.etaMs !== null
                                ? t('status_waiting', {
                                    position: store.wait.position,
                                    seconds: Math.max(1, Math.round(store.wait.etaMs / 1000)),
                                })
                                : t('status_waiting_noeta', { position: store.wait.position }))
                        : t('status_' + store.statusKey)}</span>
                </div>
                {store.busyNotice?.text && (
                    <p className="text-[11px] leading-snug text-gray-600 dark:text-gray-300 break-words">
                        {store.busyNotice.text}
                    </p>
                )}
                {store.textReply && (
                    <div className="text-[11px] leading-snug text-gray-600 dark:text-gray-300">
                        {store.statusKey !== 'tts_busy' && (
                            <div className="font-medium text-amber-700 dark:text-amber-400">{t('status_tts_busy')}</div>
                        )}
                        {/* The whole reply, scrollable when long: small talk never enters the
                            chat, so this caption is the only place it can be read. */}
                        <p className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words pr-1">
                            {store.textReply}
                        </p>
                    </div>
                )}
                {store.mainTask && (
                    <div className="flex items-center gap-2 text-[11px] text-gray-500 dark:text-gray-400">
                        <span className="flex-none scale-[0.45] -m-2.5"><AgentAvatar mode="working" /></span>
                        <span className="truncate">{t('mainWorking')}</span>
                    </div>
                )}
            </div>
        </div>
    </>);
}

// ── earcons: tiny synthesized audio cues (no asset files) ──
// start = gentle ascending two-tone, end = descending twin, accept = one soft
// blip the moment an utterance is accepted for processing ("I heard you"), busy = two
// low tones when a speech queue turned the turn away and no spoken line came with it.
// A short-lived AudioContext per cue; calls originate from a user gesture
// (call button) so autoplay policy is satisfied.
function playEarcon(kind: 'start' | 'end' | 'accept' | 'dial' | 'busy') {
    try {
        const ctx = new AudioContext();
        const gain = ctx.createGain();
        gain.connect(ctx.destination);
        const tones: Array<[number, number, number]> =
            kind === 'start' ? [[440, 0, 0.10], [660, 0.10, 0.12]]
            : kind === 'end' ? [[660, 0, 0.10], [440, 0.10, 0.12]]
            : kind === 'dial' ? [[425, 0, 0.45]]  // phone ringing tone while the model loads
            : kind === 'busy' ? [[330, 0, 0.16], [330, 0.26, 0.16]]  // two low tones: busy, try again
            : [[880, 0, 0.06]];
        const vol = kind === 'accept' ? 0.10 : kind === 'dial' ? 0.08 : 0.16;
        const t0 = ctx.currentTime;
        const total = tones[tones.length - 1][1] + tones[tones.length - 1][2];
        for (const [freq, off, dur] of tones) {
            const osc = ctx.createOscillator();
            osc.type = 'sine';
            osc.frequency.value = freq;
            osc.connect(gain);
            osc.start(t0 + off);
            osc.stop(t0 + off + dur);
        }
        gain.gain.setValueAtTime(0, t0);
        gain.gain.linearRampToValueAtTime(vol, t0 + 0.015);
        gain.gain.setValueAtTime(vol, t0 + Math.max(0.02, total - 0.05));
        gain.gain.linearRampToValueAtTime(0, t0 + total);
        setTimeout(() => { try { ctx.close(); } catch { /* noop */ } }, total * 1000 + 200);
    } catch { /* audio cues are optional */ }
}

// Strip everything that must never reach TTS: think blocks, sentinel tokens,
// and "[Context: ...]" squash/context blocks with their tool list lines (the
// model sometimes parrots those - a live call once read one aloud verbatim).
function sanitizeForSpeech(raw: string): string {
    const noThink = raw.replace(/<think>[\s\S]*?<\/think>/g, '');
    const lines = noThink.split('\n').filter(l => {
        const s = l.trim();
        if (/^\[(Context|ASYNC_ACK|SYSTEM_LOG_ONLY|Generation stopped)/i.test(s)) return false;
        if (/^-\s*\w+\s*\(.*\)\s*$/.test(s)) return false;              // "- mail_inbox({...})"
        if (/^-\s*\w+.*(→|->)\s*(OK|FAILED)/.test(s)) return false;     // "- find_mail → OK: ..."
        return true;
    });
    return lines.join('\n').trim();
}

// ── audio helpers (same 16 kHz mono WAV contract as the chat mic) ──


function blobToBase64(blob: Blob): Promise<string> {
    return new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onloadend = () => resolve(String(r.result).split(',')[1] || '');
        r.onerror = reject;
        r.readAsDataURL(blob);
    });
}
