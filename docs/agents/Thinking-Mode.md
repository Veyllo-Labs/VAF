# Thinking Mode

Thinking mode runs the main agent in the background while the user is idle. It acts on the user's behalf: processes todos, creates automations, sends proactive messages, and can ask the user a question via their configured `main_messenger` (Telegram, WhatsApp, Discord, Slack), or, when no messenger is configured, as a tracked `ask_user` message delivered to the user's Web UI chat (e-mail is never used). Runs are multi-turn until the agent calls `thinking_done` (or a turn limit is reached).

---

## Overview

- **When it runs:** After `thinking_idle_minutes` of no activity across ALL linked channels (Web UI, Telegram, WhatsApp, etc.).
- **What it does:** One run = a short multi-turn gather→decide→act pass. The agent reads context (incl. memory) but runs with **background-safe** limits: no `memory_save`/Git, and no direct `update_user_identity`/`set_timer` (those are *proposed*, not applied - see [Background requests](#background-requests-handoff--no-re-processing)). The per-turn tool-cycle budget is far tighter than the main chat (`thinking_max_tool_turns`, default 15) to prevent tool-spin. The agent must call `thinking_done` when finished.
- **Contacting the user (`ask_user`):** The agent reaches the user with the explicit **`ask_user`** tool - a clean, user-facing `message` (so chain-of-thought can no longer leak into the chat) + an optional `proposed_action` + optional `details` (the real content behind a teaser) + optional `options`, which a background run delivers as a numbered list under the message. The same tool asks the person in front of a CHAT too, where it ends the turn instead of tracking a request ([AGENT_LOOP.md](AGENT_LOOP.md)). The message is delivered to the user's configured **main channel** (Telegram/WhatsApp/Discord, or the Web UI if none) and **tracked as a request** - the agent does NOT pick the channel, `ask_user` routes it. If it stays unanswered on a messenger, it is escalated **once** to the Web UI with a note that it was already asked there. The run then **ends immediately** (`run_has_open_request` → break) - max one message per run, then it waits for the reply; continuing would leave the background run racing the main agent on the shared local model. The question is recorded in the transcript of the chat it was delivered to - the channel session (`telegram_<chat id>` and its siblings) for a messenger, the anchor web session for the Web UI - tagged `kind="thinking"`, through the one background-append primitive (`SessionManager.append_background_message`), so the main agent answering on that channel has asked the question in its own history and a live agent already on that session rebuilds from the file. In the Web UI the question (and a later nudge, `kind="nudge"`) is shown live by an `agent_message_append` event on the event port, published only after the message was stored and for the chat it was stored in; a message the chat could not take is neither shown nor reported as delivered. The anchor web session is a web chat the account owns (`is_owned_web_chat` in `vaf/core/session.py`, asked by both writers under the chat's lock): a stored anchor that is not one, such as a record written before the check that names another account's chat, is replaced by the account's newest web chat and the request is re-pinned to it. The waiting latch adds the proposal and the findings on top when the user replies; it is not the record. It used to be: delivery opted out of recording so the question would not appear twice, and when a room wake consumed the latch the question was nowhere (live 2026-09-02).
- **Fallback delivery via `thinking_done(message=...)`:** Contacting the user must always go through a **tool call** - a question written as plain assistant text is never delivered (it would otherwise leak reasoning). Because a small local model sometimes composes the question but forgets to call `ask_user`, `thinking_done` accepts the same optional `message`/`proposed_action`/`source_note_id`/`source_todo_id`; both routes share one delivery path (`deliver_tracked_message`) that records the request, sets `waiting_for_reply`, and delivers via the user's main channel (`send_to_main_messenger`) - Telegram/WhatsApp/Discord, or the Web UI when no messenger is configured. A `run_has_open_request` guard prevents a second message when `ask_user` already raised one this run.
- **Outbound channel guard:** before the run starts, `_filter_thinking_send_tools()` removes **all** outbound send tools (an explicit name set, not a prefix match: `send_telegram`, `send_whatsapp`, `send_discord`, `send_slack`, `send_mail` and the channel-agnostic `send_to_user` - a new send tool must join `_SENT_TOOLS` or it survives as an untracked channel). The agent contacts the user only via `ask_user`, which routes the tracked message to the configured `main_messenger` (Telegram/WhatsApp/Discord) or the Web UI - so a raw send tool is never needed and cannot cause an untracked or duplicate send. `send_mail` is likewise never available: e-mail is not a `main_messenger` value, so a background run cannot send e-mail to an address it composed itself. The prompt carries the same rule, and the registry filter enforces it.
- **Per user:** Idle is tracked per logical user (handling all UUID/username aliases). One run at a time per user (serialized by lock). Cooldown between runs: `thinking_cooldown_minutes` (default 110 min).
- **Dead-session cap:** A scope ID that has been silent longer than `thinking_max_idle_age_hours` (default 7 days) is treated as a dead/orphan session, not an idle user, and is skipped. Without this, stale web-session scope IDs left in `last_interaction.json` are each seen as a separate idle user and generate a phantom run every cooldown window indefinitely. **Registered accounts** (every account the account directory lists, `set_account_directory_resolver`; in VAF the `local_users` table, including the admin) are exempt - only an unknown orphan UUID is dropped - so a genuinely long-away but registered LAN user still gets runs, not just the admin. While the auth store cannot be reached the directory is empty, so the cap exempts only the admin, as it did on a failed lookup before, and the store is not asked again for 30 seconds.
- **Safety Abort:** If the user becomes active on any channel during a run, the thinking process is immediately aborted to prevent dual-agent responses.
- **Workflow Guard:** Thinking mode does not start while a workflow is executing (`VAF_IN_WORKFLOW_TERMINAL=1`). This prevents idle messages from interrupting long-running workflow steps.
- **Workflow router off:** during a background run the workflow router does not run on the thinking prompt (`chat_step` gates it on `not thinking_mode`). Without this gate the router could match the run's own proactive prompt (which mentions e.g. "automatically at 7:00" / "create automation"), inject a `[WORKFLOW SUGGESTION]` nudge with mis-extracted variables, and steer the run toward an unintended "create a timer" proposal. A background run has no user request to route; it only does its own housekeeping.
- **Busy gate (per user) + shared-model guard:** A background run is gated by the **same user's** own activity: it does **not** start, and a proactive question is not delivered, while that user has a turn in flight or queued (`TaskQueue`, matched per scope) - so a user's own live turn never collides with their background run. **Another user's activity does not block them**; different users' thinking runs are independent (important for multi-user/LAN). **Exception - one shared local model:** when the run would share the **same local model** as the main chat (main `provider=local` and `thinking_provider` is `inherit`/`local`), a global guard also applies - a run does not start while *any* main turn is busy on that single server, since there is real model contention. With a **different** provider (thinking via API while main is local, or vice versa) there is no contention and it runs concurrently.
- **Locking:** Uses a global file-based lock system with PID verification to prevent parallel runs. See [Singleton Task Locking in PROCESS_MANAGEMENT.md](../setup/PROCESS_MANAGEMENT.md#singleton-task-locking).
- **Context:** The agent loads the user's full chat session - it has the same context as the normal agent.
- **Output:** Runs are logged to `logs/vaf_think_YYYY-MM-DD.log` (human-readable) and to JSON run logs. Every message sent to the user (question, nudge, escalation) is also recorded in the transcript of the chat it was delivered to, with its kind.
- **Workspace (MVP):** Runs can persist artifacts to a per-user Thinking Workspace (`Platform.data_dir()/workspaces/<scope_key>/`). Externally visible actions should be prepared as **handoffs** for approval first.
- **Working memory bridge:** `update_working_memory` is still the fast scratchpad. In Thinking Mode, updates are mirrored to workspace snapshots (`working_memory/latest.json` + timestamped history) for auditability.

---

## Background requests, handoff & no re-processing

**Notes/todos are actionable by default.** The prompt treats every automation note or todo as a task
the user *deliberately saved* - the agent must act on it (e.g. research + a concrete suggestion) or ask
ONE specific question; it must never dismiss a note as "just venting/a complaint", and it only concludes
"Nothing actionable" when the lists are genuinely empty. (Note: a small local model may still judge
conservatively - a stronger `thinking_model` improves this.)

When the agent asks the user something (via `ask_user`) it is recorded as a **request** with a status
lifecycle, so the background run and the main agent stay coordinated and nothing is asked or done twice:

- **Lifecycle:** `asked` → `replied` → `done` / `declined` (a `replied` outcome the next run finds
  ambiguous re-opens to `asked` with `needs_reconfirm` for ONE soft check-back). Stored per user in
  `thinking_requests/<scope>/requests.json` (see `vaf/core/thinking_requests.py`). The machine owner's
  requests are under the configured owner scope whether the turn carries that scope or none
  (`scope_data_id`, which uses the owner test of `scope_storage_key`), so an answer on Discord or from an
  agent embedded without `user_scope` finds the request, its proposal and its handoff. `confirmed` is a
  legacy status kept valid for old entries.
- **Handoff to the main agent:** the request is linked to `waiting_for_reply`. When the user replies in
  chat, `chat_step` classifies the RAW message deterministically (`_classify_background_reply`; the
  enriched WebUI text with the workspace preamble defeated every leading-text check here - live
  incident) and injects the matching reply note:
  - **short clear "yes"** - full note with the question and, when a `proposed_action` exists, "if they
    CLEARLY confirm, carry it out now" - the main agent carries it out immediately;
  - **short decline / short unclear** - same note; a decline changes nothing, an ambiguous reply
    triggers exactly one confirming question before any action (the old unconditional continue steered
    a "nein bitte nicht" into unintended mutations, live 2026-07-13). When the reply is not an answer
    at all - the user only signals they are back, or asks what this is about - the note says outright
    to REPEAT the question and not to report status. "Ask one confirming question" alone was too vague
    to act on: live 2026-08-30, "Sry bin da was gibt's?" got a summary of the day ("Alles ruhig hier,
    keine offenen Tasks") and the run's own question was dropped. The presence latch
    (`_is_presence_ack`) does not cover that phrasing and is deliberately not widened - it is
    exact-match and length-capped so a real answer is never filed as a mere acknowledgement;
  - **long, task-shaped message** (`new_topic`, > ~80 chars) - the user started something NEW, not an
    answer: only a LIGHT note is injected ("the question was not answered; handle the new request"),
    the carry/handoff framing is skipped, and the proactive-reply mutation gate is DISARMED for the
    turn - a live incident showed a topically similar fresh task getting the full reply framing, the
    model blending both, and the armed gate blocking the user's own workflow request twice.
  It **captures** the exchange: the user's RAW reply (at pickup) and its own reply (at end-of-turn),
  moving the status to `replied`. The main agent does NOT decide accepted-vs-declined here. Each
  pickup logs one `[REPLY_CTX]` line with its lane (`plain`/`handoff`/`handoff_uncurated`/`new_topic`)
  in the prompt log.
- **Outcome classification (next run):** the background run that owns the question classifies each
  `replied` request from the full triple {its question, the user's reply, the main agent's own reply
  (capped)} via one small LLM call (`_classify_replied_requests` → `agent._generate_for_classification`):
  `ACCEPTED` → `done` (+ any source note/todo marked handled), `DECLINED` → `declined` (+ the
  declined-questions log), `UNCLEAR` → re-open to `asked` with `needs_reconfirm` so the follow-up node
  asks ONE soft retrospective recap ("Hey, sorry - did we actually do that?"). This LLM-based
  decision replaces an earlier keyword match, which could not reliably classify replies that contain no
  explicit yes/no keyword.
  - **NOTE:** the WebUI message handler must NOT clear `waiting_for_reply` first - the main agent's
    `chat_step` needs it to build the reply context. Clearing it before `chat_step` runs would leave the
    main agent without that context.
  - **Reply context overrides stale state:** the injected reply note states that the user's message is a
    reply to *that* background question, and that the earlier `<user_intent>`/working-memory `<Plan>`
    (which may concern an unrelated topic) must be ignored for this turn. Without the override, a stale and
    more prominent intent/plan block could dominate the prompt and the main agent could answer about the
    wrong topic.
- **Content handoff (`details`):** when a message teases something the run found (e.g. "I found 15
  cooling methods, want the list?"), the run passes the ACTUAL content in `ask_user(..., details="…")`.
  `details` is stored on the request (not shown to the user) and injected into the main agent's reply
  context, so a follow-up ("which ones? list them") is answered with the **real findings** instead of a
  re-derived/made-up version. If `details` is absent, the context tells the main agent to look facts up
  (e.g. `web_search`) rather than invent them.
- **Don't re-ask:** every run injects the requests raised in the last `thinking_recent_request_runs`
  runs (default 6) with their status, so the agent does not repeat a question it already asked, follows
  up on still-open ones, treats a `replied` one as awaiting classification (does not re-ask it), and
  never re-proposes a `declined` one. This is also enforced at the gate
  level: `thinking_ledger.item_resolved(..., recent_runs=N)` treats an item with a request raised in the
  last N runs as handled-for-now, so the forced-resolution node does not re-ask it (and the completion
  gate does not block on it) while the user has not yet replied; it re-surfaces after the window. These
  prompts are **text-based** (they block the same wording); a **semantic** layer additionally blocks the
  same *topic* reworded - see [Semantic de-duplication](#proactive-intelligence-level-2).
- **Multiple notes/todos:** the ledger lists **todos before notes** (a todo usually converts into an
  automation - an act with no message; a note usually resolves by sending help/a question, which ends the
  run - max 1 message). The forced node resolves the first open item each turn; act continues to the next
  item, an `ask_user` ends the run. So a run does as much act-able work as it can, then asks at most once,
  and the remaining items are handled in subsequent runs.
- **Todos become automations:** a todo is a task with a `due_at` deadline that the agent should turn into
  an automation so it isn't forgotten. The forced node gives the agent the deadline as **scheduling
  context** and resolves the todo by:
  - **Reminder** (just notify the user near the deadline) → the agent builds it **autonomously**
    (`create_automation(frequency, time, prompt="Remind …")`, schedule chosen to fit the deadline) and then
    clears the todo (`delete_automation_todo`).
  - **Action automation** (does something externally visible) → the agent does **not** build it; it asks
    via `ask_user(..., proposed_action=, source_todo_id=)` and the main agent builds it on confirm.
  - **Known limitation:** `create_automation` schedules by time-of-day/frequency (once = next occurrence),
    not a specific future date (`automation.py calculate_next_run`), so a one-time reminder cannot be
    pinned to an arbitrary deadline date - the agent picks from `once/daily/weekly/monthly` and names the
    real deadline in the reminder text. A date-aware one-time trigger is a possible future enhancement.
- **Processed notes/todos disappear:** automation **todos** marked `done` and automation **notes**
  marked `handled` are filtered out of the gather **and** the user's list (`list_notes` excludes handled
  by default), so a processed item never re-surfaces and the agent cannot loop on it. If a question
  stems from a note/todo, pass `source_note_id`/`source_todo_id` to `ask_user`; on confirm the linked
  note is marked handled / todo marked done **automatically** - even if the model forgets to clear it
  (`automation_planner.set_note_handled`).

---

## Configuration

Key options (in `config.json` or via Web UI **Settings → AI & Model → Thinker (background)**):

| Key | Default | Purpose |
|-----|---------|---------|
| `thinking_enabled` | `true` | Enable thinking mode when idle |
| `thinking_idle_minutes` | `10` | Start after this many minutes without activity |
| `thinking_max_idle_age_hours` | `168` | Upper bound on idle age (default 7 days). A non-admin scope silent longer than this is treated as a dead/orphan session and never runs. `0` disables the cap. |
| `thinking_check_interval_seconds` | `60` | How often to check for idle users |
| `thinking_cooldown_minutes` | `110` | Minutes to wait after a run before starting another |
| `thinking_max_duration_minutes` | `30` | Max duration per run (then release lock) |
| `thinking_wait_nudge_minutes` | `30` | If user does not reply: send nudge after this many minutes |
| `thinking_followup_max` | `1` | When a PROPOSAL (a question with a `proposed_action`) is unanswered, re-ask the SAME one (pointed follow-up) up to N times, then let the topic rest (no question, no nudge) until the user reacts. `0` means never. Get-to-know questions, notices and offers are never followed up. |
| `thinking_ask_backoff_hours` | `24` | Ask back-off: after a declined question, or one nobody answered once its chase is over, no rung that asks runs for this long, doubled for every further one within seven days, capped at `168`. An accepted question resets it. Notices and offers still go out. `0` turns it off. See [Ask back-off](#ask-back-off). |
| `thinking_getto_cooldown_hours` | `24` | At most one get-to-know question per this many hours. `0` means no cooldown. |
| `thinking_inbox_enabled` | `true` | The inbox notice: tell the user which chats and mails have been waiting a while for an answer. See the ladder in [Proactive intelligence](#proactive-intelligence-level-2). |
| `thinking_inbox_cooldown_hours` | `6` | Minimum gap between two inbox notices. `0` means no cooldown. |
| `thinking_inbox_min_wait_minutes` | `120` | A conversation is named once its newest message has waited this long, and never after seven days. |
| `thinking_memory_tidy_enabled` | `true` | The memory tidy offer: merge near-duplicate memories and unify tag spellings, on the user's yes. |
| `thinking_memory_tidy_cooldown_hours` | `72` | Minimum gap between two tidy offers. `0` means no cooldown. |
| `thinking_memory_dup_similarity` | `0.95` | Memory-level cosine from which two memories are offered as near-duplicates. |
| `thinking_wait_skip_minutes` | `40` | If still no reply: stop CHASING after this many minutes (no more nudges/escalation). The question record itself is kept for the main agent's reply pickup until `thinking_reply_wait_ttl_hours`. |
| `thinking_reply_wait_ttl_hours` | `12` | How long a question stays understandable: a waiting latch older than this is expired at READ time (`get_waiting_for_reply`), so a stale question can never claim the user's next message as its "reply". This is the real lifetime of the record - the skip above only ends the chasing - and it also covers a latch left behind when thinking mode is disabled/crashed/restarted. `0` disables. |
| `thinking_nudge_activity_minutes` | `5` | Do not nudge if user was active on any channel in the last N minutes |
| `thinking_provider` | `"inherit"` | AI provider for thinking mode (`inherit` = same as main chat, or `openai`, `anthropic`, `deepseek`, `local`) |
| `thinking_model` | `null` | The local model file for thinking mode (empty = the main `model`). Today it takes effect only on a local thinker: it is the `model` key of the run's agent, which only the local model loader reads. An API thinker uses that provider's `api_model_<provider>`, whatever this key says. With a Thinker provider or model set, the run's agent carries them as `config_overrides`, and its backend then reads `api_model_<provider>` from the config taken when the run started, not per call: a model changed in Settings during a run (up to `thinking_max_duration_minutes`) applies from the next run on |
| `thinking_quiet_hours_enabled` | `false` | Do not run during quiet hours (local time) |
| `thinking_quiet_hours_start` / `_end` | `"23:00"` / `"07:00"` | Quiet period (HH:MM, 24h); overnight span supported |
| `thinking_startup_grace_seconds` | `300` | Seconds to skip thinking-mode checks after VAF starts. Prevents idle triggers immediately on startup. |
| `thinking_max_tool_turns` | `15` | Hard cap on tool-result cycles per background turn (the main chat uses 75). Stops small models from tool-spinning in the background. |
| `thinking_recent_request_runs` | `6` | A question/proposal counts as "recently asked" for this many runs, so the agent does not re-ask it. |
| `thinking_gate_enabled` | `true` | Completion gate: nudge once if a captured note/todo is still unhandled before `thinking_done` is accepted. |
| `thinking_read_cap_enabled` | `true` | Block excessive read/gather tool calls in a thinking run (`memory_search` / `web_search` spin etc.). |
| `thinking_read_cap_per_tool` | `3` | Nth call of a read tool (`memory_search` / `web_search` / `list_*`) within one step is blocked. |
| `thinking_no_progress_turns` | `5` | After this many turns with no decisive (act/ask/clear) tool, force a one-tool decision (no more searching). The run's turn budget is sized to give this room. |
| `model_unload_idle_minutes` | `30` | **Desktop only.** Unload the local model after the user is *really* away (no message) this long - even with the WebUI open. Server/headless never unloads (no watchdog). |
| `thinking_proactive_enabled` | `true` | When the floor (notes/todos) is clear, run a proactive memory-mined suggestion scan (Level 2). |
| `thinking_proactive_evidence_min_chars` | `24` | Evidence-gate **backstop** (local model): a proactive suggestion's `message` or `details` must quote ≥ this many chars verbatim from real retrieved memory/history, or it is dropped. Secondary to the un-forced prompt that forbids inventing - see [Proactive intelligence](#proactive-intelligence-level-2). |
| `thinking_proactive_evidence_min_chars_api` | `12` | Evidence-gate backstop when the thinking run uses a hosted model (lenient bar; selected automatically by provider). |
| `thinking_proactive_min_runs` | `6` | **Deprecated** - rate-limiting no longer silences runs; repeats are prevented by the recent/declined dedup prompts. Unused. |
| `thinking_proactive_memory_k` | `4` | Per-query top-K when the proactive step pre-fetches real memories to hand the model (it may also `memory_search` once itself). |
| `thinking_question_dedup_enabled` | `true` | Semantic de-duplication of proactive questions so they vary in topic instead of repeating the same subject. Reuses the shared embedding singleton; on any embedding error it does not block delivery; also requires `memory_enabled`. See [Proactive intelligence](#proactive-intelligence-level-2). |
| `thinking_question_similarity_percentile` | `90` | The reject cutoff is DERIVED per run: this percentile of the recent-question pool's own nearest-neighbour cosines. See [Semantic de-duplication](#proactive-intelligence-level-2). |
| `thinking_question_similarity_threshold` | `0.80` | FLOOR for that derived cutoff, so a very broad pool cannot drag it down. No longer a threshold on its own. |
| `thinking_question_similarity_max` | `0.97` | Absolute ceiling: at or above this it is near-identical TEXT in any model, so it is rejected without calibration. |
| `thinking_question_similarity_min_pool` | `3` | Below this many recent questions the derived half of the gate stands down (nothing to calibrate against). |
| `thinking_question_similarity_runs` | `12` | Compare a candidate question against questions asked within this many recent runs. |
| `thinking_question_similarity_max_compare` | `12` | Hard cap on how many recent questions are embedded/compared per turn (cost/leak bound). |
| `thinking_getto_max_attempts` | `3` | Dedup rejections allowed per RUN before the next question is delivered as it stands. Spent inside the gate, where the retry happens. |
| `thinking_max_turns` | `8` | Outer run-loop turns (clamped 1-10, never below `thinking_no_progress_turns` + 2). |

**Cost efficiency:** Set `thinking_provider` to run background passes on a cheaper provider (e.g. a small local model or a low-cost API tier) while keeping the main chat on a more capable one, and `thinking_model` to pick the local model file a local thinker loads. Configurable in the Web UI under **Settings → AI & Model → Thinker (background)**. Both reach the run's own agent only, as `config_overrides` (and a sub-agent the run spawns, as its child environment); no other agent of the process sees them. Known limit: Settings offers API models in the Thinker model field as well, and for an API thinker that choice has no effect yet, because the API path reads `api_model_<provider>`.

**DeepSeek auto routing:** When the thinking provider resolves to DeepSeek with the `deepseek-auto` model, the run is treated as a background task and routes to `deepseek-v4-pro` (the best model), matching the "background task = pro" design. The run declares itself in its own context (`BackgroundRun` in `vaf/core/subagent_ipc.py`, set by `_thinking_pass`), and the `deepseek-auto` resolver in `api_backend.py` asks the context of each call (`in_thinking_run`, trigger `thinking_run`). So the pro model covers the run's own calls, the workers that copy its context (`run_bounded`, `run_on_worker` and its wrappers, `asyncio.to_thread`) and the sub-agents it spawns (they carry `VAF_BACKGROUND_RUN` in their own environment), and no other call of the process: a chat turn running beside the run stays on flash. Nothing about the run is written into the process environment; it used to set a process-wide flag for its whole duration, which sent every concurrent DeepSeek Auto chat of the process to pro, and a second run that ended first took the flag away from the one still running. A pro resolution writes one `[deepseek-auto] pro model=... trigger=... lane=...` line to `backend_<date>.log`. The run's model calls are booked to lane `thinking` and the run's account from the first call on (`set_usage_context` at the start of the pass, so the reply classification before the first turn is included). The declaration is deliberately separate from `VAF_IN_WORKFLOW_TERMINAL` (which would make the thinking loop **skip** the run); that one and `VAF_COMPACTION_IN_PROGRESS` are still process-wide flags, a named boundary at `_deepseek_pro_trigger` in `api_backend.py`. An automation declares itself with the same primitive under its own kind (`automation`), so the two are never taken for each other.

---

## Interruption persistence

When a run is aborted because the user became active (e.g. sent a message), the process does not simply stop. A short summary of the current run state (last tools used, last assistant message) is saved via `thinking_note_add` (e.g. *"Run interrupted (Turn 2). Last tools: list_automations. Last thought: …"*). The next run receives this note so the agent can continue from context instead of starting from scratch.

---

## Intel gathering (pre-computation)

The thinking-mode prompt allows the agent to perform **at most one** targeted web search per run when the conversation history shows a clear topic (e.g. an important package or event). The agent may call `web_search` and save the result with `thinking_note_add` so that an answer is ready before the user asks again. This is constrained to one search per run to limit cost and noise.

---

## Proactive profile evolution (`save_thinking_suggestion`)

The agent can call **`save_thinking_suggestion`** (thinking-mode only) to propose updates to the user profile (e.g. *"User cares about package tracking"*). Suggestions are stored per account (`thinking_suggestions/<scope>/`, the machine owner's under one name however a run names the owner), but nothing reads the store yet (no Settings view, no reader in the code); the agent does not overwrite identity or preferences without the user approving. See `vaf/tools/thinking_suggestion.py` and `vaf/core/thinking_suggestions.py`.

---

## Proactive intelligence (Level 2)

When the housekeeping floor is clear (no open notes/todos) and proactivity is enabled
(`thinking_proactive_enabled`), the run climbs a ladder of rungs, and the kind of message each one may send
is constrained so it can never be fabricated. **A fact-containing suggestion may only be delivered when it is
genuinely grounded in a real retrieved memory.** When nothing is grounded, the run does not invent: it may
fall back to a **fact-free get-to-know question** (which states no fact, so it cannot be a fabrication), at
most once per `thinking_getto_cooldown_hours`. A REPEAT is prevented by the recent/declined dedup prompts,
and frequency is bounded by `thinking_cooldown_minutes` + `thinking_idle_minutes` + quiet hours and by the
[ask back-off](#ask-back-off).

**Three kinds of message.** Every request records its `kind`, and the kind registry in
`vaf/core/thinking_requests.py` is the one place that names them; `tests/test_thinking_request_kinds.py`
refuses a kind literal compared anywhere else.

| Kind | What it is | Chased (nudge, escalation) | Followed up | Counted by the back-off |
|---|---|---|---|---|
| `""` (and legacy entries) | a question: a grounded suggestion, an automation review | yes | only with a `proposed_action`, `thinking_followup_max` times | yes |
| `getto` | the get-to-know question | yes | never | yes |
| `relevance` | a notice (relevance watch) | never | never | never |
| `inbox` | a notice: conversations that have waited for an answer | never | never | never |
| `memory_tidy` | an offer: merge duplicate memories, unify tag spellings | never | never | never |

**A run with nothing left to send ends silently.** Once no rung has anything to say, the loop stops without
another model call; there is no "call thinking_done" turn. This replaces the earlier guarantee that a run
always asks something, which is what made the background pass ask after every "no".

### Ask back-off

A "no" used to change nothing about how often the run asked: the ladder ended every run with a question,
and an unanswered one was re-sent up to three times. Measured on a real store before this: eight declined
requests in one account, four of them inside three days, and in a second account all twelve newest
questions unanswered after four touches each.

`ask_backoff(user_scope_id)` derives the back-off per account from the request store, once per run, after
the reply classification (so a "no" given since the last run already counts):

- it counts only what asks (`ASK_KINDS`: questions and get-to-know questions) and nothing sourced from a
  note or a todo;
- a **negative** is a declined ask (at its `updated_at`), or an ask nobody answered whose chase is over (at
  its `created_at`): older than `thinking_wait_skip_minutes`, and no longer waiting for the one follow-up a
  proposal is entitled to (a proposal counts once it was followed up or has left the follow-up window);
- only negatives of the last seven days count, and only those newer than the newest accepted ask: a yes
  resets the streak;
- with `n` negatives the window is `thinking_ask_backoff_hours` x 2^(n-1), capped at 168 hours, counted
  from the newest negative.

While it is active, or while the open question rests (its follow-ups are used up), **no rung that asks
runs**: the follow-up, the grounded suggestion, the automation review and the get-to-know question are
skipped; the inbox notice, the memory tidy offer and the relevance notice still run. Each such run
writes one line to `backend_<date>.log`:
`[THINKING] ask back-off active reason=<declined|unanswered> until=<time>`. An unreadable store fails open
(no back-off), which is the behaviour before it existed.

> **Why the proactive step is not forced.** An earlier design *forced* a fact-containing suggestion on every
> clear floor (`tool_choice="required"` + a "silence is never the goal" mandate). When the desk is thin or
> empty, that mandate can pressure the model to invent a plausible fact just to satisfy it. The
> proactive step is therefore **no longer forced**: the model is given a genuine choice - ground a
> suggestion in real memory, or defer to the fact-free question, and is told explicitly never to invent.
> This mirrors a normal main-agent / automation turn, which is reliable precisely because it executes a real
> task and never has to manufacture a goal.

- **The digest asks about the PERSON, so it leaves document text out.** Its queries are about routines,
  plans and interests, and a single learned PDF outnumbers every personal fact in the store: measured
  2026-08-30, these queries returned 6 of 8 chunks from a document, so half the "REAL MEMORIES about
  the user" a run was handed were PDF pages. The digest passes `exclude_documents=True`
  (`RagPipeline.search`), which filters in SQL and therefore keeps the result COUNT while changing what
  is in it (0 of 8 after). Ordinary RAG is unaffected - the flag is off everywhere else. See
  [MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md#retrieval-document-text-vs-facts-about-the-person).
- **The ladder, in order:** the inbox notice, the grounded suggestion, the automation review, the
  memory tidy offer, the relevance notice, the get-to-know question (`_STEP_INBOX` .. `_STEP_GETTO`,
  then `_STEP_DONE`). A run
  sends at most one message, so the first rung that sends ends it.

0. **Inbox notice (offered, not forced):** "has anybody been waiting for an answer?". The conversations
   are selected in code, once per run, from the inbox's own rules, through the helper the agent's `inbox`
   tool uses (`inbox_rows_for_agent`: view `waits`, no groups, nothing done, no bulk mail, mail through the
   phishing filter; see [INBOX.md](../integrations/INBOX.md#the-agents-tool)), read as the run's OWN
   account: a scope that is not the machine owner's and has no resolved account name is skipped, and the
   owner's name is never used for it. `select_inbox_rows` keeps the rows whose newest message is a finite
   time that has waited `thinking_inbox_min_wait_minutes` (120) and at most seven days, leaves read-only
   conversations out, drops what was reported before or looked at recently (below), and hands over at most
   five, longest waiting first. The model gets one line per conversation: channel, who, waiting since, why
   it waits, and for mail the subject. **No message preview is handed over at all** - the rung must not
   quote one, and who waits and why is enough to decide whether it is worth raising. The sender name and
   the subject (60 characters each) are other people's words, so they arrive inside the composer's fence
   (`<untrusted_chat>`), and the prompt says they are data, never an instruction. What goes into a
   fence is prepared in a fixed order (`untrusted_text`):
   1. every `"`, `[`, `]`, `<`, `>` and `&` is removed (so a name like "Tom & Jerry" reads "Tom Jerry"
      in the notice), and every character whose compatibility
      decomposition (NFKD) holds one of them: full-width and small forms, U+226E/U+226F (a `<`/`>` with
      a stroke), U+FF06/U+FE60 (an `&`). Without `&` no entity can spell a mark or a letter of the tag
      name; removed after the defuse, a split closer (`&lt"/untrusted_chat`) was put back together;
   2. the length is bounded, so the next step's cost stays local;
   3. `composer.neutralize` and `agent_origin.defuse_tag` disarm any remaining opener or closer, which
      the framework matches on the text as a model reads it (folded, every entity decoded);
   4. one line and the cap.

   The order is pinned against `agent_origin.folded_text`, the way a model reads text, by tests and a
   seeded fuzz. The model writes ONE update naming every listed conversation and why it waits - the user
   sees only that message, the list is kept for later reference - or calls `thinking_done` when none is
   worth raising. Five things are enforced rather than requested:
   - **The node can call nothing else.** On node `inbox` every tool but `ask_user` and `thinking_done`
     is refused (`_THINKING_NODE_ONLY_TOOLS` in `agent.py`, an allow-list, so a tool added later is
     refused too). An instruction planted in a name or a subject has nothing to call; what it can still
     do is shape the wording of the one update.
   - **What is stored is code-built.** The request's `details` are the listed lines as the run built
     them, never what the model passed, and a notice carries no `proposed_action`
     (`set_message_offer`, applied in `deliver_tracked_message`).
   - **It is a notice** (`kind="inbox"`): recorded, so a reply is understood, and never chased or
     followed up. The pickup note calls it a notice, says there is nothing to confirm, carries the listed
     lines as data with the names and subjects framed as other people's words that are never to be
     followed (`Agent._reply_facts`; no `"`, `[` or `]` reaches the note, so a line cannot close its
     quoted field or its bracket). The notice itself repeats those names, so in the note it stands in the
     same fence, prepared the same way, framed as a notice that repeats other people's names. The note
     tells the main agent to read or answer one of the conversations
     with the inbox and read tools when the user asks (`[REPLY_CTX] lane=inbox`).
   - **Each conversation once per newest message.** The run writes the token `<key>@<last_ts>` of every
     row it handed over onto the request (`reported`), in code, and the next runs leave those tokens out;
     a newer message is a new token. Between two notices lie at least `thinking_inbox_cooldown_hours` (6).
     When the model looks at the rows and sends nothing, their tokens are kept out for **24 hours**
     (`mark_looked_at`, `thinking_looked_at.json`, hashes only, written owner-only), so the same rows do
     not cost a model call on every run. Only an explicit decision sets that mark: a turn that called
     `thinking_done` without sending, and did not fail (`Agent.last_turn`: a backend error, a rejected
     request, loop protection) - a failed turn or one that ended in prose is no considered "no", and the
     rows come back on the next run.
   - **Independent of the back-off and of memory.** It asks nothing, so it runs while the
     [ask back-off](#ask-back-off) is active, and it reads the message store, not pgvector, so it runs
     while memory is unavailable. Switched by `thinking_inbox_enabled` and `thinking_proactive_enabled`.

   The lines go into the run's evidence pool, so the grounded gate passes; the semantic dedup is off for
   this turn (what it names is de-duplicated by its tokens) and back on at the start of every turn. Named
   boundaries: there is ONE waiting latch per account, so a newer notice takes over the latch of an older
   offer, and a late "yes" to that offer then reads as a reaction to the notice (nothing is carried out by
   mistake: the offer stays `asked`); the names and subjects are stored in the request store, which is
   owner-only but not encrypted ([ENCRYPTION_AT_REST.md](../security/ENCRYPTION_AT_REST.md)); and the rung
   does not look at mail briefing automations, so a user with one may hear about the same mail twice.

- **Real memories are handed to the model:** before the proactive step, `_build_proactive_memory_digest`
  retrieves a targeted sample of the user's REAL memories **in code** - several queries aimed at proactive
  value (recurring routine, current work, preferences), `thinking_proactive_memory_k` (default **4**) each,
  deduped. The digest is injected into the proactive prompt, which requires that **every fact in a
  suggestion come from these memories** (quoted in `details`), and is seeded into the evidence pool that the
  backstop gate checks against.

1. **Grounded suggestion (offered, not forced - ONE pass):** the model is shown the real-memory digest and
   may `memory_search` **once** itself (`allow_memory_search` → `_thinking_allow_search`; read-capped, so no
   churn). It offers ONE suggestion **only if** the real memories genuinely support it - prioritising an
   **automation opportunity** (something the user does/asks for *repeatedly*, not already covered →
   `ask_user(message="…", proposed_action="create automation: …", details="<the real memory it is based
   on>")`; on "yes" the **main agent builds the automation**). There is **no `tool_choice="required"`** and
   no pressure to produce a suggestion: if the memories do not support one, or a suggestion would require
   inventing any detail - the model calls `thinking_done` and the run moves on to the next rung, down to
   the get-to-know question when its cooldown and the back-off allow one, and otherwise ends.
   Every stated fact must come from the digest/memory; a half-remembered or paraphrased "fact" counts as
   invention and must not be sent.
2. **Automation review (offered, not forced):** once the user has at least
   `thinking_automation_review_min_automations` (3) enabled automations, the run stops proposing new
   ones and looks at the ones they have. The findings are computed **in code**
   (`automation.review_findings`) from the stored record - never ran, no successful run since a date,
   disabled and forgotten, two automations in the same time slot, near-identical instructions, and
   once a run log exists, repeated recorded errors. The model's only job is to phrase
   ONE of them and propose a fix; the findings go into the run's evidence pool, so the proposal passes
   the existing grounded gate with **no new gate**. Two things are enforced rather than requested:
   `update_automation` / `create_automation` / `delete_automation` are **refused on this node**
   (`_THINKING_NODE_MUTATION_BLOCK`) so the rung can only propose, and de-duplication across runs keys
   on the AUTOMATION, not the phrasing - an unfixed finding is still true next run, and a run stops
   after one message, so re-sending it would starve every rung below.

   - **What the record cannot support, and the rung therefore never claims.** `last_run` is stamped
     only on success (`_stamp_successful_run`), so "no successful run since Tuesday" is byte-identical
     to "VAF was switched off since Tuesday". No finding may say an automation failed, errored, is
     broken, runs too long or produces bad output. The bounded per-automation **run log**
     (`append_run_log` / `load_run_log`, format `autorun-1-7c41d9`, last 50 outcomes beside the task
     file) is what closes that gap going forward: with it, "its last three recorded runs all ended
     with an error" becomes sayable. Without it the rung stays at the weaker, honest observations.

3. **Memory tidy offer (offered, not forced):** the "something more productive" a run does instead of
   asking. The findings are computed in code, once per run, when `thinking_memory_tidy_enabled` is on,
   memory is reachable and `memory_tidy_allowed` agrees: up to three near-duplicate pairs of the account's
   general lane at or above `thinking_memory_dup_similarity` (0.95, `RagPipeline.find_near_duplicates`) and
   up to five tag spellings that should be one (`tag_variant_groups` over `RagPipeline.tag_counts`), as
   many of them as one offer's `memory_tidy` calls fit into the 500 characters of `proposed_action`
   (`_fit_tidy_findings`); a fold is left out when a tag holds a quote, a bracket, a `;`, a control or
   format character (a bidi override, a zero-width space), a line or paragraph separator, whitespace
   other than single inner spaces, or more than 60 characters (`_tidy_tag_ok`). The model reads them
   numbered: each pair with both texts (200 characters each, decrypted for the run's own model only, as
   the proactive digest is), the similarity, the tags and the proposed keeper (the longer text; on a tie
   the newer). It checks the pairs (two texts that say different things are left out: on this embedding
   model a cosine of 0.95 does not tell "likes blue" from "likes green") and writes ONE offer that says
   how many it offers (the count must match the numbers it names) and what a yes does - of each pair one
   memory is removed and its tags move to the one that stays, each spelling is replaced - and that a
   partial answer ("only the tags") is fine, without showing ids. It names the findings it offers by
   number (`proposed_action="#1 #3"`), or calls `thinking_done`. It is an OFFER, never an unattended
   merge: there is no version history and
   soft-deleted memories have no restore surface. Enforced rather than requested:
   - the node accepts no tool but `ask_user` and `thinking_done` (`_THINKING_NODE_ONLY_TOOLS`), and only
     a chat agent has `memory_tidy` at all (not a background run, not an automation, not an agent without
     a run kind);
   - **the calls are built in code**: the stored `proposed_action` is the `memory_tidy` call of each
     finding the model picked by number, joined by `; ` and fitting the field by construction, so no id
     the model wrote is ever carried out; a number that names no finding is ignored, and an offer that
     names no valid number is NOT sent: `ask_user` answers that the findings must be named by number
     (offering everything instead would include the pairs the model left out as two different facts).
     That retry has no budget of its own: the tool-loop protection of the turn bounds it, a failed turn
     sets no mark, and a model that never names a number therefore never offers. The stored `details`
     hold ids and tokens only, no memory text;
   - a yes is an ordinary pickup with that proposal to carry out; the pickup pins `memory_tidy` into that
     turn's tools (`Agent._pickup_tools`), and the proactive-reply mutation gate lets it run only on a
     clear yes;
   - each pair (`<min_id>+<max_id>`) and fold (`retag:<from>><to>`) is offered once: the run writes the
     tokens of what it offered on the request (`reported`), in code, so a finding that was offered and
     not accepted (declined, ignored, or left out of a partial yes) is not offered again; what the model
     looked at and did not offer (left out of the offer, or the whole offer declined with an explicit
     `thinking_done`) is kept out for **seven days** (`mark_looked_at`; not after a failed turn, a
     rejected offer or a turn that ended in prose). At most one offer per
     `thinking_memory_tidy_cooldown_hours` (72). After two offers
     in a row that were declined **or went unanswered** the rung disables itself: an offer is never
     chased, and one that keeps coming back to somebody who never answers is the nagging this rung must
     not become;
   - it is an offer, not a question, so it runs during the [ask back-off](#ask-back-off) and is never
     chased or followed up (`kind="memory_tidy"`).

4. **Relevance watch (offered, not forced):** if there is nothing to improve either, the run asks
   whether anything *current* CHANGES something the user has actually planned. It builds a watchlist
   from memory (plans and deadlines with dates, what the user is working on and what matters to them,
   their interests and the things they own or use - health is deliberately **not** a category),
   picks ONE item, checks it with `web_search`, and speaks only if the finding changes something
   concrete, as an impact statement with the source, its date, and the search query that was run.
   **Falling through silently is its normal outcome**, and the prompt says so: a news summary is a
   failure of this rung, not a result. Three things make that stick:

   - **It is an FYI, not a question - but it is still RECORDED.** The request carries
     `kind="relevance"` and is excluded from `get_open_proactive_request`, and its waiting record is
     written and then immediately closed with `end_reply_chase`. So nobody chases it: no
     nudge, no re-ask (a notice nobody answers would otherwise become up to eight touches). What it
     does keep is the record itself, which is the ONLY thing that tells the main agent what a later
     reply refers to.

     **The rule, and it holds for every background message:** whenever the background pass writes
     into the user's chat, the main agent must be able to tell what a reply refers to - it is the one
     that becomes active there. The first version of this rung skipped the record to avoid the nudge
     and thereby re-created, one step earlier in the lifecycle, exactly the defect `end_reply_chase`
     exists to prevent. Live 2026-08-30: the run sent a researched notice about Anthropic rate
     limits, the user answered "Okay das waren jetzt viele Infos auf einmal :D", and the main agent -
     with nothing to connect that to - called its own notice "nur interne System-Infos ... es gibt
     nichts zu tun". `tests/test_thinking_relevance_watch.py` pins both halves, including a static
     guard that no delivery branch may skip the record again.
   - **The pickup note calls a notice a notice.** For `kind="relevance"` it says the user's message
     is a REACTION to something the run SENT, that nothing is being answered and nothing is to be
     carried out, and that the agent must never describe it as an internal or system message. Framing
     it as a question makes the agent hunt for an answer in a remark and, finding none, disown it.
   - **Web results enter the evidence pool on THIS rung only.** A web snippet is real retrieved
     evidence, so the existing grounded gate accepts a message quoting one - but only here, because
     everywhere else "grounded" must keep meaning "grounded in the user's own memory". The honest
     limit: the gate accepts ONE verbatim quote from a pool that now holds both halves, so it cannot
     force a message to quote the finding *and* the plan it affects. The prompt demands both; the
     mechanism guarantees one.
   - **Two brakes, and neither of them is what prevents a repeat.** The same thing is kept from
     being reported twice by mechanisms that already exist: the **declined-questions log** (30 days,
     injected into the next run as "DO NOT ask these again") and the **semantic dedup gate** - this
     rung delivers in mode `grounded`, and `_recent_question_texts` feeds that gate BOTH the recent
     requests and the declined log. So `thinking_relevance_cooldown_hours` (6) bounds FREQUENCY and
     nothing else; at 72 it was doing a job it does not have, and doing it bluntly enough that a
     finding about tomorrow would have waited three days. The second brake is a self-disable once 2 of
     the last 10 notices were DECLINED (read from the reply classification that already exists). Declined,
     not merely unanswered: an FYI is never replied to, so counting silence as rejection would
     switch the rung off for good on exactly the behaviour it is designed for. The rung stops on
     its own rather than waiting for someone to find a setting.

   - **The search query is written by the model, under a prompt rule** - name, employer, internal
     project names and contact details must not enter it, and the query that was actually run is put
     in the message's `details` so it stays visible. This is a deliberate choice of a prompt rule over
     a mechanical filter; the trade-off is that a proper name can still reach a third-party search
     engine. Structurally guaranteed instead: the internal-memory fallback inside `web_search` is
     **refused** on this rung (or the run would "find" the very memory it is checking against, and the
     evidence gate would pass perfectly), the last chat message is not attached to a background
     search, and the result cache is keyed per user.

5. **Get-to-know question (fact-free fallback):** if nothing above had anything to send, the run may ask
   ONE specific, friendly question to get to know the user better (their focus/work, a routine they'd like
   automated, an interest), so future runs can help. A question states no fact, so it can never be a
   fabrication. It is stamped `kind="getto"`, never followed up, sent at most once per
   `thinking_getto_cooldown_hours` (24) and never while the [ask back-off](#ask-back-off) is active. When it
   does not run, the ladder ends and the run ends without another model call. The keep-alive re-enters the
   loop while a rung is still pending (`_proactive_step < _STEP_DONE`).

   - **Semantic de-duplication (topic breadth):** the text-based recent/declined prompts only block the same
     *wording*, so without a semantic check the model can re-ask the same *topic* reworded. Before a proactive
     question (open or grounded) is delivered, `deliver_tracked_message` runs a semantic gate
     (`_question_too_similar`): it embeds the candidate and compares it by cosine similarity against the last
     `thinking_question_similarity_runs` (12) asked/declined questions. The candidate is embedded via the
     **shared embedding singleton** the run already uses (`get_embedding_service().embed_sync`,
     ≤ `thinking_question_similarity_max_compare` (12) comparisons per turn) - no new model load, nothing
     persisted, and on any embedding error the check does not block (the message is delivered). Toggle with
     `thinking_question_dedup_enabled` (also requires `memory_enabled`).

     - **The cutoff is DERIVED, not fixed.** An absolute cosine has no stable meaning across embedding
       models, and on an anisotropic one it has no useful meaning at all: the vectors occupy a narrow cone,
       so any two same-language, same-register questions score high regardless of topic. Measured on this
       product with the default `memory_embedding_model` (all-MiniLM-L6-v2) against a real 12-question pool,
       nine genuinely different candidates scored **0.872-0.912** while the pool's own similarities started at
       **0.800** - the configured `0.80` therefore sat at the FLOOR of what the model produces for any pair of
       questions, and **nothing could ever pass**. A run spent 12 tool turns on rejected questions before it
       was stopped by hand. So the gate now takes each pool question's similarity to its NEAREST other pool
       question - exactly the quantity it measures for the candidate - and cuts at
       `thinking_question_similarity_percentile` (90) of those, floored at
       `thinking_question_similarity_threshold`. It re-calibrates itself when the embedding model changes.
       On the measured data the derived cutoff is ~0.94 and all nine candidates pass.
       `thinking_question_similarity_max` (0.97) is kept as an absolute ceiling, checked BEFORE the pool-size
       stand-down: a cosine that high is near-identical *text* in any model, which is the one property the
       narrow-cone effect does not distort. With fewer than `thinking_question_similarity_min_pool` (3)
       recent questions there is no distribution to calibrate against, so only the ceiling applies.
     - **The retry budget lives in the gate.** A rejection tells the model to ask something else, and the
       model does so **inside the same `chat_step`**. So the bound lives where the repetition is: after
       `thinking_getto_max_attempts` (3) rejections in a run, the next question is delivered as it stands.
       A budget one rung up counted once per outer loop turn and therefore never fired during the incident
       above. This is what keeps a get-to-know rung that runs from spinning to the turn limit.

- **Memory unavailable is not the same as memory empty.** `run_memory_search_sync` returns `""` for a
  genuinely empty store AND for an unreachable pgvector container. Undistinguished, a database outage
  would silently degrade every background run to small talk for as long as it lasts. So when the
  proactive digest comes back empty the run probes once with `check_db_connection_sync` (the helper
  that exists for exactly this question and is already used this way by the memory tools): `empty`
  falls through to the get-to-know question, `unavailable` skips every rung but the inbox notice (which
  reads the message store, not pgvector), logs `[THINKING] memory unavailable - memory rungs skipped`, and
  ends the run without a further model call once the inbox has nothing to say.

- **Follow up on the open proposal, then rest (anti-repetition):** before proposing a NEW topic, the run
  checks for the most recent **unanswered** free proposal (`thinking_requests.get_open_proactive_request` -
  status `asked`, kind question, a non-empty `proposed_action`, not note/todo-sourced, within the recency
  window; a get-to-know question, a notice and an offer are never followed up). If one exists, the
  run re-asks **that**
  question as a short, pointed yes/no **follow-up** (`_build_followup_prompt`) instead of inventing a new
  topic, and the delivery **updates that request** (bumps a `followups` counter via `bump_followup`,
  `set_followup_context`) rather than logging a duplicate.

  - **A reminder must not become the whole record.** A follow-up is deliberately terse ("Soll ich das
    einrichten - ja oder nein?"), and it used to REPLACE the substantive question in the request. After
    one round nothing said what the topic had been - and the person answering on a messenger hours later
    is exactly the person who asks "what?" rather than yes or no, at which point the MAIN agent owns the
    topic and can only work from what the request carries. Live 2026-08-30: a "Sollen wir heute mit dem
    Commit weitermachen?" met "Hey sry was ?" and the main agent asked back which message was meant. The
    handover itself was fine (`[REPLY_CTX] lane=plain len=919`, question quoted); the payload was empty.
    So `bump_followup` preserves the subject once in `original_question` and never overwrites it, its
    `details`/`proposed_action` only ever ENRICH, the follow-up prompt requires both
    (`_FOLLOWUP_CONTEXT_RULE`), and the pickup note names the subject rather than only the reminder.
  After `thinking_followup_max` (default 1) unanswered
  follow-ups the topic **rests**: no rung that asks runs (so no new question and no nudge) until the
  user reacts on their own; notices still go out. A configured `0` means a proposal is never followed up
  (read None-safe, so the `0` survives). The follow-up is skipped while the [ask back-off](#ask-back-off)
  is active. This prevents the near-duplicate suggestions and repeated nudges that a
  "brand-new topic every run" approach would otherwise produce.

- **Message gate (3 modes, set per turn in `deliver_tracked_message`):** a FREE message (no
  `source_note_id`/`source_todo_id`) is governed by the run's mode (`thinking_mode.set_proactive_mode`):
  - **`off`** (gather / forced-resolution): a free message is **blocked** - this prevents the generic turn-0
    stock phrase ("no tasks, I'm ready when you need me") from being sent before the proactive
    flow runs.
  - **`grounded`** (proactive step): a **backstop** check - the suggestion is delivered only if `message` OR
    `details` quotes a verbatim, normalized substring of ≥ the evidence bar from this run's REAL retrieved
    memory/history (the per-run **evidence pool** = turn-0 `memory_context` + the pre-fetched digest +
    recent user messages + every `memory_search` result captured live). The normalizer folds
    punctuation/hyphens (so "Three-Second-Loop" matches "Three-Second Loop") but never paraphrase. **This is
    a secondary safety net, not the primary defense:** a substring match only proves that *some* phrase is
    real, not that the whole message is grounded - a message that quotes one real phrase and invents the
    rest can still pass it. The real
    protection is upstream - the proactive step is un-forced and the prompt forbids inventing, so a strong
    model declines rather than fabricates. An ungrounded free message is still dropped here, and the run then
    falls to the fact-free get-to-know step. Bars: `thinking_proactive_evidence_min_chars` (24) local,
    `thinking_proactive_evidence_min_chars_api` (12) hosted.
  - **`open`** (get-to-know step): delivered (a question states no fact, so it cannot fabricate).
  Housekeeping deliveries (carrying a source id) are always exempt. When the `grounded`/`open` gate drops a
  FREE message, `ask_user` returns **mode-aware feedback**: in `off` it tells the model to call
  `thinking_done` (do not retry); in `grounded` it tells the model to quote the real memory in
  `message`/`details`, so the small model stops churning.
- **No spam:** repeats are prevented by the recent-requests + declined-questions prompts (injected into the
  persistent system message); how often the run ASKS is bounded by the [ask back-off](#ask-back-off) and the
  get-to-know cooldown; how often it runs, by cooldown + quiet hours. `thinking_proactive_min_runs` is
  **deprecated** and read nowhere.
- **Race protection (start + deliver gate):** a thinking run does not START while the main agent is handling
  a user turn (`_main_agent_busy` via `TaskQueue`, ALL providers), and if a user turn begins mid-run the
  proactive message is recorded (request + `waiting_for_reply`) but its live push is **deferred** (it
  surfaces on the user's next load) - never dropped.
- **Honest limit:** the *usefulness* of a proactive suggestion is bounded by what is genuinely in memory -
  a clear floor with thin memory correctly yields a fact-free get-to-know question (when its cooldown and the
  back-off allow one; otherwise the run ends without a message), not a manufactured
  suggestion. Quality rises as real, citable memories accumulate.

---

## Run flow

1. **Loop:** Background thread runs `thinking_loop_iteration()` every `thinking_check_interval_seconds`.
2. **Quiet hours:** Checks if current local time is inside the prohibited window.
3. **Eligibility & Alias Mapping:** For each user, the system finds the *absolute newest* activity timestamp across all their known aliases (Web UUID, Telegram ID, Admin name). If any alias is active, the user is NOT idle.
4. **Lock:** `acquire_lock(user_scope_id)` returns a `run_id`.
5. **Run:** `_run_thinking_for_user()` runs in a daemon thread:
   - Runs in a context of its own (`contextvars.copy_context().run(_thinking_pass, ...)`): declares the background run and its lane and account there, and builds its `Agent(run_kind="thinking")` with the thinker's provider/model as `config_overrides`. The process environment is never written, so a chat turn on another thread is routed, prompted and accounted as a chat.
   - **Loads user's chat session** to ensure context parity.
   - **Level-0 ledger:** a deterministic snapshot of the open notes/todos is built at run start
     (`thinking_ledger.build_ledger`). It is the housekeeping floor the run must clear.
   - **Content-driven ladder (not turn-count):** turn 0 gathers; from turn 1, each open note/todo is driven
     through a **forced-resolution node** (the model is compelled via `tool_choice="required"` + disabled
     gather to emit `ask_user`/`delete_*` for that item - see Loop protection). Once the ledger is resolved
     the prompt switches to optional proactive upkeep (Level 1). No "wrap up now / FINAL TURN" pressure.
   - **Completion gate:** before a `thinking_done` is accepted, each ledger item must be resolved
     (acted-and-cleared, or a tracked question raised this run carrying its `source_note_id`/`source_todo_id`).
     If not, the run gets ONE targeted nudge naming the specific items, then continues; a second unresolved
     check accepts termination and logs `[THINKING_GATE] incomplete`.
   - **History Synchronization:** every message the run sends (`ask_user`, the `thinking_done` fallback, the nudge, the escalation) is appended to the transcript of the chat it was delivered to at the moment of delivery, tagged with its kind (`thinking` / `nudge`). There is no separate scan of the run history for send tools any more: the send tools are stripped before the run, so the scanner that used to do this could never fire.
   - **Real-time Abort Check:** Before each turn, the agent checks if the user's logical ID has seen new activity. If so, it breaks the loop immediately.
6. **After run:** Logs are saved and waiting states are updated.
7. **Unlock:** Lock is released; cooldown recorded.

---

## Loop protection (API cost safety)

To prevent runaway API usage (e.g. the model repeatedly calling `thinking_done` or the same tool with the same arguments), the following safeguards apply:

- **`thinking_done` hard break:** When the model calls `thinking_done`, the agent’s internal tool loop exits immediately. The dispatch is special-cased in `vaf/core/agent.py` (chat_step tool loop) and returns before the normal tool execution, so it also runs the `thinking_done(message=...)` delivery inline via `deliver_thinking_done_fallback` (otherwise the message fallback would be silently dropped). No further API request is made for that turn; the tool result is written to history and the run ends. The branch fires only in a thinking turn (`chat_step(thinking_mode=True)`) and only while `thinking_done` is inside the agent's allowed set (`set_allowed_tools`), because nothing in front of it checks either: matched on the name alone, a contact's Front Office turn delivered a proposal to the owner's messenger and recorded it for the owner's next "yes" (measured). In any other turn the call takes the normal path, where `execute_tool`'s thinking-only guard or the dispatch funnel refuses it. Guard: `tests/test_front_office_tool_set.py`.
- **Completion gate (guards the exit):** the OUTER thinking loop (`thinking_mode.py`) does not accept the first `thinking_done` while a captured note/todo is unresolved - it injects ONE targeted nudge and continues. Single-shot per run (`thinking_gate_enabled`). See [Run flow](#run-flow).
- **Forced-resolution node (the enforceable gate-tree):** a small local model may narrate its intended action as prose instead of emitting the tool call (for example, describing an `ask_user` call in text while only actually calling `web_search`). So housekeeping is **enforced**, not requested: for each open ledger item, the loop drives a forced node - it calls `chat_step(..., force_tool_choice="required")` with a per-item prompt, and during that generation the read-cap blocks ALL gather tools from the first call. The model therefore **must** emit a decisive tool (`ask_user` / `delete_automation_*`) for that item - it can no longer escape into search or prose. The force applies to the first generation of the step only, then reverts to `auto` so the model can finish, and the gather block follows it: it is DERIVED from `force_tool_choice` + `_force_tool_choice_used` rather than stored. A stored twin of that answer was never reset, so the block outlived the force and kept every gather tool shut for the whole step. `tool_choice` is honoured by the local llama-server (verified). **On DeepSeek** (flash/pro), the API rejects `tool_choice="required"` with a 400, so `APIBackendManager.chat_completion` auto-downgrades it to `"auto"` (see the DeepSeek rows in `docs/llm/PROVIDER_MODES.md`); the forced node still works because the per-item prompt + the read-cap (which blocks all gather tools on the forced step) compel the decisive tool call without the API-level force. In `vaf/core/thinking_mode.py` (`_build_forced_item_prompt` + the outer loop) and `vaf/core/agent.py` (`chat_step(force_tool_choice=...)`).
- **Progress-gate (backstop against spinning):** the completion gate only fires *when* the model calls `thinking_done`. As a backstop for the proactive rung, the progress-gate counts consecutive turns with no decisive tool (`ask_user`, `delete_automation_*`, `create_automation`, `save_thinking_suggestion`, `thinking_done`) and, after `thinking_no_progress_turns` (default **5**), forces a single-tool decision. In `vaf/core/thinking_mode.py` (`_turn_used_progress_tool` + the outer loop).
- **Guaranteed exit tool (termination is enforced, not routed):** the per-turn tool set is chosen by an LLM router and then narrowed again by a size cap and two safety nets. In a thinking run `thinking_done` and `ask_user` are **pinned** through all of it (`_THINKING_EXIT_TOOLS`, `_apply_tool_cap`, `_ensure_thinking_exit_tools` in `vaf/core/agent.py`), because a turn that drops `thinking_done` while `tool_choice="required"` is set is a deadlock by construction: the model must emit a tool call and owns nothing that ends the turn. That is not hypothetical - it is how a run came to spend 12 tool turns re-calling a rejecting `ask_user`. The cap also sorts its input before truncating, so *which* tool gets cut is reproducible rather than hash order.
- **A rung owns the tools its prompt names.** The relevance rung is told to check something with
  `web_search`; when the router did not offer it, the model spent a tool call on `search_tools` to go
  find it first (live 2026-08-30, the 16:30 run). `_THINKING_NODE_REQUIRED_TOOLS` pins what a rung was
  instructed to use, through the same cap and backstop as the exit tools. A prompt that names a tool the
  set does not carry costs a turn, and on a turn budget sized for the ladder that is the rung.
- **Node-specific block text:** when the read-cap refuses a gather call it must answer with something the CURRENT rung can actually do. The housekeeping text ("resolve the open item, pass a `source_note_id`") is correct on the forced-resolution node and nonsense on the proactive and get-to-know rungs, which have no open item - and it demands an id the model cannot obtain, because listing notes is exactly what is blocked. `_THINKING_NODE_POLICY` maps the rung (passed as `chat_step(thinking_node=...)`) to its block text and its read budget. Every variant keeps the `[BLOCKED]` lead, which is what `tool_result_is_error()` keys on.
- **Read-tool cap (anti-churn):** in a thinking run a read/gather tool (`memory_search`, `web_search`, `list_automation_notes/todos`, `list_automations`) is blocked after `thinking_read_cap_per_tool` (default **3**) calls within one step, returning a result that tells the model to act. This catches the varied-query `memory_search`/`web_search` spin the redundant block misses (it needs exact args). Gated by the agent's own run kind (`_is_thinking_run` / `_thinking_read_cap_step` in `vaf/core/agent.py`), never the `VAF_THINKING_MODE` environment variable: that variable was process-global and a background pass used to set it for its whole duration, so it imposed this cap on any chat turn running at the same time. The run no longer sets it at all. The main chat is unaffected - which is what this line always claimed, and now describes.
- **Max tool turns per step:** A background thinking turn is capped at `thinking_max_tool_turns` (default **15**) tool-result cycles; the main chat uses a higher cap (75). If the model keeps calling tools without finishing, the run stops at the cap. Enforced in the chat_step tool loop in `vaf/core/agent.py` - this tighter background cap limits the repeated tool calls a small local model can otherwise produce.
- **Redundant tool call block:** If the model calls the same tool again with the same arguments (already executed in context), that call is blocked and the internal retry counter is incremented so the run can hit the empty/fallback stop logic sooner.
- **Logging:** When any of these triggers, `[LOOP_PROTECTION]` / `[THINKING_GATE]` / `[THINKING_READ_CAP]` is written to `logs/backend_YYYY-MM-DD.log` (and visible in run summaries). Examples: `thinking_done detected - breaking loop`, `blocked memory_search`, `GATE nudge`.

These apply to both normal chat and thinking mode. Run logs in `logs/vaf_think_YYYY-MM-DD.log` remain the main place to inspect thinking runs.

---

## Tools available in Thinking Mode

The agent has **the same tools as the normal agent**, with these exceptions:

| Tool | Status | Reason |
|------|--------|--------|
| `ask_user` | **Thinking Mode, automations and chats** (an agent whose run kind is `thinking`, `automation` or `chat`) | In a background run, the single, tracked channel to contact the user (clean `message`; no chain-of-thought leak); records a request. In a chat it asks the person in front of it and ends the turn ([AGENT_LOOP.md](AGENT_LOOP.md)) |
| `thinking_done` | **Only in Thinking Mode**, and **always present** | Signals end of the run; optional `message`/`proposed_action`/`source_note_id` deliver a final question as a fallback for `ask_user` (same tracked path). Pinned into every thinking turn regardless of what the tool router selected - see [Loop protection](#loop-protection-api-cost-safety) |
| `thinking_note_add` | **Every agent** | Saves persistent notes for the next run; a chat turn can leave one too (e.g. "user confirmed X, do not ask again"). The note goes to the caller's own scope (injected, never read from the environment) |
| `save_thinking_suggestion` | **Only in Thinking Mode** | Proposes user-profile updates for review in Settings |
| `memory_save` | Excluded | Thinking should read memory, not write to it |
| `memory_update` / `memory_tidy` | Excluded | The same: a background run offers a tidy-up, the main agent carries it out on the user's yes. `memory_tidy` is loaded by a chat agent only, never by a background run, an automation or an agent without a run kind |
| `update_user_identity` | Excluded | Do not mutate the profile in the background - propose via `save_thinking_suggestion` |
| `update_intent` | No-op | A background run must not overwrite the main chat's `user_intent`. The tool returns a no-op inside a thinking run (asked of the call's own context, `in_thinking_run`, not the shared environment - a concurrent chat turn used to get the same no-op), so a run cannot write itself a directive that the next run would read back as a standing order |
| `set_timer` | Excluded | Do not schedule user-facing actions directly - propose via `ask_user`; the main agent sets it on confirm |
| `git_init` / `git_add_commit` / `git_status` / `git_log` | Excluded | VAF is the user's project, not the agent's |
| `update_codex` / `add_memory` | Excluded | A propose-only run must not create files (they write a project's `.vaf/` notes) |

---

## Persistent Thinking Notes (`thinking_note_add`)

The agent can call `thinking_note_add` to save notes for its next run - e.g.:

> *"User confirmed Alice birthday automation is fully handled - do not mention it again"*
> *"User wants to keep Daily calendar check, it is intentional"*

Notes are stored in `thinking_notes.db` (SQLite, per-user isolated, made owner-only by its writer on
every open) and injected into every subsequent system prompt. They auto-expire after **30 days**
(max 50 notes per user). A run that stops because the user became active leaves a note of its own
(`_abort_note`: its last tools and its last thought). A thought written on a notice or offer rung
is never taken, whichever turn the run stopped on: each message is judged by the prompt of its own
turn (`_rung_flags`), so a later turn that commits no text of its own (a tool-only step, a failed
one) cannot let the rung's text through. The rule fails closed where the prompt is unknown: a
compression inside the run (`manage_context`) can drop a rung's prompt and keep its prose, so a
message with no prompt of its own before it in the history counts as a rung message, and so does
everything after the checkpoint glue (`[CONTEXT RESTORED]`). A rung prompt is recognised by the
first 120 characters of its head (`_RUNG_HEAD_MATCH`), so a copy the overflow prune cut to 1000
characters still counts as one. An ordinary run is unaffected, its history begins with the run's
first prompt. It may quote other people's names and subjects or
decrypted memories, and a note is read back unfenced as the agent's own.

**System prompt section:**
```
**Deine eigenen Notizen aus früheren Thinking-Runs:**
- [2026-02-20 14:30] User confirmed Alice birthday automation handled - do not ask again
- [2026-02-19 09:15] User wants to keep Daily calendar check, it is intentional
```

---

## Declined questions

When the next thinking run classifies a replied request as **DECLINED** (see *Outcome classification*
above), it:
- Records the question text + user reply in `thinking_declined_questions.json` (auto-expire 30 days, max 20 entries)
- Injects a "DO NOT ask these again" section into the next run's system prompt

This is no longer a keyword guess at reply time. A reply that asks a question back (e.g. "no, I didn't, why do you ask?")
is therefore never silently dropped as a decline: the LLM classifier weighs
both the user's reply and the main agent's answer, and an outcome it cannot decide re-opens the request for
one soft reconfirm instead of logging a refusal. The question text comes from the tracked request.

---

## Waiting for user reply

- When the agent sends a message during a run → `set_waiting_for_reply()` is called with the question text
- **Nudge:** After `thinking_wait_nudge_minutes`, a short "are you there?" nudge is sent. The wording is
  **varied and multilingual** - picked (rotating, so it differs each time) from the backend **vocabulary
  book** (`vaf/core/vocab`, key `nudge`) in the user's `preferred_language`, falling back to English. The
  phrasings are generated/expanded across languages by `scripts/generate_vocab.py` (dev-time; the runtime
  never calls an LLM for a nudge).
  - **Inactivity Protection:** No nudge is sent if the user was active on ANY channel within the last `thinking_nudge_activity_minutes` (default 5 min).
- **Stop chasing (not "forget"):** After `thinking_wait_skip_minutes` the agent stops chasing the
  question - no further nudge, no second escalation, and background runs are no longer held back. The
  RECORD of the question is kept (`end_reply_chase` stamps `chase_ended_at_ts`; `chase_is_active()` is
  the predicate for "the agent is blocked on the user"). Deleting it here used to end both at once, and
  the record is the only thing that tells the main agent what a later message is answering: a live
  incident had the question escalated to the web chat at 11:49:50, the record deleted at 11:59:51, and
  the user's answer at 12:31 reaching an agent that behaved as if it had never asked. The kept record is
  bounded by the same TTL safety net (`thinking_reply_wait_ttl_hours`, checked in
  `get_waiting_for_reply`) that covers a latch left behind when thinking mode is disabled, crashed or
  restarted - so a question is never immortal, and a message days later is not framed as its answer.
  This lane runs inside `_process_waiting_reply`, i.e. only when a thinking run actually fires.
  The admin panel's "waiting for a reply" line follows the CHASE, not the record: once the chase ends
  the line disappears and the open question stays visible in the same panel's request list, with its
  `asked` badge. Pinned by `tests/test_late_reply_still_carries_the_question.py`.
- **User replies:** When the user next sends a message, `clear_waiting_for_reply(user_reply_text=...)`
  is called with the RAW message text (the enriched WebUI text would store the workspace preamble as
  the recorded reply - observed live in a request record).
- **Presence re-ask:** If a nudge was already sent (`nudge_sent_at_ts` set) and the user's reply is a
  bare "I'm here" acknowledgement (`_is_presence_ack` - `ja`/`yes`/`da`/`bin wieder da`/👋, exact match
  only), the reply is treated as a presence signal, NOT as the answer: `chat_step` re-arms the wait
  (resets the nudge timer) and the main agent warmly **re-asks the original question**. A bare "ja" sent
  straight to the question (no nudge yet), or any reply with real content (`ja mach das`, `nein!`), is
  still handled as a normal answer. This stops a "yes" to "are you there?" from being mis-recorded as the
  answer to the actual question.

### Automatic Cleanup ("Nudge Killer")

To ensure the background agent doesn't keep waiting (and nudging) while the user is already interacting with the Main Agent, the "waiting for reply" state is cleared automatically:

1. **Centralized Sync (`vaf/core/agent.py`):** In `chat_step()`, the state is cleared with the full `user_reply_text`. This covers all input channels (Web, CLI, Messenger) - and ONLY a turn that is the user speaking in their own chat. The waiting latch is scope-keyed on disk, so every `chat_step` on that scope reads it: the runner's room and drain turns, an automation run, the thinking run itself. `Agent._turn_is_from_the_user` is the one test both "the user replied" latches use (this one and the ask-first latch): a synthetic drain turn, a queue turn the harness marked as not a person (timer, automation), and a background run's own prompt (`run_kind` thinking/automation) neither record a reply nor clear the state. Neither does a turn that answers somebody else under the owner's identity: an agent under an allowed set (`set_allowed_tools`), which is every Front Office turn. Such a turn is a person (`_turn_is_from_a_person`, which the intent lock reads) but never the user: it sees neither the question nor its proposal, details or handoff digest, leaves the request `asked`, the handoff bundle `open` and the waiting record as it was, and does not set the ask-first latch itself. Live 2026-09-02: an A2A room wake ran through the pickup, the room prompt was recorded as the user's reply, the latch was cleared, and the real answer on Telegram an hour later met an agent that had never asked. Measured on the real `chat_step` before the test read the allowed set: a contact's "ja" was recorded as the owner's answer, the waiting record deleted, and the next background run read the contact's text as "User reply to your last question". Pinned by `tests/test_contact_turn_leaves_owner_questions.py`.
   - **Context Injection:** If the user was being waited on, the Main Agent receives a context hint explaining which background question the user is likely responding to. This prevents "I'm not sure what you mean" replies to short answers like "Yes, why?".
2. **No early cleanup:** Nothing clears the state before the turn; the turn's own `chat_step` does (point 1), and `clear_waiting_for_reply` has that pickup as its only caller. The web server deliberately leaves the state alone when a message arrives (`vaf/harness/web_server.py`): the turn needs the waiting record to rebuild the question's context, and clearing it on arrival once left the agent answering without it.

The other end of the lifecycle is deliberately NOT a cleanup: when the user never replies, the chase
stops after `thinking_wait_skip_minutes` but the question is kept (see [Waiting for user reply](#waiting-for-user-reply)),
because the context hint above is the only thing that lets the main agent understand an answer that
arrives later.

The reply is:
- Injected as "User reply to your last question" in the next run's system prompt
- Captured onto the tracked request (status → `replied`); the next run classifies the outcome, and a
  `DECLINED` outcome is then saved to the declined-questions log

---

## Admin status endpoint (`GET /api/thinking/status`)

The Logs > Overview "Background agent" panel reads one ADMIN-gated, read-only
endpoint (`vaf/api/thinking_routes.py`) that reports the proactive agent
**per user across all scopes**: active run, waiting-for-reply question (with
channel and nudge state), minutes since the last completed run, tools of the
newest run log, and the recent question lifecycle from `thinking_requests`
(whitelisted fields only - replies and details stay in the chat surfaces;
one entry per account directory, and the no-scope `_default` directory, which
the store no longer files anyone under, is not shown).
It is built on `thinking_status_snapshot()` in `thinking_mode.py`, which is
strictly read-only: an expired waiting latch is skipped but never deleted
(deletion belongs to the lifecycle readers, not to a status probe). The
waiting line follows the CHASE, not the record: once the chase has ended
(`chase_ended_at_ts`) the panel stops claiming a wait, while the open question
stays in the same panel's request list with its `asked` badge. Non-admins
get 403; there is no per-user variant of this route. Guarded by
`tests/test_thinking_status_route.py`.

## Output: logs only, not in Web UI

Thinking mode output is **not shown in the Web UI chat list**. It is logged to:

| Location | Format | Purpose |
|----------|--------|---------|
| `logs/vaf_think_YYYY-MM-DD.log` | Human-readable text blocks | Debugging - readable with any text editor. Cleaned by GC after `gc_max_age_hours`. |
| `~/.vaf/thinking_mode_logs/<scope_key>/<run_id>_<ts>.json` | JSON | Internal - used by `_get_last_thinking_summary()` for context injection. Cleaned by GC after `gc_max_age_hours`. Owner-only modes (`data_stores.py`, `harden=True`). The inbox and memory tidy prompts are logged without their findings (`_log_safe_prompt`: the head and a line count), and the model's own text on those turns only as its length (it quotes a finding while it weighs it; the tool names stay), here and in `vaf_think_*.log`; the run summary leaves out a `thinking_done` summary written there, and the note a run leaves when the user comes back (`_abort_note`, in `thinking_notes.db`) never takes a thought written on such a turn, whichever turn the run stopped on (every message is judged by its own turn's prompt, `_rung_flags`, the one rule all three read; it fails closed, so a message whose prompt a compression dropped, or one after the checkpoint glue, counts as a rung message, and a rung prompt is recognised by the start of its head, so a copy the overflow prune cut short still counts). Every system message of the run's slice and the checkpoint glue are logged only as their length: the compression's state message and the glue copy recent assistant text (the run's own system prompt is not in the slice). So no decrypted memory text and no sender name or subject is written to a log or a note. |

**`vaf_think_YYYY-MM-DD.log` format:**
```
================================================================================
[THINKING RUN] 2026-02-20T14:30:45.123
  run_id:    a1b2c3d4
  user:      default
  started:   2026-02-20T14:28:00
  ended:     2026-02-20T14:30:45
  duration:  165.0s
  turns:     3

  [system] (system prompt, 4200 chars)
  [user] ## THINKING MODE\nYou are the main agent...
  [assistant] Tools: list_automation_todos, list_automations
  [tool] (completed)
  [assistant] I checked your todos...
```

---

## Idle detection

- **Source:** `last_interaction.json` in platform data dir (see `vaf/core/last_interaction.py`)
- **Activity sources:** Web UI WebSocket connect, chat message sent, headless task processed
- **Scope normalization:** `"default"` and the local admin UUID are treated as one user; duplicates removed
- **Model-unload coordination (desktop only):** the desktop tray's local-model unload watchdog
  (`vaf/tray.py` `check_activity_loop`) shares this idle signal. It unloads the local model only once the
  user is really away (`model_unload_idle_minutes`, by last message - even with the WebUI open) AND
  `thinking_mode.should_defer_model_unload()` is false (no run active or due). So the model stays loaded
  while a thinking run is happening or imminent - think first, then unload. Server/headless runs no
  watchdog, so the model is never unloaded there.

---

## Which chat a run reads

A run reads the recent messages of the account's main messenger chat. Without a messenger it reads the
chat the web opens for the account when it names none (`default_session_id`), for the machine owner as
for everyone else.

---

## Data files (platform data dir)

| File | Purpose |
|------|---------|
| `thinking_mode_locks.json` | Per-user run locks (run_id, started_at_ts) |
| `thinking_looked_at.json` | Per-user hashes of inbox and memory-tidy findings a run's model looked at and sent nothing for, with their expiry (24 hours for an inbox conversation, seven days for a tidy finding), so the same findings do not cost a model call on every run. Plain SHA-256 of the tokens (no keyed hash: a fold token is two of the user's own tags), written owner-only. Runtime state: losing it costs a model call, nothing else |
| `thinking_waiting_reply.json` | Per-user "waiting for reply" state (question_sent_at_ts, nudge_sent_at_ts, chase_ended_at_ts, username, question_text, request_id, session_id, channel, escalated_to_web). `chase_ended_at_ts` set = the chase is over and the record only survives so a late reply is still understood; absent in records written before it existed, which read as an ACTIVE chase |
| `thinking_last_reply.json` | Per-user last reply preview for the next run (consumed on read) |
| `thinking_last_session_id.json` | Per-user last thinking session id (for attaching user replies) |
| `thinking_last_completed.json` | Per-user timestamp of last completed run (for cooldown) |
| `thinking_declined_questions.json` | Per-user list of refused questions (auto-expire 30 days) |
| `thinking_notes.db` | Per-user SQLite DB of persistent agent notes (auto-expire 30 days), owner-only modes set by its writer |
| `thinking_suggestions/` | Profile suggestions from `save_thinking_suggestion`. Stored per account (`thinking_suggestions/<scope>/suggestions.json`); nothing reads the store yet |
| `thinking_requests/<scope>/requests.json` | Per-user background requests + status (`asked`/`replied`/`done`/`declined`; `confirmed` legacy) from `ask_user` or the `thinking_done(message=)` fallback. Fields incl. `kind` (`null` for a question, `getto`, `relevance`, `inbox`, `memory_tidy`; see the kinds table in [Proactive intelligence](#proactive-intelligence-level-2)), `proposed_action`, `details` (real content for the handoff), `source_note_id`/`source_todo_id`, `user_reply`/`main_reply` (the captured triple for outcome classification), `needs_reconfirm`, `original_question` (the subject a follow-up would otherwise have overwritten - see [Follow up](#proactive-intelligence-level-2)), `reported` (the tokens a notice or an offer named, written by the run in code). The ask back-off is derived from this file; there is no store of its own |
| `thinking_run_seq.json` | Per-user monotonic run counter (drives the "recently asked" window and the gate's "this run" boundary) |
| `automation_planner/<scope>/notes.json` · `todos.json` | Per-user notes/todos - the Level-0 ledger source; a note is cleared by delete or `handled`, a todo by delete or `done` |
| `workspaces/<scope_key>/` | Per-user Thinking Workspace (tasks, workspace files, handoffs, archives) |
| `last_interaction.json` | Last activity per user; used for idle detection |

Run logs: `Platform.vaf_dir() / "thinking_mode_logs" / <scope_key> / <run_id>_<ts>.json`
Debug log: `logs/vaf_think_YYYY-MM-DD.log` (human-readable, all users in one file)

---

## Relevant code

| Component | File | Key functions |
|-----------|------|---------------|
| Loop & run | `vaf/core/thinking_mode.py` | `start_thinking_mode_background()`, `thinking_loop_iteration()`, `maybe_start_thinking_for_user()`, `_run_thinking_for_user()` (thread target) -> `_thinking_pass()` (the body, in its own context) |
| Run declaration | `vaf/core/subagent_ipc.py` | `BackgroundRun`, `set_current_background_run()`, `get_current_background_run()`, `in_thinking_run()`, `in_automation_run()` - which background run (kind `thinking` or `automation`) a call belongs to, per context; read by the DeepSeek Auto resolver, `_emit_to_web_ui()`, `update_intent` / `update_working_memory` and `deliver_tracked_message()`; `BackgroundRun.child_env()` is what a sub-agent of the run starts with (merged in `Platform.open_new_terminal`) |
| Context-copying worker | `vaf/core/bounded_run.py` | `run_on_worker()`, `call_with_deadline()`, `run_coroutine_on_new_loop()` - a model call on a thread of its own, in the caller's context (the tool router, the validation call, the failover's first chunk, `complete()`, `generate_text`, the research workers, the attachment and learn lanes) |
| Scope / key | `vaf/core/thinking_mode.py` | `_key()`, `scope_storage_key()`, `scope_data_id()` (the owner's scope id for the request, handoff and planner stores), `get_idle_user_scope_ids()` |
| Cooldown | `vaf/core/thinking_mode.py` | `_last_completed_path()`, `_set_last_run_completed()`, `_minutes_since_last_run()` |
| Declined questions | `vaf/core/thinking_mode.py` | `_declined_path()`, `_save_declined_entry()`, `_get_declined_questions_prompt()` |
| Reply classification | `vaf/core/thinking_mode.py` | `_classify_replied_requests()`, `_classify_reply_outcome()`; `agent._generate_for_classification()` |
| Waiting for reply | `vaf/core/thinking_mode.py` | `set_waiting_for_reply()`, `clear_waiting_for_reply()`, `get_waiting_for_reply()`, `end_reply_chase()`, `chase_is_active()` - the last two split "stop chasing" from "forget the question" |
| Persistent notes | `vaf/core/thinking_notes.py` | `add_note()`, `get_notes()`, `build_notes_prompt()` |
| Background requests | `vaf/core/thinking_requests.py` | `add_request()`, `record_reply()`, `reopen_for_reconfirm()`, `update_request_status()`, `list_requests()`, `recent_requests_prompt()`, `get_open_proactive_request()`; the kind registry (`KIND_*`, `FYI_KINDS`, `UNCHASED_KINDS`, `ASK_KINDS`, `is_fyi()`, `is_unchased()`, `is_ask()`) |
| Ask back-off | `vaf/core/thinking_mode.py` | `ask_backoff()` -> `_backoff_from()` (pure), `getto_allowed()` -> `_getto_cooling()` (pure) |
| Memory tidy rung | `vaf/core/thinking_mode.py` · `vaf/memory/rag.py` · `vaf/memory/tag_links.py` · `vaf/tools/context_tools.py` | `memory_tidy_allowed()`, `_memory_tidy_findings()`, `_fit_tidy_findings()`, `_memory_tidy_offer()`, `_PROMPT_MEMORY_TIDY`; `set_message_offer()` and its use in `deliver_tracked_message()`; `mark_looked_at()` / `looked_at()`; `RagPipeline._tidy_rows()`, `find_near_duplicates()`, `merge_memories()`, `retag()`, `tag_counts()`; `tag_variant_groups()`; `MemoryTidyTool`; `Agent._pickup_tools()` |
| Inbox rung | `vaf/core/thinking_mode.py` · `vaf/tools/inbox.py` · `vaf/core/agent.py` | `_inbox_rows_for_run()`, `select_inbox_rows()` (pure), `inbox_token()`, `inbox_allowed()`, `_inbox_offer()` and `_untrusted()` (the fence), `_PROMPT_INBOX`; `inbox_rows_for_agent()` (shared with the `inbox` tool); `_THINKING_NODE_ONLY_TOOLS`, `_reply_ctx_lane()`, `_reply_facts()`, the `inbox` branch of `_build_reply_pickup_note()` |
| Run counter | `vaf/core/thinking_mode.py` | `next_run_seq()`, `current_run_seq()` |
| Level-0 ledger & gate | `vaf/core/thinking_ledger.py` | `build_ledger()`, `item_resolved()`, `unresolved_items()`, `build_gate_nudge()` - the completion-gate logic (pure, unit-testable) |
| Completion gate (loop) | `vaf/core/thinking_mode.py` | `_run_thinking_for_user()` outer loop - single-shot nudge before accepting `thinking_done` |
| Forced-resolution node | `vaf/core/thinking_mode.py` · `vaf/core/agent.py` | `_build_forced_item_prompt()` + outer loop; `chat_step(force_tool_choice="required")` - compels a decisive tool call per open item |
| Progress-gate | `vaf/core/thinking_mode.py` | `_turn_used_progress_tool()` + outer loop - backstop one-tool decision after N gather/analyse-only turns |
| Read-tool cap | `vaf/core/agent.py` | `_thinking_read_cap_step()` - per-step anti-churn incl. `web_search`; blocks ALL gather on a forced node (`_thinking_force_progress`) |
| `ask_user` tool | `vaf/tools/ask_user.py` | `AskUserTool` - in a thinking run or an automation a tracked user contact + request creation; in a chat a question to the person in front of it. Registered by run kind in `_load_tools()` (`thinking`, `automation`, `chat`), never on an agent without one |
| Shared delivery | `vaf/core/thinking_mode.py` | `deliver_tracked_message()`, `run_has_open_request()`, `deliver_thinking_done_fallback()` - one path for `ask_user` + the `thinking_done` fallback (also called from the agent's thinking_done dispatch) |
| Transcript record | `vaf/core/session.py` · `vaf/core/messaging_connections.py` | `SessionManager.append_background_message()` - the one way a background lane writes into a chat (question, nudge, escalation, automation result); `send_to_main_messenger(kind=...)` mirrors a messenger delivery into the channel session through it |
| Who counts as a reply | `vaf/core/agent.py` | `_turn_is_from_the_user()` - the one test both latches read; a room wake, a timer, an automation and a background run's own prompt, also one it sends through a command such as `vaf prompt`, fail it (their markers live in `_turn_is_from_a_person()`), and so does a turn under an allowed set (`set_allowed_tools`, every Front Office turn) |
| Notes handled flag | `vaf/core/automation_planner.py` | `set_note_handled()`, `list_notes(include_handled=False)` |
| Main-agent pickup | `vaf/core/agent.py` | `chat_step()` - loads the request, carries out `proposed_action`, advances status |
| `thinking_done` tool | `vaf/tools/thinking_done.py` | `ThinkingDoneTool` - end of run; optional `message=` fallback delivery |
| `thinking_note_add` tool | `vaf/tools/thinking_note_add.py` | `ThinkingNoteAddTool` |
| `save_thinking_suggestion` tool | `vaf/tools/thinking_suggestion.py` | Proposes profile updates; stored via `vaf/core/thinking_suggestions.py` |
| Thinking workspace core | `vaf/core/thinking_workspace.py` | `create_task()`, `write_workspace_file()`, `create_handoff()`, `approve_handoff()`, `reject_handoff()` |
| Thinking workspace tools | `vaf/tools/thinking_workspace_*.py` | Read/write/handoff operations (Thinking Mode only) |
| Tool loading | `vaf/core/agent.py` | `_load_tools()` - thinking-mode-only tools gated by the agent's own run kind (`_run_kind == "thinking"`), never the process-global `VAF_THINKING_MODE` |
| Loop protection | `vaf/core/agent.py` | `chat_step()` - `thinking_done` hard break, max 15 tool turns, redundant call block; see [Loop protection (API cost safety)](#loop-protection-api-cost-safety) |
| Debug log | `vaf/core/log_helper.py` | `log_thinking_run()` → `logs/vaf_think_YYYY-MM-DD.log` |
| Session context | `vaf/core/agent.py` | `load_session_context()` |
| GC | `vaf/core/garbage_collector.py` | `_clean_old_thinking_sessions()`, which keeps a chat while a message it wrote still waits for the person (`SessionManager.has_waiting_drafts`); dated log files deleted by date in filename (older than gc_max_age_hours) |

---

## See also

- **AUTOMATIONS.md** - Scheduled automations and todos that thinking mode can create/modify
- **THINKING_WORKSPACE.md** - Per-user virtual desktop, handoff flow, and safety model
- **MEMORY_SYSTEM.md** - RAG memory that thinking mode can search (read-only)
- **TELEGRAM_INTEGRATION.md**, **WHATSAPP_INTEGRATION.md** - Channels used for agent messages and nudges
