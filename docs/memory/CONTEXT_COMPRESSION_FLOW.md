# Context Compression – Step-by-Step Flow

This document describes **exactly** what happens during context compression in VAF: where it is triggered, what the `ContextManager` does, and how this ties in with the dynamic system prompt.

---

## 1. Where is compression triggered?

**File:** `vaf/core/agent.py`

Compression is checked at the start of each user turn in `chat_step()`, **before** the new user message is appended to the history, AND inside the turn: `Agent.manage_context` runs after every tool result and after the final answer, so a long tool loop compresses many times within one turn (measured live: from round 20 of a 37-round turn, after every result). The request of the current turn is therefore pinned by the compression itself (section 4.5), not only kept by being recent.

Order within `chat_step()`:

1. `context_manager.decay_state()` – the TTL of state entries (files, etc.) is decremented.
2. **Dynamic Context:** when `user_input` and `prompt_manager` are present:
   - Detect the language, call `analyze_context(user_input)`, and build `new_prompt = build_prompt(...)`.
   - `new_prompt` is set **only within this block**; it is **not** written into the history.
3. **Context Compression:**
   - **Condition:** `context_manager.should_compress(self.history)` must be `True`. The check and the `compress()` call live in `Agent._compress_history_if_needed`, which is shared with the session-load path (section 7b) and reports the result to the Web UI system log (message count and remaining tokens). Right after a compaction it fires the attached compaction hook (`CoreAgent.set_compaction_hook`, `Agent.on_compaction`), whose returned string is appended as one system note: the seam for state a summary loses.
   - If **yes:** call `compress()`, then append the context glue to `new_prompt` and overwrite the system prompt in `history[0]` with this `new_prompt` (including the glue and, if present, PROJECT CONTEXT).
   - If **no:** nothing happens to the history; a `new_prompt` built earlier is **not** written into `history[0]` (it is applied only when compression runs this turn).

---

## 2. When does "should be compressed" apply?

**File:** `vaf/core/context.py`

```python
def should_compress(self, history: List[Dict]) -> bool:
    usage = self.get_usage_percent(history)
    return usage >= self.trigger_threshold
```

- **`trigger_threshold`:** Dynamic, based on `max_tokens` (e.g. 0.70 for small windows, 0.85 for large windows up to 128k, 0.90 for very large windows).
- **`get_usage_percent(history)`:**  
  `estimate_tokens(history) / max_tokens`  
  – i.e. the estimated tokens of the current history divided by the manager's effective limit.

**The effective limit is NOT always the model window.** For API providers the
agent pins the manager to `min(model window, context_compress_tokens)`
(`Agent._sync_compression_limit`, called from `get_token_usage` and
`manage_context`): an API resends and bills the whole history on every LLM
round-trip, so waiting for 85% of a 128k window meant a ~65k-token conversation
was resent in full on every turn and compression never fired. Local models keep
the window as the limit (their tokens are free). The **emergency purge** in
`manage_context` deliberately stays on the real window: an overflow breaks the
request, so the budget must never shrink that guard. Limit changes go through
`ContextManager.set_max_tokens`, which re-derives `trigger_threshold` and
`recent_memory_size` in place - the manager instance is NEVER replaced, because
the state registry's `ContextStateProvider` holds a reference to it (a rebuilt
manager persisted as an empty snapshot and lost the checkpoint summary). A
session snapshot never sets the limit: `ContextStateProvider.restore_state`
restores intent and state but not `max_tokens`/`trigger_threshold`, so a chat
saved under another engine or config (an `n_ctx` of 128000 while vLLM serves
32768) cannot put its old limit back.

**What the counts before routing leave out.** Until a new turn has routed its
tools, `TOOLS` is the whole registry (about 40k tokens of schema for the main
agent, measured on a Qwen3 tokenizer), while the request that is sent carries
only the routed set. The calls `chat_step` makes before routing - the first
count, the context broadcast and both `manage_context` calls - therefore pass
`include_tools=False` (`Agent._counted_tool_schemas` is the one rule every
count reads: the estimate, the server's `/tokenize`, the local tokenizer and the
breakdown in the broadcast). Counting the full schema there made every turn of a long local
chat an overflow and purged it. The request itself is still guarded after
routing, with the routed schema counted (the proactive compression and the core
tool subset of the local server lane). The router's own "context tight" safety net
(`_select_turn_tools`, the core tool subset when the router chose nothing) reads that
first, schema-free count as well, so it judges the history alone; the routed request is
still checked after it. On an API backend a count without tools is the history estimate
alone, never the provider's reported usage of the last request, which includes that
request's tool array and its output. After routing, the counts read the array the request
builder sends (`_tools_and_choice`: the resident array on a provider with `allowed_tools`)
and none for a request that goes out without tools (`disable_tools`, a forced text turn). When the purge does fire, it keeps the
system prompt, the turn's request (`turn_anchor_index`, for the same reason the
compression keeps it: inside a tool loop it lies more than six messages back)
and the last six messages; the compression right after it rebuilds the summary
block.

