# Observability: Streaming, Events, and Machine-Readable Output

How to watch what an embedded or scripted VAF agent is doing. VAF exposes three
channels per run, plus an NDJSON CLI mode that combines the first two for
non-Python integrations.

| Channel | Carries | How to attach |
|---|---|---|
| Text stream | the model's output as it is generated | `Agent.run(prompt, on_token=...)` or `chat_step(..., stream_callback=...)` |
| Event sink | structured tool/gate events and the start of every generation round (dicts) | `CoreAgent.set_event_sink(callable)` |
| Event listeners | the sink's events plus the UI events (tool cards, the context gauge, the files and documents a tool announces, the account and chat signals such as a changed inbox, a notification, the memory snippets or an unread mark, the live views of VAF's sub-agents and browser, a streamed round the agent takes back, in VAF's chat runner the turn's text, its end, the context figures, the model state and the sub-agent results it delivers to a chat, in VAF's terminal the turn's state, text, end and context figures, an automation's result or a thinking pass's question as a bubble of its own, the Workflow Runtime panel, the document panel and a piped sub-agent's output lines), each a stamped `vaf.AgentEvent`; any number of them, per agent or for the whole process | `vaf.add_event_listener(fn)`, `Agent.add_event_listener(fn)` |

The sink is one slot per agent and the first of that agent's subscribers: it gets
each event's original dict before any listener, and it never receives a UI event.
The one exception to "original": while the chat holds a credential (one the person
typed or a background run's prompt gives in a credential phrase, or one the agent stored), the sink and every listener get
a copy with it hidden, `[redacted]` or `[VAF_SECRET_<NAME>]`
([EMBEDDING.md](EMBEDDING.md), "A chat's credentials are hidden in every event").
`set_event_sink`/`on_event` and `vaf prompt --output-format stream-json` therefore
keep exactly the vocabulary of the table below. The listeners and their stamps are
documented in [EMBEDDING.md](EMBEDDING.md), "Showing what the agent does in your
own UI".

Audience: developers embedding VAF ([EMBEDDING.md](EMBEDDING.md)) or driving it
as a subprocess. The Web UI uses its own WebSocket channel (see
[WEBUI_WEBSOCKET_FLOW.md](web-ui/WEBUI_WEBSOCKET_FLOW.md)). Its tool cards, the
context gauge, the prompt X-ray, the cross-chat hints, the file chips, the documents it
opens, the refetch signals of the inbox, the rooms, the calendar and the Veyllo App room,
the notifications, the memory snippets, the learning banner, the unread marks, the held
drafts and the live views of the sub-agent and browser windows (the coder's project and
code, research and document progress, the librarian, learning progress, browser
screenshots and steps) come from VAF's web interface listening to every agent of the
process (`add_event_listener`; a tool announces a file with `vaf.announce_file` and a
changed list with `vaf.announce_change`; a sub-agent child's listener relays its views to
the server); its chat
lane also installs a sink of its own for each turn, takes it off when the turn
ends, and reads only `round_start` from it, to show each generation round as its
own bubble. The confirmation dialog has a lane of its own.

---

## The text stream

`on_token` (facade) / `stream_callback` (engine) is called with raw text
deltas on the thread that runs the turn. Expect more than prose:

- Reasoning models: explicit reasoning is bracketed with synthetic
  `<think>` / `</think>` markers; inline `<think>` tags from the model are
  passed through as-is.
- Status strings are injected into the stream: error texts such as
  `[Error] API backend failure: ...`, and `\n\n[Generation stopped by user]`
  when a run is stopped while it streams; reasoning still open is closed with
  `</think>` in front of it, so the notice is text.
- A trailing `\n` follows each generation. Where one generation ends and the
  next begins is not in the text: the event sink's `round_start` marks it (see
  "Generation rounds" below).

An exception your callback raises is yours, not an `[Error]` of the stream: the
callback is called no more, the turn ends like a stopped one, and `run()` /
`chat_step` raises that same exception ([EMBEDDING.md](EMBEDDING.md), "Streaming").

