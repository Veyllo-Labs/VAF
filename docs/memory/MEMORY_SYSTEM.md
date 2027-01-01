# VAF Memory System

The Memory System provides persistent memory storage with content encrypted at rest and RAG (Retrieval-Augmented Generation) capabilities for VAF. It enables the agent to remember and retrieve information across sessions using semantic search.

## Features

- **Encrypted Storage**: AES-256-GCM encryption at rest for memory text (parent content, chunk text, and the on-disk profile cache); embedding vectors and metadata (titles, tags, dates) are stored unencrypted - see [Encryption](#encryption)
- **Vector Search**: PostgreSQL with pgvector extension for semantic similarity search
- **Redis Caching**: Fast caching for embeddings, RAG queries, and graph data
- **RAG pipeline**: Retrieval and answer generation with source citations
- **Graph Visualization**: Interactive WebGL memory graph (Sigma.js, force-directed) that renders the WHOLE store of the current user, with one node per messenger chat the agent learned from
- **Auto-Connections**: Automatically links semantically related memories
- **Streaming**: Token streaming for RAG query responses
- **Session Compaction**: Background process that every N user turns prompts the LLM to write durable memories (MEMORY:/NO_REPLY) into RAG. The model sees only a user/assistant dialogue excerpt (no system or tool messages). See [Session Compaction (background)](#session-compaction-background).
- **Document learning**: The agent can learn a document (PDF, TXT, MD) via the `learn_document` tool; one tag per document, one contextual LLM summary per section. See [Document memories (learn_document)](#document-memories-learn_document).

### Self-learning behavior

The memory system is **self-learning**: it improves with use. The more you chat (Web UI), the more the framework learns about you and your context.

- **Automatic learning:** Every N user turns (default 15), [session compaction](#session-compaction-background) runs: the LLM is given a recent conversation excerpt and writes durable facts into RAG (preferences, decisions, events, follow-ups). No manual saving is required; normal chat is the main source of long-term memory.
- **Explicit saves:** The agent can call the `memory_save` tool during a conversation to store important information immediately (e.g. after you state a preference or share a detail). Before writing, the tool checks for a NEAR-DUPLICATE (a pure-cosine vector search via `RagPipeline.search(hybrid=False)` at similarity >= 0.90 - the hybrid fusion's RRF ranks carry no similarity a threshold could read). On a hit it does not save; it answers with the existing memory's `memory_id` and text and hands the decision to the model: update that memory in place via `memory_update`, or insist on a separate save by calling `memory_save` again with `confirm_new=true`. The check is best-effort by design - any failure (database down, timeout) saves anyway, because a duplicate check must never stand between the user's "remember this" and the save.
- **Explicit updates:** The `memory_update` tool rewrites an existing memory in place (full new text; re-encrypted, re-chunked, re-embedded by `RagPipeline.update_memory`, the same primitive the Memory page's PUT route uses). The id comes from `memory_search` results (the tool lane appends `memory_id` to each snippet; the per-turn prompt injection deliberately does not) or from `memory_save`'s duplicate notice. Updating matches both id and owner scope, so a guessed foreign id updates nothing. **Document memories are refused** (`_memory_update_refusal`, keyed on `doc_tag`; the ephemeral attachment lane likewise): a learned document's section is a record of what the source says, and an in-place edit would replace source text with model prose while the section keeps wearing the document's name - with no version history to restore from. The refusal names the honest lanes: a newer document version is learned with `learn_document`, and a correction stands alongside as its own `memory_save` note, which retrieval returns together with the section. The standing tool contract (search first, save new, update changed, the duplicate-notice decision) lives in the code-owned `<memory_instructions>` block of the system prompt (`vaf/core/system_prompt.py`), deliberately NOT in the user-editable soul - the soul may encourage it, but behavior must not depend on what a user wrote there. `memory_tidy` (below) is deliberately NOT part of that standing contract: it is carried out on a person's yes to an offer, and the reply pickup pins it for that one turn.
- **Tidying (merge and retag):** The `memory_tidy` tool folds near-duplicate memories into one (`action=merge`: `keep_id`, `drop_ids`, optional `content`) or replaces one tag spelling with another (`action=retag`: `from_tag`, `to_tag`), through three framework primitives on `RagPipeline`: `merge_memories` (every id must belong to the scope, a foreign id reads as not found; the kept memory gets the union of the tags and `merged_from`, each dropped one `merged_into` and a SOFT delete, so a restore stays possible; without `content` the kept text is unchanged and only its memory-level vector follows the new tags), `retag` (per scope, a metadata update that recomputes the memory-level vector from content head plus tags; the tag is matched case-insensitively, as `tag_counts` counts, so a legacy "Project-X" is not left behind; per scope on purpose, because a [tag link](#tag-links) is one global file) and `find_near_duplicates` (a pgvector self-join over the newest 1000 rows of ONE scope, pairs at or above a cosine, same embedding model only). All of them touch only the general lane, through ONE eligibility rule (`RagPipeline._tidy_rows`): no chat namespace, no Front Office knowledge, no attachment lane, no document text (`doc_tag` or a document type), no row stored on another agent's request (`origin`); and they refuse a missing scope. A merge also refuses an already deleted row, and the tool refuses a document in `_memory_update_refusal`'s words and names no memory id in its answers (the agent relays them). `tag_variant_groups` (`vaf/memory/tag_links.py`) groups spellings that differ only in case, separators (whitespace, `_`, `-`, `/`, `.`) or a trailing plural `s` above four characters, and maps each to the most used one. Nothing tidies unattended: only a chat agent loads `memory_tidy` (never a background run, an automation, which reads other people's mail with nobody there to agree, or an agent without a run kind; an embedder passes `run_kind="chat"`). The background thinker OFFERS a tidy-up (up to three duplicate pairs at `thinking_memory_dup_similarity`, 0.95, and five tag folds, as many as fit one offer, at most once per `thinking_memory_tidy_cooldown_hours`, silent after two offers in a row that were declined or went unanswered; the calls a yes carries out are built in code from the findings, never written by the model; see [Thinking-Mode.md](../agents/Thinking-Mode.md#proactive-intelligence-level-2)), and the main agent runs `memory_tidy` on the user's clear yes, behind the proactive-reply mutation gate. The tool is refused on another agent's request. Why an offer and not an automatic merge: there is no version history, the soft-deleted rows have no restore surface yet, and on an anisotropic embedding model a cosine of 0.95 does not tell "likes blue" from "likes green". Measured on a real store (read-only): 30 pairs of personal memories at 0.95 or above, involving 47 memories, and 14 groups of tag spellings holding 28 tags; a full pairwise scan of an 868-row table took 1.16 s.
- **Document learning:** The agent can ingest a document via the `learn_document` tool (one tag per document, one contextual LLM summary per section); see [Document memories (learn_document)](#document-memories-learn_document).
- **Attachment retrieval lane:** Web UI attachments are indexed in a separate ephemeral lane (`attachment_ephemeral`) scoped by `session_id + user_scope_id` (TTL-based). This lane is used for active attachment Q&A and is excluded from normal long-term RAG by default.
- **Attachment → long-term transfer:** Use `learn_attached_knowledge` (explicit confirmation required) to persist selected attachment knowledge into long-term memory as `type=knowledge`.
- **Better recall over time:** RAG retrieval runs before each reply. As more memories are stored (from compaction and `memory_save`), semantic search returns more relevant context, so answers become more personalized and consistent across sessions.
- **Scope:** Learning is per user (`user_scope_id`) and, inside a messenger chat with a contact, per chat: the main user's own conversations (Web UI and their own channel chats) compact into the general lane; a chat the agent answers for a contact (an allowed contact, or anybody while that channel's Inbound is open, on WhatsApp, Telegram and Discord alike) compacts into that chat's own namespace, which the general lane never reads (see [Chat memory namespaces](#chat-memory-namespaces-what-a-contact-chat-teaches-stays-in-that-chat)). Telegram relay contacts get no agent answer and no learning, and messages the bridges only store never reach a session.

#### User isolation (retrieval is per-user and fails closed)

Memory **retrieval** is per-user, not just writes. Both retrieval lanes - the vector lane and the lexical/hybrid lane - filter on `Memory.user_scope_id == user_scope_id` (the caller's scope). The isolation is **fail-closed**: a missing or empty scope returns **no results**, never a "search all" fallback, and an unparseable scope is treated as a deny rather than a wildcard.

Server-vs-local resolution: `run_memory_search_sync` denies (`RAG_DENY` / `SEARCH_DENIED`) for a missing scope in server mode, and floors to the local-admin scope only in single-user/local mode. See [USER_ISOLATION.md](../security/USER_ISOLATION.md) for the full isolation model.

Memories the machine owner saved before the present account existed can carry an earlier scope. After a start, `reown_memories` (`vaf/memory/rag.py`) gives them and their chunks the present one, in one transaction through the owner connection and in the background. When each memory was last changed stays as it was. See [What the owner has under an earlier scope](../security/USER_ISOLATION.md#what-the-owner-has-under-an-earlier-scope).

See [Session Compaction (background)](#session-compaction-background) and the `memory_save` / `memory_search` tools for implementation details. For a high-level overview of self-learning in VAF (including future extensions), see [SELF_LEARNING.md](SELF_LEARNING.md).

## Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                    MEMORY SYSTEM ARCHITECTURE                   │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │                    WEB UI (/memory)                     │    │
│  │  ┌─────────────┐  ┌─────────────┐  ┌───────────────┐    │    │
│  │  │ Memory Graph│  │ RAG Query   │  │ Memory Detail │    │    │
│  │  │ (Sigma.js)  │  │   Panel     │  │    Panel      │    │    │
│  │  └─────────────┘  └─────────────┘  └───────────────┘    │    │
│  └─────────────────────────────────────────────────────────┘    │
│                              │                                  │
│                         WebSocket/REST                          │
│                              │                                  │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │                    BACKEND (FastAPI)                    │    │
│  │  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────┐   │    │
│  │  │   RAG    │  │  Graph   │  │ Embedding│  │ Crypto │   │    │
│  │  │ Pipeline │  │ Manager  │  │ Service  │  │AES-256 │   │    │
│  │  └──────────┘  └──────────┘  └──────────┘  └────────┘   │    │
│  └─────────────────────────────────────────────────────────┘    │
│                              │                                  │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │              POSTGRESQL + PGVECTOR (Docker)             │    │
│  │  ┌──────────┐  ┌──────────┐  ┌──────────────────────┐   │    │
│  │  │ memories │  │  chunks  │  │     connections      │   │    │
│  │  │(encrypted)│ │(vectors) │  │   (graph edges)      │   │    │
│  │  └──────────┘  └──────────┘  └──────────────────────┘   │    │
│  └─────────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────────┘
```

### Chat integration (pre-generation injection)

In chat, retrieval runs in the **input phase** before the LLM is called: the user message is used to run a memory search, and the result is injected as the "Memory context (relevant to this query)" block in the first prompt. Below those snippets the same block can carry **Cross Chat Hint** pointers into the user's other chats - a separate, database-free lane described in [CONTEXT_MANAGEMENT.md](CONTEXT_MANAGEMENT.md#cross-chat-hint). When `memory_rag_refine_query` is enabled (default), short queries that look like user-profile questions (e.g. "who am I", "what do you remember") are expanded before search so that profile and compaction memories match more often. The `memory_search` tool is for follow-up short queries only; it must not be given model output (e.g. `<think>` content). See [CONTEXT_MANAGEMENT.md](CONTEXT_MANAGEMENT.md#rag-and-memory-context-pre-generation-injection) for details.

**Note:** This Memory System (RAG) is separate from the main agent’s **working memory** (scratchpad: notes, plan, tasks in `working_memory.json` in the chat's folder below `~/.vaf/main/`). Working memory is per-session state with limits and optional timestamps; see [CONTEXT_MANAGEMENT.md](CONTEXT_MANAGEMENT.md) for the persistent layer and working memory behaviour.

**Resume compaction:** Context compression/checkpoints can append a deterministic resume block after the normal compressed summary. This block is rule-based (no LLM call) and exposes operational fields such as current work, pending work, key files, tools used, decisions, and next action. It is controlled by `resume_compaction_enabled` (default `true`) in `config.json`.

## Requirements

- **Docker** (required for PostgreSQL + pgvector + Redis)
- **Python 3.10-3.13**
- **onnxruntime** and **tokenizers** (auto-installed; the embedding engine, see
  "Embedding Engine" below)
- **redis** (auto-installed)

## Quick Start

### 1. Start the Services

```bash
vaf repair
```

VAF starts the stack itself when it starts; `vaf repair` does it on its own. Among the
services the installation profile needs are the two the memory uses:
- **PostgreSQL 16** with pgvector extension (port 5432)
- **Redis 7** for caching (port 6379)

The same by hand, with the Redis password VAF keeps, is in
[DOCKER_SERVICES.md](../setup/DOCKER_SERVICES.md#start-the-services).

### 2. Enable Memory System

The Memory System is enabled by default. There is no UI toggle - it stays on unless you opt out by setting `memory_enabled: false` in `~/.vaf/config.json`.

### 3. Access the Memory Graph

- **Via Settings**: the **View Graph** button in Settings → Persona (RAG / memory section)
- **Direct URL**: `http://localhost:8001/memory`

## Configuration

Memory settings live in `~/.vaf/config.json` (the Memory System has no UI toggle - it is on by default):

| `config.json` key | Default | Description |
|---------|---------|-------------|
| `memory_enabled` | `true` | Enable/disable the entire memory system |
| Chunk Size | 512 | Size of text chunks in tokens for RAG retrieval |
| Auto-Connect Threshold | 0.7 | Cosine similarity threshold (0-1) for auto-connecting memories |

### The /memory right column: a result set above, one record below

The right column holds a RESULT SET on top and the DETAIL of one memory below.
A result set comes from a search, from a tag, or from a chat: clicking a tag node in
the graph fills the search panel with the memories carrying that tag, clicking a
chat node fills it with what the agent learned inside that messenger chat, and the
list stays while the user clicks through its entries, so a selection change never
costs the list. Only a new search, a different hub, or the panel's clear button
replaces it. Tag details below then show the tag's stats and its delete action,
plus a button that pins the list again; the memory tag chips do the same, which is
the only way to reach a tag's memories below the lg breakpoint, where the graph is
hidden. Chat details show the chat's label (channel and person) and its count, the
same pin button, and ONE delete that empties the whole namespace: hard, every memory
learned in that chat, chunks and connections included, behind the inline confirm the
single-memory delete uses. A chat node and its memories share the `Chat` legend
toggle, so hiding the type never leaves an orphan hub. The chat strings are the
first on this page to come from the catalogues; the rest of the page's chrome is
still English and waits for its own sweep.

### Advanced Configuration (config.json)

Additional settings in `~/.vaf/config.json`:

```json
{
    "memory_enabled": true,
    "memory_rag_refine_query": true,
    "memory_db_url": "postgresql://vaf:vaf_dev_secret@localhost:5432/vaf_memory",
    "memory_embedding_model": "intfloat/multilingual-e5-small",
    "memory_auto_connect_threshold": 0.7,
    "memory_chunk_size": 512,
    "memory_chunk_overlap": 50,
    "memory_db_echo": false,
    "memory_compaction_enabled": true,
    "memory_compaction_interval": 15,
    "memory_compaction_max_tokens": 4000
}
```

| Key | Default | Description |
|-----|---------|-------------|
| `memory_rag_k` | `5` | Max RAG snippets per query (1–20). Configured in Settings → Persona & Memory by an admin; it holds for every account. |
| `memory_rag_threshold` | `0.3` | Min relevance score (0.0–1.0). Only snippets with relevance ≥ this value are included (e.g. 0.3 = 30%). Configured as "Min Relevance %" in Settings → Persona & Memory by an admin; it holds for every account. |
| `memory_rag_refine_query` | `true` | Expand short user-profile-style queries (e.g. "who am I", "preferences") before search to improve recall. Set to `false` to use the raw user message only. |
| `cross_chat_hint_enabled` | `true` | Cross Chat Hint: append pointers from this user's other chats below the retrieved snippets. Needs no database. |
| `cross_chat_hint_k` | `2` | Max cross-chat hints per turn (`0` disables the lane). |
| `cross_chat_hint_min_terms` | `2` | Distinct query terms a chat must match; a single rare term also qualifies. |
| `cross_chat_hint_min_score` | `0.45` | Min share of the question's informative terms a chat must cover. |
| `cross_chat_hint_max_age_days` | `30` | Chats not touched within this many days are not scanned. |
| `memory_hybrid_enabled` | `true` | Enable long-term RAG hybrid retrieval (vector + lexical) with RRF fusion. |
| `memory_hybrid_rrf_k` | `60` | Reciprocal Rank Fusion denominator constant (higher values smooth rank impact). |
| `memory_hybrid_lexical_k` | `20` | Max lexical candidates retained before fusion. |
| `memory_hybrid_lexical_scan_limit` | `400` | Max lexical chunk rows scanned for hybrid retrieval. |
| `memory_hybrid_lexical_min_score` | `0.05` | Min lexical score required before fusion. Conservative floor to remove zero-overlap lexical noise while preserving recall for RRF fusion. |
| `memory_compaction_interval` | `15` | Run session compaction every N user turns (cumulative per session). |
| `memory_compaction_max_tokens` | `4000` | Max tokens for the compaction LLM reply (API, local LLM, and server mode). Allows more `MEMORY:` lines per run. |
| `resume_compaction_enabled` | `true` | Append a deterministic resume block after context compression and `checkpoint_context` so long sessions resume more predictably. |

### Attachment Lane Retrieval Tuning (config.json)

Use separate thresholds for vector and lexical scoring in the attachment lane:

| Key | Default | Description |
|-----|---------|-------------|
| `attachment_rag_enabled` | `true` | Enable the attachment-specific RAG lane used for session-scoped uploaded documents. |
| `attachment_rag_threshold` | `0.28` | Vector similarity threshold used by attachment vector retrieval (cosine-like relevance scale). |
| `attachment_rag_lexical_min_score` | `0.05` | Lexical score floor used by attachment lexical retrieval (safe mode + hybrid lexical candidate filtering). Keeps lexical scale independent from vector scale. |
| `attachment_rag_safe_mode` | `false` | When true, attachment retrieval uses the bounded lexical safe lane (no embedding/pgvector path). Default is now `false` (vector mode); see the note below. |
| `attachment_rag_hybrid_enabled` | `true` | In vector mode, combine vector + lexical candidates with RRF fusion. |
| `attachment_rag_hybrid_lexical_k` | `16` (dynamic default) | Max lexical candidates retained before fusion in attachment hybrid mode. |
| `attachment_rag_hybrid_lexical_scan_limit` | `96` | Max attachment rows scanned for lexical candidates before filtering/ranking. |
| `attachment_rag_hierarchical_enabled` | `true` | On by default. Two-tier hierarchical indexing for large structured documents (vector mode only; see below). |
| `attachment_rag_hierarchical_min_chars` | `4000` | Minimum document length in characters to activate hierarchical indexing. Shorter docs use flat chunking. |
| `attachment_rag_hierarchical_max_sections` | `15` | Maximum number of sections indexed per document. |
| `attachment_rag_hierarchical_coarse_k` | `3` | Number of sections selected in the Tier 1 coarse search before Tier 2 chunk search. |

Practical guidance:
- Start with `attachment_rag_lexical_min_score=0.05` as a conservative floor.
- Raise only if lexical-only noise starts dominating fused top-k.
- Keep `attachment_rag_threshold` and `attachment_rag_lexical_min_score` independent; they are different score scales.

**Why vector mode is the default.** Earlier the attachment vector path could trigger runaway RSS growth under repeated index/search/clear loops, so the bounded lexical "safe mode" was the conservative default. The root cause turned out to be an infinite loop in the text chunker's tail handling (unbounded chunk creation), **not** the embedding model or pgvector - it is fixed in `TextChunker.chunk()` (`vaf/memory/embeddings.py`, with a `reached_end`/`end >= len(text)` break plus a non-increasing-`start` guard). The vector and hierarchical paths were then verified stable (RSS stays flat over long index/search/clear runs), so vector mode is now the default. Set `attachment_rag_safe_mode=true` to force the lexical fallback. Note that the vector path requires the pgvector database (`vaf-memory-db`) to be running, like the rest of the memory system.

### Hierarchical Attachment Indexing

When `attachment_rag_hierarchical_enabled=true`, large structured documents (patents, contracts, financial reports) are indexed using a **two-tier hierarchy** instead of flat chunking. This prevents hallucinations caused by chunks with no structural context.

**How it works:**

1. **Section detection** - the document is split into sections using markdown headers (`## Title`), page markers, or paragraph breaks. Sections shorter than 500 chars are merged; sections longer than 5 000 chars are split at sentence boundaries. For PDF attachments these Markdown headings are produced by the shared extractor (`vaf/core/pdf_extract.py`), which infers headings from font size and renders tables as Markdown; without it PyPDF2 yields unstructured text and only page-marker sections are found.
2. **Section summaries (Tier 1)** - one LLM call per section generates a 1-2 sentence summary. Each section is stored as a `Memory` row whose embedding encodes the summary. If the LLM call fails, the first 300 chars of the section are used as a fallback.
3. **Chunk index (Tier 2)** - the section's full text is chunked normally (512-token chunks, 50-token overlap) and stored as `Chunk` rows linked to the section Memory.

**Retrieval:**
- Query is embedded → cosine search over **section embeddings** → top `coarse_k` sections selected
- Cosine search over **chunks** scoped to those sections only → top-k chunks returned
- Each result includes `[Section Title]\n<section summary>\n\n<chunk text>` so the LLM gets structural context alongside the raw excerpt

**Fallback chain** - hierarchical mode is silently bypassed and flat chunking is used when:
- `attachment_rag_safe_mode=true` (safe mode always takes precedence)
- Document length < `attachment_rag_hierarchical_min_chars`
- Fewer than 2 sections detected (plain prose, no structure)
- Any error during hierarchical ingest or retrieval

**Requirements:** vector mode (`attachment_rag_safe_mode=false`, the default since the chunker fix). Recommended to raise `attachment_rag_op_timeout_sec` to ≥ 60 for documents with many sections, as section summary LLM calls run during ingest.

### Session Compaction (background)

**Session Compaction** is an automatic background process that periodically asks the LLM to write durable memories from the current session into RAG. It does not append anything to the chat UI.

- **When:** Compaction runs for the main user's own sessions (the Web UI chats and the main user's own Telegram, WhatsApp and Discord chats: a channel task without the `from_contact` flag) into the general lane, and for a chat the agent answers for a contact (a task with `from_contact` and no `relay`: the ingress reasons `contact_allowed` and `front_office_open` on WhatsApp, Telegram and Discord, and the Telegram contact entries) into that chat's own namespace, never the owner's general lane. The rule is channel-agnostic: `ChatNamespace.from_task` reads the two flags and takes the channel from the task's `origin_channel` or the session id's prefix, so an accepted Discord direct message (`discord_<id>`, admitted through the admin's Inbound) learns into its own namespace exactly like a WhatsApp or Telegram contact chat. The two are one gate: a contact task exists only when the agent answers there, so learning from a person's chat is bound to "the agent may answer in this chat". The runner decides with `ChatNamespace.from_task` and enqueues the same compaction task with the namespace keys. After every chat task, the headless runner checks whether that session has reached the compaction interval (number of user turns since last compaction). Default: every **15 user turns** (`memory_compaction_interval`). The count is cumulative per session; only messages with role `user` are counted.
- **What:** A single non-streaming LLM call with a prompt like “Store durable memories now. Write any lasting notes to memory/{date}.md. Output MEMORY: \"...\" lines or NO_REPLY.” The prompt includes a **conversation excerpt (user and assistant messages only; no system prompts or tool calls)**. Reply format: `MEMORY: "content" [tag1, tag2]` (tags optional but recommended) or NO_REPLY. Parsed lines are ingested with metadata: `type=conversation`, `source=memory/{date}`, `tags` (orange in memory graph). Then the user-profile summary cache is refreshed. Max reply length: `memory_compaction_max_tokens` (default 4000). With `chat=ChatNamespace(...)` the same call learns about the person in ONE messenger chat instead: the prompt asks for facts about that person and what was agreed with them (and forbids facts about the owner, the assistant or third parties), the transcript is the stored session labelled with the person's name, the facts land under `source=chat/<session id>` with `chat_key`, `chat_channel` and `chat_label`, and the user-profile cache is NOT refreshed, because it feeds every system prompt and must never carry a contact's facts.
- **Grounding constraint:** the prompt instructs the model to store **only** facts the user stated explicitly or that are directly evidenced in the excerpt. It must not infer or invent habits, routines, schedules, numbers, or preferences that were not stated, and must not convert an exploratory or philosophical remark into a durable preference. This prevents a thin or speculative remark being written back as a hard "fact" that later retrieval treats as ground truth.
- **Quality rules (prompt, added after a live review of a learning run):** each fact must be **self-contained** (retrieval returns facts individually, so subjects are named explicitly - "patent US...", never "the patent"); relative time must be converted to **absolute dates** and drifting snapshot facts (finances, funding status, plans) must carry "as of {date}" in the fact text (the prompt now states today's date); short-lived **conversation state and open todos are not memories** ("has not sent the email yet"); long-established basics (name, company) are not re-stored unless changed.
- **Model-independent gates (`_apply_fact_gates`, between parse and ingest):** length bounds 15-500 chars, junk-marker rejection (NO_REPLY echoes, `<think`, injected-context markers, meta commentary, nested `MEMORY:` lines) and a hard cap of 12 facts per run - a weak model cannot flood the store. Rejections are logged per fact (`COMPACTION_FACT_REJECT` with reason). Additionally, each surviving fact runs a **dedup check** before ingest (chunk-level similarity search, threshold 0.95, same primitive as the auto-capture lane and the same singleton embedding service): near-identical existing facts are skipped and logged as `COMPACTION_DEDUP_SKIP`. The check is a pure cosine search (`hybrid=False`, as the `memory_save` check): the hybrid fusion returns rank values no threshold can read, and its lexical lane admits any row sharing one token, which in a small namespace would have made the first fact the only fact. On a chat run the check looks only inside that chat's namespace, so a fact about the owner never suppresses a contact's fact and the other way round. Dedup is best-effort and never blocks ingestion on errors.
- **Reasoning-trace stripping:** before the reply is parsed, `_parse_memory_reply` runs `strip_think_blocks` (`vaf/core/completion.py`, the one rule for marked reasoning) to remove `<think>`/`<thinking>` blocks in any case and `<redacted_reasoning>` blocks, an unclosed opener cutting to the end. A reasoning model (e.g. `deepseek-v4-pro`) drafts inside `<think>` first, so without this its raw reasoning - and any `MEMORY:` line it merely drafted *inside* the reasoning - would be persisted verbatim. The write path now matches the query and `learn_document` paths, which already strip reasoning.
- **Context:** The conversation excerpt passed to the LLM contains **only user and assistant messages** (no system prompt, no tool calls or tool results). Built from the last N messages in session history, truncated by character limit (~12k chars).
- **Where:** Logic in `vaf/memory/rag.py` (`run_session_compaction_sync`); triggered from `vaf/core/headless_runner.py` (after each chat, or enqueued as a separate task when using a local LLM so only one LLM call runs at a time). State per session: `~/.vaf/compaction_state.json` (last compaction turn per `session_id`). A chat run receives its transcript through `conversation=` from `session_dialogue_excerpt` (the stored session, never the live agent history, which holds the Front Office wrapper around the person's message) and skips without a model call when there is none. A failed turn's stored text (a provider's raw failure, a loop-protection note), and a failure that followed an answer, are left out of that transcript (`session.model_text`): it is no fact about anybody, and what a contact chat learns is read back into that chat's turns.
- **Contact chats (WhatsApp, Telegram, Discord):** what the agent learns in a chat with a contact is about that person and what was agreed with them, and it stays in that chat: `source=chat/<session id>`, retrievable only by a turn inside that chat and by the WhatsApp Composer for that chat, never by the owner's Web UI, automations, thinking runs, rooms, voice or the mail Composer, and never copied into the user-profile cache. It is visible in the Memory graph as one node per chat and deleted hard, as one unit, from there. This replaces the earlier rule that contact conversations were never written to memory at all: the rationale is the same (a person's words belong to that person's conversation), the mechanism is a namespace the rest of the product cannot reach instead of no memory. Messages the bridges only store without an agent run (rejected senders, a channel with inbound switched off, the owner's manual sends) still never reach a session, so they cannot be learned from; Telegram relay contacts are answered by nobody and learn nowhere; the admin's own Discord direct message carries no `from_contact` and stays in the general lane, while a stranger's, admitted through the Discord Inbound, is a contact chat with a namespace of its own.
- **Config:** `memory_compaction_enabled` (default `true`), `memory_compaction_interval` (default `15`), `memory_compaction_max_tokens` (default `4000`, used for API, local LLM, and server mode). All require `memory_enabled` to be `true`.
- **Logs:** Compaction events are written to **memory.log** (same directory as other app logs: `VAF_LOG_DIR`, repo `logs/`, or platform data dir). Each line is prefixed with `[COMPACTION]` and includes: `COMPACTION_SKIP` (interval not reached), `COMPACTION_START`, `COMPACTION_NO_REPLY`, `COMPACTION_FACT_REJECT` (gate rejection with reason + preview), `COMPACTION_DEDUP_SKIP` (near-duplicate skipped), `COMPACTION_DONE` (with `memories=N deduped=N rejected=N`), `COMPACTION_LLM_FAIL`, `COMPACTION_INGEST_FAIL`. All lines have an ISO timestamp at the start. The headless runner also writes `QUEUE_DONE session_id=... (compaction)` to `queue.log` when the compaction task finishes.

**Log structure:** One file per domain under the same log directory. **rag.log**: RAG timing, search, embed calls, snippet count, user scope. **memory.log**: compaction, RSS usage, embedding load, profiler, Whisper load. Each line starts with an ISO timestamp. In memory.log, the prefix on each line (`[COMPACTION]`, `[USAGE]`, `[EMBED]`, `[PROFILER]`, `[WHISPER]`) indicates the source.

### Tag Links

**Tag links** create bidirectional associations between tags. They are each account's own: they show in
that account's dialog only and change only its memories. When an account links tags A and B:

- All its memories with tag A automatically get tag B (and vice versa)
- New memories saved with tag A get tag B added; new memories with tag B get tag A added
- Applies to memory_save, compaction ingest, and manual tag adds

**Creation:**
- Via UI: "Link Tags" button in the memory header, enter two tags and click Link
- Via API: `POST /api/memory/tag-links` with `{"tag_a": "...", "tag_b": "..."}`
- A linked tag has at most 128 characters and an account at most 500 links; more is refused with a
  reason (400). All accounts' links are in one file that every save of a memory reads, so its size is
  everybody's cost. Links from before the limits stay.

The graph renderer has no draw-an-edge gesture: linking runs through the Link
Tags dialog or the API.

**Storage:** `~/.vaf/tag_links.json` (or Docker config dir): `links` holds the machine owner's, which
is the only list the file had while links were shared, and `links_by_scope` every other account's
(`vaf/memory/tag_links.py`). A file that cannot be read is never written over. No database migration
required.

**Sync:** When a link is created, the account's existing memories with either tag are updated to include the other tag.

### Document memories (learn_document)

The agent can **learn a document** into long-term memory via the **`learn_document`** tool. Use it when the user asks to "learn", "remember", or "ingest" a document (e.g. a PDF or text file) so the agent can answer questions about it later.

- **Input:** File path (required) and optional `document_title` (e.g. "Tora"). Supported formats: PDF, TXT, MD.
- **One tag per document:** All memories from that run share a single tag derived from the title (e.g. `doc-tora`). In the memory graph, one tag node is linked to many purple document nodes (one per section).
- **One memory per section (contextual):** The document is extracted to Markdown and split into sections (by headings / page markers / paragraphs). For each section, one **LLM call** produces a contextual summary; that summary becomes the memory **title** - which drives the embedding/retrieval key in `RagPipeline.ingest` - and is prepended to the section text before storage. A single `document_index` root memory holds the document summary, so it is not repeated on every section.
- **Scoping:** Uses the current user’s `user_scope_id` (same as `memory_save`). **Access** is decided by the shared `is_safe_path` rule, asked inside the per-user jail (`user_jail(..., mode="read")`) - the same rule every other file tool uses. It is asked at every read, in the learn job as well, and the file that is read is the one that was judged (`open_stored`). `~/.vaf`, `.ssh`, `.env` and `id_rsa` are refused for everyone including the machine owner, and a non-admin caller sees only their own tree. A scope that is no UUID and not the configured owner's is refused, and nothing is stored (`learn_scope` in `vaf/tools/learn_job.py`).

**Batched background learning.** A full learn is roughly one LLM call per page, so
large documents can never fit one bounded tool call. With
`sub_agents_in_separate_terminals` on (the default), `learn_document` spawns a
`learn_agent` child (via `spawn_subagent`, tracked in the sub-agent IPC queue) and
returns immediately; the child learns the document in batches of
`learn_batch_pages` pages (default 10):

- each batch extracts ONLY its page range (`extract_pdf_markdown(first_page=...)`
  streams and closes pages, so memory stays batch-sized regardless of document
  size) from the document as it is opened and judged for this batch, ingests with a
  globally monotonic `section_offset`, and **commits in its own transaction** - a crash loses at most one batch;
- a document the account may not read is refused before the ledger is written and
  before `force_relearn` removes anything; one that is refused at a later batch ends
  the job as `failed`, the finished batches stay and a new run continues there;
- progress rides the child's heartbeat onto the IPC record (`progress_done/total`,
  rendered by the TUI TasksLine) and reaches the Web UI as `learn_state` frames
  (batch N of M, the learning banner);
- the completion message arrives exactly once through the runner drain and carries
  the real numbers (pages of total, sections, empty page ranges, and - when a cap
  fired - the config key that fired);
- a **LearnLedger** (`~/.vaf/subagent_queue/learn_ledgers/<doc_tag>__<uid8>.json`,
  one file per document and user) records every committed batch. Re-running the
  tool RESUMES at the first unfinished batch; crash orphans past the ledger's cut
  line are soft-deleted first (`RagPipeline.delete_document_sections`), which makes
  resume idempotent - the ingest itself has no dedup. A source file that changed
  since (checksum mismatch) is refused unless `force_relearn=true`, which
  soft-deletes the old sections and starts over.
- with separate terminals OFF, each `learn_document` call learns exactly ONE batch
  inside the tool budget, saves the progress and says so honestly - repeated calls
  finish the document; the chat is never frozen by an hours-long in-process run.

- **Config (optional in `config.json`, all admin-only spend keys):**
  `learn_document_max_pages` (default 0 = the whole document) and
  `learn_max_sections` (default 0 = all sections) are opt-in caps - when one
  fires, the reply names it and reports "X of Y" instead of a bare success count;
  `learn_batch_pages` (default 10) sets the batch size = progress tick = commit
  unit. Until this round the effective values were a silent 200 pages / 40
  sections (hard-clamped to 80): 3.9% of a 1000-page book was learned and
  reported as success.

Implementation: `vaf/tools/learn_document.py` (tool + shared ingestion),
`vaf/tools/learn_job.py` (batch loop), `vaf/core/learn_ledger.py` (resume state);
ingestion uses the same `RagPipeline.ingest()` as other memories with
`type=document`, `source=learn_document`, and `tags=[doc-<title>]`. The
`document_index` root additionally carries `learned_pages`, `total_pages`,
`learn_status` (`complete`/`partial`), `source_path`, `content_sha256` and
`learned_at` after a batched run. See the memory graph legend: **Document** = purple.

## API Reference

**Authentication and scope.** In server mode the memory endpoints derive `user_scope_id` via `get_current_user_scope`, and an unauthenticated request **fails closed** - it returns no results. A valid access JWT is required to see your own memories; the scope is taken from the token, never from the request body. The plain unauthenticated `curl` examples below only return data in single-user/local mode, where the endpoints fall back to the local-admin scope.

### Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/memory` | POST | Create a new memory |
| `/api/memory` | GET | List memories (paginated) |
| `/api/memory/{id}` | GET | Get memory by ID (decrypted) |
| `/api/memory/{id}` | PUT | Update memory content/metadata |
| `/api/memory/{id}` | DELETE | Delete memory (soft/hard) |
| `/api/memory/by-doc-tag/{doc_tag}` | DELETE | Delete every memory of one learned document (soft/hard) |
| `/api/memory/chat/{chat_key}` | DELETE | Delete every memory learned inside one messenger chat (hard; refuses a missing scope) |
| `/api/memory/graph` | GET | Get graph data for visualization |
| `/api/memory/rag/query` | POST | Long-term RAG query (returns answer + sources; excludes ephemeral attachment lane by default) |
| `/api/memory/rag/query/stream` | POST | Streaming RAG query (SSE) |
| `/api/memory/search` | POST | Semantic search (no LLM) |
| `/api/memory/stats` | GET | System statistics |
| `/api/memory/health` | GET | Health check |

### Create Memory

```bash
curl -X POST http://localhost:8000/api/memory \
  -H "Content-Type: application/json" \
  -d '{
    "content": "Important meeting notes about project timeline...",
    "metadata": {
      "title": "Project Meeting Notes",
      "tags": ["work", "meetings"],
      "type": "note"
    },
    "auto_connect": true
  }'
```

### RAG Query

```bash
curl -X POST http://localhost:8000/api/memory/rag/query \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What was discussed in the project meeting?",
    "k": 5
  }'
```

### Semantic Search

```bash
curl -X POST http://localhost:8000/api/memory/search \
  -H "Content-Type: application/json" \
  -d '{
    "query": "project timeline",
    "k": 10,
    "threshold": 0.5
  }'
```

## Data Model

### Memory

```python
{
    "id": "uuid",
    "metadata": {
        "title": "string",
        "tags": ["string"],
        "type": "note|conversation|document|document_index|attachment_section|attachment_ephemeral|code|knowledge",
        "source": "memory/<date> | memory_save | room/<id> | chat/<session id> | attachment_ephemeral | ...",
        "chat_key": "session id, only on a memory learned inside one messenger chat",
        "chat_channel": "whatsapp | telegram | discord, with chat_key",
        "chat_label": "the person's name as the bridge knew it, with chat_key",
        "origin": "veyllo_app, only on a memory stored on a request of the Veyllo App's agent",
        "merged_from": ["uuid", "... the memories memory_tidy folded into this one"],
        "merged_into": "uuid, on a soft-deleted memory memory_tidy folded into another",
        "preview": "string (first 200 chars)",
        "created_at": "ISO datetime"
    },
    "parent_id": "uuid | null",  # For tree hierarchy
    "chunk_count": "integer",
    "created_at": "ISO datetime",
    "updated_at": "ISO datetime"
}
```

`metadata.origin` marks a memory stored in a turn another agent asked for (a request of the
agent in the user's Veyllo App): `memory_save`, `memory_update`, `learn_document` and
`learn_attached_knowledge` declare the `request_origin` identity key and set it. Every model reads such a row inside the fence of that
request (`rag._readable_memory_text`, asked by `_format_sources`, which builds a turn's memory
block, `memory_search` and the user-profile cache, by the memory page's question lane and by
`memory_save`'s near-duplicate notice), so it is never taken for the user's own words; see
`vaf/core/agent_origin.py`. The compaction's transcript (`_format_compaction_dialogue`) leaves
such requests and their answers out, so nothing it learns from them reaches the general lane.

### Connection

```python
{
    "id": "uuid",
    "source_id": "uuid",
    "target_id": "uuid",
    "strength": "float (0-1)",  # Cosine similarity
    "connection_type": "semantic|manual|temporal",
    "label": "string | null"
}
```

### Retrieval: document text vs facts about the person

A learned PDF contributes hundreds of chunks; the facts about someone are a handful. A similarity
search over everything therefore returns document text by sheer volume, and the two places that ask
for personal facts do so in plain words with no way to say what they mean.

Measured on a real store on 2026-08-30 - 704 chunks, of which 475 (67.5%) were document-derived
(`document` 455, `document_index` 6, `attachment_section` 5, `attachment_ephemeral` 9):

| query the product actually runs | document chunks in its top 8 |
|---|---|
| `user profile facts preferences about this user` (the `known_facts` block of every system prompt of the user's own turns; a Front Office turn carries it only with **Also use my general memory** on) | 4 / 8 |
| `plans, deadlines, appointments and commitments the user has stated` (relevance rung) | 6 / 8 |
| `a recurring routine or habit the user does regularly` (proactive digest) | 6 / 8 |

`RagPipeline.search(..., exclude_documents=True)` keeps that text out. Three properties matter:

- **It is applied in SQL, not after the fetch.** The older `metadata_filter` runs in Python over rows
  the database already ranked, so filtering there returns FEWER results rather than better ones - out
  of a 20-candidate window dominated by documents it hands back the 3 personal ones that happened to
  be included. In SQL the vector search ranks WITHIN the personal memories. Measured after the change:
  0/8 document chunks on all three queries, **still 8 results** - recall is kept, not traded away.
- **Both lanes of the hybrid search apply it.** The fusion is only as clean as its worse half; without
  it the lexical lane feeds documents back into the RRF the vector lane just excluded them from.
- **Untyped memories are KEPT.** The exclusion names the document types rather than listing the
  personal ones, because this store predates the `type` field and an inclusion list would silently
  drop old facts.

**Ordinary RAG is unchanged** by this flag. It is off by default, so every other lookup - the chat memory
block, the `memory_search` tool, librarian, coder, research, voice, mail - searches all non-chat memories
exactly as before, and a question about a document still answers from the document. The one lane every
ordinary lookup leaves out regardless of this flag is the chat namespaces described in
[Chat memory namespaces](#chat-memory-namespaces-what-a-contact-chat-teaches-stays-in-that-chat). Verified on the
same store after the change, through the ordinary path with no flag:

| query, default path | document chunks in the top 8 |
|---|---|
| `BSI Testkriterien Re-Evaluation` | 6 / 8 - a document question still answers from documents |
| `was habe ich zu VAF gespeichert` | 1 / 8 - a mixed question is still mixed |

The attachment lane is untouched as well: it builds the same `RagPipeline` but runs its own retrieval
with its own `attachment_rag_*` keys and never passes through this argument.

Exactly two callers opt in, both of which ask about the PERSON in plain words:
`refresh_user_profile_summary` and the thinking run's memory digest.

### Chat memory namespaces: what a contact chat teaches stays in that chat

A memory learned inside one messenger chat with a contact is an ordinary row in `memories` and
`chunks` whose `meta.source` is `chat/<session id>` and whose `meta` also carries `chat_key` (the
session id the bridge built, `whatsapp_<user>_<digits>` or `telegram_<id>`), `chat_channel` and
`chat_label` (the person's name as the bridge knew it); `type` stays `conversation`. The session id
IS the namespace: the agent answering in that chat, the compaction that learns from it and the
Composer drafting for it all derive the same lane from the same id, and nothing else names one.

The contract, implemented once in `vaf/memory/lanes.py` and applied by `RagPipeline.search`,
`list_memories` and `GraphManager.auto_connect_memory`:

- **Every ordinary lookup leaves every chat namespace out**, in SQL, in both lanes of the hybrid
  search (`source IS NULL OR source NOT LIKE 'chat/%'`). Rows without a `source` are kept, because
  the store predates the field. A lookup that names one namespace (`chat_key=`) sees exactly that
  source and nothing else, ranked within it.
- **The switch is a parameter, never a `metadata_filter` entry.** `POST /api/memory/search`,
  `/rag/query` and `/rag/query/stream` forward the client's `metadata_filter` unfiltered, and a
  namespace that a request body could open by guessing a session id would not be a namespace. The
  attachment lane's `metadata_filter["source"]` escape is deliberately not the model here.
- **The lane is set at ingest and an update cannot move it.** `RagPipeline.ingest` strips the
  namespace keys from every writer but the chat compaction (`keep_namespace`), so a request body
  cannot plant a row in a namespace, and `update_memory` pins `source` and the three namespace keys
  of a chat memory and strips them from any other memory (`pin_namespace`). The graph groups a
  memory under a chat node only when its SOURCE is a chat lane, the same rule the delete uses.
- **Auto-connect never crosses the lane.** An API-created memory (which auto-connects by default)
  is never wired to a chat memory; chat memories are ingested without auto-connect.
- **The graph and read-by-id are the owner's admin view.** `get_graph_data` keeps chat memories in
  its query and groups them under one node per chat; `GET /api/memory/{id}` returns one when the
  owner asks for it by id. Nothing else in the product reaches them.
- **Deleting a namespace is hard.** `RagPipeline.clear_chat_namespace(chat_key, scope)` deletes
  every row of that source in the caller's scope (chunks and connections go with the database's
  ON DELETE CASCADE), refuses a missing scope, and leaves nothing to audit: it is the right to be
  forgotten for a person who is not the account owner, so a soft delete that keeps their facts on
  disk would be the wrong tool.

Who writes into a namespace, who reads it inside a chat, and how it looks in the graph is
described under [Session Compaction](#session-compaction-background) and the graph section.

### The Front Office lane: what the agent knows when it answers a contact

The documents the owner hands the agent for the people it answers on their behalf (Settings →
Connections → Front Office → Knowledge) are ordinary `document` rows whose `meta.source` is
`front_office` (`vaf.memory.lanes.FRONT_OFFICE_SOURCE`), learned by the same batched pipeline as
`learn_document` with `LearnJobSpec.source = "front_office"` and a `fo-<title>` tag. The lane
follows the chat-namespace contract, implemented in `vaf/memory/lanes.py`:

- **Every ordinary lookup leaves the lane out**, in SQL, in both lanes of the hybrid search
  (`source IS NULL OR source != 'front_office'`); rows without a source are kept. A lookup that
  asks for it (`RagPipeline.search(front_office=True)`) sees exactly that source.
- **A contact's turn reads it instead of the owner's memory.** `turn_memory_context(front_office=True)`
  searches the Front Office lane (`[Front Office Source N]`) and the chat's namespace, and the
  general lane only with `use_general_memory=True`, the profile switch **Also use my general
  memory** (off by default): a stranger is driving that turn. Before this lane a contact's turn
  searched the owner's whole memory, learned documents included.
- **The lane is set at ingest and an update cannot move it.** `pin_namespace` keeps `source` on a
  Front Office row and strips `source = front_office` from every other writer; the learn passes
  `keep_namespace=True`. No graph edge crosses the lane either: the auto-connect skips it, a
  manual edge from the Memory page is refused on the shared write path
  (`GraphManager.create_connection` returns None), and the graph draws no edge into it.
- **The duplicate check keeps the lanes apart.** `find_completed_learn` without a source covers
  the owner's lanes and leaves the Front Office out, so the same file learned for both is two
  documents.
- **The graph and the list are the owner's admin view** and show the documents like any other
  learned document; removing one in the window soft-deletes its tag (`delete_by_tag`), drops the
  ledger and the stored file.

## Encryption

Memory TEXT is encrypted at rest using AES-256-GCM - both the parent content
(`memories.encrypted_content` + `nonce` columns) and every chunk text
(`chunks.text`, stored in the `enc:gcm:<nonce>:<ciphertext>` field format and
decrypted on read; a startup migration encrypts legacy plaintext rows). The
user-profile prompt cache on disk is encrypted the same way.

- **Key Generation**: 32-byte random key, resolved in one order - the data
  keyring first; then a legacy `memory_encryption_key` in `config.json`, which
  is adopted byte-identically and the plaintext copy blanked; and only a
  genuine first run (neither) mints, logged loudly when it happens
- **Storage**: Base64-encoded in the data keyring (`data_keys.enc`), which is
  envelope-encrypted under a master key that lives in the OS keyring on Windows
  and in an owner-only file on Linux and macOS (`secure_store_kek_backend`
  overrides either; with `VAF_MASTER_PASSPHRASE` set it is derived from the
  passphrase instead and never written to disk). Not in `config.json`
- **Key safety**: a PRESENT but corrupt/wrong-length key is a hard startup
  error and is never silently replaced - a silent regenerate would
  permanently orphan every encrypted row. The same applies to an UNREADABLE
  config: the key loader re-reads the raw file and refuses to mint while the
  file cannot be parsed (a torn read during a concurrent config write must
  never look like "no key"). A legacy config entry stays protected against a
  save that omits it (`PROTECTED_KEYS`) until the keyring has adopted it; after
  that the keyring is the only copy, and a key store that has vanished is an
  error rather than a first run - the way back is the recovery key, never a
  fresh key. Back the key up separately.
- **Nonce**: Unique 12-byte nonce per encryption
- **Unencrypted by necessity**: embedding vectors (similarity search operates
  on them), tags, dates, and titles (no longer content-derived by default;
  content previews are no longer persisted in meta at all)

**Residual risk, stated honestly**: text embeddings are practically
invertible - published attacks reconstruct short factual sentences from the
vectors with high fidelity. Column encryption therefore raises the bar
against file/backup/dump exposure but does NOT protect against an attacker
with full database access; the fail-closed RLS on `memories` and `chunks`
is the control for that layer, and full-disk/volume encryption is the
recommended complement for complete at-rest protection.

The SQL lexical search lane no longer pre-filters on chunk text (it cannot
match ciphertext): candidate rows are fetched under the scan limit and
scored app-side on the decrypted text - same semantics, the SQL `ilike`
optimization is gone. Query tokens are additionally filtered against the
vocabulary-book `stopwords` lists before scoring: without this, a natural
question ("Kannst du dich noch an Kai erinnern?") diluted its one signal
word to 1/7 of the score while a bare "Kai" query scored 1.0. A query
consisting only of function words keeps its tokens (never emptied).

### Key Rotation / Recovery (`vaf memory rekey`)

When the key was rotated (deliberately, or a backup restored an older
config), rows written under the previous key stay intact but unreadable.
`vaf memory rekey` re-encrypts them with the CURRENT key:

```bash
vaf memory rekey --old-key-file /path/to/config-backup.json --dry-run
vaf memory rekey --old-key-file /path/to/config-backup.json
```

The old key is read from the backup file and never printed. Rows already
readable with the current key are skipped (idempotent); rows neither key
opens are counted and left untouched. The command needs the memory DB
container running and connects via `memory_db_owner_url` (the RLS-restricted
app role cannot see the whole store). Take a `pg_dump` first for a rollback
path.

### Embedding-Model Migration (`vaf memory reembed`)

Vectors from two different embedding models are mutually meaningless even at
the same dimension, and the dimension check cannot see that. Every memory and
chunk therefore carries an `embedding_model` stamp, and `vaf memory reembed`
re-embeds every row whose stamp differs from the target model:

```bash
vaf memory reembed --dry-run   # count what would change; writes nothing
vaf memory reembed             # decrypt, re-embed, re-stamp (resumable)
```

The app start runs this automatically when the configured model and the
stored vectors diverge (a background worker process; the Web UI shows a
progress banner). Until the whole store is migrated, queries keep using the
model the vectors were written with - the configured model is only switched
over when the pending count reaches zero, so search never runs in a mixed
vector space. Rows the current encryption key cannot open are stamped
`unreadable` and skipped (they cannot block the migration); after a
successful `vaf memory rekey`, `--include-unreadable` retries them. The
command is idempotent and keyset-paginated: a killed run resumes at the
stamps. Like `rekey`, it connects via `memory_db_owner_url`. Progress is
logged to `memory.log` as `[REEMBED]` lines.

## Redis Caching

Redis provides a high-performance caching layer for the Memory System:

### What Gets Cached

| Cache Type | TTL | Purpose |
|------------|-----|---------|
| Embeddings | 7 days | Avoid re-computing same text |
| RAG Queries | 1 hour | Instant response for repeated questions |
| Graph Data | 5 min | Fast graph visualization loading |
| Stats | 1 min | Dashboard statistics |

### Cache Benefits

- **Embedding Cache**: ~100x faster for repeated text (skip model inference)
- **RAG Query Cache**: Instant response for repeated questions
- **Reduced API Costs**: Fewer calls to embedding models
- **Better UX**: Graph loads instantly after first fetch

### Configuration

```json
{
    "redis_url": "redis://localhost:6379/0",
    "redis_enabled": true
}
```

### Fallback Behavior

If Redis is unavailable, the system falls back gracefully:
- In-memory caching still works (per-session)
- All features remain functional, just slower for repeated queries

## Embedding Engine (ONNX Optimized)

VAF uses a highly optimized embedding pipeline to minimize resource usage while maintaining high retrieval accuracy.

### Architecture
- **Runtime:** **ONNX Runtime (CPU)**
  - Replaces heavy PyTorch/Sentence-Transformers dependencies.
  - **Performance:**
    - **RAM Usage:** ~200 MB (vs. ~1.5 GB with PyTorch).
    - **Startup Time:** < 1 second (vs. 10-200 seconds depending on system load).
    - **Inference:** on the order of 100 ms per query on standard CPUs (e5-small is somewhat slower than MiniLM; both stay interactive).
- **Model:** `Xenova/multilingual-e5-small` (Quantized; the ONNX export of the
  default `intfloat/multilingual-e5-small`)
  - 384-dimensional dense vectors, multilingual (100+ languages).
  - Asymmetric retrieval prefixes ("query: " / "passage: ") are applied by the
    embedding service automatically; call sites only declare which side of the
    asymmetry a text is on.
  - Automatically downloaded from HuggingFace Hub on first launch.
- **Tokenizer:** Rust-based `tokenizers` library for sub-millisecond tokenization.

### Optimization Strategy
1.  **Lazy Loading:** The embedding model is loaded only when the first RAG request occurs or background indexing starts.
2.  **Quantization:** Uses int8 quantization to reduce model size without significant accuracy loss.
3.  **Non-Blocking:** Embedding operations are offloaded to avoid blocking the main event loop, ensuring the UI remains responsive even during heavy indexing.

### Supported Models
The engine loads exactly the models it has an ONNX export mapping for
(`_ONNX_MODEL_MAP` in `vaf/memory/embeddings.py`); any other
`memory_embedding_model` value is refused at load time with an error that names
the supported ones. There is no PyTorch fallback.
- **English-only:** `all-MiniLM-L6-v2` (the previous default; smaller and slightly faster).
- Changing `memory_embedding_model` strands existing vectors in the old model's
  space; every row carries an `embedding_model` stamp, and the app start
  re-embeds the store automatically before switching queries over (see
  "Embedding-Model Migration" above).

## Docker Management

### Start Services

```bash
docker compose --env-file ~/.vaf/compose.env -f docker-compose.memory.yml up -d postgres redis
```

This starts both PostgreSQL and Redis; `--env-file` carries the Redis password VAF keeps,
without it Redis is recreated with none and every cache call fails to authenticate.

### Stop Services

```bash
docker compose -f docker-compose.memory.yml down
```

### View Logs

```bash
docker compose -f docker-compose.memory.yml logs -f
```

### Reset Database

```bash
# Stop and remove volume
docker compose -f docker-compose.memory.yml down -v

# Create them again, with an empty database (`down -v` removed the containers, so a
# plain `restart` has nothing to restart)
docker compose --env-file ~/.vaf/compose.env -f docker-compose.memory.yml up -d postgres redis
```

`down -v` deletes every account and every memory; `vaf backup create` first is the way
back. The new database starts with the published passwords (`vaf_dev_secret` for the
owner role `vaf`; VAF creates the app role `vaf_app` with `vaf_app_dev_secret` when it
starts). If the passwords were rotated before (`vaf secure rotate-db`, or
`vaf server provision`), `config.json` still names the rotated ones and VAF cannot
connect: put the published passwords back into `memory_db_url` and
`memory_db_owner_url` in `~/.vaf/config.json`, start VAF once, then run
`vaf secure rotate-db` again.

### Connection Details

**PostgreSQL:**
- **Host**: localhost
- **Port**: 5432
- **Database**: vaf_memory
- **User**: vaf
- **Password**: vaf_dev_secret (change in production!)

**Redis:**
- **Host**: localhost
- **Port**: 6379
- **URL**: redis://localhost:6379/0

## Troubleshooting

### Database Connection Failed

1. Check Docker is running: `docker ps`
2. Check container status: `docker compose -f docker-compose.memory.yml ps`
3. Check logs: `docker compose -f docker-compose.memory.yml logs`
4. Verify port 5432 is not in use: `netstat -an | grep 5432`

What the agent says while the DB is down: the SEARCH lane deliberately
returns an empty string on any failure (a chat turn must not die because
RAG is down), but the `memory_search` TOOL probes the database before
trusting an empty answer (`check_db_connection_sync`) and tells the model
the memory database is unreachable - it must never report a dead DB as
"no stored memories" (live incident: the stack had been stopped for hours
and the agent declared its long-term memory a blank slate). Both `vaf tray`
and `vaf run` start the stack when Docker and the compose file are present
(`vaf/core/service_stack.py`).

### Embedding Model Slow to Load

The embedding model is downloaded on first use (the quantized multilingual-e5-small ONNX export, roughly 113 MB). Subsequent loads use the cached model.

### Memory Not Appearing in Graph

1. Ensure the memory was created successfully (check API response)
2. Wait for auto-connect threshold processing
3. Refresh the graph using the refresh button
4. Check if Memory System is enabled in settings

### Decryption Failed

If you see "[Decryption failed]" for memory content:
- The encryption key changed (e.g. a config backup was restored): recover
  with `vaf memory rekey --old-key-file <backup-config.json>` - see
  "Key Rotation / Recovery" above. Run `--dry-run` first.
- Memory data may be corrupted (unreadable rows are counted by the rekey
  dry-run and never overwritten)

### Attachment-RAG Memory Spike (Resolved Root Cause)

If Attachment-RAG vector indexing shows rapid RSS growth under repeated loops (for example index/search/clear stress), check the chunking path first.

Root cause fixed in this codebase:
- A chunk-tail edge case could keep `start` below `len(text)` forever when overlap was applied at end-of-text.
- This created an effectively unbounded chunk loop, which then amplified memory usage when chunks were embedded and written.

What is now implemented:
- End-of-text hard break in `TextChunker.chunk()`.
- Non-progress guard (`next_start <= start`) with warning log, so future overlap regressions fail safe instead of looping forever.

Operational debugging checklist (fast isolation):
1. Run three isolated tests with the same guard window:
   - ONNX-only embedding loop
   - pgvector/DB-only insert loop
   - full `RagPipeline.ingest()` loop
2. Compare peak RSS:
   - if only full ingest explodes, inspect chunking/embedding handoff and per-phase ingest logs.
3. Enable phase logs for ingest:
   - set `memory_ingest_profile_enabled = true` and inspect `INGEST_PROFILE` lines in `rag_YYYY-MM-DD.log`.

This incident showed that component-level stability can still fail in composition. Use isolation early before tuning allocator or thread settings.

## Security Considerations

1. **Change the shipped database passwords** with `vaf secure rotate-db` (`vaf server provision` does it on a server). `POSTGRES_PASSWORD` in the compose file only applies when the database volume is first created, and the app role (`vaf_app`) is not set by it at all
2. **Encryption key storage**: the key lives in the data keyring, not in `config.json`. Its master key is in the OS keyring on Windows and an owner-only file on Linux and macOS; `secure_store_kek_backend` overrides either (`keyring` on Linux or macOS only for installs that start VAF from inside a desktop session)
3. **Network isolation**: The Docker container only exposes port 5432 to localhost
4. **Backup encryption keys** separately from data backups
5. **User isolation - defense in depth, enforced and fail-closed at the database**: `get_db(user_scope_id=...)` sets the per-transaction `app.current_user_scope_id` GUC, and PostgreSQL Row-Level Security on the `memories` table (the `user_isolation_memories` policy) enforces it. The policy is **fail-closed**: a row is visible or writable only when its `user_scope_id` equals the GUC; an unset or empty GUC matches nothing (deny), and a row whose `user_scope_id` is NULL is not blanket-visible. RLS is `ENABLE`d and `FORCE`d on `memories`, and the application data connection uses a non-superuser role (`vaf_app`, `NOBYPASSRLS`) via `memory_db_url`, so RLS is actually enforced for every memory data path. A separate owner connection (`memory_db_owner_url`, superuser role `vaf`) is used for DDL, migrations, global maintenance, and exactly one admin-gated aggregate lane: `get_admin_isolation_metrics()` (served via `GET /api/security/overview`, admin only), which returns cross-scope METADATA only (scope counts, sizes, usernames - never memory content) and must never be exposed on a per-user route. The application-layer scope filter (see [User isolation](#user-isolation-retrieval-is-per-user-and-fails-closed)) remains the first line of defense; database RLS is an independent, fail-closed second guard. `chunks` additionally carries its **own** `user_scope_id` column and the same forced fail-closed policy (`user_isolation_chunks`): chunk rows hold the searchable text and the embedding vectors (which are practically invertible back to text), so relying on the join to `memories` alone would leave direct chunk access unprotected. The column is stamped at ingest and backfilled by DB migration v2. `connections` has no policy of its own - its queries join `memories`.

## Performance

- **Vector Index**: HNSW (Hierarchical Navigable Small World) for fast approximate nearest neighbor search
- **Batch Embedding**: Multiple texts embedded in parallel
- **Connection Pooling**: SQLAlchemy async with connection reuse. The main thread keeps one pooled engine per event loop: a new loop (a second `asyncio.run` in a command) gets a new pool and the old one is let go without being awaited, because an asyncpg connection belongs to the loop that opened it. Other threads use a NullPool engine per call
- **Caching**: Embedding results cached in-memory (LRU, 1000 entries)

Typical performance:
- Memory creation: ~500ms (including chunking, embedding, storage)
- RAG query: ~1-2s (embedding + search + LLM)
- Graph load: default `limit=0` returns ALL memories of the scope; the
  WebGL renderer (Sigma.js + ForceAtlas2) is sized for thousands of
  nodes - selection and hover restyle via reducers without rebuilding
  the graph. `limit>0` still returns a most-recently-updated window
  (the Settings preview uses 100).