**In short:** compression is triggered as soon as the estimated usage of the history reaches the dynamic threshold of the effective limit (model window, or the pay-per-token budget on APIs).

---

## 3. Token estimation (`estimate_tokens`)

**File:** `vaf/core/context.py`

- Per message:
  - The estimate uses dynamic ratios depending on `max_tokens`.
  - Small contexts (`<= 16384`) use more conservative ratios (more estimated tokens per character) than large contexts.
  - Role fields are also counted using the active text ratio.
- Then: a **+10 %** safety margin is added to the total (special tokens, formatting).

No real tokenization (e.g. tiktoken) is used, only a character-based estimate.

---

## 4. Flow of `compress(history)` – step by step

**File:** `vaf/core/context.py`, method `compress()`.

### 4.1 Precondition

- If `len(history) < 3`: **no** compression; `history` is returned unchanged.

### 4.2 Step 1: Archive

- `_archive_history(history)` is called.
- **On disk:** a JSON file is written under `~/.vaf/context_archive/` (`context_YYYYMMDD_HHMMSS_<hash>.json`) containing the history, intent, state, and token count. The write goes through `data_files.write_json_atomic`, so the file is owner-only (`0600`) and, while `file_encryption_enabled` is on, a `VAFENC1:` container rather than readable JSON. Optional; errors are silently ignored. Nothing reads it back into an agent. The file names its chat (`chat`) and the account of the turn (`user_scope_id`, empty for a run without one), so that deleting an account for good finds the account's copies, also those of a chat deleted earlier. Deleting the chat for good removes its copies (`archived_histories` finds them).
- **Retention:** the startup sweep (`vaf/core/at_rest_migration.py`) deletes archives older than `context_archive_max_age_days` (default 14; `0` keeps them forever). `ContextManager.cleanup()` removes only what its own instance wrote and only on a clean shutdown, so it cannot be the retention rule.

### 4.3 Step 2: Update intent and state from **all** of the history

- **All** messages in `history` are iterated over:
  - For `role == "user"`: `update_intent(msg["content"])` – extracts goals, keywords, and constraints (regex patterns) from the person's words; the text of a file in the message is left out (`without_file_blocks`), here, in `update_state` and in the resume block's "what was asked last". Not covered: a document the document panel, the editor, Telegram or Discord put into the message; `without_file_blocks` in `vaf/core/at_files.py` names why.
  - For **every** message: `update_state(msg)` – extracts:
    - files (created/read/modified),
    - errors (error/failed/fehler),
    - tools (from `role=="tool"`),
    - "Key decisions" from assistant text (without `<think>`),
    - code snippets from code blocks.

This keeps intent and state up to date **before** the old messages are discarded.

### 4.4 Step 3: Critical tool results from the "middle part"

- **Middle part:** `history[1 : -recent_memory_size]` (everything except the first entry and the last `recent_memory_size` messages).
- Within it, messages with `role == "tool"` and a `name` in `preserve_tools` are searched for (including core tools such as `set_todos`, `write_file`, `read_file`, plus further safety-relevant tools depending on the current implementation).
- Per match: the content is truncated (`critical_tool_budget()`: 300 characters on a window up to 16k, 800 up to 64k, 1200 above) and collected in `critical_tools` as a message with `role`, `name`, `content`, and `tool_call_id`.
- Later, the **newest 5 / 10 / 15** of these critical tool messages (same three tiers) are carried over into the new history. Each one remembers its place in the old history, so a result of the current turn is put back AFTER the turn's request (see 4.7).
- Measured limit: the kept results stay in the history (the turn-end squash and the saved chat see them), but the model does not. Their assistant `tool_calls` message is not kept, and `Agent._prepare_messages` drops every `role:"tool"` result that no surviving tool call claims, before each send.

### 4.5 Step 4: Building blocks of the new history