The text stream is not masked: a credential the person typed and the model repeats
arrives here as written, while the events hide it. A value can be cut across two deltas,
and hiding it would mean holding text back. The stream is yours: keep it with the person
it belongs to.

Treat streamed text as non-final until the call returns: the facade's `run()`
returns the cleaned final answer (reasoning stripped) regardless of what was
streamed. If you drive `chat_step` directly, read
[CORE_AGENT.md](CORE_AGENT.md) first - it returns the turn's answer, but a status
string in the cases listed there (a failure, a stop, a loop that ended with no answer).

## The event sink

```python
agent = Agent(config={"provider": "deepseek"})
agent.on_event(lambda evt: print("EVENT", evt))   # facade shortcut
agent.run("List the files in this folder.")
```

(`agent.on_event(cb)` is the facade shortcut for `agent.core.set_event_sink(cb)`;
it can be called before the first run and survives backend swaps.)

Contract (all verified against `vaf/core/agent.py`):

- The sink is a callable taking one plain `dict`. Return value is ignored.
- Events fire synchronously on the thread executing the tool call, in strict
  order per call: `[gate_required -> gate_decision] -> tool_start -> tool_end`.
- A raising sink is swallowed (`try/except`): a broken consumer can never
  break the run.
- Tool execution, every generation of a turn (`round_start`) and (on API
  providers) LLM calls emit sink events. Context compression emits none on the
  sink: the reset of the history (`context_checkpoint`) and the context figures
  (`context_status`) reach event listeners only.

### Event types

