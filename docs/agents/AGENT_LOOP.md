# The Agent Turn Loop (`chat_step`)

A faithful high-level map of what happens in **one user turn**, to orient contributors
before they read the ~9.7k-line [vaf/core/agent.py](../../vaf/core/agent.py). The entry
point is the `chat_step` method in [agent.py](../../vaf/core/agent.py). This is a map, not
an exhaustive trace - grep the method/symbol names below to find the real code.

A turn is not a single LLM call: `chat_step` runs an inner loop that streams the model,
dispatches any tool calls, feeds results back, and repeats until the model produces a
final answer (or a budget is hit). The companion subsystems each have their own doc:
[TOOL_ROUTER_ARCHITECTURE.md](TOOL_ROUTER_ARCHITECTURE.md),
[TOOL_INPUT_REPAIR.md](TOOL_INPUT_REPAIR.md),
[TOOL_SUPERVISION.md](TOOL_SUPERVISION.md),
[CONTEXT_MANAGEMENT.md](../memory/CONTEXT_MANAGEMENT.md),
[SUBAGENT_IPC.md](SUBAGENT_IPC.md).

## Flow

```
user input
    │
    ▼
┌─────────────────────────────────────────────────────────────┐
│ 1. PRE-TURN SETUP                                            │
│    record intent (a person's turn) · decay state ·          │
│    rebuild dynamic system prompt · compress if over limit   │
└─────────────────────────────────────────────────────────────┘
    │
    ▼
┌─────────────────────────────────────────────────────────────┐
│ 2. WORKFLOW / SKILL MATCH                                   │
│    _try_workflow(): if a workflow matches (≥ confidence),   │
│    run it and return; else surface a hint to the model      │
└─────────────────────────────────────────────────────────────┘
    │
    ▼
┌─────────────────────────────────────────────────────────────┐
│ 3. RECORD INPUT                                             │
│    append user msg · reset per-turn gate budgets            │
│                                                             │
└─────────────────────────────────────────────────────────────┘
    │
    ▼
┌─────────────────────────────────────────────────────────────┐
│ 4. TOOL ROUTER                                              │
│    _route_tools(): pick the active tool set for this turn   │
│    (capped at router_max_tools; safety-net fallback)        │
│    skipped with an allowed set: the set is the turn's       │
│    tools (set_allowed_tools)                                │
└─────────────────────────────────────────────────────────────┘
    │
    ▼
┌─────────────────────────────────────────────────────────────┐
│ 5. ADAPTIVE STATE                                          │
│    analyze_intent() → adaptive temperature                  │
└─────────────────────────────────────────────────────────────┘
    │
    ▼
╔═════════════════════════════ INNER LOOP ════════════════════╗
║   ┌─────────────────────────────────────────────────────┐   ║
║   │ 6. LLM CALL (streaming)                             │   ║
║   │    _prepare_messages -> api_backend / server /      │   ║
║   │    library · parse tool_calls from the stream       │   ║
║   └─────────────────────────────────────────────────────┘   ║
║       │                                                      ║
║       ▼                                                      ║
║   ┌─────────────────────────────────────────────────────┐   ║
║   │ 7. GUARDRAILS                                       │   ║
║   │    model-health · result-grounding · team-await     │   ║
║   └─────────────────────────────────────────────────────┘   ║
║       │                                                      ║
║       ├── tool calls present ──┐                            ║
║       ▼                        ▼                            ║
║   (final answer)        ┌─────────────────────────────┐     ║
║       │                 │ 8. TOOL DISPATCH            │     ║
║       │                 │   per call: read-cap ·      │     ║
║       │                 │   redundancy/anti-spin ·    │     ║
║       │                 │   execute_tool() →          │     ║
║       │                 │   inject result · compress  │     ║
║       │                 │   large output              │     ║
║       │                 └─────────────────────────────┘     ║
║       │                        │  (tool_turn_count budget)  ║
║       │                        └──────── loop back to 6 ────╫──┐
║       ▼                                                      ║  │
║   ┌─────────────────────────────────────────────────────┐   ║  │
║   │ 9. EMPTY-RESPONSE RECOVERY + FINAL-ANSWER VALIDATION │   ║  │
║   │    retry on reasoning-only / drift                  │   ║  │
║   └─────────────────────────────────────────────────────┘   ║  │
╚═════════════════════════════════════════════════════════════╝  │
    │                                                            │
    │  10. PENDING-TASK AUTO-CONTINUE ──────────────────────────┘
    │      (tasks remain → re-inject step nudge, keep working)
    ▼
┌─────────────────────────────────────────────────────────────┐
│ 11. FINALIZE                                                │
│    compress turn · append answer ·                          │
│    _clean_reasoning() → return the turn's joined answers    │
└─────────────────────────────────────────────────────────────┘
    │
    ▼
final answer (reasoning stripped)
```

## Before the turn: the turn binding