- **System prompt:** `system_prompt = history[0]` (**always** carried over; its content can still be replaced by `new_prompt` in the agent afterwards).
- **Recent:** `recent_messages = history[-recent_memory_size:]` (dynamic, depending on `max_tokens`) – kept **unchanged** ("raw").
- **The turn's request:** `turn_anchor_index(history)` finds the message the current turn answers (the last user-role message that is not a checkpoint's `[CONTEXT RESTORED]` block). When it is older than the recent window it is carried over too, in its place among the kept tool results (see 4.7), and it is never dropped to fit the limit (only the kept tool results and the summary give way). Without it a long turn lost the person's own request: the model then followed the `<user_intent>` block alone, and the save that anchors the turn's steps on the request found nothing to anchor on.

### 4.6 Step 5: Build the context summary ("glue")

- `_build_context_summary()` produces a text block consisting of:
  - **Narrative summary** (if set by the state; written just before `compress()` by `Agent._generate_summary` over the removed messages, sized by `summary_budget_tokens()`: two or three sentences on a small window, a structured summary that merges the previous one above it - see CONTEXT_MANAGEMENT.md, rule 8),
  - **Project state:** created/modified/read files,
  - **Errors,** key decisions,
  - **Primary goal** from the intent.
- Format: Markdown with headings such as `RECENT SUMMARY`, `PROJECT STATE`, etc.

### 4.7 Step 6: Assemble the new history

- `new_history = [system_prompt]`
- If `context_summary` is not empty: a **second system message** with content `context_summary` is appended.
- Then: the critical tool messages from before the turn's request (see 4.4).
- Then: the turn's request, when it is older than the recent window (see 4.5).
- Then: the critical tool messages of the current turn. Put before the request, such a result read as older than the request it answers, the turn-end squash (it starts after the request) left it out of the turn's `[Context: ...]` summary, and the saved chat lost it.
- Then: `recent_messages` (the last 10 messages).

Result: significantly fewer messages and a sharply reduced token count, while preserving "stability" (intent, state, last N messages).

### 4.8 Logging

- UI messages such as "Compressing (X/Y tokens, Z%)…", "Compressed: N → M msgs, X → Y tokens", "Preserved K critical tool results", "The chat keeps every message."

---

## 5. What happens in the agent **after** `compress()`?

**File:** `vaf/core/agent.py` (directly after `self.history = self.context_manager.compress(self.history)`):

1. **Add the context glue:**
   `context_glue = self.context_manager._build_context_summary()` is built **again** and appended to **`new_prompt`** (`new_prompt += ...`).
   Note: `new_prompt` only exists if the "Dynamic Context" block ran during **this** turn (i.e. `user_input` and `prompt_manager` were present). Otherwise `new_prompt` is not defined in this branch.

2. **Project context (VAF.md):**
   `Agent._project_context_block()` is resolved again for THIS turn's chat and appended to `new_prompt` (it is no longer copied from the previous prompt: one agent serves every chat; see CORE_AGENT.md).

3. **Replace the system prompt:**
   `self.history[0]["content"] = new_prompt`
   – so the dynamic system prompt (including the glue and PROJECT CONTEXT) ends up in the history **only on compression**.

---

## 6. Quick overview: when is what done?

| Step                    | Where / When |
|---------------------------|-----------|
| Check "should it be compressed?" | Every turn in `chat_step()`, when `usage >= trigger_threshold` (dynamic) |
| `compress(history)`       | Only when `should_compress(history)` is True |
| Archive (a file)          | Always at the start of `compress()` |
| Intent/state from the history   | In `compress()`, across all messages |
| Keep: system + last N + glue + critical tools | In `compress()` |
| Glue + PROJECT CONTEXT in the system prompt | In the agent only **if** compression happened this turn **and** `new_prompt` was set |

---

## 7. Configuration (ContextManager)

- **`max_tokens`:** Set when the `ContextManager` is created and moved afterwards ONLY via `set_max_tokens` (re-derives the two values below in place; the instance is never replaced, see section 2).
- **`trigger_threshold`:** Dynamic, depending on `max_tokens` (small/medium/large windows).
- **`recent_memory_size`:** Dynamic, depending on `max_tokens` (from small windows up to 200 for very large windows).
- **`context_compress_tokens`** (config key, default 45000, shown as "Context effort"): the pay-per-token budget for API providers; the agent pins the manager to `min(window, budget)`, floored at `CONTEXT_EFFORT_MIN` (8000) so a hand-edited config cannot ask for a budget that compresses every turn. `0` restores window-based triggering. Local models ignore it. Settings surfaces read `resolve_context_effort()` for the rung ladder; admin-only to write.
- **`preserve_tools`:** The tool list is extended; core tools are retained, and additional tool types are taken into account as well.

## 7b. Compression on session load

