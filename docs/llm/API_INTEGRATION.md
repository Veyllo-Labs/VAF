# VAF API Integration Guide

VAF now supports multiple AI providers through API integration, allowing you to use commercial AI services alongside or instead of local models.

## Supported Providers

- **Local** - llama-server (default, runs locally)
- **Veyllo** - First-party Veyllo API. `veyllo-chat` is multimodal, a single model for both text chat and image input (vision); the same key also serves speech-to-text via `veyllo-transcribe` (set `speech_stt_provider = veyllo`), which becomes the default STT lane the first time a Veyllo key is added, at onboarding or later, when no STT provider was chosen (local fallback always applies)
- **OpenAI** - GPT-5.6 Terra, GPT-5.6 Luna, GPT-5.6 Sol
- **Anthropic** - Claude Sonnet 4.6, Claude Opus 4.8, Claude Haiku 4.5 (native Messages API: tool use, streaming, adaptive thinking, prompt caching)
- **DeepSeek** - DeepSeek Flash, DeepSeek V4 Pro
- **Google AI Studio** - Gemini 3.5 Flash-Lite, Gemini 3.8 Flash (native google-genai SDK: tool use, streaming, thinking)
- **OpenRouter** - Multi-provider access (Claude, Gemini, DeepSeek, Llama, etc.)

## Configuration

### 1. Set AI Provider

Run VAF and open settings:

```bash
vaf run
# Press 's' for settings
# Select "AI Provider: LOCAL"
```

Choose your provider and enter API key when prompted.

### 2. API Key Management

**Best Practices Implemented:**

- API keys live in the **encrypted store** (`vaf/core/api_keys.py`), not in
  `~/.vaf/config.json`. They used to be base64 in that file, which is obfuscation
  and not encryption; the encoding and the claim are both gone. A key written by
  an older version is still READ from there, so nobody loses one on upgrade.
