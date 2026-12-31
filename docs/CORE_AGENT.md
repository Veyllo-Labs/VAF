# CoreAgent Reference

`vaf.CoreAgent` (the engine class `vaf.core.agent.Agent`, ~11k lines) is the
advanced embedding surface behind the `vaf.Agent` facade. This page is the
reference for the parts an embedder can rely on; start with
[EMBEDDING.md](EMBEDDING.md) and use the facade unless you need engine-level
control. Design map of the turn loop: [AGENT_LOOP.md](agents/AGENT_LOOP.md).

Stability: `CoreAgent` is part of the declared stable surface at the level
documented HERE (constructor, lifecycle, `chat_step`, `complete`, `execute_tool`,
`set_tool_authorizer`, `set_confirmation_responder`, `set_allowed_tools`, `set_event_sink`, `add_event_listener`, `remove_event_listener`, `set_compaction_hook`, `last_turn`, the accessors below). Underscore-prefixed attributes are
internal; the ones listed at the end are known extension points that may
change with a changelog note.

---

## Constructor

```python
CoreAgent(
    verbose=False,           # extra stdout diagnostics; also un-suppresses llama-cpp stderr
    register_signals=True,   # SIGINT/SIGTERM(/SIGHUP) handlers -> shutdown();
                             # pass False off the main thread (registration
                             # there degrades to a warning no-op)
    config_overrides=None,   # dict merged over ~/.vaf/config.json, in memory only;
                             # api_key_<provider> is passed RAW (not Base64-decoded)
    run_kind=None,           # "chat" | "thinking" | "automation" | None (see below)
    host_audio=False,        # opt-in host-speaker TTS; interactive CLI only
    system_prompt=None,      # persona override (the facade's system_prompt=)
    *,
    backend=None,            # a vaf.ScriptedBackend: answer from a script, offline;
                             # anything else raises TypeError
)
```

With `backend=` the agent's model is the script, whatever the configuration says:
`provider` reads `"scripted"` (in memory only; no configuration value selects this lane),
`_build_api_backend` returns the bound backend for every build, and one backend binds to one
engine (a second one raises ValueError). See docs/EMBEDDING.md, "Running without a model".

Two tools depend on the run kind: `ask_user` is loaded for `"chat"`, `"thinking"` and
`"automation"`, and `memory_tidy` (merging memories, retagging) for `"chat"` only, because a
merge needs a person who can say yes. An agent left at `run_kind=None` has neither
(in a process whose environment says `VAF_BACKGROUND_RUN=automation`, as in a command one of VAF's
automations started, it is built as `"automation"`); an embedded
chat passes `run_kind="chat"`.

Construction is heavy: it loads config, resolves the model, scans and
registers all tools (in-tree, custom dir, pip entry points, MCP), and for API
providers builds the HTTP backend (failures are swallowed; `api_backend`
stays `None`). With `config_overrides` set, `reload_api_backend()` becomes a
no-op - embedded config is caller-controlled.

Unlike the facade, constructing `CoreAgent` directly does **not** set
`VAF_NONINTERACTIVE`: set the env var yourself for headless use. An agent built with
`run_kind="automation"` is non-interactive without it: no plan gate, no question on the store of
open questions, and its workflows open no file or folder on the desktop. So is every agent in a
program that one of VAF's automations started, whatever its `run_kind`. That holds for these
agents alone, so a chat beside them in the same process still asks. The links of a web search
(`ux_auto_open_links`) and the research agent's output go by the declared run, not by the agent's
kind: for a scheduler of your own, turn that setting off or set the variable.

## Lifecycle

```python
agent = CoreAgent(register_signals=False, config_overrides={...})
agent.init_chat()      # builds the system prompt, RESETS history and the chat's
                       # context state (summary, decisions, goal)
agent.load_model()     # local provider only: download + start/reuse the one
                       # llama server on 127.0.0.1:8080; no-op for API providers
...
agent.shutdown()       # idempotent cleanup; safe to call manually
```