`Agent.load_session_context` replays the FULL saved transcript into the LLM
history (the session file is the UI archive and keeps every message by design),
except a failed turn's stored text and a failure that followed an answer
(`session.model_text`), which the live history never held either.
After the replay it runs `_compress_history_if_needed` - the same structural
pass as the per-turn check in `chat_step`, with no LLM summarization call. It
reuses the narrative summary restored from the session's `runtime_state`, so a
checkpoint or compression made before a restart keeps its effect instead of
being replayed away. `Agent.restore_context` (`/restore`) is this same load, forced for the
chat the agent is on. Before this pass existed as a budget-aware lane, a restart
silently rebuilt the full history and every later round-trip resent it.

The summary it reuses is only ever the loaded session's own. The loader clears
the context manager before the load restores anything (`Agent._reset_chat_state`),
so a session without saved state starts with no summary at all rather than with
the one the agent built for the chat it served before; one agent serves every
chat of a runner worker, and that summary used to reach the next chat's prompt
and its first "Previous Summary" merge.

---

## 8. Edge cases and safeguards

An earlier `new_prompt` `NameError` on compression without user input has been resolved and is no longer a live failure path. When investigating behavior in this area, verify against the current `agent.py` rather than relying on older descriptions.

### Dangling `tool_calls` after compression

`compress()` keeps the last N messages as `recent_messages` and discards the middle section. If this middle section contains a `{role: "tool", tool_call_id: "X"}` response while the corresponding `{role: "assistant", tool_calls: [{id: "X"}]}` message ends up in `recent_messages`, a "dangling tool_call" is created - the API (e.g. DeepSeek) rejects this state with HTTP 400.

**Fix (since 2026-05-14):** `_prepare_messages()` in `agent.py` runs a cleanup pass before every API call: all `tool_call_id`s in `{role: "tool"}` messages are collected; `tool_calls` entries in `assistant` messages without a matching response are removed. If all calls in a message are dangling, `tool_calls` is removed entirely.

---

## 9. Where user-related info appears (system prompt vs. separate message)

The model receives user-related information in two ways:

### 9.1 In the system prompt: "User identity (current user)" block

**Location**: `vaf/core/system_prompt.py`, `build_prompt()` → block **"## User identity (current user)"**.

- **When `username` is set**: Name and `preferred_language` (and preferences, do's, don'ts) are read from **`user_identity.json`** in that user's workspace (`~/.vaf/users/<username>/user_identity.json`). See [USER_IDENTITY.md](USER_IDENTITY.md).
- **When `user_scope_id` is set**: In addition, **"Known facts from memory"** is read from a cache file:
  - Path: `Config.APP_DIR / "user_profile_cache" / f"{user_scope_id}.txt"`
  - Content: Result of a RAG search with the fixed query `"user profile facts preferences about this user"` (k=8).
  - **When the cache is written**: In `vaf/memory/rag.py`, `refresh_user_profile_summary(user_scope_id)` runs after **session compaction** (every N user turns). So the cache is updated periodically, not every turn.

The main system prompt therefore includes the current user profile (from `user_identity.json`) and, if present, the cached RAG summary. This is in `history[0]` once `build_prompt()` has run and the result is written into history (every turn when the dynamic prompt is applied).

### 9.2 The "Memory context (relevant to this query)" block

**Location**: `vaf/core/agent.py`, immediately before the LLM call (`api_backend.chat_completion` or server payload). Built by `_memory_system_block`, spliced by `_splice_memory_block`.

- `memory_context` is passed into `chat_step(..., memory_context=None)` by the caller (headless runner or automation), which runs a RAG search with the **current user message** as the query. The CLI, the TUI and the embedding facade pass nothing, so there the block carries only its placeholder plus any cross-chat hints.
- The block is **appended to the first system message**, not sent as a second one: strict local chat templates (Qwen, Gemma) reject a non-leading system turn. So the model sees `[system prompt + memory block, user, assistant, ...]`. A separate system message is only produced when message 0 is not a system message to begin with.
- It is spliced into a **copy** of that first message. Merging in place wrote it into `self.history`, and the generation loop re-splices once per LLM round-trip, so a single turn stacked the block again and again (measured: 24 copies in one 145k-character system message). Because it is no longer part of the history, its size is added to the token estimate separately.
- Below the retrieved memories the block can carry **Cross Chat Hint** pointers into the user's other chats; see [CONTEXT_MANAGEMENT.md](CONTEXT_MANAGEMENT.md#cross-chat-hint).

The query-specific RAG results are therefore appended to the main system prompt rather than living inside its stored text. User-related info comes partly from the prompt (user_identity.json + optional cache) and partly from this appended block.
