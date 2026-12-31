# Voice Agent (Live Call)

The voice agent is the fast conversational FIRST LAYER of a live call in the
Web UI. On a call the user talks to this layer, not to the main agent: one LLM
step per turn, no tool loop, RAG snippets as the only grounding - that keeps
per-turn latency at speech level. Anything that needs real work (tools, files,
messages, research) is DELEGATED to the main agent through the normal
TaskQueue; the user keeps talking while the main agent works, and the finished
result is spoken into the call as an update.

Read this before changing: `vaf/core/voice_turn.py` (the turn PIPELINE as an
engine object - see below), `vaf/core/voice_agent.py`, `vaf/core/voice_model.py`
(dedicated voice GGUF + one-server swap), the `voice_call_*` /
`speaker_enroll_*` handlers in `vaf/harness/web_server.py` (the thin consumer:
wire, ownership gate, TTS timeouts, the delegation enqueue),
`web/components/VoiceCallLayer.tsx`, `web/components/VoiceCallBar.tsx`,
`web/lib/voiceCallStore.ts`, or `vaf/core/speaker_id.py` /
`vaf/core/speaker_confirm.py`.

## Requirements

- A live LLM. The lane is CONFIGURABLE (`voice_agent_provider`/`voice_agent_model`,
  admin-only, Settings > Voice; `vision_infer.select_vision_backend` pattern):
  empty = ride the main provider (API main with a key, or local main via the
  llama server); `local` = a DEDICATED local voice GGUF (default: Gemma 4 E4B,
  `voice_model.py` - chosen for natural spoken German), where the ONE llama
  server SWAPS models: the voice model holds it during the call, the main
  model takes it back while a delegated task runs (model-aware
  `backend.ensure_local_model`; the runner has a swap-back belt so a
  main-agent turn never runs on the voice model); or an API provider id =
  the call runs on that API regardless of the main provider.
  `voice_agent.available()` probes `/v1/models` for the local flavors;
  in-process library mode has no voice lane. Inherit-local is TIME-SHARED:
  the one model serves the voice agent first, and while a delegated task runs the voice
  agent goes temporarily mute (see invariant 10). `available()` is checked
  at call start: when it is false in local mode the handler feeds the same
  activity heartbeat a chat message feeds (`tray_context.register_activity()`,
  the tray watchdog then runs its locked model load - never a second
  server) and replies `reason: "model_loading"`; with a DEDICATED voice
  model the handler instead loads the voice GGUF directly
  (`voice_model.ensure_voice_model_async`, bypassing the tray heartbeat -
  which would load the MAIN model - and pushing `model_state` itself when
  ready). The window shows a loading state with a soft phone-ring tone
  (425 Hz every 2.5 s, audio only per the GPU rule) and re-sends
  `voice_call_start` once the `model_state` push reports loaded, so the
  call heals itself and greets (live incident: the call button never
  triggered the lazy load and the call opened dead until the user sent a
  chat message). The inherit flavor loads the MAIN model directly in a
  worker thread (`ServerManager.ensure_model_present` +
  `ensure_local_model`), so this works WITHOUT the desktop tray too
  (headless/server installs); the tray heartbeat is still fed, and the
  lock/reuse semantics prevent a second server either way. With local
  vision enabled the dedicated voice model also loads its OWN projector
  (its repo comes from the voice ref), so vision keeps working mid-call.
  A non-local provider that is unavailable keeps `reason: "no_model"` and
  the muted-mic state.
  **The embedder lane needs no live LLM.** `VoiceTurnEngine(state, ...,
  backend=vaf.ScriptedBackend([...]))` answers the reply layer from a script:
  `voice_reply` and `chime_in_reply` receive the backend, resolve no lane from
  the configuration (no `_resolve_backend`, no model role, no local server, no
  voice GGUF) and `_call_model` streams from it in the slot a configured manager
  fills, with the same filtering. Each reply and each chime-in is one streamed
  round, so one step of the script; the scripted backend books nothing. Only a
  `ScriptedBackend` is accepted, and one backend serves one engine or one agent.
  The web call never passes one: both of its engines are built from the
  configuration.
  **Nothing keeps a model resident for a call that has not started.** Loading it is the
  call's own job, which is why the load-then-heal path above exists at all. The tray's
  cloud-provider unload used to spare the model whenever `voice_agent_provider` was `local`
  and any websocket was connected - but a connected websocket is not a call, it is true for
  as long as the app is open, so a dedicated-voice setup pinned its GGUF (~3.4 GB) forever
  on a machine whose main provider no longer used it. A call that is genuinely RUNNING is
  protected instead by the tray's work-in-flight probe, which reads the call registry and
  intersects it with the live sockets (`tray._work_in_flight`, reported as `Voice call`);
  that probe fails towards keeping the model, so an unreadable registry never costs a call
  its model mid-sentence. The cost of not reserving is the first call after an idle period
  waiting for the load - exactly the case the loading state, the ring tone and the re-sent
  `voice_call_start` were built for.