`chat_step` runs on whatever the agent holds, so a host that moves one agent between
conversations has to put the next one in place first. VAF's runner does: one agent per worker
serves every chat and every account, and each of its three lanes (a queued task, an agent
room's turn, the summary of finished sub-agent work) binds its turn through
`vaf/core/turn_binding.py` before calling `chat_step`, with a producer of its own in
`vaf/core/headless_runner.py` (`_task_turn_binding`, `_room_turn_binding`,
`_drain_turn_binding`). `bind_turn(agent, binding)`, in this order: the account check
(`revocation.account_stands`; a refused turn changes nothing), the identity, the source and
every turn marker (the allowed set, the Front Office mode, chat and contact, unattended, the
person, the wake, the room turn, synthetic, the hidden tools, the decision note, the requesting
agent), the per-context
session, turn, room and conversation, then the conversation itself (the chat through
`load_session_context`, with the caller's identity re-asserted after a successful load, or a
conversation of its own for a room turn), and last the chat's project folder. `end_turn(agent)`
clears the markers again; the loop's per-iteration `finally` runs it on every exit path. Every
attribute the agent carries is classified by lifetime (`AGENT_STATE`: engine, step, chat,
account, binding), and only the binding class is written per turn.

A turn whose text another agent wrote carries `asked_by_agent` (today the agent of the user's
Veyllo App, `agent_ask`; `vaf/core/agent_origin.py`). The binding forces `is_human` to False for
it and adds the tools `agent_origin.agent_request_refusal` names to the hidden ones (the tools
kept off chats on a channel that is not the account holder's own device, every tool that
writes files, and every tool whose `BaseTool.agent_request` refuses: work that keeps running,
standing changes, what needs the person). While it holds, the first turn gate (gate e,
`_agent_request_gate_decision`) refuses those names with an `[APP AGENT]` result, and the
tool call runs with `interactive=False`, no dialog push and `ToolCaller(channel_lift=False)`: a
call that needs a confirmation is refused at once, and the admin's `channel_tools_unrestricted`
does not lift anything for it; a policy refusal reaches the model in gate (e)'s words, and a send
to a third party is parked by `outbound_hold` (`asked_by_agent`; a park that fails refuses the
call). The ToolCaller hands `request_origin` to a tool that declares it, so a memory written
in the turn is marked and read back fenced. The runner wraps the turn's input in the fence
(`app_agent_request_text`), stores the raw text with `kind="app_agent"` and skips the last
interaction record.

A tool among the refused ones that declares a card kind (`BaseTool.agent_request_confirm_kind`:
the coder, the automations and their notes, workflows, skills, the user's identity) is not
refused but PARKED in such a turn: `agent_origin.agent_request_decision` answers
`("confirm", kind)`, so the binding keeps it offered, and gate (e) (`_park_for_confirmation`)
records the call in the step attribute `_parked_this_round` (tool, stored arguments, their
`call_digest`, the card's text `confirm_what`, and the tool's own question for those arguments,
`tool_dispatch.tool_ask_reason`, shown on the card under `VAF asks:`), ends the turn with the invisible
`TURN_ENDS_AT_DRAFT` sentence exactly as a held draft does (`_close_turn`), and answers the
call with `agent_origin.parked_result` (`NOT RUN YET.`, no id). Refused instead: a second
parked call or a call after a draft in the same round (one card per request at a time), a call
whose card text would be over `WHAT_MAX` (never cut; the refusal names the longest argument),
and any call inside a confirmed one. The runner hands the round's parked call or first held
draft to the app link, which sends the asking device the card
(`vaf/core/app_link/confirmations.py`). The user's Yes queues a wake turn of kind `confirm`:
the runner first runs exactly the parked call once through `execute_tool`, inside
`agent_origin.confirmed_call_scope(tool, digest)`. That scope is a one-shot pass: gate (e)
lets the first call with that tool and digest through (`confirmed_call_allows`) together with
the other turn gates (they judge a model's step in a round, and this call is the person's
confirmed one), the confirmation gate answers `allow_once` for it (never a standing grant)
only while the funnel's `question` for it equals the one the card showed
(`confirmed_call_question`; else the call does not run and the model reads that the question
changed after the card), and every other call, a second identical one included, is answered as
in any request. The
report of the run (`CONFIRM_WAKE_PREFIX`, then the result) is bound as the wake's text, so
`_turn_reports` counts it, and it is the turn's input, neither fenced nor stored as the app
agent's words. A call refused after the tap (its question changed, a policy refusal) is
reported as not run, by the funnel's own `dispatched` flag.

On a channel whose far end is the account holder's own device (the Veyllo App,
`channels.Channel.holder_device`) a tool kept off chats by the `"channel"` sentinel is carded,
not refused: in a request of the app's agent `agent_request_kind` answers `"off_chats_card"`,
the binding keeps the tool offered, and the call parks as above for a card of kind `tool`. In a
turn the person started there (`_turn_is_human`: a message from the app, or a line to VAF's
agent in the Veyllo App room) the card is the gate's answer instead: the chat lane passes
`ToolCaller(holder_present=True)`, the policy confirms such a tool on every call (section 1h,
`ask_each_call`: no standing grant, trusted folder, chat grant or admin bypass silences it, and
only "once" and "cancel" are offered), and `decide` is `_ask_on_device`
(`confirmations.ask_on_device`), so no question is opened on the store of open questions and no
web dialog is shown. Every gate
of such a turn takes that way, also one the policy asks for another reason (the app chat has no
dialog anybody sees); those still honour standing answers. The turn's device and reply id are
bound by the runner (`confirmations.bind_turn_device`, after the reply id is minted, and
unbound in the loop's per-iteration `finally`). The decider receives the call's arguments and
the tool's own question as the funnel computed them (the `args` and `question` keywords of
`decide`), puts VAF's text of the whole call on a card for that device, and waits for the tap
at most five minutes; Stop, a revoked account and a device that no longer stands end the wait
at once. A No, an expiry or a Stop ends the waiting for the rest of the turn: it shows no
further card (`GATE_HELD`), so a turn waits at most once without a Yes (a turn whose cards are
each answered Yes waits once per card). A refusal replaces the gate's `[CANCELLED]` text with the
card's own sentence (`[VEYLLO APP] '<tool>' did NOT run: ...`). A wake turn (a timer, a background command) is not
the person's and keeps the channel's rules.

**Who answers a confirmation** (`_execute_tool_outcome`, the `decide` it hands the funnel), in
this order: the card the person confirmed on the phone (a request of the app's agent), a device
turn's card (above), the agent's registered responder (`set_confirmation_responder`; the classic
terminal lane registers its prompt, `vaf/cli/terminal_confirm.py`), and with none of those the
store of open questions (`vaf.wait_for_confirmation`, `vaf/core/confirmation_store.py`) when the
call has a chat (`_dispatch_session_id`) and the agent is not `_noninteractive`. The store opens
the question for that chat, its listeners show it (the web manager pushes the dialog to the
chat's tabs), and the web UI and the terminal app answer through `vaf.answer_confirmation` with
the question's id. A background run (`_run_kind` "thinking" or "automation", `_background_run`)
and a turn another agent asked for are never asked: the call is refused at once
(`interactive=False`), no question is opened and no dialog is pushed anywhere. No lane passes
`on_gate_required` any more. The engine never prompts a terminal itself. Nor does it paint
one: a tool call, the router, the intent check and the workflow match each say what they do as
a narration line (`new_log`), and a terminal shows that line through VAF's printer.

Every web, channel and room turn goes through the runner's lanes above: a terminal takes nothing
from the task queue but the full-screen app's own wake turns ([TUI.md](../platform/TUI.md)).

## Phases and where they live

All phases live in `chat_step` (and its helpers) in [agent.py](../../vaf/core/agent.py) -
grep the symbol names to find them.

| # | Phase | Key methods / symbols |
|---|-------|------------------------|
| 1 | Pre-turn setup / intent / context decay / compress | An empty history first gets a conversation (`init_chat()`): an agent whose load failed closed, or that never had `init_chat` called, would otherwise send the turn without the system message. Then `_forget_at_turn_boundary` before anything else: a credential stored in an earlier turn (`BaseTool.secret_args`, `vaf/core/forget_secrets.py`) leaves the history, and the signed replay blocks that turn still needed are dropped where they carry it; and the values the turn's input hands over in a credential phrase, when a person wrote it or it is a background run's own prompt (never a turn VAF writes itself in a chat, such as a delivered sub-agent result), are held for the turn's observers (`forget_secrets.hold_typed`, read by `user_secrets.typed_values`), before the first `context_status`, so every event of the turn hides them while the history keeps the text. Then `main_persistence.update_user_intent`: the system prompt built right after carries it in `<user_intent>`, and writing it after the build left that block one message behind in every turn (measured live: a long turn followed the stale block back to the previous task). Written from `raw_user_input` (the person's words, never the lane's enrichment) and only when `_turn_is_from_a_person` (1b) says a person sent the turn: a wake, a timer or a drain turn does not become the goal, while a contact's words do become the goal of the contact's own chat (the intent store is bound per session). A background run's prompt is the goal only while the run lasts (`MainPersistenceManager.set_run_goal`, in memory; a turn without an input goes on with it inside the run and drops it after): `<user_intent>`, the final-answer check and the loop reminders read it, and the stored goal stays; a sub-agent the run starts gets no request into its delegation record, which a later turn reads; a thinking pass reads it for the final-answer check alone. Then `decay_state`, `prompt_manager.build_prompt` (with no last-interaction record while an allowed set holds: the record is the user's own, and a turn under a set answers somebody else), `context_manager.should_compress`, `_compress_history_if_needed` (fires the compaction hook, `set_compaction_hook`) |
| 1b | Who is speaking: the two "the user replied" latches | `_turn_is_from_the_user` decides whether this turn is the user in their own chat; only then is the ask-first latch (`_pending_user_question`, kept per account: the bound scope, canonical key `thinking_mode.scope_storage_key`, so one account's turn neither clears nor sets another's, and a drain or room turn reads only the latch of the account it runs as) cleared and a waiting background question (`thinking_mode.get_waiting_for_reply`) picked up as answered and cleared. It is `_turn_is_from_a_person` (did a person send it) plus "no allowed set holds". A synthetic drain turn (`_synthetic_drain_turn`: runner drain, A2A room wake), a queue turn the harness marked as not a person (`_turn_is_human=False`: timer, automation, a request of the Veyllo App's agent) and a background run's own prompt (`run_kind` thinking/automation, or any agent in a context or process that belongs to such a run, `get_current_background_run`: a `vaf prompt` the run starts) fail both tests. A turn under an allowed set (`set_allowed_tools`, every Front Office turn) is a person but not the user: it answers somebody else under the user's identity, so it neither answers nor clears the user's questions, and phase 10 does not set the ask-first latch for it either (one agent serves every chat of a runner worker; see "Before the turn: the turn binding"). See [Thinking-Mode.md](Thinking-Mode.md) (Automatic Cleanup) |
| 2 | Workflow / skill match (not run while the agent has an allowed set: the explicit `@workflow_id` lane would run a workflow past the set with no model call in between) | `_try_workflow` |
| 3 | Record input | the user message is appended; the intent was recorded in phase 1 |
| 4 | Tool router (not asked while the agent has an allowed set: the set is the turn's tool set and nothing rides along, see `set_allowed_tools`). The routed set can grow during the turn: a tool a call's answer advises (`vaf.advise_tools`) joins it for the rest of the turn, and `_select_turn_tools` clears that advice when the next turn is routed | `_select_turn_tools`, `_route_tools` |
| 5 | Adaptive temperature | `analyze_intent` |
| 6 | LLM call (streaming) + parse tool calls | `_prepare_messages` runs on ALL THREE lanes (api_backend / local llama-server / llama-cpp-python in-process) before the call - it strips dangling `tool_calls`, drops orphaned `role:tool` messages, converts images to text and downgrades synthetic tool ids; the memory block is spliced into the first system message right after. The server lane re-prepares per retry attempt, because its 400/500 recovery rebinds the history between attempts. Then `api_backend.chat_completion`, `_parse_qwen_tool_calls`, `_parse_gemma4_tool_calls`. A stop seen in the stream ends the round right after the stream, on all three lanes, before any parsing, guard or tool: its calls, streamed or written as text, are never committed and never run (the stop paragraph below). The API lane sends no non-streamed fallback for a stopped round and does not check the cut-off calls' names |
| 6b | Recover tool calls leaked as TEXT | `vaf/core/tool_call_recovery.py` - see below |
| 7 | Guardrails | model health first (a stuck model is re-run once with a tool call forced, then gets an honest note; see [Model health](#model-health-a-stuck-model-or-a-normal-error)), then result grounding (the last unsupported verdict of a reply chain appends a fixed unconfirmed-claim note instead of another model rewrite); team-await note (a reply claiming completion while a sub-agent runs is KEPT - never erased - and a history note keeps the next turn honest); outbound messenger sends (normal headless path AND runner drain) apply the shared `_prepare_channel_outbound` chain incl. a conservative untagged-CoT prefix guard, with the drain text taken from its stored copy of the stream (the return is a status) |
| 8 | Tool dispatch. What the answer advises (`ToolCallOutcome.advised_tools`) is added to the turn's tool set, never to the history, and put back after the two mid-turn narrowings (see [TOOL_ROUTER_ARCHITECTURE.md](TOOL_ROUTER_ARCHITECTURE.md#a-tool-result-that-advises-a-tool)) | `execute_tool`, `_take_tool_advice`, `_pin_advised_tools`, `_anti_spin_step` |
| 9 | Empty-response recovery + final-answer validation (an EMPTY reply only; a reply the provider cut off at the output limit has content, so this phase passes it through and the turn ends there. The provider's `finish_reason` is recorded as `cut=` in `logs/usage_*.log` and acted on nowhere) | `_final_answer_probe` decides what counts as an answer - closed AND unclosed `<think>`/`<thinking>` blocks in any case and `<redacted_reasoning>` blocks are thinking, not answer (an unclosed one once passed as the reply and suppressed the retry), by the reply cleaner's own rule, `strip_think_blocks` (`vaf/core/completion.py`), so a reply that is only such blocks, or an answer cut away by an unclosed opener, is retried rather than returned as "". A code fence's markers go and the code inside it counts (the fence lines, a run of backticks with an optional language tag alone on its line, then any marker left inside a line), so a reply that is only a code block is an answer: deleting every fenced block whole once took it for none, retracted the bubble the user was reading and asked again. A fence with nothing in it is still nothing, and so is a lone opener line that was never closed (also one that a dropped tag put on a line of its own, `</think>```py`). Inside a closed fence nothing is read as a tag either (`_drop_angle_tags_outside_fences`): a code-only HTML, XML or JSX reply (`<input type="text">`) counts, where the leftover-tag strip used to leave it empty; the reasoning blocks are already gone at that point, inside fences too, and an opener that is never closed protects nothing, so leaked markup after a stray fence line is still markup. The first such retry keeps the turn (`_history_for_first_retry`): every message the turn committed stays, verbatim and in order (its tool exchanges, which a reset to the request made the model run again; the answers the user was already shown and the notes under them), and only what an earlier empty retry of the same turn appended is dropped (possible after the API lane's delayed retry resets the count), matched by identity, never by text, wherever it sits; then the empty round and a nudge, its reasoning MARKED: a local engine's reasoning channel arrives without tags and is stored as a `<think>` block in front of the round's content (`_marked_round_text`), so the model still reads its own thinking on the retry and no later reader of the history takes it for an answer (an automation's result fallback once delivered it); a round with neither is stored as the placeholder `[Empty]` (`EMPTY_PLACEHOLDER` in `vaf/core/completion.py`, beside the tool round's `Thinking...`). The later retries start fresh after the turn's base, the message the turn started on (its request, the onboarding note after it, or the previous last message on a call without input), found again by identity and, when a compression dropped it, by `turn_anchor_index` (`_turn_start_index`): an index taken at the start of the turn goes stale once the compression after a tool result rebuilds the list, and a slice by it once cut an assistant `tool_calls` message off its result. They keep only the turn's tool exchanges (`_turn_tool_exchanges`; a result over 2500 characters is cut to exactly 2500, its truncation note included, so a second pass leaves it as it is) and drop the text rounds and notes, kept answers included: those stay in `kept_turn_answers` and in the return. There is no separate clear down to the request a few retries before the hard limit: it could only drop those exchanges again. The probe reads the reply both ways, non-greedy and greedy, and an answer in either counts, because it also decides whether a guard may retract a shown bubble and must fail toward keeping it: the chat closes a leading block at its first `</think>` unless a stray closer follows, then at the last one. When neither reading reaches two characters, the longer one is the probe (`<think>a</think>4<think>b</think>` keeps the answer `4`). Its leftover-tag strip and the echo check (`_reply_is_reasoning_echo`, through `split_think_blocks`) are single walks, linear in the reply. Named boundary: a reply with an answer BETWEEN two think blocks (`<think>a</think>Hello<think>b</think>`) counts as an answer here while the greedy cleaner returns it empty, so the reply passes this phase and `_validate_final_answer` judges it with the think text still in it |
| 10 | Pending-task auto-continue (a continuation round APPENDS to the turn's reply, never replaces it: every answer that passed validation and reached the final history append is collected in `kept_turn_answers`, `_join_turn_answers` builds the returned reply from all of them, and every clear of the web stream buffer is handed them (`_clear_stream_buffer`: a callback's `clear(keep)`, or for a `clear()` without an argument the clear plus the kept text as one chunk, see `stream_callback` in [CORE_AGENT.md](../CORE_AGENT.md)), so the stored answer keeps what the user was already shown; the bubbles keep it because each round is shown in its own (see "Generation rounds" below). Live incident: a 2259-character deliverable was displaced by a 227-character auto-continue confirmation, on the return value AND on screen. The clear itself runs before the round that follows a tool round, keyed on the completed round (`_tool_round_completed`), never on `history[-1]` being a tool result: a deferred error nudge, an anti-spin or no-progress note, a limit reminder or a compaction trim all put something else last, and every such round used to stack into the buffer - which is both the web bubble and the answer the session stores, so a reloaded chat showed seven rounds' think blocks as plain text) | `_reply_needs_user`, `_task_stuck_step` |
| 11 | Finalize (compress / append / clean). The return value is the turn's validated answers, joined (`_join_turn_answers` over `kept_turn_answers`, the same value the failure closure returns for a turn that answered); only a loop that ended with no kept answer returns a status (`"..."`, or a tool-finished line). `_clean_reasoning` removes only marked reasoning (through `strip_think_blocks(greedy=True)` in `vaf/core/completion.py`, the probe's rule too and the one every lane that stores or forwards a reply uses, exported as `vaf.strip_think_blocks`: `<redacted_reasoning>` blocks first, so a `<think>` quoted inside one cannot cut it open, and once more after the think strip, where a stray redacted closer is dropped and a redacted opener left without its closer cuts to the end; `<think>`/`<thinking>` blocks in any case from the first opener to the last closer, an unclosed opener cutting to the end) and leaked tool-call JSON from the answer's content (`full_content`, never `full_response`, which also holds a local engine's reasoning channel without its marks). The order matters: the marked reasoning goes FIRST and the JSON after it, because the JSON patterns cut to the end of the text, so run first they cut a block's own closer when its reasoning ends tool-call-shaped, and a stray closer the model quoted earlier then ended the block and leaked the rest; the marked rule then runs once more on what the JSON pass left, since removing a tool-call token from the middle can join a tag ("<thi" + token + "nk>"). The history append stores `full_content` alone, or, for a round with no content (only when the empty retry did not run: a thinking run, a compaction), its reasoning as a `<think>` block (`_marked_round_text`, also the first empty retry's form); plain text is never guessed away, because a phrase list cannot tell reasoning from an answer that starts "I will". The final answer is not spoken on the host speakers: only the thinking fillers are | `summarize_tool_turn`, `_clean_reasoning`, `_join_turn_answers` |

### Step 6b - tool calls the model wrote as text

A model does not always put a tool call in the structured `tool_calls` field. It may write
it into its own content, in whatever dialect it was trained on, and the call then never runs
while the raw markup is shown to the user. **The agent is not made to prefer one format** -
the fallback chain reads the dialects that actually turn up, in this order, each tried only
once nothing above it matched:

| # | Dialect | Parser |
|---|---|---|
| 1-4 | streamed / paren / Qwen-Hermes / Gemma | `_parse_paren_tool_calls`, `_parse_qwen_tool_calls`, `_parse_gemma4_tool_calls` (`agent.py`) |
| 5 | Anthropic `<invoke name>` + `<parameter name>`, including DeepSeek's `<｜｜DSML｜｜invoke …>` token-wrapped form and its spaced variant `<｜｜DSML｜｜ invoke …>` with a bare `calls` wrapper (one Veyllo-served leak; stripping the token alone left `< invoke`, which matched nothing, so three calls never ran and the raw block was the reply); Morph `<tool_use name>`; tool-as-tag `<write_to_file>…` | `extract_xml_tool_calls` |
| 6 | Bare OpenAI wire JSON `{"tool_calls": [...]}` leaked as content | `extract_wire_json_tool_calls` |

Whatever is recovered is dispatched, and `strip_tool_call_markup` removes the raw markup from
what is displayed and persisted.

**Arguments that are not a JSON object are not dispatched.** Whatever lane a call came
through, its arguments are decoded by `decode_arguments` (`vaf/core/tool_dispatch.py`), and
text that is not an object is answered with `Tool Error: the arguments of this '<tool>' call
are not valid JSON (...), so nothing was run`, in the call's own tool message. The loop used
to fall back to `{}` and run the tool anyway: `update_working_memory`, whose parameters are
all optional, answered "Working Memory updated." for a call whose string value the model had
not quoted, the plan it carried was lost, and the next turn worked from the stale one (2 of
560 stored calls). The prefix is not "error", so the "do not retry" nudge stays off: this is
the one failure a retry fixes. The know-how re-feed skips it too, because the tool never ran.
Arguments nested deeper than 100 levels (`MAX_ARGUMENT_DEPTH`) get the same treatment, with
`Tool Error: the arguments of this '<tool>' call are nested deeper than 100 levels, so nothing
was run`: such a value used to raise in the funnel's recursive walks and come back as
`Error executing tool: maximum recursion depth exceeded`, after a two-second pause and an error
line on the console.

**The batch is taken whole.** DeepSeek emits several `<invoke>` blocks inside one
`<｜｜DSML｜｜tool_calls>` wrapper; recovering only the first left the rest to be erased by
`strip_tool_call_markup`, so one of four files was read and nothing said the other three were
not (live incident). Sibling blocks are independent, so an entry naming an unknown tool is
skipped while its neighbours still run - unlike the wire-JSON lane, which refuses its whole
object for one foreign name because that format is a SINGLE structure and a bad name makes
all of it suspect.

**A malformed wire-JSON item refuses the whole leak, too.** An item that is not an object,
a `function` that is not an object, or a name that is not a non-empty string is treated like
a foreign name: `extract_wire_json_tool_calls` returns nothing, no call is built, and the text
stays in the reply as the model wrote it (the strip runs only for recovered calls). The name
rule holds without a name list as well, which is how the coder calls it. The item loop used to
assume objects, so a reply holding `{"tool_calls": [1]}` raised out of `chat_step` and ended
the turn, and a number as the name was dispatched under its repr. Arguments that are a JSON
value but not an object (`0`, `false`, `[1]`) are passed on as JSON text, so
`decode_arguments` answers the call in its own tool message with the type it got; they used to
become `{}` and run the tool with nothing. An id that is not a non-empty string gets a
synthetic one.

**A structured call can arrive in pieces.** OpenAI-shaped providers stream one call as several
deltas that share an `index`: id and name first, then the arguments bit by bit. Google sends each
call whole, and Anthropic's SDK puts its pieces together. `collect_tool_calls`
(`tool_call_recovery.py`) is the one place that joins the frames of `api_backend`, for the chat and
for the librarian. `read_answer` beside it reads a finished answer in one go (text, calls in order,
Anthropic's raw blocks), for a caller that shows nothing while it arrives: the librarian, and the
chat's second request after an empty stream. The other tool-calling loops do not read those frames
and keep their own joining: the coder reads the provider's HTTP stream itself, shows the file while its
arguments arrive, and returns keys it does not know; the two local lanes of the chat (server and
in-process library) fill `streaming_tools`, a shape the loop after them works on. The research and
document agents, the browser agent, workflows and `complete()` send no tools. Guards:
`tests/test_tool_call_frames.py`, `tests/test_librarian_streamed_tool_calls.py`.

**An answer that ends early runs no half call.** In the librarian that is an answer cut at the
reply cap (1024 tokens), one a content filter or an error stopped, and one whose stream stopped
without a finish reason: every answer the model did not end itself (`cost.ended_by_model`). Broken-off arguments are no
JSON and are refused as above. Empty ones would run as `{}`, so `refuse_unstarted_calls` breaks
them off too, and a last call that shows `{}`, which is how Google shows missing arguments. The call
is answered with `Tool Error: ... nothing was run`, calls that arrived whole run, and the model is
asked again. Anthropic's SDK closes cut arguments to an object, so `AnthropicProvider` hands over the
last call of a cut answer without them, in every lane. An answer that failed without a call ends the
librarian's run with the provider's error, and a run in which no call arrived whole ends with
`Error:`, not with a report.

**Every lane knows every dialect.** The main agent, the librarian and the coder each parse
model content on their own fallback path; a dialect only one of them knows means the same
leak "works in chat but hangs the coder". The coder is the one deliberate difference: it
dispatches one call per loop iteration and re-prompts after each result, so a batched leak is
asked for again rather than lost - the main agent's turn ends after its fallback, which is why
it takes everything.

**The XML lanes read in linear time.** `extract_xml_tool_calls` and `strip_tool_call_markup`
find each opener, `>` and closer once and look them up by position (`_Positions`, n log n).
The lazy regexes they replaced rescanned to the end from every opener with no closer after
it: 3.2 s for 128 KB of unclosed `<invoke name="x">`, 27 s for 128 KB of unclosed child tags,
and about 15 minutes for 128 KB of `<tool_use name="a" ` heads, whose head backtracked over
every `name="` before the first `>`. The lane runs twice per generation round (the
model-health guard and the fallback), and each call held the interpreter lock throughout. The
results are those of the regexes, match for match; `tests/test_tool_call_recovery_linear.py`
keeps the regex implementation as its oracle. Named boundaries: dialect 3 is one pass per tool
name, because the result follows the order of the names; the reply length is not capped; and
the `agent.py` text lanes for `<tool_call>`, json fences, Gemma and Qwen, and the coder's own
Formats 0, 0b and 0c, are still quadratic on their unclosed openers (the `<tool_call>` lane:
0.48 s at 32 KB).

Host-speaker TTS (the thinking fillers, `_speak_filler`) only fires for agents
constructed with `host_audio=True`, which is exclusively the interactive CLI
(`_make_cli_agent`). The final answer and the answer chime are not spoken on the host: the
code that did it sat after a check that never let it run, and it was removed with that
check. `_speak` and its gate (`tests/test_host_speech_gate.py`) stay for when it comes back. Headless queue turns, automations, thinking runs, `vaf run -p`,
and embedders are fail-closed silent on the host; browser TTS is a
separate frontend-pulled lane (`message_complete` -> `speak` WebSocket command) and
is not affected by this gate.

## The outward send a person ordered waits for them

Between the assigned identity and the dispatch sits the chat lane's own stage
(`Agent._chat_session_plumbing`, the funnel's `before_dispatch` hook). It is the last point
that sees the final arguments, the identity AND the chat source, and a string it returns
becomes the tool result without the tool running. That is where a send the person ordered in
the web chat is turned into a draft: a mail is built and parked by its own tool, a WhatsApp
message to an explicit number is parked as a call, with a copy of its file, and re-dispatched when
the person says so. A call whose file cannot be kept is answered with the reason, and nothing is
sent or parked (`outbound_hold.HoldRefused`).
Only that surface holds, because the workflow engine and the automations dispatch through the
same funnel with nobody watching.

**The turn ends at the draft.** `_announce_held_send` (the post-dispatch hook, keyed on the
held marker) notes the draft for the round and retires an older waiting draft to the same
person in the same chat (`replace_older_drafts`). Once every result of that round is in the
history, `chat_step` appends the fixed `TURN_ENDS_AT_DRAFT` sentence and returns it: no
further model call, every tool call answered. The turn is not held open for the click: one
chat worker serves every chat by default, so a turn waiting on a person would stall every
other chat and channel for as long as they read. Send wakes the chat instead (a queued wake
turn, `kind="draft"`), Discard ends it. At the start of the chat's next turn, right BEFORE the
input, `_note_decided_drafts` adds one `[Context:` note for every draft of this chat the history created
and nothing since has reported (`outbound_hold.decision_notes`), so the agent learns about a
discard, a replacement or a send from the terminal once. Before, not after: the person's
message stays the last one, which is what `_append_turn_block` needs to place the turn block
ahead of it. The runner stores the note ahead of the user message itself
(`_turn_decision_note`, cleared by the turn binding before every turn because one agent serves every chat), since
the turn's own context persistence starts after the user message.

**A question ends the turn the same way, and so can any tool.** The turn end is a declaration
on the tool: `BaseTool.ends_turn = True`, with `turn_closing(args, result)` saying what the
person reads (default: the result, unless it is an error, after which the model has to go on).
`_chat_post_dispatch` asks it after every call (`_close_turn_if_declared`, keyed on the
declaration, never on a name) and the draft sets the same slot from its marker, because the hold
is the funnel's decision and not the tool's (`_close_turn`). Once the round's results are all
in, `chat_step` ends the turn with the closing. A visible closing is STREAMED like any answer,
so the web chat, the terminal apps and the channels all show it without a branch of their own;
the draft's fixed sentence is not streamed, its card is the answer. Visible wins over the
draft's sentence, and two visible closings of one round are both kept. The first tool that
declares it is `ask_user` in a chat: the question with its `options` as a numbered list is the
answer, and the person's reply, typed or picked, is the chat's next turn. The second is
`user_phone`: its second "not connected" for the same chat within five minutes, with no Veyllo
App connected in between, ends the turn with a sentence in the person's language that the app
is not connected and should be opened (`vaf/core/app_link/phone_tasks.py`, `closing_of`); a
live turn had probed the absent app eight times before.

**What VAF reported is evidence, and the agent can look a draft up.** The result-grounding
judge weighs a reply against the turn's tool results, and a wake turn's text is none: in a live
incident the woken agent answered that the mail was out, the judge called that unsupported,
and the correction told the person the send could not be confirmed. `_turn_reports` now puts
what VAF itself told the agent this turn in front of the judge, labelled `VAF report`: the
decision note, and the input of a wake turn whose kind is a report
(`task_queue.WAKE_REPORT_KINDS`: `draft`, `process`, `confirm`; a timer's text is the agent's own). The
runner says which wake a turn is and hands over the wake's own text (`agent._turn_wake`, from
the queue and cleared after the turn), never the typed text, which anybody can write; the text
as VAF wrote it, because the turn's input opens with the chat's workspace note and would push
the report past the judge's per-entry cut. And the agent can ASK: `list_drafts` reads
the same ledger as the card (`outbound_hold.chat_drafts`, `draft_rows`, `status_line`),
this chat's drafts or one by its ref, in the words `decision_notes` recognises, so a draft it
looked up is not reported to it a second time. Guard: `tests/test_draft_verification.py`.

The rule, the measurements and the named boundaries are in
[`vaf/core/outbound_hold.py`](../../vaf/core/outbound_hold.py); the card and the verbs are in
[WEB_UI.md](../web-ui/WEB_UI.md).

## Loop budgets (so a turn can never spin forever)

| Counter | Purpose |
|---------|---------|
| `empty_retry_count` | retries when the model returns only reasoning / empty |
| `tool_turn_count` | soft reminder ~50, hard stop ~75 tool steps in one turn |
| `_plan_gate_blocks` | gate bounces before proceeding anyway. Workflow launches (`execute_workflow`, `create_agent_workflow` with steps) are never bounced: the call itself IS the plan the gate demands, so the gate SEEDS working memory's plan from the call (template id + variables, or the steps list) and allows it - a bounce here cost a weak model the thread (live incident: bounce, plan set, workflow forgotten, manual steps). Launch calls without a usable plan payload (e.g. `action='list'`) still bounce normally |
| `_anti_spin_streak` | consecutive bookkeeping-only calls before tools are disabled for a turn. The forced text turn explicitly FORBIDS claiming results (an earlier wording said "state your result" - with tools off, a weak model answered by fabricating one, live incident). Two sibling self-poisoning guards close the same loop end to end: the working-memory NOTE FIREWALL (`_working_memory_note_gate`) refuses outcome/progress-claiming notes ("Workflow wurde erfolgreich gestartet", "Web-Suche: läuft") while no non-bookkeeping tool has run this turn - a model that narrates fiction into its notes gets that fiction re-injected as trusted context next generation and then coherently reports work it never did; and RESULT GROUNDING gained a deterministic rule: a final reply asserting tool outcomes after a bookkeeping-only turn is UNGROUNDED without consulting the LLM judge (which had waved exactly this case through). Working-memory note timestamps are now rendered in the user's timezone (they were UTC, misdating the model's own recent actions) |
| `_nonprogress_streak` | consecutive read-only/verify-only tool turns (`list_*`/`read_*`/`get_*`, `list_automations`, `read_automation`, …; NOT `web_search`/`memory_search`, which are genuine gathering) before a nudge then a forced text answer - catches a "verify forever" loop where the work is already done; any mutating/producing tool resets it (`nonprogress_max_turns`, default 6) |
| `_reflexed_classes`, `_reflex_next_round` | the API-error reflex (see "A turn that produces no answer"): at most one per refusal class and turn, and none on the round right after a reflex, so a turn adds at most three provider requests for it, and none for a rate limit, a login, quota or server error, or the network |
| `_model_health_retried` | the model-health re-run: at most ONE per turn, and its forced generation is one generation (the next round is `auto` again), so a turn the score sends back can always end with a text answer |
| `redundant_block_count` | repeated identical tool calls before a nudge. Three layers share it: (a) the adjacent check against the newest tool message (failure retry + immediate repetition; streamed-call lane), and in one CROSS-LANE filter that runs after EVERY parsing lane (streamed AND the XML/JSON/paren/recovery fallbacks - the in-loop-only version was bypassed by fallback-parsed batches, live incident with `streaming_tools=0`) and before the assistant tool_calls message is built: (b) a WINDOWED exact-duplicate check for pure lookups (`_find_redundant_read_call`): an identical read call that already SUCCEEDED this turn is refused with a pointer to its result, unless a mutating tool succeeded in between (fail-open), and (c) an in-batch dedupe that silently drops an exact (name, args) duplicate WITHIN one model response (for a send tool that hole meant a double-send) |
| wall-clock backstop | a generous per-turn deadline (`chat_step_wall_clock_seconds`, default **3600s = 1h**) checked at each tool-turn boundary; independent of tool count or provider speed, it is the last-resort stop for a true infinite/zombie loop and never aborts legitimate long work (the no-progress guard + per-tool timeouts stop the common case far earlier). The 75-turn cap is a secondary guard. |

The gates above are deliberately **bounded** - each blocks a few times, then lets the turn
proceed so nothing hard-locks. The two universal backstops (`_nonprogress_streak` and the wall-clock)
exist because a *slow* runaway (a reasoning provider grinding many varied tool turns, e.g. an agent that
kept re-verifying an already-created automation) evades the count- and 5-second-based guards. Their
config keys are in [CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md) (the `*_gate_*`, `anti_spin_*`,
`nonprogress_*`, `chat_step_wall_clock_seconds`, `result_grounding_*` families).

## Generation rounds

One pass of the main loop is one generation, one provider call: a **round**. A turn has one
round per tool step, and a guard that sends a reply back adds one (the model-health re-run,
a result-grounding correction, the empty-response retry, the pending-task auto-continue, the
too-large retry and the API-error reflex). The stream does not say where one ends, so the
engine marks it, for every lane:

- **Opened at the loop top**, after the stop check and the per-round resets and BEFORE the
  post-tool clear: a record `{"round", "tool_call_ids", "answer"}` is appended to
  `_turn_rounds` (step state, reset with `_turn_failed`; a call with `auto_retry=True`
  keeps counting, it is the same turn) and `round_start` is emitted on the event
  sink. Before the clear, because a host that keeps one display segment per round must have
  switched to the new, empty segment when the clear arrives.
- **Tool ids** at the tool-call commit, the `self.history.append(msg)` of the assistant
  message that carries the calls.
- **`answer`** on the final-answer path, beside `kept_turn_answers.append` and
  `_last_kept_is_final = True`. A reply a guard keeps and sends back is NOT marked: it stays
  in `kept_turn_answers` with `_last_kept_is_final = False`.

`last_turn.rounds` hands the records out as `vaf.TurnRound`s ([OBSERVABILITY.md](../OBSERVABILITY.md),
"Generation rounds"). The retraction names its round too: `_clear_last_assistant_ui` publishes
`clear_last_assistant` on the event port (`agent_events.publish`) with the newest round's number
as `data["round"]`, for the chat of the retry (the agent's own when the thread names none), so a
UI drops that round's bubble and never an earlier round's text. It calls no UI itself: VAF's web
interface is a listener of the port, and so is an embedder's. The background gates stay first:
`_emit_to_web_ui()` (nothing in a context that declares a thinking run or an automation) and the agent's own
`agent_events.runs_in_background` (nothing from a thinking or automation agent, or one marked a
background run, also on a thread that declared nothing); the web listener also sends nothing
for a retraction stamped `background` or one without its `round`.

What a host does with them is the host's. The web chat lane keeps one display segment per
round next to its stored copy (`_ChatTurnStream` in `vaf/core/headless_runner.py`), the stored
copy is unchanged byte for byte, and the turn's answer is stored with the split
(`TURN_ROUNDS_KEY`), see [WEBUI_WEBSOCKET_FLOW.md](../web-ui/WEBUI_WEBSOCKET_FLOW.md). The
stream hears `round_start` as a listener of the turn's agent, added before `chat_step` and
removed in the turn's `finally`, and publishes each round as an `agent_message_update` event of
that agent; the agent's sink slot stays free for its embedder. The TUI opens a new bubble on
every `round_start` after the first.

## Model health: a stuck model or a normal error

A small local model in a long chat can stop acting. Measured in one stored chat on a 4B model:
the person asked in German for ten package installs, the model answered in English that it
would run them, called nothing, and returned the same reply word for word to "ja bitte fang
an", "JA BITTE FANG AN" and "ja". Result grounding then asked for a prose correction, and the
model invented a network restriction. In between, one turn DID call the sandbox and it timed
out: that is a normal error, and it must not count. `vaf/core/model_health.py` tells the two
apart with deterministic signals (no model call) and one cumulative score per chat; the module
docstring holds the full rationale.

| Signal | Fires when (only on a turn in which no progress tool ran) | Weight |
|---|---|---|
| `reasoning_action_mismatch` | the visible reply names a tool of the turn's task set (the router's pick, without riders, discovery and bookkeeping tools) as a whole word | 1 |
| `action_tag_mismatch` | an `<Action>` block matches a task tool with score >= 0.7 (only with `action_tag_enabled`) | 3 |
| `step_repetition` | the reply is >= 0.85 similar to the chat's previous text reply (a bounded head and tail of each) | 3 |
| `language_drift` | a reply of >= 40 characters is in another language than the chat (both detected concretely) | 2 |
| `confirmation_unheeded` | the person's message is a plain yes (<= 40 characters, no `?`), matched with the voice confirmation's vocabulary (`speaker_confirm.parse_reply`) in the chat's language | 1 |
| `user_repeats` | the person's message is >= 0.6 similar to their previous one (the history's last user message, never the stored intent, which the model can write through `update_intent`) | 1 |
| `ungrounded` | result grounding found an unsupported claim in this turn | 2 |

**A question is answered, not re-run.** A message with a question mark of any script
(`vocab.QUESTION_MARKS`, the set the inbox and the voice agent read too) fires none of the
three "should have acted" signals (`reasoning_action_mismatch`, `step_repetition`,
`user_repeats`), and its turn is never re-run, forced or noted. Measured before the rule: four
German follow-up questions about `host_bash` reached mid on the fourth, and the re-run forced a
call of the tool asked about.

**The score.** Each signal counts once per turn. A turn without progress sets
`S = max(0, S_prev + sum(weights) - 1)`; a turn in which a progress tool ran sets `S = 0`, also
when that tool failed. Below 3 nothing happens, from 3 (mid) the turn is re-run once, from 8
(high) the reply after that re-run gets the note. The chat's language is sticky (taken from a
message of the person of at least 20 characters whose language the detector names), so a turn
whose whole text is "ja" keeps it. The score lives in the chat's `model_health.json`
(score, language, time; no text), keyed per session.

**Measured** on 50 stored chats (698 turns, 550 person turns scored, 10 hand-labelled stuck):
mid caught 6 of 10 stuck turns with 0 false crossings, the highest score of any unlabelled
turn was 1.0, and naming a tool at weight 2 instead of 1 already lifted two chats that only
discussed tools to a false mid. Replayed after the question rule (557 person turns, 257 of
them questions): the same turns act as before, and no question turn does.

**Where it runs and in which order.** Only on the user's own turn (`_turn_is_from_the_user`:
no drain, wake, timer, background or thinking run, no sub-agent process, and no allowed set,
under which a forced call could force a send to a contact), for a generation that put an
answer on the screen, called no tool and wrote no call as text either (`_text_tool_calls`, the
step 6b chain, would run that one), never on a generation the person stopped. In phase 7:

1. the generation is scored;
2. at mid or high with the re-run unused: the RE-RUN, and result grounding does not judge
   this generation;
3. otherwise result grounding as before; an unsupported verdict that is not the chain's last
   lifts the score by `ungrounded`, and when that reaches mid with the re-run unused, the
   re-run REPLACES the grounding correction (no correction message, the correction counter is
   not spent): the prose correction is what the stuck model answered with an invented excuse;
4. at high with the re-run spent: the note in the chat's language (seven languages, English
   otherwise) is appended once per turn and streamed, like the grounding note, and grounding
   does not judge that generation, so a reply carries one note, never two;
5. the ledger is written on every exit of a turn that answered: the final answer (phase 11), a
   delegation to a sub-agent (`[ASYNC_ACK]`) and a turn a tool closed (`ask_user`, a draft);
   a turn that ends without an answer writes nothing. Every scored generation writes one `[MODEL_HEALTH] score= level=
   signals= reaction=` line to the backend log and is counted for the `model` row of
   `vaf health` (counts only).

**The re-run.** The reply stays where the person read it and in `kept_turn_answers` (never
retracted). The history gets that reply, then a system note that quotes what the person wrote
this turn (for a plain yes it points at their own earlier message in the conversation and
quotes nothing stored), says that the reasons the reply gave come from no tool result, and
names the tools to call. No tool call is pending between the two, so the adjacency invariant
holds. The next generation is forced where the lane can (`Agent._can_force_tool_call`), and
only to task tools that may be forced (`model_health.forceable`): a fail-closed name list,
`model_health.FORCEABLE_TOOLS`, of VAF's own tools that already run on any turn without asking
the person (`python_sandbox`, `sandbox_exec`, `sandbox_files`, the file readers, `write_file`,
`edit_file`, `web_search`, `webfetch`). That is all it promises: the sandbox's network reaches
the internet and the LAN, a project environment's folder is the real one, a file write is not
revisioned and for a non-admin may land in a joined room's shared folder, and the web tools
send a query the model wrote. A listed tool is forced only when the tool registered under that
name is VAF's own (a custom tool can take a listed name), and never when its contract says
`dangerous`, `system` or `irreversible`. A forced call runs without the sandbox's tool bridge
(`with_vaf_tools` is refused at dispatch, `_forced_call_gate`). Everything else is never
forced: sends, deletes, the room tools (their messages are read by other accounts and agents), `host_process`,
`execute_workflow`, custom and MCP tools. A list of exclusions read from the contracts was
measured first and forced `room_send`, `room_invite`, `host_process` and `execute_workflow`.
Where none is left the re-run runs unforced with the same note. On a provider that restricts
callability separately the resident array stays and the
`allowed_tools` dict carries mode `required`; elsewhere the array is narrowed to the forced
tools and `tool_choice` is `required`. The riders are left out on purpose
(`ask_user` would let the model ask "shall I start?" again). One helper, `_forced_request`,
builds this at all three request sites, and a thinking run's forced node passes through it
unchanged. The local server lane forces (vLLM and llama-server both accept `required`); on the
API lane `ProviderSpec.forces_tool_calls` decides (OpenAI only, see
[PROVIDER_MODES.md](../llm/PROVIDER_MODES.md)); the library lane, an empty task set and a turn
that offers every tool run the same re-run unforced.

**Named boundaries** (with their reasons in the module docstring): no LLM judge, no token
entropy (llama.cpp refuses `logprobs` with tools and streaming), no hand-over of a stuck local
turn to a paid API model, no forced `coding_agent` (a heavy sub-agent whose `deploy_to` reaches
confirmed servers, and a forced coder run on a weak model has frozen a desktop), and tool-call
loops stay with the redundant-call filter, anti-spin and the no-progress streak. Not on the
facade: no host reads the verdict today, and every lane gets
the re-run and the note through `chat_step`.

## A turn that produces no answer

A turn ends without the model's answer in two ways: the backend fails (it raises, it
returns the local server's `[Error] ...`, or a provider's `[API Error from <provider>: ...]`
arrives as a content chunk of its own, `completion.is_failure_chunk`, also after text the
round already streamed), or loop protection stops it (the spend cap, the wall clock, the
hard stop, all carrying `[LOOP_PROTECTION]`). Every one of these exits returns through one
closure, `_end_turn_without_answer`: NOTHING of the text is committed to the history, and
the turn ends. A backend failure is in the stream; a loop-protection note and the local
server's statuses are not (they reach the person as the turn's text or an event), and only
a streamed text is recorded in the turn-local `_turn_failure`, so a host takes off its stored
copy exactly what that copy holds. Hosts read both flags through the public `last_turn`, a
frozen `TurnStatus` (`failed`, `failure`; CORE_AGENT.md), never the fields themselves
(`tests/test_turn_status_layering.py`). What the turn returns depends on whether it had already
answered. A turn whose newest kept answer passed the final-answer path (the pending-task
auto-continue re-entered after it) has answered: it returns its answers and is not failed.
Any other turn failed, `_turn_failed` is set and the text is the return value; that
includes a turn whose newest kept reply a guard (model health, result grounding) had sent
back for correction, because that reply is an unchecked claim whose correction never came.
Both flags are reset at the start of every `chat_step`, like `_turn_closed_by_tool`, which
hosts read as `last_turn.closed_by_tool` (a call ended the turn: the runner then opens no
document editor and corrects no claim). A
failed round's tool calls do not run: they are a stream cut off mid-way. The text is the
engine's, not something the model said: in the next turn's context the model would repeat a
provider's raw answer, a masked key or the owner's spend as its own words, to whoever the
chat is with. So the model also does not know a failure happened: asked "what went wrong?",
it sees its request with no answer after it and usually answers that request again, which
is what "try again" needs. The one exception is the API-error reflex below: for a refusal
the model can act on, it is told within the turn, with a fixed note that quotes nothing of
the provider's text, and the person's screen shows a System status line in place of the
error (the error is shown only when that round fails too). For every other failure the
person's screen shows the error. Every host that stores
the streamed text for a transcript (the queue runner's chat lane and its sub-agent result
drain, the interactive CLI and the TUI) stores it as one message, the way it was shown, and
builds that copy and its mark with `stored_turn_copy(stream, agent.last_turn, clean)` (a
stream that does not end with its failure is marked failed); `vaf run -p` and the chat lane
when nothing streamed store the return value through `returned_turn_copy(answer,
agent.last_turn, clean)`, which takes off a leading `[ASYNC_ACK]` or `[SYSTEM_LOG_ONLY]` and
marks a `[SYSTEM_LOG_ONLY]` notice failed, as it marks a failed turn. The automation prompt lane
judges its run the same way (`returned_turn_copy(answer, agent.last_turn)`): a turn marked failed
is delivered as a failed run and not counted as done, and a turn that answered delivers its return
value (AUTOMATIONS.md, "How a run's outcome is decided"). `last_turn`, `stored_turn_copy`,
`returned_turn_copy` and `model_text` are all on the facade (`Agent.last_turn`,
`vaf.stored_turn_copy`, `vaf.returned_turn_copy`, `vaf.model_text`), so an application that
keeps its own transcript of the stream or of the return value does the same (EMBEDDING.md). Every
reader that builds a model's context from a stored chat reads it through
`session.model_text` (SESSION_MANAGEMENT.md). The runner also answers a contact's failed
turn with a fixed sentence, and a turn that answered first with that answer
(FRONT_OFFICE.md); a room turn that failed posts nothing into its room. Guard:
`tests/test_failed_turn_context.py`.