- `init_chat(*, keep_chat_state=False)` rebuilds the system prompt from the current
  tools/config, loads the project's `VAF.md` (capped, see below), and resets
  `agent.history` to just the system message. Call it once before the first
  `chat_step`, and again only when you want a fresh conversation. A fresh
  conversation also drops the previous one's context state: the compressed summary,
  the key decisions, the goal and the files and errors noted there, which otherwise
  reach the model on every turn. `keep_chat_state=True` rebuilds the prompt for the
  SAME conversation and leaves that state alone; the engine uses it in exactly two
  places, `load_session_context` after it restored the session's own state, and
  `reload_local_model`, which re-attaches the history. A `chat_step` on an agent that
  holds no conversation (an empty history: `init_chat` never called, or a load that
  failed closed) runs `init_chat()` first, so no turn goes out without the system
  prompt; a history you built without a system message is left as it is. The
  `VAF.md` section is resolved again on every turn (`_project_context_block`):
  from the folder the turn works in upward when no chat source is set (a
  terminal, an embedder; `vaf.work_folder`, else the cwd), and in VAF's runner (web, messaging channels; it sets `_current_chat_source`)
  from the chat's own project folder the runner hands over per turn
  (`_chat_project_dir`), never climbing above the person's own
  `VAF_Projects/<uid8>` - the server's working directory is nobody's project. A
  message typed in a terminal attached to the service is looked up like a
  terminal's own turn, from the folder it was typed in, and an automation and a
  thinking run like a terminal in the service's folder. On every lane the file
  counts only when the agent's account may read it: an administrator and an agent
  that names no account read every file, any other account its own projects, the
  shared folders of its rooms and the skills it sees (`vaf.jail_allows`). So a
  `VAF.md` in the service's folder reaches the owner's automations and no other
  account's.
  The text must be the folder's own: a `VAF.md`, or a `.vaf`, that is a link is
  followed only to a file inside the same folder that the file tools may read
  (`vaf/core/project_context.py`). One that is skipped is said once per process: a
  line in the `backend` log and, for a person who works in that folder (a terminal, an
  embedded agent, a turn typed in an attached terminal), a narration line
  (`new_log`) that says to replace the link with a real file. An automation and a
  thinking run only log it, and so does a turn of an account that may not read that
  folder. A link that leads to no file is neither logged nor told in a terminal and
  in an embedded agent; on VAF's runner, and in a run without an audience, it is
  logged like any other. The model is not told.
- `load_model()` is NOT lazy-called by `chat_step`: in local mode you (or the
  facade, which does this for you) must call it before chatting, else the
  turn aborts with "Agent not initialized". Caveat: it reuses ANY healthy
  already-running server without checking which model it serves - the
  model-aware stop-and-respawn lives in the server manager's start path and
  only runs when no healthy server responded. After changing the configured
  model, call `reload_local_model()` (which routes through the model-aware
  `ensure_local_model`) rather than relying on `load_model()` to swap it.
- `shutdown()` stops background helpers and reference-counts other VAF
  processes before touching the shared llama server, so it will not kill a
  server other sessions still use.

## chat_step

```python
chat_step(
    user_input: str,
    stream_callback=None,      # callable(str) - see OBSERVABILITY.md for delta caveats
    auto_retry=False,          # internal recursion flag; leave default
    skip_input=False,          # skip routing/analysis/prompt rebuild
    disable_workflows=False,   # bypass the workflow router
    disable_tools=False,       # send no tools (tool_choice="none")
    memory_context=None,       # str injected as a "## Memory context" section
    thinking_mode=False,       # background-thinking turn (proactive runs)
    images=None,               # [{data, mime_type, name, ...}] vision input
    force_tool_choice=None,    # thinking_mode only
    allow_memory_search=False, # thinking_mode only
    raw_user_input=None,       # the message before your own enrichment
    typed_input=None,          # the line as typed, when the message also holds files
) -> str | None
```

**`raw_user_input` is what routing reads.** A lane that prepends its own context to
`user_input` (a workspace preamble, a front-office block) passes the person's message
here: the workflow and skill routers, variable extraction and the tool router classify
it, while the model still sees the enriched `user_input`. Without it, routing reads
`user_input`, which is right for a caller that does not enrich. The suggestion notes
`chat_step` prepends itself never reach the tool router either way.

**`typed_input` is what the turn keeps.** When the message holds more than the person typed
(VAF's terminals put the text of a file named as `@path` into it), pass the line as typed:
the chat's goal (`user_intent.md`, which later prompts carry) and the recorded reply to a
background question hold that line. Routing and the model work on the whole message.

**`stream_callback` may carry a `clear(keep="")` method** when you store what it
received as the turn's answer. The engine calls it before the generation that follows a
tool round (so announcements like "I will check the page..." do not pile up in the stored
answer) and when it retracts an empty generation. `keep` is the turn's already-validated
answers, joined, or "" when there are none: restart your buffer from it, because the person
has already read that text. It is not streamed again; with `round_start` on the event sink
you can still show it in the round that wrote it. A `clear()` that takes no argument still
works: it is called, and the kept text then arrives as one ordinary chunk. A callback
without `clear` (a plain function) never sees any of this. `Agent.run` passes the call on to
the object given as `on_token`, but only to a `clear` with a parameter named `keep`
([EMBEDDING.md](EMBEDDING.md), "Streaming").

Runs one full turn: routing, system-prompt rebuild, context compression, the
LLM/tool loop (with loop budgets), guardrails, persistence.

**`memory_context` is a string you supply; the section around it is the engine's.**
The engine wraps it in the `## Memory context (relevant to this query)` heading and
its guidance sentences, falls back to a "no memories found" variant when you pass
nothing, and appends its own Cross Chat Hint block underneath when the caller's
scope has matching other chats (`cross_chat_hint_enabled`). The result is spliced
into a copy of the first system message, never into `agent.history`.

Several production sites in this repo hand-roll "retrieve snippets and hand them to a
prompt" (the `memory_rag_k` clamp itself now exists once, in `turn_memory_context` -
four lanes used to repeat it), and the headless
runner splices seven further ad-hoc context blocks inline. That is the measured
case for a general context-contributor seam on the public surface. It has not been
built: no feature so far has needed a second labelled sub-block, and until one
does, a registry would be speculative. The number is recorded here so the decision
starts from a measurement rather than a hunch.