- The speech stack (STT + TTS, local Docker or a cloud voice provider - see
  [SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md)).
- Optional but strongly recommended: an enrolled speaker profile
  (Settings > Voice). Without one, delegation is not voice-gated.

## Turn pipeline (server side, `voice_call_turn`)

Since 2026-08 the pipeline below lives in `vaf/core/voice_turn.py`
(`VoiceTurnEngine.turn()`, one sync call returning one `TurnOutcome`), sharing
the per-call record in `web_server._VOICE_CALLS` as its state. The WebSocket
branch is its consumer: the ownership gate, base64 decode, ONE executor hop
into `turn()`, the TaskQueue delegation enqueue, TTS with the per-variant
timeouts (30 s short lines, 60 s chime, 130 s reply), and the send_json
mapping stay in the handler. The extraction is guarded by a frozen baseline
(`tests/test_voice_call_baseline.py`) measured against the pre-extraction
handler. The engine is on the public facade (`from vaf import VoiceTurnEngine,
TurnOutcome`; embedder contract in [EMBEDDING.md](../EMBEDDING.md)) - the
handler being a thin consumer of the same object is the proof the surface
suffices.

0. **Exclusive-model belt** (local time-sharing): when
   `voice_agent.is_exclusive()` and the turn carries `main_busy`, the server
   answers `voice_call_error "busy_local"` immediately, before the noise
   gate and STT (invariant 10). The frontend normally never sends these
   turns; this is the server-side belt. An engine built with a scripted
   `backend=` skips the belt: no local server serves its reply, and
   `is_exclusive()` would read the configured lane, which the script does not use.
1. **Noise gate**: `voice_agent.active_speech_seconds()` - clips with less
   than 0.3 s of audible 30 ms frames never reach STT (Whisper-class models
   hallucinate text on silence). Convenience gate, fail-open on analysis
   errors.