**The API-error reflex.** A few provider refusals are about what the model produced, and the
model can act on them. On the API lane, a provider failure that arrives before any answer
text of its round (thinking may have streamed; it stays where it is) is sorted by
`api_error_reflex_class` (`vaf/core/agent.py`), fail-closed:

| Class | Provider wording it recognises | Fed back when |
|---|---|---|
| `malformed_call` | the provider refused the tool call the model generated: Groq's `tool_use_failed` / `failed_generation` (also routed by OpenRouter), Gemini's `MALFORMED_FUNCTION_CALL`, a tool name that was not offered | always (once) |
| `content_refused` | the provider's content check: `content_filter`, `content_policy_violation`, OpenAI's `invalid_prompt` | only right after a tool round, whose results are withheld |
| `too_large` | `request_too_large` (the same test as the compression retry above) | only after a tool round, whose results are withheld, and only once the compression retry is spent (also when its own round, on the shrunk history, is refused again) or did not shrink the history |

Only a client error (`APIBackendManager._classify_failure`) can get a class. A rate limit, a
timeout, the network, a server error and every unknown failure (the 402 quota refusal is
one) never do, and neither does a 401, 402, 403 or 404, a key, quota or permission refusal,
or a refused request parameter (`unsupported_parameter`): a note cannot change the account,
and the parameters are the engine's request shape, which the backend heals itself for the
measured cases. Engine faults such as an unanswered tool call or an invalid tool schema
match no marker. The provider's text is not streamed for a class: the history gets one fixed
note per class (`API_ERROR_REFLEX_NOTES`), which quotes nothing of it, a System status line
names the class, and the round is asked again as a new round (`round_start`, no stream
clear). A request-level refusal (too large, content check) would be refused again for the
same history plus a note, so the previous tool round's results are replaced by
`REFLEX_WITHHELD_RESULT` first: ids, names and order stay, so every call keeps its answer
(Rule 4 invariant 1), and the note tells the model not to run the tool again for that reason.
"Previous" skips the rounds of this turn that were refused and asked again (the compression
retry's own round and a reflexed round among them), because nothing of them was committed.
The step is found by the assistant message that called its tools and ends at the next
assistant message (`_reflex_withheld_step`): an earlier exchange that reused a tool-call id
and a tool result a compaction kept apart from its call are left as they are. Results already
withheld do not count, so a step with nothing left to withhold gets no reflex: the request
would be the one just refused plus a note. A failed tool's result is also quoted whole in the
system note after that step (`_tool_error_note`); that copy, inside the step, is rewritten
the same way.
The guard: one reflex per class and turn, none on the round right after a reflex, so a turn
adds at most three requests and a rate limit none. A reflex round that fails ends the turn
the way any failure does, its error is streamed then, and its note is taken back out of the
history (found by identity, wherever a compression left it); withheld results
stay withheld, as the compression after a 413 stays. Every decision is logged in the backend
log (`api_error_reflex: class=...` or `api_error_reflex: no <class> (<reason>)`).
Named boundaries: the `[Error] ...` chunks, the exception path, the non-stream fallback and
the local server lane never reflex (the server lane has its own 400 recovery); the coder,
librarian, browser agent, voice and composer loops have their own model calls and no
measured need. Guard: `tests/test_api_error_reflex.py`.

**A turn that is stopped.** Two things stop a turn before its own end: a Stop pressed for its
chat, and an exception the host's stream callback raises. Both are read by ONE check,
`Agent._take_stop`: it says whether the turn ends here, takes the chat's stop flag away and sets
the turn-local `_turn_stopped`, which hosts read as `last_turn.stopped` (never together with
`failed`, and False for a stop that found the answer finished). Nobody reads a stop out of the
text: a reply may quote the marker. The check is asked before the turn asks any model (below),
at the top of a round, on every chunk of the stream on all three lanes, before each tool and
after a tool round, and on the API lane around the second, non-streamed request an empty stream
gets (what that brings back after a Stop is dropped, since nobody saw it). It writes one
`turn_stopped:` line to the backend log and no narration: a note shown while the reply streams
would cut its bubble in two in the terminal. `Agent._stop_due` is the same question without
taking the flag, for the explicit `@workflow` lane, which asks it between two steps.

*The host's callback.* `chat_step` hands the engine the callback inside `_HostStream`. What the
callback raises is the host's own failure, not the provider's: the first exception is kept, the
callback is called no more, and the next check ends the turn by the same exits as a Stop, so the
text so far is committed (the chunk that raised included), open calls are answered, no tool
starts and no request goes out. Two checks more stand after the stream for a callback that
raised on the last chunk or on a guard's note, because what follows would ask a model for a host
that is gone; and the explicit workflow lane starts no second coder after its last step's line
raised. `chat_step` then raises that same exception; a turn that finished first is committed and
raises it all the same. Only an `Exception`: a `KeyboardInterrupt` leaves at once. Guard:
`tests/test_stream_callback_errors.py`.

*Before the turn.* A Stop that lands before the turn asked anything (the worker has the task,
the chat is still loading or its context is prepared), while the workflow router is asked, or
between two steps of a workflow commits the person's message and the marker and returns the
marker: no router, intent or main request goes out, and the question is not lost.

A stop commits its text: the person ended the turn, and what they see is what they asked for.
Every stop in the loop returns through one rule (`_end_turn_on_stop`): the stopped round's text,
cleaned like any answer (`_clean_reasoning`: its marked reasoning, an unclosed block included,
and leaked tool-call JSON go), after the turn's earlier final answers (`_join_turn_answers`; a
kept reply still under correction is not returned, as in the failure closure). The return
carries the marker exactly when the stopped round wrote no answer text (nothing, or reasoning
only), and for a stop inside a stream the marker is also the last text the callback gets;
reasoning the model had not closed yet is closed in front of it
(`completion.open_reasoning_closer`), or every reader would take the marker for more of it.
A stop seen in the stream ends the round right after the stream, on every lane, before the
model-health check, result grounding, the tool-call parsers and the tool section. The cut
stream's calls are not what the model would have sent (a later call missing, arguments cut
mid-JSON, an Anthropic round without its signed blocks), so the round commits its text only,
the rule a failed round follows; a call written as text is committed as that raw text and
never runs. It used to reach that exit only without a tool call: a call that had already
streamed ran, and the turn asked the model again. The stop before a tool comes after the
batch's `tool_calls` message is committed, so it answers that call and every later call of
the batch with `STOPPED_CALL_RESULT` (calls that ran keep their real results), then the
deferred notes of the calls that ran, then the marker: the shape `_turn_closing` leaves, so
the stored history stays a valid tool sequence (Rule 4.1). Inside a `multi_tool_use.parallel`
wrapper the stop is read before each inner call without consuming it: the inner calls after
the press are recorded as `STOPPED_CALL_RESULT` in the wrapper's result and do not run, and
the batch's own check after the wrapper ends the turn. Named boundaries: a retry's wait
(1-3 s) ends in `continue`, and the loop top sees a stop after it; the emergency loop breaker
still returns with the batch's later calls unanswered, and the local server's request retries
do not check a stop (both measured, separate fixes). Guard:
`tests/test_stop_after_tool_call.py`, with a seeded fuzz over where the stop lands.
The flag these checks read is armed only while the chat runs: `chat_step` declares its turn with
`TaskQueue.turn_running` (as do the facade's `run()` and a task a worker took), and a stop
nobody consumed ends when the chat goes idle, so a Stop pressed after the answer never stops the
next turn (`tests/test_stop_flag_lifetime.py`). A stop that arrives as the turn ends (after its
last check) may find nothing left to stop; it dies with the turn and the next turn is
unaffected: the finished answer is stored, without a notice, and delivered in the account's own
chats; a contact gets nothing from a turn somebody stopped, however late (FRONT_OFFICE.md). The
queue runner has no stop check of its own on a turn: its stream callback never raises, and it
reads `last_turn.stopped` after the turn, puts `*[Generation stopped]*` into the round the stop
hit when the stream does not already end with the engine's marker, and stores the turn like any
other, question included (`tests/test_stopped_turn_is_stored.py`, with a fuzz over the moment of
the Stop). After a stopped turn it neither runs the correction pass nor opens a text in the
editor. A Stop during the summary of a sub-agent's result ends the summary, not the result: the
raw result follows what was said, through the drain's deterministic message. The correction pass
(the re-ask after an answer that claimed a sub-agent runs) is a `chat_step` like any other: a
stop ends it with one notice after what it streamed, and the main answer is still delivered.
That second pass runs after the answer's own end, so it always sends exactly one end
(`message_complete`) of its own: with what it streamed and the notice of a stop, or empty when
it only called a tool or raised. A turn that ends before `chat_step` (a web message for a
messenger's chat, an account without access, an error outside the turn's own handler) ends the
same way, with one plain line saying why (`_close_unrun_turn`); an unexpected error's own text
goes to the log only.
The other early returns keep the old shape (`_turn_failed` stays unset). The emergency loop
breaker (ten tool calls in under five seconds) commits a note that names no internals. The empty
retry's hard limit streams "Model Not Responding" and returns it uncommitted; an API provider
that keeps answering empty never reaches it (measured: it ends in `[SYSTEM_LOG_ONLY]`, which the
runner sends to no channel, after its own delayed retries), so only the local lane can, and the
text names no internals. When the loop ends with no answer at all, the closing fallbacks return
a status (`"..."`, a tool-finished line quoting the start of the last tool result). The queue
runner sends what streamed instead, or its own `[Error] No response was produced`; the facade's
`run()` swaps only a bare `"..."` for the stream and passes a tool-finished line on. None of
them is a backend failure or a loop-protection stop.