**Return contract - read this before using the value.** `chat_step` streams
the answer and returns it:

- On a normal completion it returns the turn's answer: every answer of the turn
  that passed the final-answer path, joined with a blank line (the pending-task
  auto-continue can add a second). Each answer is the text the person saw, never the
  reasoning channel's text, with the reasoning stripped where the model marked it (its
  reasoning channel, which a local engine streams as `<think>`, or its own
  `<think>`/`<thinking>` tags in any case, an unclosed one cutting to the end); plain
  text is never guessed away as reasoning. Narration before a tool call
  ("I will check...") is streamed but is not part of it. Only a loop that ended
  with no answer at all returns a status: the placeholder `"..."`, or a
  check-mark-prefixed `"Tool '<name>' finished: ..."` line when it ended on a tool
  result. The facade's `run()` returns the same answer and falls back to the
  cleaned stream for a bare `"..."`.
- `None` means no backend (call `load_model()` / fix the provider), a local
  server error, or an inference exception.
- Meaningful strings are returned for: workflow results, errors
  (`[Error] API backend failure: ...`, `[Error] Server rejected ...`), user
  stop (`[Generation stopped by user]` exactly when the stopped round wrote no
  answer text, nothing or only reasoning; a mid-stream stop after answer text
  returns that partial answer instead, cleaned like any answer; either way
  after the answers the turn had already given; read `last_turn.stopped`, not the
  text, to know that a turn was stopped), loop protection
  (contains `[LOOP_PROTECTION]`, prefixed by a warning emoji - match by
  substring, not prefix: the safe side, which also catches a reply that
  quotes the marker; the engine's own `completion.is_stop_note` checks for
  the marker at the start, after that emoji), async sub-agent acks
  (`[ASYNC_ACK]...`), and handled degradations (`[SYSTEM_LOG_ONLY]...`).
- A provider's own failure is not a return value: the backend yields it as a content
  chunk, `[API Error from <provider>: <raw answer>]`, so it reaches `stream_callback`
  and the stored answer, also after text an earlier round streamed. The exception is a
  refusal the API-error reflex answers (below): its chunk is not streamed, a System
  status line is logged instead, and the chunk reaches the stream only when the reflex
  round fails too. The `[Error] ...`
  statuses above are streamed as well. `vaf.is_error_reply(text)` recognises both
  shapes; ask it of the accumulated stream before the text goes to anybody who must
  not read internals (the raw answer can carry a masked key, a path, an id).