2. **STT** via `speech_client.transcribe` (provider lane first). The STT container
   serves one request at a time, so the turn waits in its fair queue
   (`vaf/core/fair_queue.py`, queue `stt`, keyed on the call's scope): the window shows
   its place (`voice_call_wait`), and a turn that gets no slot within
   `speech_client.WAIT_LIVE_S` (15 s), or whose queue is full, ends as
   `kind == "busy"` - like `no_speech`, nothing enters the call history, and the handler
   says so (`voice_call_error "busy"`, below). A cloud STT provider is never held back.
   The detected language drives LANGUAGE FOLLOW: when it differs from the call
   language and the lane the call actually speaks with can speak it
   (`SpeechManager.call_lane_speaks`: a configured cloud TTS provider
   counts as multilingual, else the Docker container is asked for its
   INSTALLED languages; fail-closed, never a download mid-call, verdict
   cached per call), the turn answers and speaks in the detected language. The call base language is
   identity `preferred_language`, else the `default_language` config (the
   user's default voice language), else the UI locale.
3. **Speaker label**: `speaker_id.score_wav` against the owner profile and
   all named third-party profiles; the transcript gets a `[Name]: ` prefix. The
   embedding extractor is PRE-WARMED in the background at `voice_call_start`
   (`speaker_id.prewarm`, only when a profile exists) - otherwise it lazy-loads on
   the first `score_wav` and the owner scores as `unsure`/guest for the whole
   cold-load window (formal replies, a needless recheck, side-talk silence).
   With an enrolled profile the check is AUTHORITATIVE for delegation
   (`_speaker_ok`, see invariants). The raw score runs through
   `speaker_id.resolve_label` for IN-CALL HYSTERESIS + length-awareness (per-call
   `last_self_ts`): a confident `self` verifies and, for `STICKY_WINDOW_S`, keeps a
   following borderline/short/missing score as the owner (short clips score too
   noisily to trust a downgrade), while a CLEAR stranger (reliable-length `other`
   well below the band, or a named match) flips immediately - so the owner's own
   quick replies stop flickering to a guest. A non-owner turn may queue a confirmation
   question (`speaker_confirm.maybe_request_confirmation`) without interrupting
   the call: promptly if the speaker CLAIMS to be the owner (a spoofing check),
   or, restrained, on a plain "unsure" score (adaptive reclaim). See the
   confirmation flow in [../web-ui/SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md).
   The heard utterance is also appended to the durable rolling transcript
   (`voice_context.record`, session/scope-scoped, bounded, fail-open) that the
   reflex policy reads - it outlives the 16-entry call ring and is cleared at
   call end. See [VOICE_REFLEX.md](VOICE_REFLEX.md). SPEAKER RECOVERY: an ambiguous
   turn (`unsure`) that is DIRECTED at the agent (`voice_agent.wants_speaker_recheck`
   - a second-person address, wake word, or engage command) is probably the owner
   mislabeled in a noisy multi-person call; the agent asks "did you mean me?" (a
   per-call, cooldown-bounded spoken question, `pending_speaker_check` on the call
   record) and never leaves that question's answer silent: if the NEXT turn verifies
   as a real confident self it RECOVERS the owner (any engage command on THAT verified
   turn arms engagement - never the earlier unverified text); if the answer is an
   affirmative "yes" that still does not verify, the agent speaks a "confirm on your
   screen/messenger" line (`speaker_recheck_confirm`) and leans on the queued
   confirmation card. It authorizes nothing - recovery needs a real self score; the
   profile is learned only over the authenticated confirmation channel. See
   [VOICE_REFLEX.md](VOICE_REFLEX.md).
3a. **Pending-answer resolution** (`voice_policy.answer_verdict`, no LLM): if the agent
   asked a question on the previous turn, a short-lived call-scoped `pending_q` was armed
   (`voice_agent.is_question`). This turn resolves it: the owner's reply (`speaker_ok`, so
   also the fail-open owner when no profile is enrolled) becomes the ANSWER (the prior
   question is injected into `voice_reply`'s owner-gated
   `_ANSWER_BLOCK`, so a terse "yes" / "at three" is understood as the answer - in a
   multi-person scene a LONGER owner utterance must be on-topic (`answer_relevance`), else it
   reads as side-talk); a "say that again" (`voice_agent.is_unclear_reply`) RE-ASKS the same
   question once (the `reask_pending` vocab line, a `reask: true` reply); a guest's clearly
   on-topic remark earns a spoken, never-acting reply while the owner's question stays open;
   anything else CONTINUES as a normal turn. Bounded by a TTL + turn budget so a stale
   question never hijacks a later utterance; it authorizes nothing (a non-owner "answer"
   stays tool-locked, and the owner's question is never replayed to a guest). See
   [VOICE_REFLEX.md](VOICE_REFLEX.md).
3b. **Addressee clarification** (`voice_agent.wants_addressee_clarification`,
   no LLM): an address-check cue ("can you hear me", "are you there", "kannst du
   mich hoeren"; the lexicon is per-language) from a
   NON-owner speaker who did not name the agent is ambiguous - the agent speaks a
   short "did you mean me?" (`addressee_clarify` vocab) and the turn ends. Never
   for the verified owner or an unlabeled call. Authorizes nothing.
4. **Addressee gate + reflex chime-in** (`voice_agent.should_engage`, no LLM):
   side talk from other/named speakers and garbled non-owner STT noise do not reach
   the direct-reply LLM. EXCEPTION - owner-toggled guest engagement: when the owner has
   asked the agent to also answer the other person (`_call['engage_guests']`, a sliding
   TTL toggle set from an owner turn's `<talk_to_guest/>` marker),
   `should_engage(..., engage_guests=True)` turns a guest's side-talk turn into an
   engaged spoken reply (`respond_now`, reason `engage_guest`) - still tool-locked via
   `speaker_ok=False`. Genuine side talk (`side_talk`) is otherwise offered to the reflex
   policy (`voice_policy.chime_decision`): if it is GROUNDED in the owner's
   `voice_awareness_topics` and the scene mode + activity dial permit, the agent
   briefly CHIMES IN with a grounded, non-acting remark (`voice_agent.chime_in_reply`,
   silence-biased, deduped via `similar_to_any`), delivered as a `voice_call_reply`
   with `chime_in: true`. Never while the main agent is busy, never on garbled noise,
   and never unless the owner configured topics (empty topics = no chime-in). Otherwise
   the text enters the call history as room context and the reply is `silent`
   (invariant 8). See guest engagement in [VOICE_REFLEX.md](VOICE_REFLEX.md).
5. **First-layer reply**: `voice_agent.voice_reply()` - one
   `chat_completion` with `tools=None`, system prompt + RAG memory block +
   a structural digest of the OPEN CHAT (built ownership-gated at call
   start via `build_chat_digest`; the prompt tells the model to DELEGATE a
   lookup for details beyond the digest instead of guessing) + last call
   turns as history (plus the agent's own prior question when step 3a resolved
   this turn as its answer) + a dynamic SCENE block on a multi-party call
   (`_scene_block`: names the situation and language, primes the guest-engagement
   markers on an owner turn, or tells an engaged-guest turn to reply directly;
   empty and absent on a 1:1, carries no owner-private data) + a GROUP block while
   guest engagement is active (`_GROUP_BLOCK`: the shared, spoken-aloud room
   transcript scoped to after engagement started, so even a context-starved guest
   turn can follow the multi-person, multi-language dynamic - see
   [VOICE_REFLEX.md](VOICE_REFLEX.md)). After the reply is spoken, a `pending_q` is
   armed if the reply itself is a question (owner-only). The model may append
   `<delegate>task</delegate>` (parsed out, never spoken) or answer with
   exactly `<silent/>` (silence protocol: no TTS, keep listening) - EXCEPT on a turn
   directed at the owner's agent (`addressed AND speaker_ok`), where the prompt forbids
   silence, so a bare `<silent/>` is overridden to a "say that again" nudge instead of
   dropping the turn - for ANY speaker label, matching the Tier-0 pin (the belt was
   owner-only at first, and a mislabeled owner naming the agent twice was still
   dropped, live 2026-08-12; the nudge is words and authorizes nothing). On an owner turn the model may also emit
   `<talk_to_guest/>`/`<end_guest/>` to arm/disarm guest engagement (parsed out; the arm
   is gated on a REAL verified self - `speaker_ok AND confident != 'borderline'` - so a
   bridged-borderline turn cannot arm); a deterministic `engage_guest_cmd` command arms
   the same way when the model omits the marker. Spoken replies are capped at a sentence
   boundary (`_cap_spoken`).
6. **Delegation**: the task text goes into the TaskQueue for the CALLING
   session (`origin_channel: "voice_call"`); the main agent runs it as a
   normal turn.
7. **TTS** and the `voice_call_reply` payload. Every TTS of the call (greeting, short lines,
   chime, reply, `voice_call_speak`) waits in the TTS queue for at most 20 s under the
   call's scope, and its outer timeout is that wait plus the line's own synthesis budget (30
   s short lines, 60 s chime, 110 s reply, 40 s result), so a late slot still gets its full
   synthesis time. A reply or short line whose voice gets no slot, or no audio within the
   budget, goes out as text with `audio: null` and `tts_busy: true` - nothing already
   decided is withdrawn, and a greeting that gets no slot is not sent, as a failed one never
   was. A request still queued when its budget runs out leaves the queue through its own
   cancel flag (not the call's, so the next turn still waits normally) instead of
   synthesizing for nobody. Model-written spoken text is voiced in ITS OWN language, not the
   input language: `_tts_lang_for` detects the reply text's language
   (`_detect_language_simple`, langid) and, when it differs from the call language AND the
   lane can speak it (`call_lane_speaks`), follows it - so a Dutch answer to a German turn
   is voiced by a Dutch voice (the Docker lane switches voice by the `language` it is
   sent, a cloud lane gets the language), else it stays on the call language (never a
   mid-call voice download). This applies to the model reply and the chime-in; vocab lines
   (greeting/reask/clarify) are already in the call language, and the delegated-result
   announcement (`voice_call_speak`) detects its own language. The payload carries
   `user_text`, `speaker_label`, `reply`, `audio`, `delegated`, `silent`, and the flags
   `greeting`/`chime_in`/`clarify`/`reask` for the call-opening greeting, a proactive
   chime-in, an addressee check and a re-ask of the agent's own question - a silent reply
   has no audio and the frontend simply keeps listening.

Every turn writes one forensic log line (`voice_call turn: active=... label=...
speaker_ok=... text=... -> reply_len=... delegate=...`).

## Invariants (each one exists because a live incident taught it)

1. **Voice-gated delegation (anti-spoofing).** With an enrolled profile, only a
   VOICE-VERIFIED owner may create main-agent work. The turn engine
   (`vaf/core/voice_turn.py`) derives `speaker_ok` from `speaker_id.resolve_label`,
   fail-closed (profile present -> False until verified); the handler only wires
   the outcome to the socket. Verification is STICKY within a call (per-call
   `last_self_ts`): a confident `self` verifies, and for `STICKY_WINDOW_S` a
   following borderline/short/missing score keeps the owner verified, so their own
   quick replies do not flicker to a guest (a clip below ~1.5s scores too noisily to
   trust a downgrade). A CLEAR stranger flips immediately: a reliable-length `other`
   well below the band, or a named third-party match, drops `_speaker_ok` and breaks
   the sticky. `voice_reply(speaker_ok=False)` still drops any delegate marker in
   CODE, and the prompt pins that the voice label outranks spoken claims ("I am Alice"
   from `[anderer_Sprecher]` stays another speaker). The sticky window is a
   deliberate, owner-approved usability/anti-spoofing trade-off: a guest speaking in
   the borderline band immediately after the owner can inherit the window, but a
   clearly different voice cannot. Named third-party profiles are known but never
   authorized.
2. **No delegation while the main agent works.** The frontend sends
   `main_busy` + `pending_task`; the prompt carries a busy block and the code
   drops markers anyway (a casual "okay thanks" must never spawn or disturb a
   run). Promises require the marker in the SAME reply, and "still running"
   may only be claimed when the busy block says so.
3. **Reasoning never reaches TTS.** Reasoning models stream thoughts as
   `<think>` sentinel chunks; the streaming walker drops them (handles open
   and close in one chunk), `_strip_reasoning` also removes UNCLOSED blocks
   (truncation), the token budget leaves room to finish thinking, and an
   all-reasoning reply degrades to a short spoken fallback. The delegated-result
   announcement (`voice_call_speak`) applies the same `_strip_reasoning` before it
   speaks or stores the main agent's text, so a stuck or thinking-leaking local
   main model never has its `<think>` reasoning read aloud (an all-reasoning
   result becomes empty and simply produces no audio).
4. **Small talk stays out of the chat.** Only delegations appear in the chat;
   the conversation itself lives in audio. A delegation renders as its own
   thing, not as a typed user message: a red-ringed bubble with a soft static
   glow and a "voice agent" tag left of the timestamp. The marker is
   `kind="voice_delegation"` - set live by the frontend and persisted by the
   headless runner on the session message (same mechanism as the
   timer/thinking bubble tags), so the styling survives reloads.
5. **Result callback is anchored on `message_complete`** (the same event that
   plays the completion chime): only THIS session's completion counts,
   `[ASYNC_ACK]` and empty content keep waiting, think/context blocks are
   sanitized before speaking (`sanitizeForSpeech`), the mic is held while the
   result plays (the agent must not transcribe its own voice), a TTS failure
   gets a short spoken notice, and the spoken text is appended to the call
   history via `voice_call_speak` so the voice agent KNOWS the result was
   delivered. A task that was dropped before it ran (a Stop) sends no
   `message_complete`: its own `turn_left_queue` with `dropped`, told by the
   turn the reply named (`delegatedTurnId`), clears the waiting task and the
   agent says that it was dropped (`voiceCall.taskDropped`), since it had said
   it would do it; a second attempt after a TTS failure says the same line.
   When the task was dropped before the reply that names it was spoken, the
   sentence stays due (`dropDueRef`) until nothing is read out and no voice is on
   its way: after that reply, or after a result that took the reply's place. A
   voice request that brought nothing frees the listen loop only when nothing is
   being read out (`readingRef`).
   Named boundary: a sentence already asked for and then superseded by a result
   is not repeated.
   Another message of the chat that is dropped or ends changes nothing for the
   task: its result is spoken, and the task stays pending until its own turn
   ends. While something is read out no listen timer starts a recorder
   (`holdLoopRef`), and only one recorder runs at a time.
6. **Mute is real mute.** The audio track is disabled while muted (the
   recorder captures silence), toggling discards the in-flight utterance, and
   unmuting opens a 400 ms grace window that swallows the toggle click. A
   turn needs >= 350 ms of ACCUMULATED voiced time (`MIN_SPEECH_MS`) - a
   click never becomes a message.
7. **All call animations are transform/opacity only and finite** (GPU leak
   rule); enter/exit choreography runs through the store's `closing` phase.
8. **Addressee gating on the always-open mic, without extra LLM turns.**
   Tier 0 wake word (no LLM, `addressed_by_name`): an utterance that says
   the agent's persona NAME (fuzzy >= 0.59 against each token, plus exact
   substring - STT garbles names) ALWAYS engages, for any speaker label and
   even garbled text, and pins an "you were addressed - answer, never the
   silence marker" block into the prompt. It authorizes NOTHING: the label
   rules stay in force and delegations remain voice-verified. The prompt
   also carries the persona: the configured agent name (Settings > Persona,
   fetched per call start) replaces the generic "VAF" self-description, and
   a hard-capped 500-char Soul excerpt keeps the first layer in character
   without eating the latency budget.
   Tier 1 (no LLM, `voice_agent.should_engage`): another/named speaker who
   does not address the agent (no name, no second-person form) is side talk,
   and garbled STT noise from anyone but the verified owner is dropped - the
   text still enters the call history as room context. Tier 2 (same LLM call
   that would answer anyway): the prompt's silence protocol lets the model
   reply with exactly `<silent/>` when an owner utterance is not directed at
   it - no TTS, keep listening. Spoken replies are additionally capped in
   code at a sentence boundary (`_cap_spoken`) so a derailed model can never
   fill the token budget with a monologue.
9. **A local voice turn must answer, not think.** `_local_chat` sends
   `chat_template_kwargs: {enable_thinking: false}`: a local reasoning model
   (Qwen) otherwise burns the whole token budget on `reasoning_content` and
   the turn ends with nothing to speak or delegate (live incident 18:39,
   runtime-verified both ways against Qwen3.5-4B; 7.6 s of the 8 s turn was
   silent thinking). Defense in depth for models that think anyway: a
   reply that is empty after reasoning-strip degrades to the tangled nudge,
   and the delegate-ack line ("one moment") is spoken ONLY when a delegation
   actually survived the gates - an empty reply without a surviving delegate
   must never sound like a promise. The system prompt also carries the
   user-local current time (timezone SSOT `user_time.py`), so clock/date
   questions are answered by the first layer instead of being delegated or
   refused. The delegation rule is phrased capability-first with a worked
   marker example, an explicit "never claim you have no tools" line and a
   blanket rule of thumb (EVERY request needing a tool, live data or an
   action goes to the main agent): a small local model read the old "you
   CANNOT use tools" opener as a reason to refuse a weather request instead
   of delegating it (live incident; verified against Qwen3.5-4B that
   weather/mail/news requests delegate while clock questions and small talk
   do not). The inverse contradiction is caught after the gates: a reply
   that DENIES the capability while its delegate marker survived every
   suppression ("I can't check your mails, but..." plus a live delegation)
   speaks the plain ack line instead - the words follow the deed. The
   denial lexicon is the vocab key `capability_denial`
   (`voice_agent.denies_capability`); the belt sits BELOW the busy and
   speaker suppressions so it can never turn a subsequently-dropped
   delegation into a spoken promise (live incident: mail check delegated
   correctly and verbally denied in the same breath).
10. **Local mode time-shares ONE server, it never runs two inferences.**
   `voice_agent.is_exclusive()` is True whenever voice and main need the
   SAME llama server: inherit + local main (time-share the one model) and
   dedicated voice model + local main (the one server swaps GGUFs; a voice
   turn during a main task would fight the swap). It is False for an API
   voice lane and for dedicated-local voice + API main (there the server
   serves ONLY the call). The backend sends `exclusive` in
   `voice_call_started` and the frontend mirrors it in the store. While a
   delegated task runs (`mainTask` set) the voice agent is temporarily
   mute: the recorder loop stops sending turns, the window shows the dimmed
   avatar + muted-mic badge with `status_deaf_busy`, and a server-side belt
   answers any turn that slips through with `voice_call_error "busy_local"`
   before the noise gate and STT (pipeline step 0). The belt has its own
   server-side truth on top of the frontend flag: live SUB-AGENTS (any
   session, `subagent_ipc.get_active_tasks`) also hold the one model - the
   main turn may already have ended, but a swap mid-inference crashed a
   sub-agent live. The frontend additionally passes a `mainBusy` hint
   (chat generation / workflow / sub-agent, the stop-button condition) into
   the layer, so ANY main-lane work mutes the call - not only
   voice-delegated tasks. Call-start load/pre-warm paths are guarded the
   same way, and the call is pinned to its ORIGIN session (chat switches
   must not re-route turns or results). When the result
   callback fires, listening resumes; with a dedicated voice model the
   first turn after the result pays the swap back to the voice GGUF
   (seconds, warm). This applies the repo-wide local-mode rule to the call:
   ONE llama server, never a second concurrent inference (swapping, not
   parallelism).
11. **A waiting turn is cancelled by the hang-up; an uncontended turn is never cancelled.**
   The receive loop handles one frame at a time and the turn awaits its executor hop inline,
   so a `voice_call_end` or a disconnect used to be read only after the turn. While a turn
   (or its TTS) WAITS in a speech queue, the handler reads the socket ahead
   (`web_server._ReadAhead`; the grant stops it again, and it holds at most 32 frames or 4
   MiB, counted as UTF-8 bytes): an end or a disconnect sets the call's `cancel` event, the
   waiting slot leaves the queue (`refused.cancelled`), the container is never called for it
   and nothing is said. Every frame read ahead is still handled afterwards, in arrival
   order, and a pending receive is never cancelled. A turn that never waits never reads
   ahead and the queue never asks it whether it was cancelled, so an uncontended call
   behaves exactly as before (`tests/test_voice_call_baseline.py` is unchanged;
   `tests/test_voice_call_queue.py` pins the waiting side).

## WebSocket events

Client -> server: `voice_call_start` (`ui_lang`), `voice_call_turn` (`audio`
base64 WAV 16 kHz mono, `format:"wav"`, `sessionId`, `main_busy`,
`pending_task`, plus a `timings` object with the browser's own latency share -
`endpoint_wait_ms`, `encode_ms`), `voice_call_end`, `voice_call_speak` (`text` - result
announcements; replies as `speaker_enroll_tts` so the chat TTS handler never
reacts). With `voice_semantic_endpoint_enabled` on (default off) the client also
streams `voice_call_chunk` (`pcm` base64 int16 16 kHz, ~100 ms frames, never while
muted) and sends `voice_call_reset` on a mute toggle; the server may push
`voice_turn_end {reason}` proposing the endpoint (the browser silence timer stays
as the fallback), and `voice_call_started` carries `server_endpoint` so the
frontend knows whether to stream at all. `voice_call_reply` carries per-stage
`timings` (gate/stt/speaker/policy/llm/tts, ms). Server -> client: `voice_call_started` (`ok`, `lang`, `exclusive`,
and when ok is false `reason: "model_loading"` - local model load kicked,
the frontend shows a loading state and re-sends `voice_call_start` on the
`model_state {loaded:true}` push - or `"no_model"`), `voice_call_reply`,
`voice_call_error` (`no_call` | `bad_format` | `no_speech` | `llm_failed` |
`busy_local` - the frontend keeps listening - or `busy`, see below).
`voice_call_wait` (`resource` `stt` or `tts`, `position` with 1 as next, `eta_ms` or
null while the queue has fewer than three service samples, `waited_ms`) reports the
call's place while a turn or its TTS waits in a speech queue, at most once a second,
and `position: 0` when the slot is granted. `voice_call_error` with `error: "busy"`
carries `resource`, `reason` (`timeout` | `full`), `waited_ms`, `text` (the
`voice_busy` line in the call language) and `audio` (that line spoken, or null when
no TTS slot was free within 10 s); a hang-up during the wait sends nothing. The
frontend shows `status_busy`, plays the audio or the busy earcon (two low tones) and
keeps listening. A `voice_call_reply` with `tts_busy: true` has its text but no audio;
the status reads `status_tts_busy` and the window shows the whole reply as a caption
under it (scrollable when long, since small talk never enters the chat), kept until a
reply that says something arrives, so it can still be read while the person answers; a
silent reply or a refused next turn leaves it in place. A `voice_call_reply` may carry
`chime_in: true` (a proactive grounded remark on overheard side talk) or
`clarify: true` (a "did you mean me?" addressee check); both carry audio and play
through the existing reply path unchanged, so the frontend needs no special handling.

Enrollment (guided live call in Settings): `speaker_enroll_start/round/
finalize/abort`, `speaker_enroll_speak`, `speaker_profile_get/delete` with
replies `speaker_enroll_started/round_result`, `speaker_profile`,
`speaker_enroll_aborted`, `speaker_enroll_tts`.

Speaker confirmation events (`speaker_confirm_*`) are documented in
[WEBUI_WEBSOCKET_FLOW.md](../web-ui/WEBUI_WEBSOCKET_FLOW.md).

## Frontend pieces

- `web/lib/voiceCallStore.ts` - Zustand store shared by bar and controller
  (`active`, `closing`, `speaker`, `agentMode`, `statusKey`, `mainTask`,
  `muted`, `hangupRequested`, `wait` - the call's own place in a speech queue -
  `busyNotice` - the current turn's refusal with its spoken line, until the next turn
  starts - and `textReply` - a reply that arrived as text only, kept apart from the
  status until a reply that says something replaces it; a silent reply or a refused
  turn leaves it readable).
- `web/components/VoiceCallLayer.tsx` - controller + agent window (top-left):
  hands-free VAD loop (silence auto-stop, max utterance cap), noise gates,
  mute handling, result callback, enter/exit choreography, red in-call ring.
- `web/components/VoiceCallBar.tsx` - the red bar overlaying the chat input
  (info left, waveform centered, mute/hangup right). The user-side waveform
  is a REAL mic level meter (AnalyserNode on the shared stream from
  `web/lib/voiceCallAudio.ts`) with a draggable noise-gate marker: bars left
  of the line are gray (ignored), right of it red (recorded); the marker
  sets `store.gateLevel`, which IS the live VAD threshold in
  `VoiceCallLayer` (persisted in localStorage, effective mid-call).
- During a call the chat avatars animate away (`voice-call-hide-avatars`);
  the window is the single agent presence.

## Barge-in (Phase 3, 8a stop-and-listen)

The user can interrupt the SPEAKING agent naturally. The mic is opened with
`echoCancellation` (plus `noiseSuppression`/`autoGainControl`), so the browser
cancels the agent's own TTS from the mic input and the two lanes can be live at
once. While the agent speaks, `watchForBargeIn` (`VoiceCallLayer.tsx`) runs a
level detector on the AEC'd mic; sustained voiced energy above the VAD gate PLUS
`BARGE_MARGIN` (a residual-echo guard, since browser AEC is imperfect) for
`BARGE_SUSTAIN_MS` pauses the agent audio (`agentAudioRef.current.pause()`) and
hands control straight back to the listen loop, with a short "go ahead" earcon.
The interrupted reply is abandoned (8a: stop and listen, not resume); the user's
continued speech is captured by the resumed listen loop. The onset lost before
the cut is bounded by `BARGE_SUSTAIN_MS`; those tunables are meant to be adjusted
live if the agent talks over the user or trips on its own voice.

Because the reply's LLM turn and TTS finish on the backend BEFORE the audio plays,
a barge-in during playback has no in-flight backend work to cancel - pausing the
audio is enough. Interrupting during the "thinking" window (backend still
generating), streaming/chunked TTS, a cooperative `voice_call_cancel`, and 8b
smart-resume are the deferred next increment (see
[VOICE_REFLEX.md](VOICE_REFLEX.md), Phase 3). Barge-in is web-call only for now;
a reference-signal AEC is the fallback only if the browser AEC proves insufficient
in live use.

## Speaker identification and confirmation

The voice DB (owner profile + named third parties), the speaker-confirmation
flow (claim/unsure paths; messenger question with audio attachment, web card fallback, "no,
that's Peter" naming) and its hard rules live in
[SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md) (section "Speaker
identification and the confirmation flow"). Core modules:
`vaf/core/speaker_id.py`, `vaf/core/speaker_confirm.py`.

## Spoken strings

Every fixed line the voice stack speaks or sends (call greeting, spoken
fallbacks, the confirmation question and acks, the enrollment script) lives
in the vocabulary book (`vaf/core/vocab`, see
[VOCABULARY_BOOK.md](../platform/VOCABULARY_BOOK.md)) under the keys
`voice_*` (among them `voice_busy`, the line a turn the STT queue turned away
gets), `speaker_confirm_*`, `speaker_enroll_*` and the reflex key
`addressee_clarify` (the spoken "did you mean me?"). The reflex system also
reads two MATCHED lexicons from the same book, `awareness_triggers` and
`addressee_check` (cues it substring-matches, not lines it speaks). Adding a language
means adding phrasings there (or running `scripts/generate_vocab.py`);
missing languages fall back to English per phrase. Never hardcode a spoken
string in voice code. Detection heuristics (reasoning-leak patterns) stay in
`voice_agent.py` on purpose: they track the language the MODEL thinks in,
not the user's.

## Config

`speaker_id_enabled`, `speaker_id_threshold`, `speaker_id_band`
(three tiers: `score >= threshold` is the owner, `threshold - band` up to it is
"unsure", below that a stranger; every scored turn writes its number as
`[SPEAKER_SCORE]` into `backend_*.log` under Debug Logs, so the bars can be tuned
against measured values rather than guessed at - lowering the threshold lowers the
impostor bar with it),
`speaker_id_confirmation_enabled` (see
[CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md)). The voice lane's own keys are
`voice_agent_provider` and `voice_agent_model` (admin-only, empty = follow
the main provider; see Requirements above). For a dedicated local lane,
`voice_agent_model` is picked from the already-downloaded GGUFs in Settings >
Voice (empty = the recommended Gemma default, fetched on selection - the
save handler kicks a download-only prefetch via
`voice_model.ensure_voice_model_downloaded_async`; a full HF ref is still
accepted). Free-form model downloads live under AI & Model, not the voice
pane. TTS/STT follow the speech stack.
Reflex awareness (admin-only, one value for every account's calls, see [VOICE_REFLEX.md](VOICE_REFLEX.md)):
`voice_awareness_activity` (the one quiet..active chime-in dial) and
`voice_awareness_topics` (the owner's interest topics that ground a chime-in).

## Tests and change notes

- `tests/test_voice_agent.py` - first-layer contracts (gating, delegate
  protocol, busy/speaker guards, reasoning filter, noise gate, the
  configurable lane: dedicated-local swap + exclusivity, API override),
  guest privacy, chime-in (grounded/silent/no-delegate/guest-memory), and
  addressee clarification.
- `tests/test_voice_scripted_backend.py` - the engine on a scripted
  `backend=`: no configured lane is touched (every lane function refuses, the
  configuration names the local server for both lanes, no socket connect), one
  step per reply and per chime-in, the delegate gates, an exhausted script,
  nothing booked, and the belt unchanged without a backend. The facade side
  (signature, TypeError, one owner) is in
  `tests/contract/test_contract_voice_turn.py`.
- `tests/test_voice_policy.py` - reflex Stage 1: trigger match, embedding
  interest score, scene modes + activity dial (`chime_decision`), chime dedup.
- `tests/test_local_model_swap.py` - model-aware server reuse,
  `ensure_local_model` swap contract, voice/vision ref resolution.
- `tests/test_speaker_id.py`, `tests/test_speaker_confirm.py` - voice DB and
  confirmation flow.
- Changes under `vaf/core/` need a backend restart; `web/` changes need
  `npm run build` (dev reload is not enough for the packaged app).