| type | Fields | Notes |
|---|---|---|
| `tool_start` | `tool`, `args` | `args` is sanitized best-effort: heavy fields such as `content`/`code` (and `command` for the `bash` tool) are replaced by `<field>_len`, `<field>_sha256`, `<field>_preview`. Arguments handed over as a list of (name, value) pairs appear as the object they run as. Credentials are masked as `[redacted]`: the arguments the tool declares in `secret_args` (also under a synonym from its `input_aliases`), any key named like a credential, and in the calls the `multi_tool_use.parallel` wrapper carries those of the tool each one runs as, read the way the wrapper reads it (arguments written as pairs keep that form there, with the values masked; a wrapped call whose arguments cannot be masked field by field shows `[redacted]` whole when its tool declares a secret; text under `args` or `parameters` that is no JSON object, or nests too deep to be read, is shown as text without the values of credential-like names, and where it is no JSON at all, without the first word of such a value; the wrapper's own `tool_start` is not stripped of heavy fields). Not exhaustive: other field names pass through - treat args as potentially sensitive |
| `tool_end` | `tool`, `duration_ms`, `ok`, `result`, and `aborted` (`stopped` \| `timeout`) only when the call was abandoned | normally closes every `tool_start`, including on tool error (the error is returned as the result string); rare early-return branches can leave a `tool_start` unclosed, so do not block forever waiting for the pair. `ok` is DISPATCH-level (False = the tool raised or the name was unknown), not the semantic success of the tool's output. `aborted` says the bounded run gave up on the call - stopped by the caller's stop check or out of its time budget - so whatever the tool did is unknown; the result is then the abort sentinel. `result` is always a string (non-string returns are stringified, `None` becomes `""`), capped at 800 characters with a `\n[…+N chars]` suffix (a literal U+2026 ellipsis, not three ASCII dots) carrying the cut length, and surrogate-scrubbed so the event survives `json.dumps`. The cap is independent of the `max_result_chars` the MODEL sees - that one may legitimately be unbounded, observation may not. On the error path the message IS the result |
| `gate_required` | `gate_id`, `tool`, `cwd`, `reason`, `args_preview` (max 300 chars), `args_preview_truncated`, `args_preview_neutralized`, `args_preview_redacted`, `command_categories` (shell tools only), `offer_standing`, `always_trusts_folder` | the confirmation gate was reached. `cwd` is the folder a standing answer would trust, for showing: one line, in which control characters, line breaks and hidden or direction-changing characters are `[U+XXXX]` markers and nothing is dropped, so two folders never have the same text. The preview is HARDENED, because a dialog is a control only while what it shows equals what will run: hidden and direction-changing characters become visible `[U+XXXX]` markers, credential material becomes `[redacted]` (the surrounding syntax is kept so the reader still sees what was passed; one word of a value is hidden, up to the first character a shell reads on at, so a command inside or behind the value is readable; that one plain word is hidden even when it is a program or a path, and what follows it in a quoted password of several words is readable in this event too, unless the command starts with a client such as `curl` or `mysql`), and a cut ends in `... [cut]` INSIDE the 300 characters. The three counters say what had to be changed; `command_categories` carries the offline classifier's verdict (`vaf/core/command_policy.py`). Two causes: a tool whose `permission_level` is `dangerous`, or an embedder's authorizer calling `req.ask()` - which gates a tool of any level and ignores a standing grant, and whose message becomes `reason`. In non-interactive mode the tool then returns an `[ERROR] ... requires confirmation ...` string and **no** `gate_decision` follows; that string quotes an authorizer's reason, while a tool's own `ask_reason` stays in the event (the person's) and the model reads a generic text in its place. `offer_standing` is false for a question that ignores standing answers (a tool's `ask_reason`, an authorizer's `ask()`): only "once" and "cancel" count there, any other answer is taken as `allow_once`. `always_trusts_folder` is false for a tool that declared `trusted_dir_grants = False`: "always" stores the tool and trusts no folder |
| `gate_decision` | `gate_id`, `tool`, `decision`: `allow_once` \| `allow_chat` \| `allow_always` \| `cancel` | interactive runs only. `gate_id` is the id the matching `gate_required` carried: an answer belongs to one question. An `allow_chat` answer given with no session to key on is reported as `allow_once`, because that is all it grants, and so is an `allow_always` that cannot be stored now (the reason is in the log) |
| `gate_bypassed` | `tool`, `cwd`, `reason`, `why`: `admin_bypass` \| `user_grant` \| `chat_grant` | a confirmation dialog was skipped by a standing hands-off switch or grant: `admin_bypass` is the machine-wide admin switch (`tool_confirmation_bypass_admins`), `user_grant` is the per-user grant the admin made in the user record (`permissions["confirmation_bypass"]`), `chat_grant` is the person's own "for this chat" answer for this tool in this session. Emitted INSTEAD of `gate_required`, once per skipped dialog - hands-off never means unobserved. An authorizer's explicit `ask()` is never bypassed |
| `round_start` | `round` | one per generation of a turn (one provider call, one pass of the engine's loop), numbered from 1 within the turn, emitted on every lane BEFORE that generation's first stream chunk. A model-health re-run, a result-grounding correction, an empty-response retry, a pending-task auto-continue, a too-large retry and an API-error reflex each start a new round. Internal calls (routers, compression, validation) emit none, unlike `llm_start`. Text streamed before the first `round_start` of a turn (a workflow's step lines) belongs to round 1. The same numbers come back in `last_turn.rounds` after the turn |
| `llm_start` | `provider`, `model` | one per chat-completion call on API providers (`model` may be None before default resolution). Note: INTERNAL engine calls (context compression, routers, title generation) also emit llm pairs - do not assume one pair per visible turn |
| `llm_end` | `provider`, `model`, `duration_ms`, `ok`, `usage` | closes every `llm_start`; `ok` False = errored OR abandoned before completion (e.g. user stop); `usage` is a best-effort snapshot of the serving provider's last request (may lag one call behind when failover served the response). Besides the token and cache figures it carries `model` and `provider`, the ones that SERVED the call: the routing alias resolved (`deepseek-auto` -> `deepseek-flash`), a model of another provider dropped in favour of this provider's own, a failover link under its own name. They come from the call's own holder, so a call that overlaps another on the same manager still names its own model. The event's own `model` is the one requested and is often None. Both keys are absent when the call reached no provider; a call that failed at the provider still names the model it was sent to. Local-server and in-process lanes do not emit llm events yet |

The per-call usage log line (`logs/usage_*.log`) carries the same figures plus a
derived `cache_hit=NN.N%`. It is ABSENT, not zero, when the provider reported
nothing about its cache: a lane that cannot report must not read like a lane whose
cache is not working. The percentage divides by the whole prompt rather than by
`input_tokens`, because Anthropic excludes the cached span from that figure while
every OpenAI-shaped provider includes it.

The same snapshot carries `finish_reason`, the provider's own word for why the
response stopped, and the log line adds ` cut=<reason>` when that word means the
output limit ended it (`length` on OpenAI-shaped lanes, `max_tokens` on Anthropic,
`MAX_TOKENS` on Google). Like the cache fields it is ABSENT rather than present
on a normal ending, so the line stays byte-identical unless something really was
cut short. Nothing acts on it yet: it is recorded so the question "how often does
a reply stop mid-thought" has an answer before anything is built on it.

### Generation rounds

A turn is a loop of generations: the model answers, calls a tool, sees the
result and answers again, and a guard can send a reply back for another
generation (the model-health re-run, a result-grounding correction). `on_token`
gets all of it as one text stream. Two things tell the rounds apart:

- `round_start` on the event sink, before each round's first chunk. A host that
  shows the stream can open a new bubble there, so a re-run's reasoning does not
  grow the previous round's thinking block, and text written before a tool call
  stays above that call.
- `last_turn.rounds` after the turn: one frozen `vaf.TurnRound(round,
  tool_call_ids, answer)` per round, in order. `tool_call_ids` are the calls the
  round committed (the ids its `tool_start` events belong to), `answer` is True
  for a round that passed the final-answer path. A reply a guard kept on screen
  and sent back is not an answer; a turn that answered and then auto-continued
  has two. `rounds` is outside `TurnStatus` equality, so
  `last_turn == vaf.TurnStatus()` still means "answered, nothing failed, not stopped".

VAF's own web chat uses exactly these two: it streams each round into its own
bubble, marks the answer rounds when the turn ends, and stores the split with
the answer so a reloaded chat shows the same order.

Two shapes to handle defensively:

- `multi_tool_use.parallel` emits its own `tool_start`/`tool_end` pair, and
  every inner tool emits its own full sequence in between - so pairs nest.
- Consume events with a stack (or by correlation), not by assuming a flat
  strictly-alternating sequence.

Cancelled gates emit no `tool_start`/`tool_end` for the cancelled call, and
hard policy blocks (`Security Error: ...`) emit nothing at all.

---

## `vaf prompt`: scripting and subprocess integration

One-shot, non-interactive turns from the CLI. This is the integration surface
for non-Python applications: spawn the process, parse stdout.

```bash
vaf prompt -p "Summarize the README" --output-format stream-json
```

Flags:

| Flag | Default | Meaning |
|---|---|---|
| `PROMPT` or `--prompt` / `-p` | required | the user message, as text (`vaf prompt "..."`) or with `-p`; one of the two, not both |
| `--output-format` | `text` | `text` \| `json` \| `stream-json` |
| `--session` / `-s` | none | load an existing session's history first (a missing id silently starts fresh) |
| `--save-session` | off | save prompt + answer as a **new** session (new id; ignored in `text` mode) |

`vaf prompt` force-sets `VAF_NONINTERACTIVE=1`: gated tools return error
strings, nothing blocks on stdin. It uses the same `~/.vaf/config.json` as the
rest of VAF (env overrides `VAF_PROVIDER` / `VAF_MODEL_OVERRIDE` apply), and it
is cwd-sensitive: a `VAF.md` found from the current directory upward (nearest
parent wins; `.vaf/VAF.md` works too; a link to a file outside its folder does not count) is
loaded as project context. `vaf run prompt` is the
same command (one implementation, `prompt_once` in `vaf/cli/cmd/run.py`). Both bind the
local-admin identity like every other CLI lane (memory/RAG read and write the same scope
the Web UI uses), never play audio, and silence HTTP client logs. `vaf run` takes an
optional message too; a first word that names a subcommand (`prompt`) is that subcommand.

### Output formats

**`text`**: the final answer on stdout. Interactive status lines are NOT
silenced in this mode (they are in the machine formats), so other output may
surround the answer. Exit 0.

**`json`**: one object on stdout:

```json
{"ok": true, "output": "<final answer>"}
```

Honest caveat: `ok` is currently always `true` and the exit code is 0 even
when the turn failed internally - handled failures come back as text like
`[Error] API backend failure: ...` inside `output`. Inspect the text; do not
rely on `ok` for error detection.

**`stream-json`**: NDJSON on stdout - one JSON object per line, flushed per
event. Event order:

1. `{"type": "start"}`
2. interleaved, during the turn:
   - `{"type": "text_delta", "text": "..."}` for every stream chunk (including
     `<think>` markers and injected status strings, see above)
   - every sink event exactly as specified in the table above (`round_start`,
     the tool and gate events, and on API providers the llm pair)
3. `{"type": "session_saved", "id": "<sessionid>"}` (only with `--save-session`)
4. `{"type": "end"}`

There is no final aggregated-result event: concatenate the `text_delta` texts
(and strip `<think>...</think>` blocks) to reconstruct the answer.

Constructed example (a run that lists a directory):

```json
{"type": "start"}
{"type": "round_start", "round": 1}
{"type": "text_delta", "text": "I'll check the folder."}
{"type": "tool_start", "tool": "list_files", "args": {"path": "."}}
{"type": "tool_end", "tool": "list_files", "ok": true, "duration_ms": 12, "result": "README.md\nvaf/\ntests/"}
{"type": "round_start", "round": 2}
{"type": "text_delta", "text": "It contains three files: ..."}
{"type": "text_delta", "text": "\n"}
{"type": "end"}
```

### stdout, stderr, exit codes

- NDJSON lines, the `json` payload, and the `text` answer go to **stdout**.
  Usage errors (missing `--prompt`, bad `--output-format`) go to stderr with
  exit code 2. Unhandled exceptions print a traceback to stderr and exit
  non-zero.
- No control character from the model's or others' text reaches stdout, since the
  answer can be steered by what the model read. The `text` answer is printed without
  escape sequences and control characters (`vaf.terminal_text`). The JSON lines write
  the ones `json.dumps` leaves raw (DEL, C1, the bidirectional controls, lone
  surrogates) as `\uXXXX` escapes, so a parser gets exactly the strings the turn
  produced; a consumer that needs the exact text reads `json`.
- In `json`/`stream-json` mode VAF's narration printer stops listening to the event
  port (`new_log`, `vaf/core/narration.py`), so the router, context and step lines stay
  off stdout. Not every residual line is guaranteed suppressed; a strict consumer should
  ignore stdout lines that do not parse as JSON.

---

## What this surface does not cover (today)

Known limitations, so you do not go looking for events that do not exist:

- No run/span ids; llm events cover API providers only (the local llama-server
  and in-process lanes emit none yet).
- No cost-in-currency events; `llm_end.usage` carries token counts, and
  `get_token_usage()` in [CORE_AGENT.md](CORE_AGENT.md) remains the polling
  accessor for context fill.
- No sub-agent progress, deliberately rather than by omission. In the shipped
  default a sub-agent runs in a child process that is constructed with no agent
  object and therefore no sink, and a callable does not cross a process boundary;
  the one lane that does have a sink, `--output-format stream-json`, is a single
  turn that ends at the `[SUBAGENT_ASYNC:...]` marker before the child does any
  work. Progress travels on the sub-agent IPC task record instead
  (`progress_done` / `progress_total`, counts and never a percentage), which is
  internal and polled per session by VAF's own terminal app - see
  [agents/SUBAGENT_IPC.md](agents/SUBAGENT_IPC.md). Three of the six sub-agents
  populate it (coder, document, learn); the other three have no denominator to
  report. The learn agent introduces NO new event types on this surface: its
  batch progress rides the IPC counts and the Web UI's `learn_state` frames
  (a live-view wire type, not an engine event), and its LLM calls go through
  `completion.complete` - covered by the same "in-process lanes emit no llm
  events" limitation above.

Changes to the event schema are announced in [CHANGELOG.md](../CHANGELOG.md)
per the backward-compatibility rules in [RELEASING.md](setup/RELEASING.md).