- A turn that ends without the model's answer, a backend failure (either shape above,
  the provider's sentinel arriving as its own chunk), a loop-protection stop, or no
  backend to run it on (`chat_step` returns None, the facade's `run()` an empty text),
  commits NOTHING to the history: `history[-1]` is then not an answer, the failure or stop
  text is the return value only, and `last_turn.failed` is True. When the turn's newest kept
  answer had passed the final-answer path (the pending-task auto-continue re-entered after
  it), it has answered: it returns its answers and `last_turn.failed` stays False. A turn
  whose newest kept reply was still under correction (a guard flagged it) fails.
  `last_turn.failure` holds the failure text when it was streamed (a backend failure); a
  loop-protection note and the local server's statuses are never streamed, and leave it
  empty. The model never reads that text as its own words in a later turn. The one
  thing the model is told is the API-error reflex: a refusal it can act on (a malformed
  tool call, a content check or a too-large request after a tool step) gets a fixed note
  and one more round within the turn, never the provider's text; when that round fails
  too, the note is taken out of the history again. The previous tool step's results,
  replaced for a content or size refusal by a fixed "result withheld" sentence, stay that
  way (docs/agents/AGENT_LOOP.md, "A turn that produces no answer"). A caller that
  stores the streamed text apart from the history builds its copy and the metadata to
  store it with through `vaf.stored_turn_copy(stream, agent.last_turn, clean)`: the answer
  and the failure are cleaned apart with the caller's own cleanup (None keeps the stream),
  the failure is recorded as the copy's tail, and a stream that does not end with its
  failure is marked failed. A copy that is the return value is built with
  `vaf.returned_turn_copy(answer, agent.last_turn, clean)`: it never holds a failure that
  followed an answer, but it can begin with `[ASYNC_ACK]` or `[SYSTEM_LOG_ONLY]`, status for
  the host that is never streamed. The head is taken off, so the copy reads as the live
  history does, and a `[SYSTEM_LOG_ONLY]` notice is kept as a failed turn, like
  `last_turn.failed`. Whatever builds a model's
  context from a stored chat reads each message through `vaf.model_text()`, which leaves a
  failed turn out, takes the failure off as the copy's tail and drops a message whose
  recorded failure it cannot take off there; an assistant message stored with a leading
  `[ASYNC_ACK]` before the head was taken off is read without it, and one with a leading
  `[SYSTEM_LOG_ONLY]` counts as a failed turn. VAF's own readers and hosts do exactly this.

An exception out of `stream_callback` ends the turn like a stop, on every lane: the callback
is called no more, the text so far (the chunk that raised included) is committed, no further
tool starts and no further request is sent, `last_turn.stopped` is True, and `chat_step` raises
that same exception once the turn is put away. If the turn finished before the engine looked
again, the answer is committed and the exception raised all the same. A `KeyboardInterrupt`
leaves at once. It is not an `[Error] ...` and never a failed turn.

A running turn is stopped with `vaf.stop_session(session_id)` (underneath,
`TaskQueue().stop_chat`). The engine checks before the turn asks a model anything (the message
is then committed with the marker, and nothing is asked), at the loop top, between stream
chunks, before each tool (the calls inside a `multi_tool_use.parallel` wrapper included) and
after a tool round; a stop in the stream runs none of that round's tool calls. The flag is armed
only while the chat's turn runs (a task a worker took from the queue, or a `chat_step` or
`run()` in progress: `chat_step` declares itself with `TaskQueue.turn_running`), and it ends
when the chat goes idle, so a stop that found nothing running does not stop the next turn.

## complete

```python
complete(prompt, *, max_tokens=512, temperature=0.2, timeout=None,
         strip_think=True) -> Optional[str]
```

One completion with this agent's backend - no tools, no history, no memory. The
opposite return contract from `chat_step`, on purpose: the RETURN VALUE is the
answer (reasoning stripped), or `None` when no backend answered; it never raises
and never returns an error message dressed as content, so the result is safe to
store without inspection. The conversation is untouched - a `chat_step` after a
`complete` sees nothing of it.

Backend dispatch follows the documented selection order with the compound gate
(an API provider whose backend failed to initialize falls through to the local
lanes, exactly as `load_model` does), and the API lane reuses `self.api_backend`,
so an embedder's passed keys and the attached event sink travel with the call.
The shared mechanics live in `vaf/core/completion.py` (metadata-frame filter,
error-sentinel handling, the local `enable_thinking:false` lane that never
starts the server); `BaseTool.query_llm` and several CLI features consume the
same primitive.

## execute_tool

```python
execute_tool(name: str, args: dict) -> str
```

Dispatches one tool through the full pipeline, in this order: policy
evaluation (admin-only and channel blocks return `Security Error: ...`), the
interaction gates and the confirmation gate (see
[EMBEDDING.md](EMBEDDING.md) "Headless safety" and "Security posture"), the
`tool_start` event, then schema validation/repair of `args` (invalid input
returns `Tool Error: invalid arguments ...` without dispatch), runtime kwarg
injection (identity, and the chat for a tool that declares `session_id`, from the
tool's own `identity_kwargs` declaration - see
[TOOL_ROUTER_ARCHITECTURE.md](agents/TOOL_ROUTER_ARCHITECTURE.md); the file tools'
session and workspace per tool), and bounded execution with per-tool
timeouts and stop polling. Event schema: the
[event sink](OBSERVABILITY.md). Always returns a string (tool result or
error text).