- Keys are **masked** when displayed (e.g., `sk-proj1...ab2c`)
- **Connection testing** before a typed key is stored and the provider is switched, in
  `vaf settings` and in the terminal app. A key the provider rejects replaces nothing: the
  stored key and the provider stay ([what each answer does](MODEL_AND_PROVIDER_SWITCHING.md#in-the-terminal)).

**Manual Configuration:**

Edit `~/.vaf/config.json`:

```json
{
  "provider": "anthropic",
  "api_key_anthropic": "BASE64_ENCODED_KEY_HERE"
}
```

**Using Python to encode keys:**

```python
import base64
from vaf.core.config import Config

# Set API key (goes into the encrypted store)
Config.set_api_key("anthropic", "sk-ant-your-actual-key-here")

# Get API key (reads the store, falling back to a legacy config.json entry)
key = Config.get_api_key("anthropic")
```

### 3. Model Selection

Each provider has default models, but you can customize:

```json
{
  "provider": "openai",
  "api_model_veyllo": "veyllo-chat",
  "api_model_openai": "gpt-5.6-terra",
  "api_model_anthropic": "claude-sonnet-4-6",
  "api_model_deepseek": "deepseek-flash",
  "api_model_google": "gemini-3.5-flash-lite",
  "api_model_openrouter": "anthropic/claude-sonnet-4.6"
}
```

**Guardrail for models of another provider:** A request never sends a model that VAF can place on another provider, or a local model name, to the active provider. That covers a local value still present while an API provider is active (for example `gemma-4-E2B-it-Q8_0.gguf` or `"auto"`) and a model of another provider, such as a tool / workflow model (`subagent_model`) or a browser lane model of Veyllo in an embedder's `config=` dict while the provider is DeepSeek. VAF falls back to the provider-specific `api_model_<provider>` value instead of failing every call with a provider-side "model not found" error, and prints one warning per process for another provider's model. The decision is `provider_registry.model_fits_provider(provider, model)`, built on the model catalog; a custom id the catalog does not know stays usable for the provider whose `api_model_<provider>` holds it, or anywhere when no key holds it: VAF cannot tell whose model such an id is, so it is sent as it is and the provider's own answer decides. See [PROVIDER_MODES.md](PROVIDER_MODES.md), row "All API". The machine configuration never keeps such a lane model: when the main provider (or the sub-agent provider) is switched, saving resets a `subagent_model` or `browser_agent_model` that is not the new provider's to empty, and a configuration that still holds one is repaired when it is loaded (`config.foreign_lane_models`).

### Single source of truth for provider models

The per-provider default model, the static fallback list shown in the dropdown and the price of every model live in one place: the model catalog `vaf/core/model_catalog.py` (as of 2026-12-31). `PROVIDER_MODELS` in `vaf/core/config.py` is derived from it. To change a default, a fallback or a price, edit the catalog only - every Python call site reads it (`Config.get_default_model()` / `Config.get_fallback_models()`, `APIBackendManager`, the agent, the browser agent, the tools' `query_llm`, the spend estimate in `cost.py`), and the web UI reads it through `GET /api/provider-models` and `GET /api/usage/prices`. A deprecated model leaves the dropdown at once and stays priced; a saved config that names it moves to the catalog's successor on the provider's shutdown day (see [PROVIDER_MODES.md](PROVIDER_MODES.md), row "All API (model catalog and prices)").

The dropdown is otherwise populated dynamically: when you enter an API key, VAF fetches the provider's live model list (`/v1/models`) and the live list takes precedence. The static fallback is used only when no key is set or the fetch fails (offline, rate limit). `local` is not in `PROVIDER_MODELS` - GGUF models are discovered from disk, not a fixed list.

## Sub-Agent Provider Configuration

**Sub-agents can use a different provider than the main agent!**

Example use cases:
- **Main:** Claude API (high quality) | **Sub-Agents:** Local (free, fast)
- **Main:** Local (privacy) | **Sub-Agents:** GPT-4 (code generation)

### Configuration

1. Open Settings → "Sub-Agent Provider"
2. Choose provider for sub-agents:
   - **Inherit** - Use same provider as main agent (default)
   - **Local** - Always use local model for sub-agents
   - **API Provider** - Use specific API for sub-agents

**Config File:**

```json
{
  "provider": "anthropic",
  "subagent_provider": "local",
  "subagent_use_separate_provider": true
}
```

## Server Auto-Start

When using API providers, you may want to disable the automatic start of the local engine's
server (llama-server, or the managed vLLM under `local_engine = vllm`):

```json
{
  "provider": "openai",
  "auto_start_local_server": false
}
```

This saves resources when not using local models.

## Web Search API Keys

The `web_search` tool can use optional search APIs when keys are set. This avoids reliance on scraping and improves reliability.

**Order of use:** Brave Search API (if key set) → Google Custom Search API (if key and search engine ID set) → scrape Google → DuckDuckGo → **internal knowledge (RAG)**.

The final fallback consults VAF's own long-term memory when every web provider fails (rate limit, missing keys, network down) or genuinely finds nothing - useful for internal topics the web cannot know. Memory hits are labeled honestly: `memory://` hrefs, titles prefixed "Internes Wissen" with the relevance score, `source: internal_knowledge`. Provider failures are also collected (`get_search_provider_errors()` in `vaf/tools/search.py`) so callers like the research agent can report "search unavailable" instead of pretending there were no results.

**Whose memory the fallback reads is the caller's.** `web_search` declares `user_scope_id` in its `identity_kwargs`, so the dispatcher assigns the calling user's scope and it travels down the chain as an argument. The tool does not resolve an identity of its own. It used to: the scope came from `os.environ["VAF_SESSION_ID"]` through that session's metadata, and that variable is process-global - with `parallel_main_workers` above one it could name another user's session at the moment of the fallback, and one person's web search would then answer with another person's memories. Note the shape: a MISSING scope was already safe (`run_memory_search_sync` refuses outright in server mode), so what leaked was a scope that was present, real and wrong. Direct callers that pass no scope get the same refusal as before.

**Where to set:** Web UI → Settings → General → "Web Search (API)", or in `~/.vaf/config.json`:

| Key | Description |
| :--- | :--- |
| `api_key_brave_search` | Brave Search API key. Create at [api-dashboard.search.brave.com](https://api-dashboard.search.brave.com/app/keys). |
| `api_key_google_search` | Google Custom Search API key (Cloud Console, Custom Search API enabled). |
| `google_search_engine_id` | Programmable Search Engine ID (cx). Create a search engine at [programmablesearchengine.google.com](https://programmablesearchengine.google.com/controlpanel/create) and set it to search the entire web. |

If no API keys are set, the tool uses the built-in path (scrape Google, then DuckDuckGo on failure). The same order applies to the agent’s internal `perform_web_search` (e.g. deep research).

## Local Server: Prompt Cache (Memory)

When using the local provider, the llama-server reserves RAM for a prompt cache so it can reuse conversation context across turns instead of re-evaluating the full history each time. You can tune this in `~/.vaf/config.json` or in the Web UI under **AI & Model** → **Local Model Settings**:

| Key | Default | Description |
| :--- | :--- | :--- |
| `llama_cache_ram` | `4096` | Cache size in MB. `0` disables the cache. `-1` uses 40% of free system RAM, capped at 8192 MB. Valid range: 0–16384. |

On systems with limited RAM (e.g. 32 GB total), a lower value (e.g. 2048 or 0) reduces the risk of swapping or out-of-memory errors. On systems with more RAM, a higher value (e.g. 8192) can improve response time in long conversations. Changes apply after the next server start.

## Local Server: Request Timeouts

The agent talks to the local llama-server at `http://127.0.0.1:8080/v1/chat/completions` with a **streamed** response. To avoid the chat queue hanging when the server stops sending data (e.g. model stuck, long “thinking”, or overload), timeouts are applied:

- **Connect:** 30 seconds to establish the connection.
- **Read:** 60 seconds for blocking reads from the stream.
- **Heartbeat stall guard:** During streaming, an additional heartbeat guard aborts when no usable chunks arrive for ~30 seconds.

On timeout:

- If the timeout happens **before** any response body is received, the agent retries (same as for connection errors), then gives up after retries.
- If the timeout happens **during** streaming, the agent stops waiting, appends a short message to the user (e.g. “Answer aborted due to timeout. Please try again.”), and ends the step so the queue can process the next message.

Logs: `backend.log` may show `server(8080) read_timeout no_data_60s`, `server(8080) heartbeat_timeout no_data_30s`, or `server(8080) read_timeout_during_stream`. If you see these often, the model or machine may be overloaded or the prompt may be too large.

## API Features

### Streaming

All API providers support **streaming responses** for real-time output.

### Tool Calling

- **OpenAI** - Full support (native function calling)
- **Anthropic** - Full support (`tool_use`/`tool_result` roundtrip via the native SDK)
- **Google** - Full support (`function_call`/`function_response` via the native google-genai SDK)
- **OpenRouter** - Provider-dependent
- **Pieces or whole:** OpenAI, OpenRouter, DeepSeek and Veyllo stream one call in several pieces that share an `index`; Google and Anthropic hand each call over whole. Read the stream with `tool_call_recovery.read_answer` or `collect_tool_calls`, never one frame as one call (see [AGENT_LOOP.md](../agents/AGENT_LOOP.md))
- **DeepSeek** - `tool_choice` limited to `auto`/`none` (see the DeepSeek rows in PROVIDER_MODES.md)
- **DeepSeek** - thinking effort selectable with `deepseek_reasoning_effort` (`low`, `high`, `max`; empty keeps DeepSeek's default `high`), sent on every DeepSeek call with or without tools (see the DeepSeek rows in PROVIDER_MODES.md)

### Vision / Image Input

Providers that support multimodal (image) input:

Which model takes images is the `vision` flag of its catalog entry (`vaf/core/model_catalog.py`); ids the catalog does not know fall back to family rules in `provider_registry.model_supports_vision`.

- **OpenAI** (the `gpt-5.6` and `gpt-6` families, and the `gpt-4o`/`gpt-4.1` generation until its shutdown) - `image_url` with data URIs
- **Anthropic** (every current Claude model) - converted to `source.base64` format
- **Google** (Gemini 2.5 and 3.x) - converted to `Part.from_bytes` (inline_data) parts
- **OpenRouter** - provider-dependent (model must support vision)
- **DeepSeek** - `deepseek-flash` takes images (OpenAI-style `image_url` parts). `deepseek-v4-pro` is text only, and `deepseek-auto` gets no images either, because it may send a turn to the pro model
- **Local** (`vision_provider = "local"`): VAF's own llama-server is launched with the model's mmproj projector and sees images itself, no cloud. The projector is resolved by `backend.resolve_mmproj_for` (explicit `vision_local_mmproj` ref, else `mmproj-F16.gguf` from the model's known repo); vision activates on the next model (re)start. With an external OpenAI-compatible server (`local_api_url`, e.g. Ollama) the loaded model must support vision itself (e.g. `llava`).

**How it works (default `vision_mode = "description_tool"`):** the main reasoning model is **text-only** - raw image bytes never enter its context. Vision is a separate, on-demand service.

1. The UI encodes images as base64 data URIs and sends them in the `files` array of the WebSocket `chat` message (`mimeType` starts with `image/`).
2. `web_server.py` separates image files from document/text files and writes each image as a **file** into the user-siloed chat folder `VAF_Projects/<uid8>/<session_id>/attachments/` (`_persist_attached_images_to_files()` → `get_session_attachments_dir()`). `task.metadata["images"]` then carries `{name, mime_type, path}` - **not** inline base64 - so the session stays lean and the agent has a real file location. (On a write error it falls back to inline `{…, data}` so vision never breaks.)
3. `headless_runner.py` passes the images to `agent.chat_step(images=...)` and persists `{name, mime_type, path, base_description}` to the session in `Message.metadata["images"]`.
4. On the turn an image first arrives, `agent.chat_step` runs it **once** through the vision backend (`vaf/core/vision_infer.py` → `vision_infer()`, with a neutral comprehensive prompt) and stores the result as `base_description` on the image. This is idempotent and persisted, so it is generated once per image and survives a reload / worker-pool pickup. The file is read for the account of the turn (see Persistence & storage).
5. `_prepare_messages()` replaces each attached image with a `[VISUAL CONTEXT …]` **text** block built from that base description (`build_visual_context_text()`); no `image_url` block and no base64 reaches the main model.
6. When the model needs more than the description covers (exact colours, positions, small text, finding an object), it calls the **`analyze_image`** tool, which re-reads the image - live agent history first, then the persisted session - and runs a fresh, targeted `vision_infer()` pass, returning text. It also looks at image FILES the agent made or found (`image_path`): a relative path means the chat workspace, an absolute one any file the person may read. The tool declares `file_access = "read"`, so it is held to the same per-user read jail as `read_file`, an attached image included; the vision model can describe nothing the caller could not already read. A refused image is an `Error:` answer that asks for the image again and names no path. `read_file` on an image returns a pointer to `analyze_image` with the image's path, never its bytes.
7. Backend selection (`select_vision_backend()`): use `vision_provider`/`vision_model` if set, else the main provider when it is vision-capable, else none. The provider classes convert `image_url` blocks to their own wire format (OpenAI passthrough; `AnthropicProvider._convert_content()` → `source.base64`; `GoogleProvider` → `types.Part.from_bytes`). `vision_provider = "local"` routes to VAF's own llama-server (OpenAI `image_url` data-URI passthrough on `:8080`); `vision_model` is unused there since the loaded GGUF does the seeing, and `_model_supports_vision("local")` probes the running server's `/v1/models` for image support so a projector-less server is not treated as vision-capable.

`vision_infer()` is the single choke point every image-to-text lane goes through - the base description and `analyze_image`, PDF OCR, and the browser agent (page descriptions and CAPTCHA tile reads; a stalled run on a vision-capable model is shown the screenshot directly instead). It never raises and filters provider error sentinels (`[API Error from …]`) and reasoning `<think>`/control-JSON chunks, so a failed or noisy vision call never becomes a stored description (it returns `None`, leaving the image to be re-described or inspected via `analyze_image` later).

**Legacy mode (`vision_mode = "inline_multimodal"`):** restores the previous behaviour - `_prepare_messages()` builds raw `image_url` content blocks straight for a multimodal main model, with a per-turn vision fallback for non-vision primaries. An image this account may not read is left out like one whose file is gone, and a vision provider is asked only when at least one image can be sent to it.

**Persistence & storage:** uploaded images are stored as **files** under `VAF_Projects/<uid8>/<session_id>/attachments/` (user-siloed, covered by the `is_safe_path` jail); `Message.metadata["images"]` keeps only `{name, mime_type, path, base_description}`. `vaf/core/vision_infer.py` → `image_to_b64()` is the single byte accessor - it reads the file at `path` (or inline `data` for legacy sessions). `load_image()` behind it judges the path at the moment of the read, for the account it is given or the jail of the running tool, and takes the bytes from the file that was judged (`open_stored` in `vaf/tools/filesystem.py`: the file tools' read rule, except that the place of `VAF_Projects` itself, a share or a folder below `/var`, is not held against VAF's own files in it). A file over 25 MB (`IMAGE_FILE_MAX_BYTES`, the limit an upload is stored up to) is not read. The memo of descriptions is keyed by those bytes. Guarded by `tests/test_chat_image_is_judged_when_read.py`. Benefits: `session.json` stays small; the agent can reference the image by path (`list_files` / `read_file` / `analyze_image`, and the path appears in the `[VISUAL CONTEXT …]` block and the `[SESSION WORKSPACE]` prompt); the WebUI re-displays the image after a reload by fetching it from `GET /api/file?path=…` (which enforces per-user isolation). Legacy sessions that still hold inline base64 keep working unchanged (no migration). The base description stays in context while its turn is in history; once that turn ages out via compression, `analyze_image` can still re-read the file on demand.

**Non-vision main providers:** in `description_tool` mode a non-vision main model (e.g. DeepSeek) still works - the configured `vision_provider` does the seeing and the main model only ever reads text. If no vision backend is available at all, the image is marked as un-analysed and the model is told to ask the user to configure a Vision Model; the vision-capability check lives in `vaf/core/agent.py` and `vaf/core/vision_infer.py` (`_model_supports_vision()`).

**Image downscaling:** Before an image is sent, oversized images are downscaled - the longest edge is capped (default 2000 px; OpenAI internally caps high-detail at ~2048 px) and the image is re-encoded (JPEG by default; PNGs with transparency stay PNG). This runs in `vaf/core/image_utils.py` → `downscale_image_b64()`, applied inside `vision_infer()` (base description, `analyze_image`, PDF OCR, and the browser agent's page and CAPTCHA reads) and the legacy `_prepare_messages()` inline path, so every provider benefits. It prevents OpenAI returning **HTTP 500** on full-resolution photos (multi-MB base64 payloads) and lowers token cost; images already within the cap are passed through byte-for-byte. The helper never raises - on any decode error it sends the original. Tunable via `vision_image_max_edge` and `vision_image_jpeg_quality`.

### Request Timeouts & Retries (API providers)

The OpenAI-compatible client (OpenAI, DeepSeek, OpenRouter, local) is created with explicit `httpx` timeouts: `connect`/`write` are bounded so a large upload cannot hang, while `read` stays generous (default 600 s) so long reasoning streams are not cut off. On a transient failure at request initiation - **HTTP 429 (rate limit)**, 5xx, timeout, or connection drop - VAF retries the call. This covers **all** providers (OpenAI/DeepSeek/OpenRouter/local, Anthropic, Google), not just the OpenAI-compatible path. The two failure kinds carry different budgets, because they recover differently. 5xx/timeouts get `api_retry_attempts` (default 2) counted retries with exponential backoff - a broken server is not made whole by patience. A **429** gets a wall-clock budget instead, `api_rate_limit_wait_max` (default 60 s, `0` disables): rate limits are per-organization, per-model windows measured in requests and tokens per minute, they drain on their own schedule, and the provider names the wait itself. That named wait is parsed from every source the provider actually uses - the `Retry-After` header (integer, fractional, or duration form) and the "Please try again in 186ms" phrase in the error body - honored as a minimum with a small random jitter on top (per the provider's own guidance, so concurrent lanes on one org do not all retry in the same instant), each individual wait capped by `api_retry_after_max` (default 30 s) so a large value cannot stall a worker. The parser is shared with the coder's raw-HTTP lane (`rate_limit_wait_seconds` in `vaf/core/rate_limit_gate.py`, re-exported by `api_backend.py`), which honors the same budget: it waits and re-enters its loop instead of ending the run, and a successful request resets its budget. The live incident this replaced: a TPM 429 asking for **186 ms** of patience surfaced as a lost turn, because only an integer `Retry-After` header was parsed (none was sent), the fallback backoff waited 1+2 s, and the attempt count ran out while the window was still saturated. The retry wraps only the request initiation (before any token is streamed), so it can never duplicate output. For every provider except Veyllo it sits on top of the SDK's own retries to ride out longer transient outages; Veyllo's client runs without them (next section). Tunable via `api_retry_attempts`, `api_retry_after_max` and `api_timeout_*`.

### Request limits (Veyllo)

The Veyllo API names the key's request window on every answer, streams and the 429 included: `x-ratelimit-limit-requests` (requests per minute for this key), `x-ratelimit-remaining-requests`, `x-ratelimit-reset-requests` (a duration such as `41s` or `1m5s`), and `retry-after` in seconds on a 429. The limit is per key and per minute, follows the account's credit tier, and can drop again within a minute, so VAF never caches the limit itself, only the deadline the latest answer names.

A provider whose registry row sets `request_limit_headers` (`vaf/core/provider_registry.py`; only `veyllo`) is paced by a request gate, `vaf/core/rate_limit_gate.py`, one per key and per process:

- a 429 closes it for exactly `retry-after` seconds, at most 600 s, without jitter (`api_retry_after_max` does not apply), else for the reset;
- an answer with `remaining-requests: 0` that names no 429 wait closes the gate until the reset has passed (60 s, one whole window, when no reset is named);
- one answer holds the gate for at most 600 s (ten windows): the contract's window is one minute, so a longer value is outside it and costs one probe request every ten minutes instead of a lockout until restart;
- the deadline only moves forward, and every lane sending with the key in that process waits on the same gate: the SDK lane through the client's `send()` (a closed gate answers a local 429 marked `x-vaf-held: 1`, nothing is sent), the coder's three chat requests and speech-to-text through `send_gated`;
- while it holds, one warning per closed window goes to the log: "Veyllo API limit reached, continuing in 41 s".

The Veyllo SDK client runs with `max_retries=0`, so `_with_retry` is the only scheduler and `api_rate_limit_wait_max` is the real total wait. Measured before the gate, against a 429 that kept naming `retry-after: 41`: one call sent 6 requests and waited 194 s against the 60 s budget, because the SDK honours `retry-after` only up to 60 s and VAF's own wait was capped at 30 s (11 s early). Now it sends at 0 s and 41 s and then reports the error; a hold longer than what is left of the budget fails the call at once, without sending, and the log line still marks the window. Speech-to-text never waits on the gate: a closed window returns at once and the voice turn falls back to the local engine.

Two named boundaries: the `/v1/models` listings are not gated (the backend's contract does not list them, every caller is started by a person, and a 429 there falls back to the static model list), and the gate is per process, so each live process (the main one, each sub-agent process) sends at most one request into a closed window (plus what it already had in flight) before it learns the deadline from that answer. Both are written in the module docstring with what would reopen them.

### Multi-Tool Wrapper Compatibility

Some models emit a wrapper call named `multi_tool_use.parallel` with a `tool_uses` array.
VAF accepts this wrapper and executes each entry as a normal tool call.

**Accepted fields per entry:**
- `recipient_name` (example: `functions.web_search`)
- `parameters` (arguments passed to the tool)

Execution is sequential to preserve tool gating and interactive prompts.

### Context Windows

Provider context limits are respected:
- **GPT-4o**: ~128K tokens
- **Claude Sonnet/Opus 4.x**: ~1M tokens (Claude Haiku 4.5: ~200K)
- **Gemini 1.5 Pro**: ~2M tokens
- **DeepSeek V4**: ~1M tokens

## Error Handling

### Common Issues

**1. Invalid API Key**

```
API Backend Error: API key not set for provider: anthropic
```

**Solution:** Configure API key in settings or manually in config.json

**2. Rate Limiting**

```
API request failed: 429 - Rate limit exceeded
```

**Solution:** Wait or upgrade API plan

**3. Network Timeout**

```
API request timed out for openai
```

**Solution:** Check internet connection, API may be overloaded

### Best Practices

1. **Test API keys** after entry (automatic in settings menu)
2. **Monitor token usage** - APIs charge per token
3. **Use local for development** - Switch to API for production
4. **Sub-agent optimization** - Use cheaper/faster model for sub-tasks

## Security Considerations

**Important Security Notes:**

1. **Base64 is NOT encryption** - API keys in `config.json` are Base64-encoded (obfuscation), not encrypted.
2. **Owner-only config** - VAF writes `config.json` with `0600` permissions automatically where the OS supports it, so other local users cannot read it. On Windows, ensure only the running user can read `~/.vaf/`.
3. **For stronger protection**, consider:
   - Environment variables: `export ANTHROPIC_API_KEY="..."`
   - System keyring for API keys (OAuth and IMAP credentials already use it - see [CONNECTIONS.md](../integrations/CONNECTIONS.md))
   - Secret management services (AWS Secrets Manager, etc.)

**Verify file permissions (Unix):**

```bash
ls -l ~/.vaf/config.json   # expect -rw------- (600)
```

## API Provider Details

### OpenAI

**Models** (the catalog's offered list):
- `gpt-5.6-terra` - Multimodal (recommended, default)
- `gpt-5.6-luna` - Cheaper, faster
- `gpt-5.6-sol` - Most capable of the family

`gpt-4o`, `gpt-4o-mini`, `gpt-4.1` and `gpt-4.1-mini` are deprecated (OpenAI shuts them
down on 2027-01-14) and no longer offered; a saved one keeps working until that day and
then moves to `gpt-5.6-terra` (`gpt-5.6-luna` for the mini models). `gpt-4-turbo` was shut
down on 2026-10-23 and moves to `gpt-5.6-sol`. `o3`, `gpt-5` and `gpt-5-pro` were shut down
on 2026-12-11 and move to `gpt-5.6-terra`, `gpt-5-mini` and `gpt-5-nano` to `gpt-5.6-luna`.
`gpt-5.1` and `gpt-5.4-nano` end on 2027-04-01. The `gpt-6` family is priced in the usage
comparison but not offered yet: VAF's request shape for it is unproven.

The context window VAF counts with for `gpt-5.6` and `gpt-6` is 922,000 tokens, the largest
input of their 1,050,000 token window. OpenAI bills a request above 272,000 input tokens at
the long tier (double input). With the default `context_compress_tokens` (45,000) a chat never
gets there; with `0` it can.

Reasoning models (`o1`/`o3`/`o4` series, `gpt-5`) are supported. VAF detects them and
adjusts the request automatically: it sends `max_completion_tokens` instead of `max_tokens`
and omits `temperature` (these models accept only the default), since the direct OpenAI API
rejects the standard parameters otherwise. This applies to the direct OpenAI provider only;
OpenRouter normalizes parameters itself, so its routes are not adjusted.

The `gpt-5.6` family (`luna`, `terra`, `sol`) additionally refuses **function tools** on
`/v1/chat/completions` unless `reasoning_effort` is sent as `"none"`, and answers `400`
otherwise, so every tool-carrying turn on those models would fail. VAF sends the value for
that family, and only on turns that actually carry tools: a tool-free call (vision
description, summary, compaction) keeps the model's server-side reasoning. The value cannot
be sent to every reasoning model, which is why it is family-scoped: `o1`/`o3`/`o4` reject
`"none"` outright ("does not support 'none'") and the `gpt-4o` family does not know the
parameter at all. A family released later that refuses the same way is recognised by its
error, recorded for the rest of the process and retried immediately, so it costs one round
trip once instead of a dead turn.

The alternative OpenAI names in that error, `/v1/responses`, is a different wire format and
is deliberately not implemented: `reasoning_effort="none"` is the documented escape hatch on
this endpoint. The trade-off is explicit, and it is real: on `gpt-5.6`, tool turns run
without server-side reasoning. A Responses-API lane is what would buy it back.

Both request shapes come from one implementation, `api_backend.openai_request_params()`,
because two lanes build an OpenAI-compatible body: the provider class (via the SDK) and the
coder, which talks raw HTTP.

**Get API Key:** https://platform.openai.com/api-keys

### Anthropic (Claude)

**Models:**
- `claude-sonnet-4-6` - Best balance of speed, intelligence and cost (recommended, default)
- `claude-opus-4-8` - Most capable Opus model, for demanding agentic work
- `claude-haiku-4-5` - Fast, cheaper, for simple tasks

`claude-sonnet-4-5` was retired by Anthropic on 2026-11-30 and moves to `claude-sonnet-4-6`;
`claude-opus-4-5` moves to `claude-opus-4-8` on 2027-01-22. The Claude 5 models are priced in
the usage comparison but not offered yet: they refuse a request field VAF still sends.

VAF calls Anthropic through the native Messages API (official SDK): tool use, streaming,
and adaptive thinking. Two optional config flags (`~/.vaf/config.json`):

| Key | Default | Description |
| :--- | :--- | :--- |
| `anthropic_thinking` | `true` | Adaptive (extended) thinking on supported models (Sonnet 4.6, Opus 4.6/4.7/4.8, Fable). Reasoning is shown wrapped in `<think>…</think>` like DeepSeek. Set `false` to disable. |
| `anthropic_prompt_cache` | `true` | Caches the system prompt prefix (`cache_control: ephemeral`) to cut cost on multi-turn / tool loops. Note: VAF's system prompt contains volatile parts (date etc.), so the cache hit rate may be limited until the prefix is stable. |

Sampling note: `temperature` is omitted automatically when thinking is active or on models
that reject sampling params (Opus 4.7/4.8, Fable) - otherwise the request would 400.

**Get API Key:** https://console.anthropic.com/

### DeepSeek

**Models:**
- `deepseek-flash` - General purpose, fast, supports function calling (default; served by DeepSeek-V4.1-Flash)
- `deepseek-v4-pro` - More capable, supports function calling
- `deepseek-auto` - VAF routing alias: `deepseek-flash` for chat, `deepseek-v4-pro` for workflows, automations and compaction. Usage and cost are recorded under the model that answered, not under the alias

Retired names move to `deepseek-flash` when the config loads: `deepseek-v4-flash`
(retired by DeepSeek on 2026-09-10), `deepseek-chat`, `deepseek-coder`,
`deepseek-reasoner` (which also had no function calling) and `deepseek-r1`.

**Get API Key:** https://platform.deepseek.com/

**Note:** only `deepseek-flash` takes images (see Vision / Image Input above).

### Google AI Studio

**Models:**
- `gemini-3.5-flash-lite` - Fast and cheap, 1M context (recommended, default)
- `gemini-3.8-flash` - More capable, 1M context
- `gemini-2.5-flash-lite` - The cheapest; Google limits it to projects that used a 2.5 model
  before

Google shut `gemini-2.5-flash` and `gemini-2.5-pro` down on 2026-12-01 and answers them with
`gemini-3.5-flash-lite` and `gemini-3.8-flash`; a saved one moves there on load. The Gemini 4
models and `gemini-helium` are priced in the usage comparison but not offered yet: VAF's
request shape for them is unproven. `gemini-3.5-flash` and `gemini-3.7-flash` are routed by
Google to `gemini-3.6-flash` and `gemini-3.8-flash`; a saved one moves there on load.

VAF uses the native **google-genai** SDK (the deprecated `google-generativeai` package
is no longer used). Tool use, streaming, vision, and thinking are supported. One optional
config flag (`~/.vaf/config.json`):

| Key | Default | Description |
| :--- | :--- | :--- |
| `google_thinking` | `true` | Surface model reasoning on thinking-capable models (Gemini 2.5/3.x), shown wrapped in `<think>…</think>` like DeepSeek. Set `false` to hide it. |

**Tool turns:** from Gemini 3 on Google sends a *thought signature* with a function call and
refuses the next request when it is missing. VAF keeps the signature and Google's own id beside
the call, as `_google` in the chat history and the stored session, and sends both back on the
same call; the results of one answer go back together, in the order of the calls. A call without
a signature (a chat from before, a call another provider made) carries the stand-in value Google
documents for that case, also for a switched-off id that Google answers with a newer model. `_google` is sent to Google only: it is taken off before a request to
another provider, and off exports and handoff bundles
(`tool_call_recovery.without_private_keys`). When a credential is forgotten and one call of
an answer carried it, the signature of that answer is dropped as well.
A frame of tool calls is checked before any of it is used: of a malformed one nothing is run, and
arguments that are no string are passed on as JSON text. The coder talks to Google's OpenAI-compatible endpoint
and returns every field of a tool call it does not know unchanged. A signature on a plain text
answer is not kept: Google recommends returning it and does not check it.

**Note:** Gemini 1.5 and 2.0 models are retired - use the models above.

**Get API Key:** https://makersuite.google.com/app/apikey

### OpenRouter

**Multi-provider access** through single API key.

**Popular Models** (OpenRouter uses dotted ids, e.g. `claude-sonnet-4.6`):
- `anthropic/claude-sonnet-4.6`
- `google/gemini-3.5-flash-lite`
- `anthropic/claude-haiku-4.5`
- `meta-llama/llama-3.1-405b-instruct`

Note: OpenRouter normalizes parameters (e.g. `max_tokens`) across all models, so VAF's
OpenAI reasoning-model gating is intentionally applied only to the direct OpenAI provider.

**Get API Key:** https://openrouter.ai/keys

## Example Workflows

### 1. High-Quality Research with Budget Optimization

**Setup:**
- Main Agent: Claude 3.5 Sonnet (API) - Best reasoning
- Sub-Agents: Local Model - Free, handle simple tasks

**Use Case:** Research reports where main analysis needs high quality, but file processing can use local model.

### 2. Code Generation with Privacy

**Setup:**
- Main Agent: Local Model - Keep prompts private
- Sub-Agents: GPT-4 (API) - Generate code in isolated sub-agents

**Use Case:** Sensitive project with public code generation needs.

### 3. All-API Setup

**Setup:**
- Main Agent: OpenRouter (multi-model access)
- Sub-Agents: DeepSeek (cheap, fast)
- Local Server: Disabled (`auto_start_local_server: false`)

**Use Case:** Cloud/server deployment, no local GPU.

## Troubleshooting

### Test API Connection

```python
from vaf.core.api_backend import APIBackendManager

# One short request with the stored key: did the provider answer?
result = APIBackendManager.test_connection("anthropic")
print(f"Connection test: {'✓ Success' if result else '✗ Failed'}")

# Why not: "rejected" (the key), "forbidden" (a 403 that names no model), "no_credit",
# "rate_limited", "unknown_model", "unreachable", "failed" or "no_backend" (nothing was
# asked: no key stored, or a proxy address the client cannot use); "ok" when it answered. A second
# argument names the model to ask, else the configured one; a third is the key to ask with, else
# the stored one, and is stored nowhere.
print(APIBackendManager.check_connection("anthropic"))
```

Only `rejected` says something about the key. The request asks for five tokens, so a reasoning
model may answer it with nothing at all; that is `ok`.

### Check Current Provider

```python
from vaf.core.config import Config

from vaf.core.config import subagent_provider_override

print(f"Provider: {Config.get('provider')}")
# Not `Config.get('subagent_provider')`: that key is half of a pair and says
# nothing on its own. The resolver applies the gate and answers None when
# sub-agents inherit the main provider.
print(f"Sub-Agent Provider: {subagent_provider_override() or Config.get('provider')}")
```

### Reset to Local

```python
from vaf.core.config import Config

Config.set("provider", "local")
Config.set("auto_start_local_server", True)
```

## Performance Tips

1. **Use streaming** - Faster perceived response time
2. **Choose right model** - Balance cost vs. quality
3. **Local for iteration** - Develop with local, deploy with API
4. **Sub-agent optimization** - Use cheaper models for simple tasks
5. **Monitor token usage** - APIs charge per token

## Next Steps

- Configure your first API provider in Settings
- Test with a simple query
- Experiment with sub-agent provider separation
- Monitor costs and optimize model selection

For more help, see:

## Network API Endpoints

These endpoints support the Local Network Hosting feature.

### 1. Get Access URL
**GET** `/api/network/access-url`

Returns the URL other devices on the LAN should use. The port is the integrated HTTPS proxy's effective bound port - 443 when bindable, otherwise 8443 after the automatic cross-platform fallback (Linux/macOS/Windows); the response always uses `https` (server mode is always TLS). `backend_port` is informational - the FastAPI backend binds `127.0.0.1` and is not reachable from the LAN.

**Response (TLS on):**
```json
{
  "host": "192.168.1.50",
  "port": 8443,
  "backend_port": 8001,
  "ports": { "access": 8443, "backend": 8001 },
  "url": "https://192.168.1.50:8443"
}
```

### 2. Get Active Connections
**GET** `/api/network/connections`

Returns a list of currently connected devices for the Network Topology map.

**Response:**
```json
[
  {
    "id": "ws_123456",
    "type": "websocket",
    "ip": "192.168.1.102",
    "device_type": "mobile",
    "username": "Guest (Connecting...)",
    "connected_at": 1700000000.0
  }
]
```

### 3. Get Network Status
**GET** `/api/network/status`

Returns the real runtime state of LAN hosting - whether the integrated HTTPS proxy actually bound and on which port (after any 443->8443 fallback), the resulting LAN URL, and the last bind error if it failed. The Local Network status dot in the UI reads this.

**Response:**
```json
{
  "enabled": true,
  "tls": true,
  "host": "192.168.1.50",
  "configured_https_port": 443,
  "effective_https_port": 8443,
  "proxy_bound": true,
  "error": null,
  "url": "https://192.168.1.50:8443"
}
```

`effective_https_port` is the port the proxy actually bound; `proxy_bound`/`error` report whether binding succeeded (e.g. `error` is set with `proxy_bound: false` when the port is taken or blocked).

### 4. Get WebSocket Config
**GET** `/api/network/ws-config`

Tells the caller which WebSocket transport to use; the answer differs per client so the same frontend build works on the desktop and over the LAN. Three branches:

- TLS off -> `{ "useWss": false, "port": 8001 }` (plain backend port).
- TLS on, request carries `X-Forwarded-Proto: https` (a LAN client behind the proxy) -> `{ "useWss": true, "port": <effective proxy port> }`.
- TLS on, no such header (the local desktop on `http://127.0.0.1:8005`) -> `{ "useWss": false, "port": 8005 }` - the internal plain channel, since the desktop's QtWebEngine rejects the proxy's self-signed certificate.
