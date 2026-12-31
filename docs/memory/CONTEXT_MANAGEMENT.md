# VAF Architecture Documentation

This document provides a deep dive into VAF's internal architecture, focusing on the context management system, sub-agents, and token optimization strategies.

## Table of Contents

1. [Dynamic System Prompt](#dynamic-system-prompt)
2. [Context Management](#context-management)
3. [Empty Response Handling and Retries](#empty-response-handling-and-retries)
4. [Sub-Agents](#sub-agents)
5. [Web Search & Deep Research](#web-search--deep-research)
6. [Context Compression](#context-compression)

---

## Dynamic System Prompt

### The Problem

Traditional LLM agents use **static system prompts** that load all instructions at once:

```
┌─────────────────────────────────────────────────────────────┐
│  STATIC SYSTEM PROMPT (~4,000 tokens)                       │
│  ├─ Identity & Time                                         │
│  ├─ ALL Tool Rules (even if not needed)                     │
│  ├─ ALL Examples (even if not relevant)                     │
│  ├─ Automation Rules (even for simple chat)                 │
│  └─ Coding Rules (even for web search)                      │
└─────────────────────────────────────────────────────────────┘

Result: Start at 50% context usage before user says anything!
```

### The Solution: Prompt Router

VAF uses a **modular system prompt** that loads only what's needed:

```
┌─────────────────────────────────────────────────────────────┐
│              DYNAMIC SYSTEM PROMPT ARCHITECTURE             │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  CORE MODULE (Always Active) ~400 tokens            │   │
│  │  ├─ Identity (Model Name)                           │   │
│  │  ├─ Time, OS, CWD                                   │   │
│  │  ├─ Language Settings                               │   │
│  │  └─ Base Rules (call tools, don't talk about them)  │   │
│  └─────────────────────────────────────────────────────┘   │
│                          │                                 │
│           ┌──────────────┼──────────────┐                  │
│           ▼              ▼              ▼                  │
│  ┌─────────────┐ ┌─────────────┐ ┌─────────────┐           │
│  │  RESEARCH   │ │  CODER      │ │ LIBRARIAN   │           │
│  │   MODULE    │ │    MODULE   │ │   MODULE    │            │
│  │ (~400 tok)  │ │  (~500 tok) │ │ (~300 tok)  │            │
│  │             │ │             │ │             │            │
│  │ web_search  │ │ coding_agent│ │librarian    │            │
│  │ rules       │ │ code rules  │ │file queries │            │
│  └─────────────┘ └─────────────┘ └─────────────┘           │
│                          │                                 │
│                          ▼                                 │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  AUTOMATION MODULE (On-Demand) ~300 tokens          │   │
│  │  └─ Scheduling rules, create_automation tool        │   │
│  └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

### Token Savings

| Scenario | Static Prompt | Dynamic Prompt | Savings |
|----------|--------------|----------------|---------|
| Small Talk ("Hello!") | ~4,000 tokens | ~800 tokens | **80%** |
| Web Search | ~4,000 tokens | ~1,200 tokens | **70%** |
| Coding Task | ~4,000 tokens | ~1,400 tokens | **65%** |
| File Analysis | ~4,000 tokens | ~1,100 tokens | **72%** |
| All Modules Active | ~4,000 tokens | ~2,400 tokens | **40%** |

### Module retention (decay)

Modules remain active for a number of turns after they are triggered instead of being removed immediately. This avoids rapid switching when the user alternates between topics. The system uses **Dynamic Decay** based on your context limit (`n_ctx`):

| Context Limit | Base Decay | Coding Module | Research/Filesystem |
|---------------|------------|---------------|----------------------|
| **Small (≤ 12k)** | 2 turns | 3 turns | 2 turns |
| **Medium (≤ 20k)**| 2 turns | 4 turns | 2-3 turns |
| **Large (> 20k)** | 3 turns | 5 turns | 3-4 turns (Default) |

### Implementation

Implemented in `vaf/core/system_prompt.py`:

```python
class SystemPromptManager:
    # Retention counts are now dynamic (initialized in __init__ based on max_tokens)
    
    def __init__(self, agent_tools, max_tokens=8192):
        self.max_tokens = max_tokens
        # Dynamic limits are set here...
        if max_tokens <= 12000:
            self.decay_start = 2
            self.module_decay_turns = {"coding": 3, "research": 2, "filesystem": 2}
        # ...
```

## Context Management

### Overview

VAF uses a **Cursor-style context management system** that tracks, compresses, and archives conversation history. The system is **VRAM-aware**, meaning it adapts its behavior based on your configured context limit (`n_ctx`).

```
┌─────────────────────────────────────────────────────────────┐
│                    CONTEXT MANAGEMENT                       │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  REAL-TIME TOKEN TRACKING (Self-Calibration)        │    │
│  │  ├─ Precise API usage: From OpenAI/DeepSeek/Claude  │    │
│  │  ├─ Dynamic n_ctx: Auto-boosts to 128k for APIs    │    │
│  │  ├─ Tool Overhead: Precise calculation              │    │
│  │  └─ Safety: Proactive tool reduction (Core set)     │    │
│  └─────────────────────────────────────────────────────┘    │
│                          │                                  │
│                          ▼                                  │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  INTENT CONTEXT                                     │   │
│  │  ├─ Primary Goal                                    │    │
│  │  ├─ Sub-tasks                                       │    │
│  │  ├─ Constraints                                     │    │
│  │  └─ Keywords                                        │    │
│  └─────────────────────────────────────────────────────┘    │
│                          │                                  │
│                          ▼                                  │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  STATE CONTEXT (RAM / Compression)                  │   │
│  │  ├─ Files created/modified/read                     │    │
│  │  ├─ Errors encountered                              │    │
│  │  ├─ Tools used                                      │    │
│  │  ├─ Key decisions                                   │    │
│  │  └─ Code snippets                                   │    │
│  └─────────────────────────────────────────────────────┘    │
│                          │                                  │
│                          ▼                                  │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  ARCHIVE                                            │   │
│  │  └─ Full history saved to ~/.vaf/context_archive/   │    │
│  └─────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────┘
```

When a session is loaded (e.g. on Web UI session switch or when processing a chat task), the ContextManager's per-chat state (intent, state, narrative summary) is first cleared (`ContextManager.reset_chat_state`, in place on the one manager) and then restored from the session’s `runtime_state` if it has one. One agent serves every chat of a runner worker, so the clear is what keeps a chat to its own high-level context: a chat without saved state (a new web chat, a contact's first message, another account's new chat) starts empty instead of with the previous chat's summary, decisions and goal. `init_chat()` clears it the same way, which is what `clear` in the terminal apps calls. See **SESSION_MANAGEMENT.md** (Session switch / LOAD_SESSION).

### Real-Time API Token Tracking (Self-Calibration)

Unlike local models where VAF uses a local tokenizer, API providers (OpenAI, DeepSeek, Anthropic, Google) provide exact usage data after each request. VAF uses this for display and calibration:

1. **Facts over Estimation**: After every API call, VAF captures the exact `input_tokens` and `output_tokens` reported by the provider.
2. **Context Bar (Web UI)**: The context bar reflects the effective context fill. In API mode the displayed total is the maximum of the last request usage and a history-based estimate (so loading an old session shows the correct fill before any new request). Estimates use weighted ratios: 2.8 chars/token for code (e.g. messages containing ```), 3.6 for plain text; tool schemas use 3.0 (in API mode too: a request carries its tool array as input tokens, which matters while a session has no reported request usage yet), and are counted once the turn's tool set is known (before routing the count leaves them out, because the request carries only the routed set; see [CONTEXT_COMPRESSION_FLOW.md](CONTEXT_COMPRESSION_FLOW.md)). When a local server is available, the breakdown (system / history / tools) can use the server’s `/tokenize` endpoint for precision.
3. **Session-Scoped Display**: Context updates (`context_status`) are sent only to the Web UI tab that has that session open (`_push_session_update(session_id, ...)`), so multiple tabs do not see each other’s token stats.
4. **Dynamic Context Windows**: When an API backend is active, VAF automatically adjusts the context limit (`n_ctx`) to **128,000 tokens** (unless manually set higher) so overflow handling can use the model's real window. The **compression trigger** deliberately does not follow the full window on APIs: the effective limit is `min(window, context_compress_tokens)` (default 45,000, floored at 8,000), because an API resends and bills the whole history on every round-trip - measured live, a ~65k-token chat fit the 128k window forever and every one-line question paid the full ~65k again. Set `context_compress_tokens: 0` to trigger on the window alone. A provider can refuse a request as too large below that limit (HTTP 413 `request_too_large`, or a context-length refusal): the round then fails as before, and the history is compressed right away, whatever the budget says, and the chat keeps a compression limit of 60,000 tokens (lowered by each further refusal, never below the 8,000 floor), so the next message goes through instead of being refused the same way: a turn reloads the chat from its file, which alone would bring the full history back (`request_too_large`, `tighten_session_cap` and `_compress_history_if_needed(force=True)` in `vaf/core/agent.py`). The limit is held per process; after a restart the first refusal sets it again. When the refusal comes before any text of the round, it is not shown: the round is asked again once, on the compressed history, so the person does not send the message again; a second refusal in the same turn ends it as before (`_too_large_retried` in `chat_step`). One step follows the retry: a refusal that comes right after a tool round, once the retry is spent (its own round refused again) or did not shrink the history, gets the API-error reflex, which replaces that tool step's results with a fixed "result withheld" sentence (ids and order kept) and asks once more with a note, because those results are what grew the request ([AGENT_LOOP.md](../agents/AGENT_LOOP.md), "A turn that produces no answer"). Rate limits, auth and server errors never trigger either.

   **Context effort (the setting surface).** The budget is offered as fixed rungs rather than a free number, because the choice is a cost tier and nobody can feel the difference between 43,700 and 45,000 tokens. `context_effort_steps(window)` in `vaf/core/context.py` builds the ladder: it always starts at `CONTEXT_EFFORT_MIN` (8,000) and always ENDS at the configured model's real window, with the tiers 16k/30k/45k/64k/90k/128k in between while they stay below it. A 128k model therefore offers seven rungs (six steps), a 32 768-token local model four, and a 1M model tops out at 1M. `resolve_context_effort()` is the one primitive every surface reads - the Settings slider (**AI & Model -> Context effort**), the CLI menu (**Settings -> Context -> Context effort**) and any embedder - so the ladder, the clamping and the "does this provider bill per token" answer (`applies`) exist once. Raising the budget spends the instance's API money on every later round-trip, and there is a single config file, so the key is **admin-only** like `spend_budget_usd_per_day` and the loop-protection budgets; a per-user budget would need a per-user config overlay, which does not exist.
5. **A reply that hits the output limit stops there.** No continuation is requested and none ever was: the code that claimed to do it was a variable that appeared once, was never set and never read, beside a terminal line promising an auto-continue that no code performed. Both are gone. What exists instead is a budget large enough that the case is rare, and a record when it happens. `api_max_response_tokens` (16384) is the per-call output cap on the API lanes, `max_generation_tokens` (10000) the one on the local lanes, and both are settings rather than figures written into the code. The budget matters most for a model that reasons, because thinking is spent from it before a word of the answer is written. When the limit does end a response, the provider's own `finish_reason` is written as `cut=` in `logs/usage_*.log`, so how often it happens is a number rather than a guess. Raising the cap is safe: a provider whose own ceiling is lower refuses the figure once, the request is repeated at a value known to work, and the lower figure is kept for the rest of the session.
6. **Limit tracks the real window**: the compression / overflow limit is re-derived from the configured `n_ctx` every turn (`get_token_usage`) and the context manager is re-synced (logged `[CTX-LIMIT]`, via `ContextManager.set_max_tokens` so the trigger threshold and recent-window size re-derive with it). A manager built before `n_ctx` was raised therefore never pins compression to the 32 768 floor while the model and server actually run at, e.g., 128 000. There is exactly ONE `ContextManager` per agent, updated in place: it is the instance the state registry's `ContextStateProvider` serializes into the session's `runtime_state`, and a second private instance (the old `manage_context` rebuild) meant checkpoint summaries were stored on an object that was never persisted.
7. **Compression fits the limit when it can**: while the result is over the limit - because the summary backfired, or because the input was already over it - the retained extras give way, the kept tool results oldest first and then the summary, down to the system turn + recent messages, which are always kept. Under the limit nothing is dropped, so a short history that grows a little keeps its resume block. The stored chat keeps every message; `/restore` reads that.
8. **What a compression keeps follows the limit.** The summary of the removed messages (`Agent._generate_summary`) and the compressed-away tool results that survive are sized by the effective limit (`ContextManager.summary_budget_tokens` / `critical_tool_budget`). A small window (up to 16k) keeps what it always had: two or three sentences (200 tokens) and five results cut to 300 characters. Above it the summary is 5% of the limit (600 to 4000 tokens; the default API budget of 45k gives about 2250) and STRUCTURED - the user's requests and standing instructions in their own words, decisions, work done with full paths, errors and fixes, what is open - and a previous summary is MERGED rather than re-rolled; 10 results of 800 characters survive up to 64k, 15 of 1200 above. The fixed three sentences were measured to lose a long session's instructions and paths after a few compressions, because each one re-rolled the last. The summary call's input is bounded too (start and end kept), so it can never overflow the model it runs on.

### VRAM-Aware Efficiency

The Context Manager dynamically adjusts its behavior based on the configured context limit (`n_ctx`). This ensures that small local models remain stable while large-context APIs can leverage their full potential.

> **Note:** VAF clamps `n_ctx` to a minimum of 32 768 in `Config.load` (lower values are raised on load), so the ≤ 8k / ≤ 12k rows below are not reachable in normal operation; they are kept for reference only.

| Context Limit (`n_ctx`) | Trigger | Recent Memory | Strategy |
|-------------------------|---------|---------------|----------|
| **Very small (≤ 8k)**   | **70%** | **8 messages**| Maximum pruning; core tools only preserved. |
| **Small (≤ 12k)**       | **70%** | **6 messages**| Aggressive compression; minimal recent window. |
| **Medium (≤ 20k)**      | **75%** | **8 messages**| Proactive compression; balanced history. |
| **Large (≤ 64k)**       | **85%** | **50 msgs**   | Extended raw history for local long-context models. |
| **API Boost (≤ 128k)**  | **85%** | **100 msgs**  | Window-based row; APIs normally run on the budget row below instead. |
| **Ultra (> 128k)**      | **90%** | **200 msgs**  | Maximum retention for Gemini 1.5 Pro / Claude 3.5. |

> The rows key on the manager's **effective limit**, not always the raw window: with an API backend the limit is `min(window, context_compress_tokens)` (default 45,000, so API mode normally uses the ≤ 64k row: 85% trigger, 50 recent messages). See point 4 above.

### Tool Output Compression

To prevent the context window from being flooded by large tool outputs (which would trigger aggressive history pruning), VAF implements **tool-output compression**. Certain tools have their output pruned *before* entering the chat history, while key facts are extracted into the permanent State Context.

**Supported Tools:**
- **Filesystem:** `list_files`, `github_get_file`, `github_list_repos`
- **Search:** `web_search`, `web_fetch`
- **Communication:** `inbox`, `list_email_accounts`

**Best Practice:** When dealing with large datasets (e.g., listing 50 emails), the agent sees a pruned version (head/tail) in history, but knows the full content is processed. This maintains conversational continuity without losing context "depth".

**`read_file` is exempt in the agent.** It declares `result_is_deliverable` and budgets its own output instead: a large text file already returns a bounded window plus a structure index naming the line numbers to continue from, so a head/tail prune on top of that would cut exactly those facts and send the model hunting again. The declaration is honored at every stage, not only here (see [TOOL_ROUTER_ARCHITECTURE.md](../agents/TOOL_ROUTER_ARCHITECTURE.md) → "Result truncation and the deliverable exemption"). `process_tool_output` still lists the tool for callers that use `ContextManager` directly and pass no `deliverable` flag.

### Per-Turn Intermediate-Step Squash (Tool Memory)

When a turn ends UNDER CONTEXT PRESSURE (the compression threshold is reached), VAF squashes that turn's intermediate steps (tool calls, tool results, reasoning) out of the live history and replaces them with a single compact `[Context: …]` summary. It used to run after every turn, and that was measured to cost money: rewriting the middle of the history makes a provider's prompt cache diverge at the rewrite, so the first round trip of every new turn was billed fresh (0 per cent cache reads, against 83 to 90 per cent for the later round trips within a turn). Without pressure the turn's steps stay in history untouched (`vaf/core/agent.py`, the squash block after the final answer). The squash starts right after the turn's request, which it finds again with `turn_anchor_index` rather than trusting the index noted at the start of the turn: the compressions that run inside a long turn rebuild the list, and that index then points somewhere else.

The summary records **each tool's outcome** (`OK` or `FAILED` plus a short single-line snippet of the result/error), not just the tool names. This way the agent still knows *what it did* and *which errors it hit* on later turns (for example it can report a previous `python_exec → FAILED: Object of type PosixPath is not JSON serializable` instead of guessing). The OK/FAILED decision comes from `tool_result_is_error` (`vaf/core/context.py`), THE single source of truth for "is this tool result a failure": it covers the failure-string families every shipping tool actually returns (gate markers like `[BLOCKED]`/`[HOST]`/`[PLAN REQUIRED]`, the filesystem path-safety refusals, the messaging "unavailable:" family, "X failed:" shapes, MCP/HTTP error idioms, connection preconditions, and more - see the tiered list in `context.py`). New tools must add their failure shapes THERE, never grow a second detector; a missed shape means a failed call renders as a green `OK`, which a weak model then reports to the user as success (two live incidents). The summary is persisted with the session and, unlike other operational system messages, is restored on reload, so this memory survives session switches and restarts. See [SESSION_MANAGEMENT.md](SESSION_MANAGEMENT.md) for the persisted format.

This is distinct from [Context Compression](#context-compression), though both are triggered by the same pressure: the squash folds the turn that just ended, compression summarises the older middle of the conversation.

### RAG and memory context (pre-generation injection)

Retrieval for the current turn runs in the **input phase**, before the LLM is called. The model output stream does not trigger retrieval.

1. **When**: Each chat entry (Web UI via headless runner, automation) runs a memory search on the **user message** before calling the agent. The result is passed as `memory_context` into `chat_step`. A turn inside a messenger chat with a contact additionally receives a second block, `[Chat Source N]`, from that chat's own memory namespace underneath the general snippets (`turn_memory_context(chat_key=)`); no other lane ever sees those rows (see [MEMORY_SYSTEM.md](MEMORY_SYSTEM.md#chat-memory-namespaces-what-a-contact-chat-teaches-stays-in-that-chat)).
2. **Placement**: The model sees it in the first prompt under the system block **"## Memory context (relevant to this query)"**, either as pre-retrieved snippets or a placeholder when none match. The block is built once, by `Agent._memory_system_block`, and spliced into a **copy** of the first message by `_splice_memory_block` - never into `self.history`. For API providers `_prepare_messages` returns the history dicts themselves, so an in-place merge wrote the block into the stored history and the generation loop re-appended it on every LLM round-trip within one turn (measured: 24 copies in a single 145k-character system message). Because the block is no longer part of the history, its size is carried into the token estimate separately.
3. **Cross Chat Hint**: Underneath the memories, the same block can carry up to `cross_chat_hint_k` pointers into the user's **other** chats (`vaf/core/cross_chat.py`). This is a second, independent source: lexical, reading the session files directly, so it also answers while the memory database is down. It is looked up once per turn inside `chat_step`, which is why it reaches every lane - including the CLI, the TUI and the embedding facade, none of which supply a `memory_context` at all. Skipped for background and automation runs, for front-office turns (a stranger is driving), for any turn under an allowed set (`set_allowed_tools`), and for voice calls. Details: [Cross Chat Hint](#cross-chat-hint).
4. **Query refinement**: For short, user-oriented questions (e.g. "who am I", "what do you remember", "my preferences"), the search query is expanded before retrieval so that profile and compaction memories are more likely to match. This is controlled by `memory_rag_refine_query` in config (default: true).
5. **memory_search tool**: Use for **follow-up or different short queries only** (e.g. "user name", "user preferences"). Do not pass full thinking or `<think>` content; the tool rejects such input and directs the model to use the Memory context block for the current turn.

**Measured, and partially collected since:** the `memory_rag_k` clamp now exists ONCE, in `turn_memory_context` (`vaf/memory/rag.py`) - the four lanes that repeated it by hand (headless runner, automation, thinking mode, the Composer lane behind the mail and WhatsApp windows) call the primitive, and the room turn joined them as its first new consumer instead of becoming the fifth copy; the headless runner and the Composer lane are also the only two consumers that may name a chat namespace (`chat_key`) (`tests/test_a2a_room_learning.py` pins the absence). The wider seam is still open: the remaining sites hand-roll "retrieve snippets and hand them to a prompt" with their own queries (voice agent, the search tool, `rag.py` itself, `context_tools`), and the headless runner splices seven further ad-hoc context blocks inline. Cross Chat Hint adds no copy of any of them.

### Cross Chat Hint

`vaf/core/cross_chat.py`. Answers a question the long-term memory structurally cannot: **which other chat did we do that in**. Session compaction writes its summaries without the originating session id, so the chat a fact came from is gone by the time the fact is retrievable.

- **Source**: the session files under `~/.vaf/sessions` - live chats AND the caller's own archived ones under `sessions/archive/<scope>/` - plus the user's agent rooms, read at query time. Archived chats are included deliberately: the delete dialog's checkbox promises "keep it so the agent can still remember this", and a memory that skipped them would make that promise false. The strict owner check applies unchanged, so an archive is only ever read for the account that owns it. Nothing is indexed, cached or written, which is also what makes the deleted-chat guarantee structural: deletion is an unlink, so a deleted chat is unreadable rather than filtered out.
- **Rooms are conversations too.** A group chat joins the same corpus on the session lane's own terms - same matching, same age window, same statistics, because two corpora would give one word two different rarities. Membership follows the sidebar's rule (both local lanes of the caller's scope); closed rooms stay in, since "where did we discuss that" is answered by a closed transcript as well as an open one. Every scanned line carries its speaker label, so a question about a member matches on the name, and the excerpt never reads a foreign agent's words as the user's. Bookkeeping and pings are not content. A room hint is labelled `group chat` in every surface, and its id is a room id no session tool can load.
- **A room turn gets hints too**, asked with what was just SAID in the room (the wake prompt is instructions, and instructions match instruction words everywhere). The turn runs in a conversation of its own, so no chat is excluded and the last chat's messages, summary, working memory and project file are not part of it; its prompt leaves out the user's profile as a turn that answers somebody else does ([A2A_PROTOCOL.md](../agents/A2A_PROTOCOL.md), "What a room turn knows"), and keeps the hints. The room excludes itself the way the current session does, and the browser hint panel is never repainted by a background room turn - those hints live in the turn's prompt only.
- **Matching**: folded (so `Pruefung` finds `Prüfung`) and reaching into compounds from both sides, because whole-token intersection measurably does not solve the case this exists for - the memory lane's scorer rates `Reisekostenabrechnung` against a chat saying `Reisekosten` + `Abrechnung` at 0.250 and `Rechnungspruefung` against `Pruefung der Rechnung` at 0.000. The two scorers therefore stay separate.
- **Not every hit is a hint.** Three rules, each added because the live store proved it necessary:
  - **Function words come from the vocabulary book** (`vaf/core/vocab`, key `stopwords`), the same list the memory lexical filter reads - never from a list inside the module. The words this lane needed were added to the book, which is also why its German list is now a hand-authored seed; see [VOCABULARY_BOOK.md](../platform/VOCABULARY_BOOK.md).
  - **Beyond that, the corpus decides what is filler.** A term found in more than half of the scanned chats is dropped before anything is ranked. Measured on a real store, `das` matched 9 of 9 chats and `kannst` 7 of 9, and two such words satisfy the two-term rule on their own - so every chat qualified for every question. A hand-maintained stopword list cannot keep up with that, and it also misses words that are only filler *here* (a recurring project name). If every term is that common the filter steps aside, because that is the "all of my chats are about this" case rather than a filler question.
  - **A chat must cover enough of the question** (`cross_chat_hint_min_score`, share of the informative terms, rarer terms weighing more). Terms that no chat contains are left out of that share, so an unanswerable word does not punish a chat that answers the rest.
  - **`cross_chat_hint_min_terms` distinct terms**, or a single term that is rare among the scanned chats.
- **Relevance is measured over the whole chat; the excerpt is chosen afterwards.** Doing both at once - "the message with the most hits" - measurably picked the wrong message: in the chat holding an HTML game, one message hit three filler words while the message actually saying "HTML" and "game" was never looked at.
- **Scanned**: user and assistant turns. Not tool results, not the turns the product writes under role `user` for timers and voice delegations, and not the text of files put into a message (`without_file_blocks` in `vaf/core/at_files.py`, the same cut the chat's goal uses; the interactive lanes used to persist inlined file contents as user text; they now store what was typed).
- **Ownership**: `SessionManager.iter_owned_sessions`, strict equality on a non-empty scope. See [USER_ISOLATION.md](../security/USER_ISOLATION.md).
- **Config**: `cross_chat_hint_enabled`, `cross_chat_hint_k`, `cross_chat_hint_min_terms`, `cross_chat_hint_min_score`, `cross_chat_hint_max_age_days`.
- **What the log says**: the `rag` domain log records `CROSS_CHAT asked_by=<session> hints=<n> terms=[...]` plus each hint's chat, score and matching terms - including the zero case. The first live round produced two plausible-looking hints whose real cause (filler words matching every chat) was invisible without those fields and had to be re-measured by hand.
- **Inspecting it**: `vaf memory cross-chat --query "..."` prints exactly what a turn with that question would inject, with per-chat scores.

**Two consumers, one lane.** Besides the per-turn injection, the `memory_search` tool calls the same functions (`search_other_chats`), so an agent that deliberately searches gets a second, labelled section listing the chats a topic appears in. Two settings differ, and both follow from who is asking: a ONE-word query only needs a single match (that word is the whole question), and there is no age cutoff. From two words up the tool keeps the two-term rule, because the model may pass a whole sentence through unshortened and one matching filler word is not an answer. It stays a keyword search either way: a common word returns the chats containing it, which is what the section it is printed under says. `cross_chat_hint_enabled` gates both - one switch for one capability. Because that lane reads files rather than the database, `memory_search` can still answer from chats while pgvector is down, instead of reporting only the outage.

### Persistent Hybrid Architecture (Agatic vNext)

In addition to the RAM-based context above, VAF now employs a **Persistent Hybrid Architecture** that maintains a "brain on disk". This ensures the Main Agent knows "where it is" and "what it's doing" even after restarts.

```
┌─────────────────────────────────────────────────────────────┐
│        PERSISTENT LAYER (~/.vaf/main/, per chat)            │
├─────────────────────────────────────────────────────────────┤
│  ├─ user_intent.md           (The "North Star")             │
│  ├─ team_state.json          (Orchestration Status)         │
│  ├─ working_memory.json      (Scratchpad / Plans)           │
│  ├─ subagent_validation.json (Result retry counter)         │
│  └─ model_health.json        (Stuck-model score, no text)   │
└─────────────────────────────────────────────────────────────┘
```

A file that is damaged or under another key is set aside where the folder allows it, and only its part starts empty; the rest of the live-state block stays in the prompt ([ENCRYPTION_AT_REST.md](../security/ENCRYPTION_AT_REST.md#what-is-encrypted)).

**Files managed by `MainPersistenceManager`:**
- **`user_intent.md`**: Stores the request of the current turn. Read-only for sub-agents, written only by a turn a person sent (a wake, a timer, a drain turn or a background run never overwrites it; the run's own prompt stands in for it during its turn, in memory), from the person's own words (`typed_input`, the line without the text of attached files, else `raw_user_input`), and BEFORE the system prompt is built, because the prompt carries it as `<user_intent>`. Acts as an "Intent Lock".
- **`team_state.json`**: Tracks the status of all sub-agents (`running`, `completed`, `failed`, `needs_clarification`). A finished agent is shown as `done HH:MM` / `failed HH:MM` and kept for a few main-agent turns (`TEAM_DONE_PRUNE_TURNS`) so the main agent registers the completion, then removed from the team list. See [SUBAGENT_IPC.md](../agents/SUBAGENT_IPC.md#team-state-synchronization).
- **`working_memory.json`**: Persists notes, plan, and tasks across sessions, with distinct roles:
  - **`plan`** = the agent's **high-level approach** (a line or two: how it will tackle the intent). Short and stable; the plan gate only requires this approach, not a full step list, and a placeholder ("test", "neuer Plan") does not count - judged on the text of the stored entries (`Agent._is_placeholder_plan`). While the orchestrator module is active, the turn block carries a plan line read afresh for every step from the gate's own state (`Agent._plan_gate_state`): "Plan set: no" says that state-changing tools are held until a plan is set, and nothing more; it says nothing is held in a run the gate does not apply to (automations, sub-agents) or a turn whose model cannot write a plan: the gate and the line apply only while `update_working_memory` is among the tools the model may see, because a gate whose only exit is a refused tool is a lock (an agent's allowed set without it, such as a Front Office turn, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#tool-restriction)). It used to be computed once per turn, kept saying "no plan" after the model had set one, and claimed a lock ("SYSTEM LOCKED", "you cannot act or search") the gate does not impose, which models reported as an injected instruction.
  - **`tasks`** = the **concrete, ordered steps** that carry out the plan. Two states: `pending` (in progress or waiting on something) and `done`; done tasks are removed 12 hours after being marked. This is where multi-step work is tracked and kept on course - a per-step reminder focuses the model on the first pending task each turn, and the plan gate requires a **real (non-placeholder) plan** before a state-changing tool runs - a filler entry like "test" or "New test plan here" (a plan made only of generic words, or near-empty) does NOT open the gate, so a weak model cannot bypass it with placeholder text; the gate's loop-cap still proceeds after repeated blocks so it never hard-locks.
  - **`notes`** = facts/observations worth remembering.

  Each list is limited to 500 entries (oldest dropped when exceeded); notes/plan entries store an optional timestamp. Set `notes`/`plan`/`tasks` to replace a list, `add_notes`/`add_plan`/`add_task` to append, `mark_task_done(index)` to complete one step, or `mark_all_done` to complete every pending task in one call (used when the user says they are finished - otherwise the model has to loop `mark_task_done` by index and tends to lose track). The agent should reset what no longer applies on a new user task. Appends are **deduplicated**: an `add_task`/`add_notes`/`add_plan` whose normalized text (collapsed whitespace, case-insensitive) already exists is skipped, and a full `tasks` replacement collapses duplicate texts (a kept task stays `done` if any of its duplicates was done, so cleanup never un-finishes a step). This stops a model from piling up the same entry many times in one turn (for example the same task appended repeatedly after a "mark everything done" request). The tool result states when an add was a no-op ("that task was already in the list - not re-added") so the model does not blindly retry. Likewise, `mark_task_done` on an index that is already done or out of range does not change any status and returns a warning that names the real open step (the first pending task), so a wrong index cannot leave the model re-doing a step that is already complete. Two safeguards keep plan and tasks aligned: a **plan-without-tasks reminder** - steps never belong in the plan, so when the agent has a plan but no tasks, a per-turn line tells it to break the plan into tasks (`plan_without_tasks_reminder_enabled`); it goes silent once any task exists (the current-step reminder takes over); and an **overwrite guard** - replacing the whole task list while steps are still pending is bounced once ("are you sure?", with the pending steps listed) and proceeds on a re-call within `task_overwrite_confirm_window_seconds`. The bounce message is phrased **imperatively** ("STOP - this is NOT an internal note … act on it") so that small local models act on it as a user-facing instruction rather than treating it as an internal reminder; the agent must handle it - `mark_task_done` the finished step or keep the others, not ignore it - and the system prompt reinforces "mark the finished step done immediately". In Thinking Mode, updates are additionally mirrored to Thinking Workspace snapshots for auditability.
- **`subagent_validation.json`**: Stores the retry count for sub-agent result validation (resets on new user message; see Sub-Agent Result Validation).
- **`model_health.json`**: The chat's model-health ledger (`get_model_health` / `save_model_health`): the stuck-model score, the chat's language and the time, tagged `modelhealth-1-d52e8a`, and never a word of the chat. See "Model health" below and [AGENT_LOOP.md](../agents/AGENT_LOOP.md#model-health-a-stuck-model-or-a-normal-error).

### Workspace Awareness

VAF is now **CWD-Aware** (Current Working Directory). It understands the difference between "Scaffolding" (New Project) and "Engineering" (Existing Project).

**`WorkspaceManager` Logic:**
1. **Detection**: Scans for `.git`, `.vaf`, `package.json`, etc. A project's own `.vaf` (its tasks and notes) counts; VAF's own `~/.vaf` does not, so a plain folder below the home folder is no part of a project called after the home folder.
2. **Which folder**: the one the turn works in (`vaf/core/work_folder.py`): a folder declared for the turn, else the one the process runs in.
3. **Anchor**: The Coder Agent works in that folder when the account may use it and it can be written to, with or without a project marker ([CODER_ARCHITECTURE.md](../agents/CODER_ARCHITECTURE.md)).
4. **Scaffold**: If the user asks to "create a new project", VAF breaks out to `~/Documents/VAF_Projects/`.
5. **Application directory**: When that folder is the application directory, the system prompt shows a neutral workspace label instead of the path so the agent does not use that directory for file operations.

### Intent Locking & Validation

To prevent "Context Drift" (where the agent gets distracted by sub-agent status reports), VAF implements an **Intent Lock**:

1. **Snapshot**: User intent is saved to `user_intent.md` at the start of the turn, before the prompt that shows it is built (written after the build, the block showed the previous message in every turn).
2. **Sub-Agent Result Validation**: Before injecting a sub-agent result as Background Intel, an LLM judges whether it fulfills the user's intent. The LLM must output `</true>` or `</false>`. If `</false>`, a retry instruction is injected so the Main Agent calls the sub-agent again with an explicit task. After 20 consecutive `</false>` results, the system instructs the Main Agent to stop retrying and inform the user of the actual status. The retry count is stored in `subagent_validation.json` and reset when the user sends a new message.
3. **Background Intel**: Valid sub-agent results are injected as "Background Intelligence", explicitly marked as *supporting data*, not new commands.
4. **Final Answer Validator**: Before answering, VAF checks:
   - Is this a "Meta-Response" (e.g., "I have processed the files")?
   - Does it answer the original question?
   - **Action**: If it's just meta-talk, the system blocks the output and forces the agent to provide the actual answer.

### Empty Response Handling and Retries

When the model returns no user-facing answer (e.g. only `<think>` content or empty text), the main agent treats this as an **empty response** and retries instead of accepting it. Implementation is in `vaf/core/agent.py` (chat loop).

A reply that is only a code block is an answer: the code inside a closed fence counts, markup included. The details, and the turn start the retries use, are in row 9 of [AGENT_LOOP.md](../agents/AGENT_LOOP.md).

- **First empty (retry count 0):** History keeps every message the turn committed, verbatim and in order: its tool calls and tool results (so the model does not run finished calls again), the answers already shown and the notes under them. Only what an earlier empty retry of the same turn appended is dropped, matched by identity. Then one assistant message with the model's last output (its reasoning marked as a `<think>` block, or `[Empty]`) and a system nudge to give a clear final answer or call tools are appended. No temperature change; one short delay then retry. The retry request extends the failed one, so the model sees its own reasoning and the explicit "answer now" instruction.
- **Second and later empties:** History is reset to the turn's base (everything before the turn) plus the turn's tool exchanges, a result over 2500 characters cut once; text rounds and system notes are dropped (kept answers stay part of the returned reply). A shorter nudge is added and the temperature is varied (sweep) to break loops. At a high retry count the emergency `manage_context` runs, and after a fixed number of retries the turn stops. There is no separate clear down to the request before that: it could only drop the tool exchanges, and the turn would loop on them.

This two-phase approach reduces endless "think-only" loops while still using the first failed attempt, with everything the turn did, as context for one retry.

**Tool-loop protection:** To avoid unbounded tool-call loops the agent enforces a two-stage limit per user turn. A "turn" here is one model response that calls tools, however many calls it contains.

- **Soft limit (`min(50, max_tool_turns_per_step - 3)`):** A `[System: …]` user message is injected into history reminding the agent of the original user intent and asking it to refocus and complete the task efficiently. The agent continues normally after this - no output is blocked.
- **Hard limit (`max_tool_turns_per_step`, default 75, admin-only):** A second injection tells the agent it may not call any more tools, instructs it to inform the user of its current progress, and asks the user if it should continue in a new reply. If the agent calls another tool despite this message, an immediate hard stop (`[LOOP_PROTECTION]`) is enforced and the function returns. Background thinking runs use their own, tighter cap (`thinking_max_tool_turns`, default 15).
- **Wall clock (`chat_step_wall_clock_seconds`, default 3600):** checked between tool turns; a turn that runs longer stops there.
- **Daily spend (`spend_budget_usd_per_day`, 0 = off):** on an API provider, checked at the same boundary; once the estimate for the person's day is over the cap, the turn stops.

Set `"tool_loop_unlimited": true` in config (admin-only) to disable the hard limit AND the wall-clock stop (the soft reminder still fires, worded without a promised stop; the spend cap still applies). Redundant calls (same tool and same arguments as an already-executed call, when no new user message has arrived since) are blocked on a **separate** loop-protection counter - never the empty-response counter, so a block can no longer cause a silent abort. After a few consecutive redundant blocks the agent is forced to answer in **plain text** (tools disabled for the rest of that turn) instead of looping. A generation whose **every** call was refused - by any of the three sites that can refuse one: a retry of a failed tool, an adjacent identical repeat, or the windowed redundant read - and that produced no answer either is generated again (at most `MAX_BLOCKED_BATCH_ROUNDS`, 3) instead of falling through as a finished reply. It has no answer to deliver, and the refusal it was just told about in a system message would otherwise never be read; the observed end of that path was the model's raw thinking delivered to the user as the turn's answer. A generation that DID answer keeps the old fall-through, because regenerating would take that answer off the screen. The decision is made once, from a flag the three sites set, and not at whichever site happened to refuse: two of them bypassed it entirely, and a generation refused there skipped every post-stream guard, since all of them require an empty `streaming_tools`. In thinking mode a `thinking_done` tool call exits the loop immediately. All limit events are logged in `logs/backend_YYYY-MM-DD.log` under `[LOOP_PROTECTION]` / `soft_limit_reminder` / `hard_stop_injection`. **Emergency dead-loop breaker:** underneath all of the above, **≥10 tool executions within 5 seconds aborts the whole turn immediately** (logged `[EMERGENCY_LOOP_BREAK]`) - a time-based circuit breaker that stops a runaway loop in seconds instead of grinding to the 75-turn hard limit. The **Stop button is also honoured *between* tools** within a single multi-call response, not only at the loop top, so stopping no longer has to drain the whole batch. See also **Thinking-Mode.md** → [Loop protection (API cost safety)](../agents/Thinking-Mode.md#loop-protection-api-cost-safety).

**API backend – delayed retries and system-log-only fallback:** When using an API backend (e.g. OpenAI, DeepSeek), after 3 consecutive empty responses the agent performs up to 4 delayed retries (3 seconds between each). A system log entry is emitted before each retry. If all 4 retries still yield no answer, the agent sends the message "API returned empty responses repeatedly. Please try again." as a **system log only** (via `new_log`); no assistant message is added to the agent's history. The headless runner detects the `[SYSTEM_LOG_ONLY]` return value and does not emit `agent_message_update`, so the Web UI shows a timeline (system) entry only, not a bot speech bubble. The stored chat does hold the notice, without its head and marked as a failed turn (`returned_turn_copy` in `vaf/core/session.py`): a reload shows it as the turn's answer, and `model_text` keeps it out of every context rebuilt from the stored chat.

**Empty / thinking-only retry (foreground only):** If a turn produces only reasoning (a `<think>` block) or an empty reply - no final answer and no tool call - the agent injects a "give a direct answer or call the tool" nudge and retries. A reply that REPEATS its own reasoning counts as thinking too (`_reply_is_reasoning_echo`): the harness wraps a provider's `reasoning_content` in `<think>` tags and appends the content field after it, so a gateway that returns the reasoning in both fields produces a reply whose answer is the thinking. Measured on one machine's stored sessions, 23 of 619 final replies had that shape, the longest being 32454 characters of deliberation shown as an answer; only duplicates over 400 characters count, because a short status line may legitimately repeat its own one-line thought (`clear_last_assistant` removes the faulty bubble). It is **on in the foreground** so the turn always closes, and **off in background thinking runs** (decided by the agent's own run kind, not the shared environment - a background pass used to switch it off for a concurrent human's turn as well, and that is exactly the case the next sentence describes), where it otherwise spammed "Empty response detected…" while the user was idle. `empty_response_retry_enabled` (default off) forces it on everywhere, including thinking runs. Without foreground recovery a thinking-only reply would never close and the Web UI would hang on a loading thinking block.

**Model health (on by default):** A small model in a long chat can stop acting: it announces the work, calls nothing, and returns the same reply to every "yes, go". `vaf/core/model_health.py` scores each of the user's own turns on deterministic signals that work in any language (a task tool named but not called, the same reply again, a reply in another language than the chat, a plain yes not acted on, the person repeating themselves, an unsupported claim) and keeps one cumulative score per chat in `model_health.json`. A turn in which a tool ran, also one that failed, resets it: that is a normal error, not a stuck model. At mid the turn is re-run once, with a tool call of the routed task tools forced where the provider allows it (only tools that already run without asking: the sandbox (its network reaches the internet and the local network), the person's own files (and the shared folder of rooms they joined), web search and fetch; never one that needs an OK, sends a message, is a delete tool or acts in a room's conversation; a project environment's folder is the person's real one, so what the sandbox removes there is gone; a question is never re-run); at high after that re-run the reply gets a fixed note in the chat's language. It never retracts: the re-run keeps the reply in `kept_turn_answers` like result grounding does. It replaced an opt-in guard that retried on a keyword heuristic and an LLM judge and was off by default because it looped. Toggle with `model_health_guard_enabled` (admin-only). Signals, weights, thresholds and the measurement: [AGENT_LOOP.md](../agents/AGENT_LOOP.md#model-health-a-stuck-model-or-a-normal-error).

**Result grounding:** The model-health score above catches a model that announces work and does none of it. The complementary case - handled here and **on by default** - is a *backward-looking* confabulated result - a reply that asserts a concrete tool OUTCOME that never happened, e.g. "Workflow failed: Tool not found" when the workflow was never actually run. After a final text reply, the agent checks whether it claims a concrete outcome (a success, a failure, a saved/created file, a specific error, or a result/count) that the turn's ACTUAL tool results do not support - including a result for a tool that was never run this turn. A cheap keyword/regex pre-filter gates an LLM judge, so ordinary replies cost nothing. Three properties decide whether that judge can be trusted, and each one is a live incident:

- **It judges the user-visible reply.** The reply is stripped of its `<think>` blocks first (the shared `strip_think_blocks`), because on a provider whose reasoning is folded into the content field the raw text is mostly thinking, and a guard grading a think block that recites "File written successfully" is grading nobody's claim. The model-health score reads the stripped text too.
- **It sees every tool result of the turn.** `_grounding_evidence` gives each result a share of a character budget instead of cutting the joined block: a result from a tool that declares `permission_level` write or dangerous, a failed result, and a result whose tool cannot be resolved are OUTCOME results, kept first and shrunk (300 characters, then 120, then 60) before any of them is dropped; the plain lookups share what is left, spread over the turn and never below 120, so a two-tool turn is not judged on less than the old fixed window gave it. Whatever is left out is counted, and the prompt is worded from that count: it says how many results are missing, says how many of them are write or failure results when any are, and only claims that every write is listed when that is true. The reassurance matters as much as the evidence, because "the write is not in the list" is the inference the whole incident turned on. The classifier is `resolve_tool_contract` plus the shared error detector, which is told when a result is a document (`result_is_deliverable`), or a successful read of a log that mentions a failure would count as a failure and crowd the real write out. The old window joined the turn oldest-first and sliced the string at 1500 characters: measured on the incident, 21 results made a 4537-character block, the cut landed inside entry 6, and the `write_file` success the reply was about sat 1881 characters past it. So the guard manufactured the exact charge the prompt asks it to test, and because the cut was byte-identical on both attempts, the correction loop could not converge: the evidence it demanded was appended where the judge could never read it.
- **A verdict is a sentinel, and it needs a named claim.** The judge answers `</grounded>` or `</ungrounded>`, the same contract the workflow and sub-agent validators in that file already use, because the default provider reasons on every call: a plain English word either drowns in that reasoning (the old substring test convicted a judge that merely weighed "ungrounded" out loud) or never arrives inside the token budget, and a guard that is on by default must not be able to go silently inert. `</grounded>` is checked first, so an answer carrying both keeps the reply; an answer with no sentinel earns one stricter re-ask and then keeps the reply, with a `[RESULT_GROUNDING]` line in the backend log so the silence is visible. A verdict must also name its claim, from a `CLAIM:` line or from the remainder of the verdict line; an `</ungrounded>` with nothing quotable counts as grounded. The old code invented the accusation instead, so the model was accused without being told of what and spent two rounds guessing in front of the user.

**The check is only asked about a reply, and it never erases one.** A generation that `_final_answer_probe` finds no answer in is not judged at all: it claims nothing to anybody and belongs to the empty-response retry below, which replaces it. A generation that did answer keeps its reply in the bubble, has it recorded in `kept_turn_answers` so a later round's buffer clear keeps it in the stored answer, and gets the correction appended below it, in a round of its own (the web chat shows each generation round as its own bubble, see "Generation rounds" in [AGENT_LOOP.md](../agents/AGENT_LOOP.md)). `result_grounding_max_retries` (default 2) counts the unsupported verdicts of one reply chain: verdicts 1 to N-1 get the correction, and verdict N gets no further model call but a fixed note below the reply (in the turn's language for the seven UI languages, English otherwise: the claim above is not backed by the tool results, check before relying on it), after which the turn ends as a final answer, so it can never loop. Another rewrite there is what a weak model answers with a reversal (live: a 4B model's three replies said done, not done, running, and all three stayed on the screen); the note is streamed, stored with the reply and part of the text a channel sends. The correction names the claim, tells the model the reply is still on the screen so it adds one short correction instead of rewriting what it cannot reach, and offers the remedy the harness allows: run a tool that genuinely never ran (for the bookkeeping-only incident below, that IS the fix), but never repeat a call whose result is already in the turn, because `_find_redundant_read_call` refuses it. The old single wording ("Either CALL the tool now") sent the model straight into that wall, and the turn ended with no answer at all. One case is decided **before** the judge and without it: if the turn made tool calls but ran **only** the bookkeeping tools (`_BOOKKEEPING_TOOLS`: `update_working_memory`, `update_intent`, `add_task`), any asserted outcome is unearned by construction - that is the live incident this rule exists for, where the judge saw a wall of "Working Memory updated." next to a claimed workflow success and waved it through. The set is the narrow one the anti-spin section describes, for the same reason: `memory_save` is a real action (`write` / `irreversible`) and is **not** part of it. It was, and that made "Saved." after a committed write a confabulation by construction - which is the shape of every plain "remember this", because the plan gate forces a plan call into that same turn and leaves nothing else in it. A save-only turn that claims something else is the judge's call, decided on the actual results. Toggle with `result_grounding_enabled` (default on). Any validator failure is treated as "grounded" so the guard never blocks a reply, and the judge call is time-bounded (`timeout_s`) so a slow backend fails the same way.

**What each guard may retract, and `clear_last_assistant` in thinking mode.** One rule across all four post-stream guards (empty response, model health, result grounding, team-await): a guard may append to what the user has already read, never take it away (Rule 4 invariant 2). So the empty-response retry always retracts, because it only runs when nothing answer-shaped was produced; the model-health re-run, result grounding and the team-await hold never retract at all, and the first two record the reply they send back in `kept_turn_answers` so the next round's clear cannot drop it. The sequence itself (drop the retracted round's bubble, clear the stream buffer down to the turn's validated answers) lives once, in `_retract_streamed_reply` - it used to be three hand copies with three policies, and they had drifted apart to the point where one site cleared the bubble only for a short reply but the buffer in every case, leaving the screen and the stored message disagreeing. The bubble half routes through one guard, `_clear_last_assistant_ui`, which is a **no-op during a thinking (background) run** (`_emit_to_web_ui()` is False then) and for an agent that is itself a background run (`agent_events.runs_in_background`: built as a thinking or automation agent, or marked `_background_run`, also on a thread that declared no thinking run). Rationale: in a background pass the "last assistant" bubble is the user's *previous real answer*, not anything produced this turn - clearing it would replace a real message. Background runs must only ever append below, never replace.

A person pressing "ask again" is a different actor and is not covered by that rule. `regenerate_last_reply` (`vaf/harness/web_server.py`) discards a settled exchange on an explicit click, never on a heuristic, never mid-turn, and never while a sub-agent of that chat is still working; the cut itself is `truncate_to_last_user_turn` (`vaf/core/session.py`), which no retry path may call.

### Best Practices for Long Conversations

To maintain maximum "depth" and accuracy in very long sessions (especially when using API providers like DeepSeek or OpenAI):

1. **Mind the cost budget on APIs:** the model window is boosted to 128,000 tokens, but compression triggers at `min(window, context_compress_tokens)` (default 45,000) because every round-trip resends and bills the whole history. Move the **Context effort** slider in Settings -> AI & Model up if you want more raw history per reply and accept the per-reply cost, down to spend less; `0` triggers on the window alone.
2. **Use `checkpoint_context` for Milestones:** If you are working on a massive multi-step task (e.g., building a full app), use the `checkpoint_context` tool after completing a major phase. This archives the "noise" of implementation details while keeping your plan and high-level progress in the "Stable Progress Glue".
3. **Tool Output Compression:** Large outputs (file contents, long email lists) are pruned automatically before entering the history. If you need the model to retain a specific detail from a large output, acknowledge it in chat (e.g., "I see the error on line 452") - this saves the fact into the State Context.
4. **Prefer `memory_save` for Permanent Facts:** For information that should survive even across different chat sessions (e.g., your birthday, server IP addresses, specific project paths), use the `memory_save` tool. This moves data from transient chat context into the permanent RAG database.


VAF uses specialized sub-agents for complex tasks. Each sub-agent has its **own isolated context**.

### Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    MAIN AGENT                               │
│  ┌──────────────────────────────────────────────────────┐   │
│  │  Context: ~1,500 tokens (dynamic prompt)             │   │
│  └──────────────────────────────────────────────────────┘   │
│                          │                                  │
│       ┌──────────────────┼──────────────────┐               │
│       ▼                  ▼                  ▼               │
│  ┌─────────┐       ┌─────────┐       ┌─────────┐            │
│  │ CODER   │       │RESEARCH │       │LIBRARIAN│            │
│  │ AGENT   │       │ AGENT   │       │ AGENT   │            │
│  │         │       │         │       │         │            │
│  │ Own CTX │       │ Own CTX │       │ Own CTX │            │
│  │ Own Hist│       │ Own Hist│       │ Own Hist│            │
│  └─────────┘       └─────────┘       └─────────┘            │
│       │                  │                  │               │
│       └──────────────────┼──────────────────┘               │
│                          ▼                                  │
│              Only results returned to main                  │
└─────────────────────────────────────────────────────────────┘
```

### Coder Agent (`coding_agent`)

The Coder Agent uses **hierarchical contexts** where each task gets its own isolated context:

```
┌─────────────────────────────────────────────────────────────┐
│              CODER AGENT - HIERARCHICAL CONTEXT             │
├─────────────────────────────────────────────────────────────┤
│  ┌─────────────────────────────────────────────────────┐    │
│  │  MAIN CONTEXT (Planning Phase)                      │    │
│  │  ├─ System Prompt with template rules               │    │
│  │  ├─ Task List from set_todos                        │    │
│  │  └─ Template Files Info                             │    │
│  └─────────────────────────────────────────────────────┘    │
│                          │                                  │
│        ┌─────────────────┼─────────────────┐                │
│        ▼                 ▼                 ▼                │
│  ┌───────────┐    ┌───────────┐    ┌───────────┐            │
│  │  TASK 1   │    │  TASK 2   │    │  TASK N   │            │
│  │ CONTEXT   │    │ CONTEXT   │    │ CONTEXT   │            │
│  │           │    │           │    │           │            │
│  │ Fresh     │    │ Fresh     │    │ Fresh     │            │
│  │ Manager   │    │ Manager   │    │ Manager   │            │
│  │           │    │           │    │           │            │
│  │ Task-only │    │ Task-only │    │ Task-only │            │
│  │ History   │    │ History   │    │ History   │            │
│  └───────────┘    └───────────┘    └───────────┘            │
└─────────────────────────────────────────────────────────────┘
```

**Benefits:**
- **No Context Pollution**: Each task starts fresh
- **Better Focus**: Task-specific prompts
- **Efficient**: Only relevant context per task
- **Scalable**: Handle many tasks without overflow

**Implementation** (`vaf/tools/coder.py`):

```python
def create_fresh_context_for_task(task_idx: int, current_task: str):
    """Creates a completely fresh context for a new task."""
    # Create NEW ContextManager for this task (isolated)
    task_context_manager = ContextManager(max_tokens=max_tokens)
    
    # Build task-specific system prompt
    fresh_system_prompt = f"""You are a Senior software developer Sub-agent.
    
## YOUR CURRENT TASK (Task {task_idx + 1})
**{current_task}**

Focus ONLY on this task. When finished, call `task_done`."""
    
    # Create fresh history (only system + user, no old history)
    task_history = [
        {"role": "system", "content": fresh_system_prompt},
        {"role": "user", "content": f"Start working on: {current_task}"}
    ]
    
    return task_context_manager, task_history
```

### Research Agent (`research_agent`)

The Research Agent processes topics **section-by-section** to avoid context overflow:

```
┌─────────────────────────────────────────────────────────────┐
│              RESEARCH AGENT - TOPIC BY TOPIC                │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│   User: "Research Machine Learning"                         │
│                          │                                  │
│                          ▼                                  │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  TOPIC SPLITTER                                     │   │
│  │  └─ Splits into 10 sections (Intro, Methods, ...)   │    │
│  └─────────────────────────────────────────────────────┘    │
│                          │                                  │
│    ┌─────────────────────┼─────────────────────┐            │
│    ▼                     ▼                     ▼            │
│  ┌───────┐          ┌───────┐          ┌───────┐            │
│  │ SEC 1 │          │ SEC 2 │          │ SEC N │            │
│  │ Intro │          │Methods│          │  ...  │            │
│  ├───────┤          ├───────┤          ├───────┤            │
│  │ Web   │          │ Web   │          │ Web   │            │
│  │ Search│          │ Search│          │ Search│            │
│  │ LLM   │          │ LLM   │          │ LLM   │            │
│  │ Call  │          │ Call  │          │ Call  │            │
│  │ Text  │          │ Text  │          │ Text  │            │
│  └───────┘          └───────┘          └───────┘            │
│  ISOLATED           ISOLATED           ISOLATED             │
│                          │                                  │
│                          ▼                                  │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  FINAL HTML REPORT                                  │    │
│  │  └─ All sections assembled                          │    │
│  └─────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────┘
```

**Key Design Principle** (from `vaf/tools/research_agent.py`):

```python
"""
VAF Research Agent - Topic-by-topic web research with bounded context.

This tool is designed to avoid "exceed_context_size_error" by:
- Splitting a research task into sections (topics)
- Running web_search per section
- Calling the model per section with only that section's context
- Assembling a final HTML report
"""
```

### Librarian Agent (`librarian_agent`)

The Librarian Agent handles file system queries with its own context:

- Own ContextManager
- Proactive compression at 85%
- Specialized for file operations
- The VAF installation directory is not allowed as a target; the agent is instructed not to delegate such tasks.

---

## Web Search & Deep Research

### Web Search Context Isolation

Each web page is processed in a **separate LLM call** to prevent context pollution:

```
┌─────────────────────────────────────────────────────────────┐
│                    WEB SEARCH FLOW                          │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│             User: "Who is Alex Rivera"                      │ 
│                          │                                  │
│                          ▼                                  │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  SEARCH ENGINE                                      │   │
│  │  └─ Returns 5 URLs                                  │    │
│  └─────────────────────────────────────────────────────┘    │
│                          │                                  │
│    ┌─────────────────────┼─────────────────────┐            │
│    ▼                     ▼                     ▼            │
│  ┌───────┐          ┌───────┐          ┌───────┐            │
│  │ URL 1 │          │ URL 2 │          │ URL N │            │
│  ├───────┤          ├───────┤          ├───────┤            │
│  │Fetch  │          │Fetch  │          │Fetch  │            │
│  │Page   │          │Page   │          │Page   │            │
│  ├───────┤          ├───────┤          ├───────┤            │
│  │Separate          │Separate          │Separate            │
│  │LLM Call          │LLM Call          │LLM Call            │
│  │(~400 tok)        │(~400 tok)        │(~400 tok)          │
│  └───────┘          └───────┘          └───────┘            │
│  ISOLATED           ISOLATED           ISOLATED             │
│                          │                                  │
│                          ▼                                  │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  SUMMARIZED RESULTS                                 │    │
│  │  └─ Only summaries returned to main context         │    │
│  └─────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────┘
```

**Implementation** (`vaf/tools/search.py`):

```python
def answer_question_with_page(user_question: str, page_content: str) -> str:
    """Use separate LLM context to answer question based on single page."""
    
    prompt = f\"\"\"User Question: \"{user_question}\"

Page Content:
{page_content}

Based ONLY on this page, answer the question.\"\"\"

    # Separate LLM call with isolated context (~400 tokens max)
    res = requests.post(
        "http://127.0.0.1:8080/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 400,  # Limited!
            "temperature": 0.2,
        },
    )
    return res.json()['choices'][0]['message']['content']
```

### Comparison: Old vs New

| Aspect | Old (Single Context) | New (Isolated Contexts) |
|--------|---------------------|-------------------------|
| 10 web pages | 10 × 2,000 = 20,000 tokens | 10 × 400 = 4,000 tokens |
| Deep research | 1 huge prompt | 10 small prompts |
| Context overflow | Frequent | Never |
| Quality | Diluted attention | Focused responses |

---

## Context Compression

### Trigger

Compression is triggered by **Adaptive Thresholds** based on your context limit:
- **≤ 12k**: 70% usage
- **≤ 20k**: 75% usage
- **Default**: 85% usage

### Process

```
BEFORE COMPRESSION (100 messages, 7,500 tokens):
┌─────────────────────────────────────────────────┐
│ System Prompt                                   │
│ User: "Create a website"                        │
│ Assistant: [Long response with code...]         │
│ User: "Add a contact form"                      │
│ Assistant: [Long response...]                   │
│ ... (95 more messages)                          │
└─────────────────────────────────────────────────┘

                COMPRESSION

AFTER COMPRESSION (8 messages, 2,000 tokens):
┌─────────────────────────────────────────────────┐
│ System Prompt (kept)                            │
│ ─────────────────────────────────────────────   │
│ [CONTEXT GLUE]                                  │
│ Intent: Create website with contact form        │
│ State: Created index.html, style.css            │
│ Summary: User requested website creation...     │
│ ─────────────────────────────────────────────   │
│ User: "Add a contact form" (recent)             │
│ Assistant: [Response...] (recent)               │
│ ... (last 6-10 messages kept raw)               │
└─────────────────────────────────────────────────┘
```

### Strategy

1. **Archive**: The history is saved to `~/.vaf/context_archive/`, for somebody who looks into a chat's course; the agent never reads it back. The stored chat keeps every message too, and `/restore` (`Agent.restore_context`) builds the agent's history from it again
2. **Keep**: System prompt + dynamic recent window (6-10 messages)
3. **Compress**: Old messages → Intent Context + State Context + Narrative Summary
4. **Density**: Small context limits trigger **High-Density Summary** mode
5. **Result**: ~70% token reduction while preserving critical information

### Plan-Act-Summarize Pattern (Recursive Task Decomposition)

The Main Agent can now decompose complex tasks into steps and execute them one at a time, surviving arbitrary context lengths. This is the same principle the Coder Agent uses (`create_fresh_context_for_task`), but applied to the Main Agent via an **Orchestrator Prompt Module** and a **checkpoint tool**.

**Loop:**

```
┌─────────────────────────────────────────────────────────────┐
│         PLAN-ACT-SUMMARIZE LOOP (Main Agent)                │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  1. PLAN: Set the approach + steps in working_memory        │
│     └─ plan=["approach"]; steps tracked as tasks (add_task) │
│                          │                                  │
│                          ▼                                  │
│  2. ACT: Execute ONE step using appropriate tools           │
│     └─ e.g. web_search, read_file, python_sandbox           │
│                          │                                  │
│                          ▼                                  │
│  3. PERSIST: Save result to working_memory                  │
│     └─ update_working_memory(add_notes=["Step 1 result…"])  │
│                          │                                  │
│                          ▼                                  │
│  4. CHECKPOINT (optional): Free context space               │
│     └─ checkpoint_context(summary="Steps 1-3 done…")        │
│     └─ Archives history, keeps system prompt + glue         │
│                          │                                  │
│                          ▼                                  │
│  5. NEXT STEP: Continue from the tracked tasks + notes      │
│     └─ Plan + tasks + notes survive → knows where it stopped│
│                                                             │
│  Repeat until all steps complete.                           │
└─────────────────────────────────────────────────────────────┘
```

**Building Blocks:**

| Component | Role |
|-----------|------|
| `user_intent.md` | Stores the original request (Intent Lock - never changes mid-task) |
| `working_memory.json` | Stores plan, notes, tasks (survives compression + checkpoint) |
| `update_working_memory` | Tool to set the approach (plan), track steps as tasks, add notes, mark tasks done |
| `checkpoint_context` | Tool to archive history and start fresh (proactive wiping) |
| Orchestrator Prompt Module | Activated by router for multi-step keywords; instructs Plan-Act-Summarize |
| Context Compression | Existing reactive compression (70–85% threshold) as a safety net |

**Why this works for small models:**
- The plan lives in `working_memory.json`, not in chat history
- Each step's result is persisted as a note before the next step
- `checkpoint_context` proactively frees context (instead of waiting for the 70–85% threshold)
- After a checkpoint, the context glue restores the narrative summary, so the model knows what happened
- A 4k-context model can complete a 20-step task this way

**Activation:**
The Orchestrator prompt module activates automatically when the tool router detects multi-step keywords (e.g. "step by step", "compare", "for each", "batch", "summarize all"). It can also be activated manually via `prompt_manager.activate_module("orchestrator")`.

**Conditional hard enforcement (small context):** When the orchestrator module is active and context is small (`n_ctx` ≤ 12k), the agent enforces that a plan exists in working memory before allowing "heavy" tools (e.g. `read_file`, `web_search`, sub-agents such as `librarian_agent`, `coding_agent`, `research_agent`). If the model tries to call a heavy tool without a plan, it receives a block message and must call `update_working_memory(plan=[...])` first. In addition, at most 2 heavy tool calls per turn are allowed; on the 3rd, the model is asked to summarize progress and use `checkpoint_context` if needed. This prevents small-context models from skipping the plan and flooding the context with tool output.

#### Plan enforcement - "explore freely, but plan before you act"

The pattern above lets the agent *own* a plan; two always-on mechanisms make sure any model - from a small local model up to a large one - actually *follows* it instead of skipping or abandoning steps. The guiding principle is **"explore freely, but plan before you act":** reading and searching stay open (the agent needs them to form a plan), but committing to a state-changing action requires a plan first. Both mechanisms are independent of context size and sit on top of the conditional small-context enforcement above. The plan, tasks, and team they read from are stored per session (see [CONTEXT_GLUE.md](CONTEXT_GLUE.md) and [SESSION_MANAGEMENT.md](SESSION_MANAGEMENT.md)), so one chat's plan never drives another.

**Current-step reminder.** Whenever the working-memory plan has pending tasks, the agent injects a compact current-step reminder into the `<working_memory>` block each turn: the first pending task (derived, so it auto-advances as tasks are completed) together with the list index to pass to `update_working_memory(mark_task_done=...)`. Tasks are rendered with their `[i]` index so the model knows which one to close. The reminder is silent when no pending task exists (plain chat is unaffected) and is governed by the `plan_step_reminder_enabled` kill-switch. See [CONTEXT_GLUE.md](CONTEXT_GLUE.md) for where this block is injected. As a companion check, if the agent marks a *later* task done while an *earlier* one is still pending, `update_working_memory` appends a soft out-of-order nudge ("did you skip it?") to its result - a reminder, never a block (`plan_drift_nudge_enabled`). The inverse mistake is caught too: if the agent marks an already-done or out-of-range index while a different task is still the current open step, `update_working_memory` returns a warn-and-redirect - it never changes a task status, it points the agent at the first-pending index (the same derived current step) and cautions against repeating an action that may already be complete (for example a purchase). This prevents a wrong mark from leaving the open-step header pushing a re-attempt of a finished real-money action.

**Pending-task auto-continue.** The current-step reminder is rebuilt from working memory at the start of each turn, so on its own it only re-fires when the user sends the next message. An agent that produces a final text answer while tasks are still pending would therefore yield and leave the list unworked. To close that gap, when a turn ends with a final answer (no tool call) and pending tasks remain, the agent re-injects the current-step reminder as a system "continue" message and loops again within the same user turn instead of yielding. The continuation counts as one tool turn, so it shares the existing soft-50 / hard-75 loop budget (see Tool Loop Protection) rather than adding a second counter - a pure-text continue loop cannot run past the hard stop. It does not fire when the reply is a question the user must answer first, detected in this order: the persisted `waiting_for_reply` state (the same explicit signal Thinking Mode uses when the agent reaches the user via a messenger tool), then a small yes/no validation-LLM classifier over the reply text, falling back to a last-line "?" heuristic when the classifier is disabled or unavailable. It is also suppressed in a background Thinking-Mode pass and when disabled. Governed by `autocontinue_pending_tasks_enabled` and `autocontinue_question_classifier_enabled`. A continuation never costs the user the answer it continues from: each validated final answer of the turn is kept, the returned reply joins all of them, and every clear of the web stream buffer is handed them, so a closing confirmation cannot displace the deliverable it confirms; on screen each answer stands in its own round's bubble, and both stay in the answer below the step timeline.

**Plan gate (main agent only).** Before the main agent runs a state-changing tool (`permission_level` `write` or `dangerous`, except `python_sandbox`), a plan must exist in working memory; read/search tools (`read_file`, `web_search`, `research_agent`) are never gated, so the agent can explore freely to build the plan. The block is satisfied in the same turn by calling `update_working_memory(plan=[...])` first (`update_working_memory` is a `system` tool, so it is never gated); a one-line plan with a verify step is enough - that verify habit also complements the result-grounding guard. After a few consecutive blocks the tool proceeds anyway so nothing hard-locks. Sub-agents (e.g. the coder) are never gated - they run their own task loops untouched. Governed by `plan_gate_enabled` / `plan_gate_max_blocks`. See [TOOL_ROUTER_ARCHITECTURE.md](../agents/TOOL_ROUTER_ARCHITECTURE.md) for the `permission_level` contract this builds on.

**Team-await (don't declare done while the Team is still working).** Async sub-agents return immediately, so the main agent can claim the overall task is complete while one is still running. When a reply asserts overall completion, the agent checks the live sub-agent state (`get_active_tasks_for_current_session`) and bounces the claim back while any sub-agent is **genuinely running**, asking it to wait for the result (it arrives via the Team status / pending results) or stop the sub-agent first. **Anti-stuck by design:** crashed/stale sub-agents are reaped first (`check_zombies`) and never block; a finished sub-agent leaves the active list so the block lifts on its own; and after `team_await_max_blocks` bounces the claim proceeds anyway, so the agent can never get stuck waiting. Governed by `team_await_enabled` / `team_await_max_blocks`. See [SUBAGENT_IPC.md](../agents/SUBAGENT_IPC.md) for the active-task / heartbeat state it reads. This complements the result-grounding guard (which catches a fabricated sub-agent result that never arrived).

**Anti-spin guard (plan forever, never act).** A weak model can churn the **bookkeeping** tools - `update_working_memory`, `update_intent`, `add_task` - over and over, re-planning the same task with slightly varying text, without ever calling the tool that does the actual work (for example firing several `update_working_memory` calls in a row and then using the wrong tool, while a large reasoning dump returns no content). The other loop guards miss this: the **redundant-call block** needs *exactly equal* arguments (the near-duplicate task texts differ), the **emergency breaker** needs ≥10 calls within 5s (these are seconds apart), and the **hard stop** is 75 turns away. The anti-spin guard (`Agent._anti_spin_step`, called per tool in the execution loop) counts **consecutive** bookkeeping calls; **any other tool resets the streak** (real progress). At `anti_spin_max_planning_calls` (default 4) it injects a firm nudge - *"stop planning, call the tool the task actually needs, or answer in plain text"* - and two calls later it **disables tools for one turn** so the model must act or answer instead of planning again. The current call still runs and the nudge is deferred via `_post_tc_messages` (no tool-message reordering). The bookkeeping set is deliberately **narrow** (`_BOOKKEEPING_TOOLS`): other `system`-permission tools (`thinking_done`, the builders, `request_clarification`, `memory_save`) are real actions and never count as spin. Governed by `anti_spin_enabled` / `anti_spin_max_planning_calls`; events log under `[ANTI_SPIN]`. This complements the redundant-call block (exact-duplicate spam) and the emergency breaker (fast runaway) by covering the *slow near-duplicate planning* case neither catches.

### Small context (e.g. llama.cpp with low n_ctx)

When `n_ctx` is small (e.g. 4k–12k), fewer messages are kept raw and compression is more aggressive. To reduce "context loss" (e.g. the model forgetting that it already used GitHub or other tools):

- **Very small (≤ 8k):** The manager keeps **8** recent messages raw (instead of 6) so roughly 1–2 full tool-using turns remain visible.
- **Preserved tool results:** Besides `set_todos`, `write_file`, `read_file`, the compressed history preserves truncated results from **GitHub tools** (`github_list_repos`, `github_get_file`, `github_list_issues`, `github_list_pulls`) and **web_search**. So the model can retain that it already accessed e.g. the repo.
- **Tools used in summary:** For small contexts (≤ 16k), the context summary includes a "Tools used this session" line (last 10 tools). This reduces confusion about connectivity or which tools were already called.

**Recommendation:** VAF enforces a minimum `n_ctx` of **32 768** - lower values are clamped up when the configuration is loaded (`Config.load`). With 100+ tools the system prompt alone (~5.5k tokens) plus all tool schemas (~6k tokens) requires at least this much headroom. The small-context mitigations above are therefore not reachable in normal operation and are kept for reference only.

### Implementation

See `vaf/core/context.py`:

```python
def compress(self, history: List[Dict]) -> List[Dict]:
    """Adaptive Cursor-style compression."""
    # 1. Archive the full history
    self._archive_history(history)
    
    # 2. Update Intent and State from ALL messages
    for msg in history:
        if msg.get("role") == "user":
            self.update_intent(msg.get("content", ""))
        self.update_state(msg)
    
    # 3. Build compressed history
    system_prompt = history[0]
    recent_messages = history[-self.recent_memory_size:]
    
    # 4. Build context summary (High-Density if n_ctx is small)
    context_summary = self._build_context_summary()
    
    # ...
```

---

## Summary

VAF's architecture is designed around **context efficiency**:

| Component | Strategy | Token Savings |
|-----------|----------|---------------|
| System Prompt | Dynamic modules | 40-80% |
| Module Decay | Dynamic retention | token preservation |
| Sub-Agents | Isolated contexts | No overflow |
| Web Search | Per-page processing | 80% |
| Deep Research | Topic-by-topic | No overflow |
| Compression | Adaptive triggers | 70% |
| Plan-Act-Summarize | Persistent plan + step results | Unbounded steps |

**Result**: You can have longer, more productive conversations without hitting context limits!