That pipeline is not private to the chat turn: it lives in
`vaf/core/tool_dispatch.py` as `ToolCaller`, and an embedder can run a tool
through the very same object (see [EMBEDDING.md](EMBEDDING.md), "Running a tool
yourself"). What `execute_tool` adds on top are the stages that belong to a chat
turn specifically - the plan and reply gates, the session plumbing, the router
bookkeeping - and it adds them as hooks into the shared pipeline rather than as a
dispatcher of its own.

A refusal is told apart from a tool that ran by the funnel, not by the text:
`ToolCaller.call(name, args)` returns a `ToolCallOutcome` whose `dispatched` is
False for every stage that turned the call away before `tool_start`, and
`chat_step` reads it from the same dispatch (`execute_tool` is that outcome's
`result`). A call refused at any of those stages is inert for the tool-learning
lane (see [WHARE_WANANGA.md](memory/WHARE_WANANGA.md)). The outcome also carries
`advised_tools`, the tools the answer told the model to use next (`vaf.advise_tools`,
filtered for this caller by the funnel's own stages), and `chat_step` adds them to the
turn's tool set for the rest of the turn, so a refusal that says "call X instead" is
followed by a request that can call X.

The workflow engine builds one `ToolCaller` per run for its non-spawn steps, with
its own differences as arguments (no confirmation gate, no tool events, no
truncation); spawn-mode sub-agent steps call the tool directly. Exactly which
stages apply where: "Evaluation order" in
[TOOL_ROUTER_ARCHITECTURE.md](agents/TOOL_ROUTER_ARCHITECTURE.md).

## Deciding about a tool call

```python
set_tool_authorizer(authorize: Callable[[ToolRequest], None] | None) -> None
```

Consulted on every dispatch that got past policy, before the confirmation gate.
The callback answers with `request.deny(reason)`, `request.ask(reason)` or
`request.allow()`; answering nothing means having no opinion and the call
proceeds unchanged, so a forgotten answer is the status quo rather than a silent
approval. `allow()` skips the confirmation question for that one call and cannot
reach a policy-blocked tool. An exception inside the callback is treated as a
refusal - the opposite polarity from the event sink, deliberately: a broken
observer must not fail a run, a broken guard must not become no guard. In-process
only; it does not cross into the coder sub-agent. Semantics and the full request
shape: [EMBEDDING.md](EMBEDDING.md).

## Who answers a confirmation

```python
set_confirmation_responder(responder: Callable[..., str] | None) -> None
```

The function that answers "allow this tool?" for this agent, called as
`responder(tool_name, reason, **keywords)` with the optional keywords it declares
(`preview`, `choices`, `gate_id`, `args`, `question`, `session_id`, `user_scope_id`,
`event`), returning `"allow_once"`, `"allow_chat"`, `"allow_always"` or `"cancel"`;
anything else, and an exception, cancels the call. A registered responder is asked even
under `VAF_NONINTERACTIVE=1`. Without one, an agent bound to a chat and not
non-interactive puts the question on the store of open questions
(`vaf.wait_for_confirmation`, answered through `vaf.answer_confirmation`); any other agent
refuses at once and never prompts a terminal. A background run (`run_kind` "thinking" or
"automation", `_background_run`) and a turn another agent asked for are never asked. A
non-callable raises `TypeError`; `None` detaches. Contract: [EMBEDDING.md](EMBEDDING.md),
"Asking your users".

## Fixing which tools the agent uses

```python
set_allowed_tools(names: Iterable[str] | None) -> None
```

Holds the agent to a set of tool names, for offering AND execution, until lifted with
`None`. `visible_tools()` becomes the registry inside the set, so the schema and every
surface that names a tool to the model agree with it, and the tool router is not asked:
the set is the turn's tool set, with nothing riding along. `execute_tool` hands the set to
the dispatch funnel (`ToolCaller(allowed_tools=)`), which refuses any other name with
`Security Error: ...` before the policy stage. No identity is exempt, unlike the account
allowlist: the set exists for an agent that answers somebody else under its owner's
identity. An empty set allows nothing; a bare string raises `TypeError`. Every call clears
the current step's tool scope. While a set holds, `chat_step` does not run the workflow
router (an explicit `@workflow_id` would otherwise run a workflow past the set) and
handles `thinking_done` inline only in a thinking turn and only when the set names it; a
refused call is inert (the tool-learning lane neither re-feeds nor re-learns from it, see
[WHARE_WANANGA.md](memory/WHARE_WANANGA.md)). A turn under the set is a person but never
the agent's own user (`_turn_is_from_the_user`): it neither answers nor clears a question
the agent has open on its user (the ask-first latch, a background or automation question
and its handoff), does not set the ask-first latch itself, and `build_prompt` gets no
last-interaction record, so the prompt has no `last_interaction` or `prior_topic` line. Not inherited by a
sub-agent or a workflow that a tool in the set starts. Contract:
[EMBEDDING.md](EMBEDDING.md), "Which tools this agent may use".

## Putting state back after a compaction

```python
set_compaction_hook(hook: Callable[[dict], str | None] | None) -> None
```

Fired right after a structural compaction, on both paths that compact (the check at the
top of a turn and the session-load pass), with `info = {"before", "after", "tokens",
"session_id"}`. A returned non-empty string is appended to the history as one system
note: the seam for what a summary loses. The hook cannot edit the history and runs outside
the tool loop. Bounded by `COMPACTION_HOOK_SECONDS` (a timeout is "nothing to add") and
forgiving: an exception is swallowed and logged, the event sink's polarity, because a
broken observer must not fail a run. `visible_tools()` beside it is the one answer to
"may the model see this tool": the registry minus `_excluded_tools` and, while an allowed
set holds, inside it; read by the schema, `list_tools`, `search_tools`, the router prompt,
the system prompt's tool documentation and the sandbox's tool bridge alike. `execute_tool`
still runs a hidden tool, but never one outside the allowed set.

## Observability and accessors

- `set_event_sink(callable)` - structured `round_start` (one per generation of a turn,
  before its first chunk) and `tool_start`/`tool_end`/`gate_required`/`gate_decision`
  events; full schema in [OBSERVABILITY.md](OBSERVABILITY.md). One slot, plain dicts: the
  first of the agent's subscribers, called before its listeners, and it never receives
  the UI events below.
- `add_event_listener(listener)` / `remove_event_listener(listener)` - every event of this
  agent as a stamped `vaf.AgentEvent` (chat, account, turn, step, room, run kind): the
  sink's vocabulary plus the UI events `tool_update`, `context_status`,
  `context_checkpoint`, `real_context_payload` and `cross_chat_hints`. Synchronous on the
  publishing thread, after the sink, in the order added; a copy per listener; a raising
  listener is skipped. `vaf.add_event_listener` hears every agent of the process. Contract
  in [EMBEDDING.md](EMBEDDING.md), "Showing what the agent does in your own UI".
- `get_token_usage(*, include_tools=True) -> (used, max)` - provider-appropriate context usage;
  `include_tools=False` leaves the tool schemas out (the agent's own counts before a turn's
  tools are routed use it).
- `last_turn` - how the most recent `chat_step` ended, beside its text: a frozen
  `vaf.TurnStatus(failed, failure, rounds, stopped, closed_by_tool)` (see the return
  contract above).
  `stopped` is True when a stop, or an exception out of `stream_callback`, ended the turn
  before its own end; never together with `failed`. `rounds` is
  one `vaf.TurnRound(round, tool_call_ids, answer)` per generation of the turn, numbered
  as the `round_start` events were; it is outside equality, so `last_turn ==
  vaf.TurnStatus()` still means "answered, nothing failed, not stopped". `closed_by_tool` is
  True when a call ended the turn (a tool that declares `ends_turn`, a draft or a
  confirmation that waits for the person), so the text is that closing; outside equality too. Reset at the start
  of every `chat_step` (the internal fresh retry keeps counting, it is the same turn); read it
  right after the turn, before another one runs on this agent. Before the first turn all
  fields are empty. The facade's `Agent.last_turn` is the same reading.
- `history` - the OpenAI-style message list (the system prompt is
  `history[0]`).
- `get_live_session_subagents()` - session-scoped, heartbeat-verified list of
  running sub-agents (use this, never process-global state).
- `restore_context()` - build the history again from the stored chat the agent is on, after a
  compression shortened it; `False`, with nothing changed, when there is no stored chat to read
  or it cannot be built up again.
  Messages not saved to the chat are not in it.
- `load_session_context(session_id, *, force=False, keep_identity=False)` - swap the agent onto a persisted
  session: declares the session first (so the system prompt is built for its workspace
  and its working memory, never for the chat being left), starts from a clean context
  state and restores the session's own saved one when it has one, rebinds identity from
  session metadata, re-inits the prompt, and replays messages preserving tool-call
  linkage. A session without saved context state (no file yet, a new chat) carries
  nothing of the chat the agent served before. A rebuild of the session the agent is
  already on is the same conversation: the loader neither resets its live provider
  state (the context state and any other registered provider) nor restores the saved
  snapshot over it. (The context broadcast that ends every load
  and every turn still reloads the session with the state registry, so a session WITH a
  saved snapshot gets that snapshot back; the boundary is named in `_enter_session`.)
  If the load raises after the session was declared, the agent fails closed: no
  history, no context state, no current session (neither `current_session_id` nor the session context
  variable the tool dispatch reads first), no working memory bound, and the identity
  the caller bound before the load rather than the one the target's file named. The
  next call rebuilds rather than returning early on a chat it never loaded.
  It returns immediately when the
  agent is already on that session; `force=True` rebuilds anyway, which is what a
  rewind or any out-of-band edit of the stored transcript needs, because the
  in-memory history is otherwise authoritative and the agent would keep answering
  from a version the store no longer holds.
  `keep_identity=True` keeps the identity the caller bound before the load: on the
  success path the caller's scope and account name are put back over the session's
  stored owner, forward only (a field the caller left None keeps the session's, and the
  role is untouched because a load never writes it). Bind the caller's identity, then
  load with `keep_identity=True`; that is what the queue runner's turn binding, the
  thinking lane, the facade with a `user_scope` and the terminal app do. The system
  prompt the load builds still names the session's owner; the next turn builds its
  prompt from the kept identity.
- Hot reload: `reload_builtin_tools()` (new in-tree files only),
  `reload_custom_tools()`, `reload_mcp_tools()`,
  `reload_api_backend(*, force=False)`.
- `reload_api_backend(*, force=False) -> bool` is the supported way to move **one**
  running agent to a different provider or API key, and it is the whole job: it takes a
  swap lock, refuses to touch an agent built with a `ScriptedBackend` (a provider change on
  disk would replace the script with a real backend), a sub-agent pinned via `VAF_PROVIDER`
  or an embedded agent with `config_overrides`, builds the backend through `_build_api_backend` (so an embedded
  `api_key` reaches it), reattaches the structured event sink, drops the local stack on
  `local -> cloud` (`use_server=False`, `llm=None`, and `stop_server()` on **its own**
  `ServerManager`), resets the tokenizer and refreshes `model_display_name`. On a failed
  build it reports `False` and leaves the agent on its previous backend rather than
  stranding it with none. Returns `True` when the active backend actually changed.
  **It can only stop a server it owns.** In the desktop/tray product the `llama-server`
  child belongs to the tray's module-level `ServerManager` (`vaf/tray.py`), not to the
  agent, so `agent.server` is `None` there and the loaded GGUF stays resident across a
  provider switch (verified on a single running instance). A WEIGHT swap is different:
  `reload_local_model()` goes through `ensure_local_model`, which stops a foreign server
  by force (`force_external=True`) - the same guarantee the voice-model lane relies on.
  **Pass `force=True` when the provider may be unchanged
  but the key may have moved** - the default skips that case, which is why a config-reload
  that does not know which key changed must force. Do not reassign `provider`,
  `api_backend`, `use_server` or `llm` by hand; guarded by
  `tests/test_provider_swap_single_implementation.py`.
  With provider `local` it also follows a changed `model` setting (while the provider stays
  the same, only with `force=True`): `filename`, `repo_id`, `model_path` and the model
  identity then name the new file, resolved by the resolver the server start uses. It
  downloads and starts nothing. It leaves the file alone under a `VAF_MODEL_OVERRIDE` pin
  and while the weights are loaded in this process, and does not follow yet while the file
  is missing, inside a turn of the agent, or while another agent of the process is in a turn
  on a different file; call it again later (`force=True`), or use
  `reload_local_model()`.
- **What it does NOT re-derive**, so a caller knows where the line sits. `prompt_manager`
  and the model name inside the system prompt are built by `init_chat()`;
  `context_manager` and the `n_ctx` it was sized with are built once in `__init__`; and the
  model server is not touched. So a **provider or API-model change is fully served** by
  this method, a **local model change** too where something else loads the server (VAF's
  runner does before every turn), while **`reload_local_model()`** (below) moves the agent
  and the server in one call, and only **`n_ctx` still needs a new agent**.
  Calling `init_chat()` to "finish" a reload is a trap: it resets `history` to the
  system message and drops the conversation's context state, which is fine when the
  caller already discarded the agent and destroys the conversation when it did not.
  VAF's terminal app uses both reload
  methods and leaves `n_ctx` to a restart.
- `reload_local_model() -> bool` is the weight-swap counterpart: it re-resolves
  `filename`/`model_path` from the live config, makes the ONE llama server hold that
  GGUF (`ensure_local_model` - model-aware, blocking, stops a foreign server by
  force, and passes the configured `n_ctx`/`gpu_layers` so a swap cannot reset
  the user's sizing to the defaults), recomputes the identity the tool-call parser gates on
  (`model_display_name` / `is_gemma_local` / `model_mode`, via
  `_apply_local_model_identity`, the same single source `__init__` uses), rebuilds
  the system prompt through `init_chat(keep_chat_state=True)` and RE-ATTACHES the
  conversation tail, so the conversation keeps its context state as well, then
  re-points session persistence. It refuses (False, untouched) under a
  `VAF_MODEL_OVERRIDE` env pin, a non-local provider, or library mode (`self.llm`
  holds the weights in-process). A failed server start also returns False but keeps
  the fields at the new resolution: the config is the source of truth and the in-turn
  connection-retry relaunches from these fields. Guarded by
  `tests/test_reload_local_model.py`.
- `reload_all_api_backends(*, force=False) -> int` (module level in `vaf/core/agent.py`)
  is what a CONFIG CHANGE should call. It applies the above to every agent alive in the
  process and returns how many changed. **This sentence used to read "the only supported
  way" about the singular form, and that wording was the defect**: a process routinely
  holds several agents - the headless runner builds one per `parallel_main_workers` -
  so re-applying to the agent a code path happens to hold repaired one of them and left
  the rest on the previous key until a restart. Five call sites had each hand-rolled that
  same mistake. The broadcast needs no policy of its own: the `VAF_PROVIDER` pin and the
  `config_overrides` guard live inside the per-instance method, so it reaches exactly the
  agents meant to follow the file. It never raises - one agent refusing must not stop the
  rest from being repaired. Agents are held weakly; note that an Agent stays reachable until
  its `shutdown()` anyway: `__init__` hands it to the process's one exit handler
  (`_stop_server_at_exit`), which keeps a list of the agents it may have to stop a model
  server for. `shutdown()` takes an agent off that list when it neither uses the local model
  server nor started one, so an API agent you drop after it is freed. One with a part in the
  server stays for the life of the process, and so does one that registered signal handlers
  (`register_signals=True` on the main thread), which hold it; off the main thread none are
  registered.
  Deliberately NOT on the public facade: it declines for every agent built with config
  overrides, which is every agent an embedder builds the documented way. See
  `tests/test_api_backend_broadcast.py` and the boundary in `docs/EMBEDDING.md`.

## Concurrency contract

One `CoreAgent` holds one conversation and one identity at a time and is
effectively **single-threaded**: per-turn state lives in instance attributes,
`history` and `tools` are mutated without locks. Do not call `chat_step` on the
same instance from two threads. Multiple instances in one process (each on its
own thread) are the intended parallel pattern. Pass `register_signals=False` off
the main thread (the facade always does). The engine's `chat_step` is synchronous
and blocks; the facade offers `await agent.run_async(...)`, a thread-executor
wrapper over `run()` (not a natively async engine).

VAF's runner is the one place that moves ONE engine between conversations: a
worker's agent serves every chat and every account of the machine. It does so only
through its turn binding, `vaf.core.turn_binding.bind_turn(agent, TurnBinding(...))`
before a turn and `end_turn(agent)` after it, from all three of its lanes (a queued
task, an agent room's turn, the summary of finished sub-agent work). Without it, one
turn ran on what the previous one left: another account's context summary in the
system message, the previous chat's tools in the tool array, a room turn inside the
chat loaded last, a user's chat summarized with the previous turn's admin role.

## Advanced identity/scoping attributes

Every attribute a `CoreAgent` carries has one of five lifetimes, listed in
`vaf.core.turn_binding.AGENT_STATE` (guarded against the code by
`tests/test_turn_binding.py`): **engine** (the agent's life: config, backend, tool
registry and caches, hooks, the lane flags below), **step** (reset by `chat_step`
itself), **chat** (one conversation: the history, the context state, the working
memory, the recent tools; swapped by `load_session_context`, started fresh by
`init_chat`), **account** (one account's state, which the binding neither swaps nor
resets; the ask-first latch `_pending_user_question` follows the bound identity: the engine
keeps it per account, so rebinding to another identity neither clears nor reads the previous
identity's open question; NAMED BOUNDARY: the room reply streak is keyed by room and cleared
by any account's person, see the module docstring) and **binding** (one turn: the identity, the source and the turn markers). Inside VAF a
binding attribute is written only by `bind_turn` / `end_turn`, by
`vaf/core/identity_binding.py` (the identity, which the facade and the terminal lanes
bind directly) and by the engine itself, never by hand (guarded by
`tests/test_runner_turn_binding.py`). NAMED BOUNDARY: the module is internal, not on
the facade. The facade fixes its scope at construction and moves its engine between the
account's conversations with `Agent.load_session_context` and `Agent.new_session`, which
check the chat's owner and load with `keep_identity`: the session half of a binding. A
binding also needs a chat source and writes the turn markers (a Front Office set, a
contact, a room turn) that only a lane serving other people's queued turns decides, and
the facade is a terminal lane with neither. The ones an embedder meets (they are underscore-prefixed: subject to
change, announced via changelog):

| Attribute | Effect |
|---|---|
| `_current_username`, `_current_user_scope_id` | identity injected into tools, memory scoping |
| `_current_user_role` | `"admin"` unlocks `admin_only` tools |
| `_current_chat_source` | e.g. `"telegram"` - activates channel restrictions |
| `_background_run` | marks automation runs (suppresses UI pushes); an engine flag, set once by the lane that built the agent |

The first three are written through `vaf/core/identity_binding.py`, never by hand:
`bind_identity(agent, identity)` writes all three unconditionally, so a field the new
turn does not carry clears the previous one, and `reassert_identity(agent, identity)`
writes only fields that carry a value, for the lanes whose caller identity outranks the
session's after `load_session_context` (which calls it itself with `keep_identity=True`). The scope is stored as supplied and never coerced
to `uuid.UUID` - see [platform/UUID.md](platform/UUID.md) for why.

For multi-user servers, every scoped datum must key on the user scope - read
[USER_ISOLATION.md](security/USER_ISOLATION.md) before building on these.
