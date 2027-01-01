# Configuration Reference

Authoritative reference for VAF's configuration keys. The single source of truth is the
`DEFAULTS` dict in [vaf/core/config.py](../../vaf/core/config.py); this page organizes those
keys by area. Defaults shown here match `Config.DEFAULTS` (402 keys).

Who may write a key through a settings save (`PATCH /api/config`, the WebSocket
`save_config`): there is one `config.json`, so every key on this page holds for the whole
installation and only an admin's save changes it, whether its row says "Admin-only" or not. A
key outside `DEFAULTS` is no exception (measured before the rule: a non-admin save of
`vaf_home` moved the TLS directory into their own folder, where the tray then wrote the server
key and the CA key). From an ordinary account's save two things are stored, both that
account's own: `tts_auto_speak` (into `tts_auto_speak_by_scope`) and its channel switches (into
`connection_enabled_by_scope`). The rest is left out, and the save still answers success
(`Config.split_connection_toggles`). The
route-owned keys (`Config.ROUTE_OWNED_KEYS`: the profile, the
engine, the own certificate pair, `server_mode`, the machine owner's identity (`local_admin_scope_id`,
`local_admin_username`, `local_admin_former`) and the per-account cloud, mail and GitHub lists) leave every
save, for every caller; only their own lane writes them. A save that is not a JSON object, that
nests deeper than `Config.MAX_SAVE_DEPTH` (64 levels), that is larger than
`Config.MAX_SAVE_BYTES` (4 MB as UTF-8 JSON, a hundred times a real config; an ordinary account's
at most 512 KB, `Config.MAX_MEMBER_SAVE_BYTES`) or that holds text
UTF-8 cannot encode is refused on both lanes, for an admin too (`Config.require_save_body`); a
value stored deeper or larger before that bound existed stays until it is replaced, by a save for a key the Settings page writes and by
editing `config.json` while VAF is stopped for a route-owned key. A page sends its whole copy with
every save, so such a value in a key it only carries along has every page save refused: remove that
one in `config.json` too, while VAF is stopped (see "Config: global vs
user-scoped" in [USER_ISOLATION.md](../security/USER_ISOLATION.md)). Inside the messenger blocks, the
sub-keys only their routes and bridges write (`Config.ROUTE_OWNED_SUBKEYS`) are put back to
their stored value on every save, and one the store does not hold is not created, because a
page loaded before a route ran sends its old copy of the whole block: `telegram_config`
`whitelist`, `relay_whitelist`, `bot_username` and `chat_activity`; `whatsapp_config`
`whitelist`, `lid_to_e164`, `lid_to_e164_by_scope`, `lid_learned_by_scope`, `owner_control_by_scope` and `chat_activity`; `discord_config`
`chat_activity`; `veyllo_app_config` `relay_enabled` and `relay_instance_id`.

Both lanes run one function, `Config.apply_settings_save`, which holds the configuration lock from
its load to its write, so a change another part of VAF makes meanwhile is kept. While nothing is
stored for Telegram or Discord (never set up, or disconnected), a save stores their block only with
a bot token: one in the same save, or one the key ring still holds. A block without one is the copy
of a page loaded before a disconnect; it is left out, the rest of the save is stored, and the save
answers success. In [server mode](SERVER_MODE.md#locked-settings) a save leaves the three locked
keys as they are.

## How configuration is set

There are two ways to supply configuration, and they compose:

1. **On disk** - `~/.vaf/config.json` (in Docker: the `VAF-Config` volume). Written by the
   setup wizard, the Settings UI, and the CLI. Loaded by `Config.load()`.
2. **Programmatically** - when embedding VAF as a library:

   ```python
   from vaf import Agent
   agent = Agent(config={"provider": "openai", "api_key_openai": "sk-..."})
   ```

   The dict is merged on top of the on-disk config for that `Agent` instance only; nothing
   is written to `~/.vaf/config.json`. See [EMBEDDING.md](../EMBEDDING.md).

> **API keys - where they live.** They are no longer written to `config.json` at all: a key
> set through the product goes into the same envelope-encrypted store that already holds mail,
> GitHub and cloud credentials. `config.json` is still READ for `api_key_*`, because installs
> that predate the move still carry a Base64 value there, and such a key is migrated into the
> store the first time it is used, and the plaintext entry is blanked once the store reads the
> value back. Be precise about what the encryption buys: the master key that opens the store is
> the OS keyring on Windows and an owner-only file (`secure_store.kek`, mode 0600) on
> Linux and macOS - `secure_store_kek_backend` overrides that per install, and the split
> exists because `chmod` cannot restrict read access on Windows at all. So it protects against a copied directory, a config
> backup, a support archive and other local accounts, and against a stolen disk only as far as
> the disk encryption underneath reaches.
>
> Two consequences worth knowing. `GET /api/config` therefore answers `api_key_<provider>`
> with the empty default even when a key is configured; `GET /api/config/api-keys` reports
> which providers have one, as booleans, and never returns a value. And **a blank value never
> deletes**: it means "not re-sent", which is what keeps a partially filled form from wiping a
> key. Removing one is an explicit call, `DELETE /api/config/api-keys/{provider}`.
>
> When you pass an `api_key_*` **programmatically** via `Agent(config={...})`, give the **raw**
> key (`"sk-..."`). It is used as-is, never decoded, never stored, and takes precedence over
> both locations above.

The keys in the "Essential for embedding" section below are the ones most embedders
need; everything else has a sensible default.

---

## Essential for embedding

| Key | Default | Meaning |
|-----|---------|---------|
| `provider` | `"local"` | LLM provider: `local`, `veyllo`, `openai`, `anthropic`, `deepseek`, `google`, `openrouter`. |
| `model` | `"auto"` | Local GGUF model. `"auto"` = VRAM-adaptive default, or set `"repo/file.gguf"`. Ignored for API providers. |
| `api_key_<provider>` | `""` | API key for the chosen provider (e.g. `api_key_openai`). Raw when set programmatically; kept in the encrypted store, not in this file (see the note above). |
| `api_model_<provider>` | per provider (see below) | Model name for the API provider (e.g. `api_model_openai`). |
| `n_ctx` | `32768` | Context window in tokens. Values below 32768 are clamped up to it. Also the vLLM engine's `--max-model-len`, clamped to the model's maximum ([VLLM_ENGINE.md](../llm/VLLM_ENGINE.md)). |
| `temperature` | `0.7` | Sampling temperature (API + local). |
| `gpu_layers` | `-1` | Local model GPU offload layers. `-1` = all; `0` = CPU only. |
| `auto_start_local_server` | `True` | Start the local engine's server (llama.cpp or vLLM) automatically. Set `False` when using only an API provider. |
| `router_max_tools` | `12` | Max tools the router and the per-turn riders hand the model per turn; `list_tools` and `search_tools` come on top of it (suggested 1–100, not clamped). Lower = faster inference. |

Default API models (from `Config.PROVIDER_MODELS`, derived from the model catalog
`vaf/core/model_catalog.py`; CI-guarded by `tests/test_model_catalog.py`):

| Provider | `api_model_*` default |
|----------|-----------------------|
| veyllo | `veyllo-chat` |
| openai | `gpt-5.6-terra` |
| anthropic | `claude-sonnet-4-6` |
| deepseek | `deepseek-flash` |
| google | `gemini-3.5-flash-lite` |
| openrouter | `anthropic/claude-sonnet-4.6` |

A saved model id that its provider has retired is moved to the catalog's successor
when the config loads, and written back: at once for an id already shut down
(`gemini-2.5-flash`, `gpt-4-turbo`, `deepseek-chat`), on the shutdown day for one
that still answers (`gpt-4o` moves to `gpt-5.6-terra` on 2027-01-14). This covers
every `api_model_*` key plus `subagent_model`, `thinking_model`, `vision_model`,
`browser_agent_model`, `voice_agent_model` and `failover_backup_model`, and only for
an id of the provider the key is saved for (`api_model_<provider>`, or the lane's own
`*_provider` key, where `""` or `"inherit"` means the main `provider`); a local model
name is never touched. After the migration, the load runs a second repair: a
`subagent_model` or `browser_agent_model` that is not one of its lane's provider's
models is reset to empty and written back (see their rows).

Minimal API-provider embedding example:

```python
from vaf import Agent
agent = Agent(config={
    "provider": "openai",
    "api_key_openai": "sk-...",      # raw key
    "api_model_openai": "gpt-5.6-luna",
})
print(agent.run("In one sentence, what is Python?"))
```

---

## Providers & models

| Key | Default | Meaning |
|-----|---------|---------|
| `api_key_veyllo` | `""` | API key for the first-party Veyllo API. |
| `veyllo_base_url` | `"https://api.veyllo.app/v1"` | Veyllo API base URL (OpenAI-compatible wire protocol); override for staging or self-host. Admin-only: every Veyllo request carries the instance's Veyllo key to this address. No Settings screen shows it; check it in `config.json` (default `https://api.veyllo.app/v1`). |
| `vision_mode` | `"description_tool"` | How attached images reach the model. `description_tool` (default): the main model is text-only - an image is run once through the vision backend to a base description that is injected as text, and the model calls the `analyze_image` tool to inspect it on demand (token-efficient; works even with a non-vision main provider). `inline_multimodal`: legacy - send the raw image straight to a multimodal main model. See the vision section in [API_INTEGRATION.md](../llm/API_INTEGRATION.md). Admin-only: `inline_multimodal` sends every account's raw images to the main model. |
| `vision_description_max_tokens` | `1024` | Output bound for the one-time base description and for each `analyze_image` call. Admin-only: the output bound is spend on the instance's API key. |
| `vision_provider` | `""` | Provider used for vision - the base description and `analyze_image`, plus every other lane that turns an image into text: PDF OCR, the Image Viewer, and the browser agent's page descriptions and CAPTCHA reads. Empty = use the main provider if it is vision-capable, else none. Set an API id (e.g. `google`) to use a different provider for seeing, or `local`: the llama server launches with the model's mmproj projector and sees images itself (no cloud). Empty follows the main provider without falling back to any other vendor (DeepSeek main: no vision until one is chosen here); resolved in `vaf/core/model_roles.py`, which `vaf providers` and the settings overview read. Admin-only: it decides what runs on the instance's API key, for every account. |
| `vision_model` | `""` | Model for the vision provider; empty = that provider's default. Unused for `local` (the loaded GGUF sees). Admin-only: it decides what runs on the instance's API key, for every account. |
| `vision_local_mmproj` | `""` | Local vision projector ref `owner/repo/file.gguf` (admin-only: server launch argument). Empty = derived from the model's known repo (`mmproj-F16.gguf`, e.g. from `unsloth/Qwen3.5-4B-GGUF`). |
| `browser_agent_provider` | `""` | LLM lane for `browser_agent` runs (vision_provider pattern). Empty (or `inherit`) = ride the main provider. Any API provider id = browser runs use that provider regardless of the chat model - the browser loop needs strict structured output and gains more from native vision than chat does. A lane model that accepts images gets screenshots on demand (`use_vision` auto) plus an unrequested one whenever a run stalls; a text-only one degrades gracefully to descriptions from whatever vision backend resolves, or to DOM-only. Empty follows the main provider; resolved in `vaf/core/model_roles.py`. Admin-only: it decides what runs on the instance's API key, for every account. |
| `browser_agent_model` | `""` | Model for the browser lane; empty = that provider's default chain. Read with or without `browser_agent_provider`: alone (or with `inherit`) it overrides the model on the main provider. A value that is not one of its lane's provider's models (after a switch of `provider` or of `browser_agent_provider`) is reset to empty when the config is saved or loaded (`config.foreign_lane_models`), so the warning does not repeat. Admin-only, same reason. |
| `voice_agent_provider` | `""` | LLM lane for the live-call voice agent (admin-only: it decides whose API quota every call uses). Empty = ride the main provider (local main = time-share the one llama server). `local` = a dedicated local voice GGUF: the ONE server swaps models (voice model during the call, main model while a delegated task runs) - never two servers. Any API provider id = the call runs on that API regardless of the main provider. Empty follows the main provider; resolved in `vaf/core/model_roles.py`. |
| `voice_agent_model` | `""` | For `local`: a downloaded model filename from `models/`, picked in Settings > Voice (empty = the recommended default in `voice_model.py`, Gemma 4 E4B, fetched on selection). A full GGUF ref `owner/repo/file.gguf` is still accepted (back-compat). Not used under the vLLM engine (`local_engine = vllm`): there a local call rides the running vLLM model, and with an API main provider a local voice lane is not supported ([VLLM_ENGINE.md](../llm/VLLM_ENGINE.md)). For an API provider: model name (empty = provider default). |
| `vision_image_max_edge` | `2000` | Downscale an image before send if its longest edge exceeds this (px); prevents provider 500s on full-res photos and cuts tokens. Smaller images are sent unchanged. Admin-only: it decides what each image costs in input tokens. |
| `vision_image_jpeg_quality` | `85` | Re-encode quality (1–95) used when an image is downscaled. Admin-only, same reason. |
| `api_retry_attempts` | `2` | VAF-level retries on a transient error at request initiation - **HTTP 429 (rate limit)**, 5xx, timeout or connection drop - for **all** providers (atop each SDK's own retries, except for `veyllo`, whose SDK client runs without them; only before any token is streamed, so output is never duplicated). Admin-only. |
| `api_retry_after_max` | `30` | Cap (s) on a honored `Retry-After` header from a 429, so a large/hostile value cannot stall a worker. Admin-only. Not applied to a provider that publishes its request limits (`veyllo`): its `retry-after` is honoured exactly by the request gate (at most 600 s), and `api_rate_limit_wait_max` bounds the wait instead. |
| `api_rate_limit_wait_max` | `60` | Admin-only. Total wall-clock (s) a rate-limited call (429) may spend waiting and retrying before the error surfaces; `0` disables 429 retries. Deliberately a TIME budget, distinct from `api_retry_attempts` (which counts 5xx/timeout retries): a per-org token window drains on its own schedule, and the provider names the wait itself (`Retry-After` header, or "Please try again in 186ms" in the body) - counting attempts against that is how a live turn died after 3s of patience against a request that asked for 186ms. Both the SDK lane and the coder's raw-HTTP lane honor it. For `veyllo` it also bounds the request gate's hold (nothing is sent while the key's window is closed): a hold longer than what is left of it fails the call at once without sending, and the SDK's own retries are off, so this is the whole wait. For the other providers the SDK's own retries come on top of it (measured: up to 2 more requests per attempt, honouring `retry-after` up to 60 s). |
| `api_timeout_connect` | `20.0` | OpenAI-compatible client connect timeout (s), the coder's own requests included. Admin-only: one client for every account's API calls. |
| `api_timeout_write` | `120.0` | Request-upload (body) timeout (s) - bounds large image uploads. Admin-only. |
| `api_timeout_read` | `600.0` | Read timeout (s); kept generous so long reasoning streams are not cut off. Admin-only: a bound of a second cuts every reasoning stream, an hour holds a worker per hung call. |
| `api_timeout_pool` | `20.0` | Connection-pool acquire timeout (s). Admin-only. |
| `anthropic_prompt_cache` | `True` | Anthropic only: send the system prompt as a `cache_control: ephemeral` block so the stable prefix is cached across multi-turn / tool loops (cost saver). Read with an inline default, not part of `DEFAULTS`. Admin-only, because it decides what every request on the instance sends and therefore what everyone's input tokens cost. See [API_INTEGRATION.md](../llm/API_INTEGRATION.md). |
| `anthropic_thinking` | `True` | Anthropic only: adaptive (extended) thinking on supported models (reasoning streams wrapped in `<think>` tags); ignored on models without thinking support. Read with an inline default, not part of `DEFAULTS`. Admin-only: thinking tokens are billed, so this is instance spend. |
| `google_thinking` | `True` | Google only: surface model reasoning on thinking-capable Gemini models, wrapped in `<think>` tags like DeepSeek. Read with an inline default, not part of `DEFAULTS`. Admin-only, for the same reason as `anthropic_thinking`. |
| `deepseek_reasoning_effort` | `""` | DeepSeek only: the thinking effort, sent as `reasoning_effort` on every DeepSeek call (chat, sub-agents, the Thinker, the browser agent, the voice call, a failover backup, the coder): `low`, `high` or `max`. Empty sends nothing, so DeepSeek's own default (`high`) applies. Any other value is refused by `vaf models config` (exit 2, naming the accepted values), with the check the backend uses (`check_deepseek_reasoning_effort` in `vaf/core/api_backend.py`), because the API answers it with a 422 on every call (measured 2026-11-06). One that reaches the file another way is not sent - a hand edit, or an admin's raw `PATCH /api/config` or WebSocket `save_config`, which store what they are sent and check no value of any key: the backend logs one warning per process, and Settings shows it with an amber note that it is ignored, until a level is chosen. Settings: AI & Model, **DeepSeek thinking effort**, shown while a DeepSeek key is set or any job names DeepSeek. Honoured from an embedder's `config=`. Read with an inline default, not part of `DEFAULTS`. Admin-only, for the same reason as `anthropic_thinking`. |
| `local_api_url` | `""` | OpenAI-compatible endpoint for the API-backend consumers of provider `local` (browser agent, local vision, cloud-to-local failover), e.g. an Ollama or vLLM URL of a server VAF does not manage. Empty = VAF's own local server (llama.cpp or the managed vLLM, `local_engine`). Does NOT redirect the main chat loop (see [EMBEDDING.md](../EMBEDDING.md)). Read with an inline default, not part of `DEFAULTS`. Admin-only: it decides where those lanes send their prompts, which is an egress decision, not a preference. |
| `subagent_provider` | `"inherit"` | Provider for sub-agents; `inherit` = same as main. Half of a PAIR: read it with `config.subagent_provider_override()` and write it with `config.set_subagent_provider()`, never alone. Set without the gate below it is silently inert. |
| `subagent_use_separate_provider` | `False` | The gate on `subagent_provider`. Written by `set_subagent_provider()`, and derived by the web and REST saves (`config.pair_subagent_provider`) whenever the name or the gate in the payload differs from the stored value: a new name sets it to "the name is not `inherit`". An unchanged inert name stays inert. Nothing else should touch it. |
| `subagent_model` | `""` | Model for tools/workflows (hybrid mode); empty = same as main chat. Read only through `config.subagent_model_for(provider)`: a model of another provider than the sub-agent lane's (`subagent_provider` when its gate is on, else `provider`) is ignored as if empty, with one warning per process; `deepseek-auto` also means same as main chat. A value that is not one of its lane's provider's models (after a switch of `provider` or of the sub-agent provider) is reset to empty when the config is saved or loaded (`config.foreign_lane_models`), so the warning does not repeat. |
| `subagent_concurrent_chat_enabled` | `True` | Kill-switch for chat-while-a-sub-agent-runs (the SUB-AGENT ACTIVE prompt block). Renders only in API mode regardless (code gate on the main provider + an initialized API backend). Admin-only. |

## Failover & resilience

Automatic provider failover: if the primary provider is unreachable or errors out **before the first token**, the request is retried down a chain of fallback providers. Once a real token has streamed, no switch happens (it would duplicate output). Off by default - behaviour is unchanged unless `failover_level` is set. Configured in the UI under Settings → Advanced → Failover. All keys are admin-only.

A link that fails for an outage reason is then remembered as dead for `failover_recheck_after_s` and **skipped** rather than waited for again on every request; when that window passes it is simply a candidate again, so the next ordinary request is the probe. Nothing pings the provider in the background: a liveness ping would cost a real completion (`test_connection`) or could not tell "down" from "no discovery endpoint" (`list_models`), and it would have to run in every process rather than only where a scheduler happens to live. The state is per `APIBackendManager`, so it is shared by everything one agent does and is not carried across a restart.

| Key | Default | Description |
|-----|---------|-------------|
| `failover_level` | `"off"` | Resilience level: `off` (primary only), `basic` (→ local model), `balanced` (→ backup API → local), `maximum` (full chain, more aggressive triggers). |
| `failover_backup_provider` | `""` | Provider id used as the backup API link (e.g. `anthropic`, `openai`). Empty = no backup-API link. Skipped automatically if its API key is missing. |
| `failover_backup_model` | `""` | Model for the backup link; empty = that provider's default. |
| `failover_local_model` | `""` | GGUF filename for the local link; empty = auto. |
| `failover_timeout_s` | `30` | First-token deadline (s) before failing over to the next link; `0` = no extra deadline (rely on the provider's own timeout). |
| `failover_triggers` | `[]` | Subset of `["timeout","rate_limit","server_error"]` that may trigger a switch; empty = any error. Connection/unknown errors always switch. |
| `failover_return_to_primary` | `True` | After a fallback, prefer the primary again on the next request; when off, stay on the working link until it also fails **or until an earlier link's `failover_recheck_after_s` window has passed**. With the re-check disabled (`0`) the off position pins the working link permanently, as it did before that key existed. |
| `failover_recheck_after_s` | `300` | Seconds a link that just failed is skipped for, instead of being waited for again on every request; the first request after the window is the re-check, and a failed re-check re-arms it. `0` = never skip (every request pays the failed link again, the behaviour before this key). A 4xx never arms it (that is the request, not the provider), and nothing is skipped while the outbound history carries provider-bound `tool_call` ids or when every link in the chain is cooling down. |

## Local generation (llama-server)

These are sent only on the local path; cloud APIs ignore them.

| Key | Default | Meaning |
|-----|---------|---------|
| `auto_install_gpu` | `True` | On NVIDIA without CUDA, auto-install a CUDA build (no prompt). `False` = stay on CPU. Admin-only: it decides which packages the machine installs. |
| `n_parallel` | `0` | Parallel decode slots. `0` = auto by VRAM. |
| `llama_cache_ram` | `4096` | Prompt-cache size (MB). `0` = off, `-1` = auto. |
| `repeat_penalty` | `1.1` | Repetition penalty (anti-loop). |
| `top_p` | `0.95` | Nucleus sampling. |
| `top_k` | `40` | Top-k sampling. |
| `max_generation_tokens` | `10000` | Per-call output cap on local generation. |
| `api_max_response_tokens` | `16384` | Per-call output cap on the API lanes, and the in-process local lane reads `max_generation_tokens` beside it. Admin-only: how long one reply may be is measured in tokens the instance pays for. A reasoning model spends this budget on thinking before it writes a word, so a figure sized for an answer cuts the answer off. A provider that refuses the value is retried once at 8192 and the lower figure is remembered for the process, so raising this cannot break a model whose own ceiling is lower. |
| `model_unload_idle_minutes` | `30` | Unload the local model after this idle time. |
| `parallel_main_workers` | `1` | Concurrent main-agent workers (admin-only). `1` = serialized (default). When > 1, the effective count is clamped per provider (see the two keys below) and turns from different SESSIONS run concurrently while turns within one session stay serialized. The serialization keys on the session id, not the user, so one person's web and messaging sessions can run at the same time; the ORDER keys on the person (the next turn goes to whoever was served least recently). Pair with `queue_policy: weighted_fair` for lane fairness. |
| `max_parallel_api_workers` | `5` | Effective worker cap for API providers (admin-only). |
| `max_parallel_local_workers` | `2` | Effective worker cap for `provider=local` (admin-only); also clamped to the llama-server `--parallel` slots (`n_parallel`) to avoid VRAM exhaustion. |

## Local engine (llama.cpp or vLLM)

Which engine runs the local model; switched with `vaf engine`, in Settings > AI & Model or in
the full-screen TUI, all through `local_engine.apply`, never by a Settings save: both save
lanes drop `local_engine` and every `vllm_` key (`Config.ROUTE_OWNED_KEYS`), and
`vaf models config` refuses `local_engine` and `vllm_model`. See
[VLLM_ENGINE.md](../llm/VLLM_ENGINE.md).

| Key | Default | Meaning |
|-----|---------|---------|
| `local_engine` | `"llama"` | Engine for `provider = local`: `llama` (llama.cpp with a GGUF from `models/`) or `vllm` (the VAF-managed vLLM with a Hugging Face model, installed with `vaf engine vllm`). Compared after trimming and ignoring case; anything else means `llama`. Changed by `vaf engine` or Settings > AI & Model (`local_engine.apply`), never by a Settings save. Admin-only. |
| `vllm_model` | `"auto"` | Hugging Face repo id (`owner/name`) the vLLM engine runs; `auto` = by the GPU's total memory (`Qwen/Qwen3-4B-AWQ` below 11.5 GB, `Qwen/Qwen3-8B-AWQ` from there up). Changed by `vaf engine vllm --model` or the vLLM model picker in Settings (`local_engine.apply`), never by a Settings save. Admin-only. |
| `vllm_tool_call_parser` | `""` | vLLM `--tool-call-parser`; empty = derived from the model family (Qwen and Hermes `hermes`, Mistral `mistral`, gpt-oss `openai`). A family VAF does not know needs it set, or the start is refused. Admin-only. |
| `vllm_reasoning_parser` | `""` | vLLM `--reasoning-parser`; empty = derived from the model family (Qwen3 `qwen3`, QwQ `deepseek_r1`), `none` = off. Admin-only. |
| `vllm_gpu_memory_utilization` | `0` | Share of the GPU's memory vLLM preallocates at launch (0 to 1); `0` = automatic: computed at each launch from the free memory, (free - 512 MiB) / total within 0.50..0.92, at most (total - 3328 MiB) / total when the GPU drives a display or that cannot be read (the desktop reserve, `vllm_server.DESKTOP_RESERVE_MB`), floored to 0.01. A value set by hand is never capped by the reserve. Set through the switch, which fits and test-starts the new share before it writes the key: the GPU memory slider in Settings > AI & Model (0.30 to 0.95), `vaf engine vllm --gpu-share <0.30..0.95\|auto>` and the full-screen TUI's GPU memory row; the Settings save lanes drop it like every `vllm_` key. `vaf models config` still writes it (any 0 to 1; the start's fit checks it). A running desktop tray restarts vLLM for a change. Admin-only. |

## Tool router & agent guardrails

| Key | Default | Meaning |
|-----|---------|---------|
| `action_tag_enabled` | `False` | The `<Action>` declaration tag. Off by default (small models stall on it). |
| `model_health_guard_enabled` | `True` | Per-chat stuck-model score (`vaf/core/model_health.py`): a turn whose model announces work and calls nothing is re-run once with a tool call of the routed task tools forced where the provider allows it (only tools that already run without asking: the sandbox (its network reaches the internet and the local network), the person's own files (and the shared folder of rooms they joined), web search and fetch; never one that needs an OK, sends a message, is a delete tool or acts in a room's conversation; a project environment's folder is the person's real one, so what the sandbox removes there is gone), and a chat that stays stuck gets an honest note in its language. Only the user's own turns are scored, and a question is never re-run. Admin-only: one config file serves every account, and the guard changes what the agent sends to the provider. |
| `empty_response_retry_enabled` | `False` | Local empty-response snapshot+retry. Off (noisy). |
| `plan_gate_enabled` | `True` | Block state-changing tools until a plan exists in working memory. Admin-only: a guardrail the Security dashboard reports, read for every account's turns. |
| `plan_gate_max_blocks` | `3` | Blocks before proceeding without a plan. Admin-only, with `plan_gate_enabled`. |
| `plan_step_reminder_enabled` | `True` | Surface the current plan step each turn. |
| `plan_without_tasks_reminder_enabled` | `True` | Nudge to break a plan into tracked tasks. |
| `plan_drift_nudge_enabled` | `True` | Soft hint when a later task is marked done before an earlier one. |
| `anti_spin_enabled` | `True` | Stop repeated bookkeeping-tool churn without real work. |
| `anti_spin_max_planning_calls` | `4` | Consecutive plan/intent calls before nudging. |
| `room_unattended_report_enabled` | `True` | Admin-only: a notice its own subject can switch off is not a notice. Tell the owner when an A2A room keeps running without them. |
| `room_unattended_report_every_turns` | `20` | Admin-only. Room-driven turns for ONE room without a message from a real person between notices to the owner (20, 40, 60, ...). The work is never stopped: halting unattended but legitimate work only moves the damage, and the hard ceiling is `spend_budget_usd_per_day`. A timer or an automation does not count as the person being back. |
| `a2a_room_ping_minutes` | `60` | Admin-only. A room checks in on a member that has neither read nor written in it for this long; `0` turns it off. Addressed to that ONE peer, so a check-in never wakes the whole room, and the text is shaped by that peer's role - what a leader is told differs from what an idle worker is told. It is an invitation and never an order: a room is input, not authority, and saying nothing is a valid answer. The timer runs on the machine that HOLDS the room. |
| `a2a_room_invite_directory` | `True` | Admin-only. Whether every signed-in account may see the NAMES of the other accounts in a room's invite picker (names only, never email or role). `False` keeps the picker for admins; anybody else invites by typing the exact account name. A directory of who has an account on this machine is the operator's call. |
| `nonprogress_max_turns` | `6` | Consecutive read-only/verify-only tool turns (`list_*`/`read_*`/`get_*`, `list_automations`, …; not `web_search`/`memory_search`) before a nudge then a forced text answer. Catches a "verify forever" loop; any mutating/producing tool resets it. |
| `chat_step_wall_clock_seconds` | `3600` | Main-loop wall-clock **backstop** (1h): a single user turn can never grind past this (checked at each tool-turn boundary), independent of tool count or provider speed. Deliberately generous - never aborts legitimate long work; the no-progress guard + per-tool timeouts stop the common case far earlier. The 75-turn cap is a secondary guard. Admin-only: a run-time bound of every account's work. |
| `max_tool_turns_per_step` | `75` | Admin-only. Hard stop: tool turns one user turn may use before the loop protection ends it. The soft goal-reminder keeps its distance below the cap (min(50, cap-3), so 50 at the default). Clamped to at least 5. |
| `tool_loop_unlimited` | `False` | Admin-only. Disables the hard stop AND the wall-clock backstop entirely; the spend budget (`spend_budget_usd_per_day`) still applies. The soft goal-reminder still fires, worded without a hard-stop promise. |
| `workflow_generation_timeout_seconds` | `30` | create_automation: time-bound the inline LLM workflow pre-generation (fast-fail to robust prompt-based execution). Admin-only: a run-time bound of every account's work. |
| `result_grounding_enabled` | `True` | Send back a reply that claims a tool outcome the turn's results don't support. The reply is kept on screen (erased only when it is not an answer) and the correction is appended below it. |
| `result_grounding_max_retries` | `2` | Unsupported verdicts per reply chain before the fixed note: verdicts 1 to N-1 send the reply back for a correction, verdict N (or the first one when the value is 0 or less) gets no further model call and a fixed line below the reply saying the claim is not backed by the tool results. A verdict that cannot name the claim never counts as one. |
| `outward_send_hold` | `True` | An outward message the agent prepares on the person's own web chat turn waits for them: a mail is parked as a draft, a WhatsApp message with an explicit number as a parked call, both shown as a card to send, edit or discard, and the chat turn ends at the draft. Only calls that can reach somebody else are held, and only on the web chat and in a request of the Veyllo App's own agent (held there whatever this switch says, and also shown on the asking phone as a confirmation card); automations, workflows, other channel turns and Front Office answers send as before. Admin-only: there is one config file, so switching the hold off is a decision for every account on the machine, and a guard its own subject can disable is not a guard. |
| `team_await_enabled` | `True` | When a reply claims completion while a sub-agent still runs, keep the reply (never erased) and append a "work not finished" note for the next turn. |
| `autocontinue_pending_tasks_enabled` | `True` | Keep working within the turn while tasks remain pending. |
| `autocontinue_question_classifier_enabled` | `True` | LLM check whether a reply is a blocking question before auto-continuing. |
| `automation_run_timeout_seconds` | `600` | Wall-clock bound for a prompt-based automation run. On timeout the runner waits a bounded grace for the abandoned worker to finish (then judges its turn like any other); otherwise one timeout note is delivered with status `error` - never a partial result or a wrapped file - and the run does not count as done. Admin-only: a run-time bound of every account's work. |
| `proactive_reply_mutation_gate_enabled` | `True` | A reply to a background question that is not a clear affirmative cannot mutate stored state or delegate destructive work (confirm-style block). Admin-only: a guardrail the Security dashboard reports, read for every account's turns. |
| `ask_first_drain_gate_enabled` | `True` | While the agent awaits the user's answer to its own question, background drain turns cannot start new write-level tools or delegations. Admin-only: a guardrail the Security dashboard reports, read for every account's turns. |
| `task_overwrite_guard_enabled` | `True` | Confirm before replacing the whole task list while steps are pending. Admin-only: a guardrail read for every account's turns. |
| `task_overwrite_confirm_window_seconds` | `120` | Re-call within this window = confirmed. Admin-only, with `task_overwrite_guard_enabled`. |
| `workflow_identity_injection` | `declared` | Who a workflow's tools think is calling. Seven places construct a `WorkflowEngine`; three always passed an identity (chat user for a temporary workflow, task owner for an automation, the paused record on resume), four passed none - including the main saved-template lane - so a workflow ran as the machine owner whoever started it, and every tool keyed on the caller (memory, messaging, mail, calendar, contacts) followed. `declared` (the default since this release) makes those four pass the real identity and distributes it by each tool's `identity_kwargs`; `legacy` restores the old behaviour, in which the four pass nothing and the rest is distributed by a hardcoded name list. `legacy` and `off` reach only the runs of the machine owner and of administrators: any other account's workflow keeps its identity and its tool list in every mode. Three values and not a boolean on purpose: `off` is not the old state, and the three lanes that always passed one are unaffected either way. **Only `legacy` and `off` count as a rollback** - any other value, including a typo, means `declared`, because "as before" is now the state in which a workflow acts as the machine owner. Switching to `declared` gives 47 further tools an identity they never had in a workflow (files, GitHub, automations, skills, messenger reads) and takes none away; the reach is pinned by `tests/test_workflow_identity_blast_radius.py`. The switch now governs the WHOLE modern step lane: under `declared`, non-spawn steps dispatch through the shared funnel (hard policy, account tool allowlist, embedder authorizer; confirmation gate off); `legacy`/`off` restore the ENTIRE pre-funnel lane - name-list identity AND absence of per-step policy - and the funnel is not even constructed. The saved-template START gate (per-user workflow list) is NOT behind this switch. The legacy lane retires after the funnel lane has survived one released version with the policy stages on and no rollback report. Admin-only: it decides whether the per-step policy applies to a whole class of runs. |
| `workflow_step_validation_enabled` | `True` | LLM check that a workflow step met its goal. |
| `workflow_step_validation_max_retries` | `3` | Retries before accepting the result. |
| `channel_tools_unrestricted` | `True` | Admin-only. When `True`, messaging-channel sessions (Telegram/WhatsApp/Discord) get the same tools as the main agent - `channel_restrictions` and the per-call confirmation gate are lifted. The `admin_only` check and the channel whitelist (`paired_only` by default) still apply, and a tool that needs a person (`dangerous` and restricted on channels: `host_bash`, `python_exec`) stays refused on a channel. It plays no part for the tools kept off chats in the Veyllo App, the account holder's own device: in a turn the person started there, each call of such a tool asks on that device and runs only after a Yes, every time. Nor does it lift anything for a request of the Veyllo App's own agent (`agent_ask`): there the tools kept off chats, the coder, automations (and their notes and to-dos), workflows, skills and identity changes wait for the user's confirmation in the Veyllo App that asked and run only after a Yes there; agent rooms stay refused; and a call that needs a policy confirmation is refused at once. A turn nobody started through the app (a timer, a background command) keeps the rule of every channel. On by default; set to `False` to restrict channel sessions to non-channel-restricted tools. |
| `tool_confirmation_bypass_admins` | `False` | Admin-only. Hands-off mode for the machine owner: an identity that counts as admin skips the per-call confirmation dialog. It skips only the QUESTION - `admin_only`, the account allowlist and an authorizer's explicit `ask()` are decided earlier in the funnel and are untouched - and every bypass emits a `gate_bypassed` event, so hands-off never means unobserved. Off by default. |
| `spend_budget_usd_per_day` | `0` | Admin-only. Daily API spend cap per USER, in USD; `0` (default) means no cap. The estimate is recorded either way in `<data_dir>/spend/<scope>.json`, so an instance can measure before it caps. Prices come from a bundled table; an unrecognised model is deliberately priced at the expensive end, so a cap trips early rather than late, and the day's entry counts how many calls were priced that way. Local models cost nothing here. When the cap is reached the turn ends with a `[LOOP_PROTECTION]` message naming this key. |
| `upload_threat_scan_enabled` | `True` | Every lane that accepts a file from someone else (chat attachments, workspace and room uploads, Telegram/Discord/WhatsApp, mail attachments, cloud downloads, skill imports) hashes the content and checks it against the machine-wide known-bad list. A hit is refused outright and audited as `upload_blocked`. `False` turns the lookup off everywhere at once; the list itself is untouched. See [SECURITY_DASHBOARD.md](../security/SECURITY_DASHBOARD.md). Admin-only: the scan checks every account's uploads. |
| `upload_scan_advisory_enabled` | `True` | The non-binding half: the static scanner's opinion on arriving text (dynamic execution, pipe-to-shell, embedded keys, hidden bidi characters). It NEVER blocks - it raises an `upload_flagged` event and, where the lane has a text channel, appends a note. `False` silences it. Admin-only: the scan checks every account's uploads. |
| `skills_rescan_interval_hours` | `5` | Periodic skill re-scan (post-install tamper detection): every N hours the security scanner re-checks all installed skills on disk, updates their manifest scan blocks, and raises a security event on the Overview dashboard when a skill's risk level worsened. `0` disables. Admin-only: 0 switches the skill threat rescan off for the whole instance. |

## Sub-agents & timeouts

| Key | Default | Meaning |
|-----|---------|---------|
| `sub_agents_in_separate_terminals` | `True` | Run each sub-agent in its own terminal window. Admin-only. |
| `subagent_timeout_enabled` | `True` | Enable sub-agent timeouts. |
| `subagent_timeout_minutes` | `120` | Legacy IPC zombie-cleanup window. |
| `subagent_timeout_seconds` | `300` | Hard cap for a research/coding/document step (declared by those tools as their `budget_seconds`). |
| `workflow_agent_step_timeout_seconds` | `1800` | Worst-case cap for a heavy agent step (coder/research/document) INSIDE a workflow - a floor over the generic cap, which killed a healthy coder mid-run at minute five. Dead children are caught much earlier by heartbeat liveness. Admin-only: a run-time bound of every account's work. |
| `subagent_liveness_timeout_seconds` | `60` | Kill a sub-agent after this long with no heartbeat (primary guard). |
| `tool_timeout_seconds` | `120` | Hard cap for an in-process tool call whose tool declares no budget of its own (`BaseTool.timeout_seconds` / `budget_seconds`). Also the default deadline of one request to a local MCP server (`call_stdio` / `list_server_tools` without `timeout=`), after which its process is stopped and the next call starts a fresh one. Admin-only: a run-time bound of every account's work. |
| `coder_tool_allowlist` | `""` | Admin-only. WHICH tools the coding agent is offered, as a comma-separated list of tool names. Empty = the built-in whitelist in [vaf/core/coder_tools.py](../../vaf/core/coder_tools.py) (`CODER_ALLOWED_TOOLS`): files, code, git, shell, tests and lookups, deliberately without mail, messengers, calendars or contacts. A non-empty value REPLACES that set. The names a run cannot work without (`set_todos`, `write_file`, `read_file`, `edit_file`, `list_files`, `task_done`, `ask_user`, `request_clarification`) are added back regardless, so a typo costs optional tools rather than the coder. Admin-only because it decides what a build step may reach for: with mail or a messenger added, it acts in the outside world under the instance's credentials. |
| `coder_tool_allowlist_extra` | `""` | Admin-only. Tool names ADDED to whichever allow-list is in force, same format. This is the key to reach for when the coder should gain one specific tool; it survives changes to the built-in list. |
| `coder_audit_enabled` | `True` | Admin-only. Code audit inside the coding agent's loop: once the run's tasks are done, the coder commits, reviews its own change with its own model ([CODE_AUDIT.md](../agents/CODE_AUDIT.md)) and works every verified problem as one more task, then commits and reviews again. Off: the run ends after its tasks as before. Admin-only because every round is model calls on the instance's account. |
| `coder_audit_max_rounds` | `50` | Admin-only. The most audit rounds one coder run may take, its own after each commit and the ones the model asks for together. The loop also ends earlier: on a clean round, on an incomplete one (never read as clean, never a reason to change code on half a review), and when every finding a round reports was already given to a fix task (each finding gets one attempt). |
| `librarian_timeout_seconds` | `60` | Hard cap for the filesystem/document agent (its declared `budget_seconds`). |
| `browser_timeout_seconds` | `1800` | Worst-case browser cap (liveness is the real guard); applies where a lane bounds the self-supervised browser anyway, a workflow step. Admin-only: a run-time bound of every account's work. |
| `tool_stop_poll_seconds` | `0.5` | How often the bounded wait checks stop/deadline. |

## Memory & RAG

PostgreSQL (pgvector) + Redis back the memory system; both are optional for embedders.

| Key | Default | Meaning |
|-----|---------|---------|
| `memory_enabled` | `True` | Enable the self-learning RAG memory. |
| `memory_db_url` | `postgresql://vaf:...@localhost:5432/vaf_memory` | Memory DB DSN for per-user data. Default uses the owner role; set it to a non-superuser role (e.g. `vaf_app`) to enforce Row-Level Security on `memories` (see USER_ISOLATION.md). Admin-only and secret: never shown to a non-admin. |
| `memory_db_owner_url` | `""` | Owner/superuser DSN for DDL, migrations and global stats. Empty falls back to `memory_db_url`; set it to the owner role (e.g. `vaf`) when `memory_db_url` is the non-superuser app role. Admin-only and secret (it may carry the superuser's password): never shown to a non-admin, and blanked for an admin. A save that sends it blank keeps the stored value; change or clear it with `vaf secure` or in `config.json`. |
| `memory_db_echo` | `False` | SQLAlchemy echo (debug). Admin-only: the log then holds every memory query, every account's. The bound parameters are hidden (every memory engine sets `hide_parameters`); a value written into the SQL text itself is not. |
| `memory_embedding_model` | `intfloat/multilingual-e5-small` | Embedding model for memory vectors (384-dim, multilingual, ONNX-backed). `all-MiniLM-L6-v2` is the supported English-only alternative. Changing this strands existing vectors in the old model's space; the app start detects the divergence via the per-row `embedding_model` stamp and re-embeds the store in the background (`vaf memory reembed`) before switching queries over. |
| `memory_encryption_key` | `""` | Managed; memory-at-rest encryption key (AES-256-GCM, Base64). Held in the data keyring (`<data_dir>/data_keys.enc`), not in this file: a value left here by an older install is adopted byte-identically on first use and the plaintext entry is then blanked. Minted only when neither the keyring nor a cleanly-parsed config has one; an unreadable config refuses key resolution instead of minting a replacement. Protected (a save that omits it keeps the stored value) and redacted for non-admins. Losing it orphans every encrypted memory - back it up; recovery from a key rotation: `vaf memory rekey`. Admin-only and secret. |
| `memory_auto_capture` | `False` | Auto-store memories from conversation. |
| `memory_auto_connect_threshold` | `0.7` | Similarity to auto-link memories. |
| `memory_chunk_size` | `512` | Chunk size (tokens) for indexing. |
| `memory_chunk_overlap` | `50` | Chunk overlap. |
| `memory_rag_k` | `5` | Top-k memories retrieved per query. Admin-only. |
| `memory_rag_threshold` | `0.3` | Min similarity to include. Admin-only. |
| `memory_rag_refine_query` | `True` | LLM query refinement before search. |
| `context_archive_max_age_days` | `14` | Age sweep for the pre-compression conversation snapshots in `~/.vaf/context_archive` (`0` keeps them forever). Their old cleanup only ran on a clean shutdown, so they accumulated indefinitely. Admin-only: raising it keeps everyone's history on disk longer. |
| `context_compress_tokens` | `45000` | **"Context effort"** in Settings. API providers only: compress the conversation history once it exceeds this token budget, instead of waiting for a share of the model window. An API resends and bills the whole history on every LLM round-trip, so the 128k window is the wrong compression ceiling (a ~65k-token chat fit it forever while every one-line question paid the full ~65k again) - the budget is the price of ONE reply. The effective limit is `min(model window, this budget)`, floored at 8000; local models ignore it (their tokens are free, the window is the limit). `0` restores window-based triggering. The settings surfaces offer fixed rungs from 8000 up to the configured model's real window (`vaf/core/context.py`, `context_effort_steps`), so a 128k model shows seven rungs and a 32 768-token local model four. **Admin-only/global.** |
| `backup_dir` | `""` | Where `vaf backup create` writes its encrypted backups; empty = `<data dir>/backups`. The folder is made owner-only on use, and a folder inside one of VAF's own roots is never taken into the backup it holds. Admin-only: the encrypted copy of everyone's data lands there. See [BACKUP_RESTORE.md](BACKUP_RESTORE.md). |
| `backup_schedule` | `""` | Backups that run by themselves (`vaf/core/backup_schedule.py`): `daily`, `weekly` (on Sunday) or `off`. Empty means never chosen and runs nothing like `off`; `vaf server provision` turns an empty value into `daily`, a chosen `off` stays. Set with `vaf backup schedule`. Admin-only. |
| `backup_time` | `"03:00"` | Time of day (`HH:MM`) of the scheduled backup, in the admin's own timezone. A machine that was off at that time backs up soon after it starts again. Admin-only. |
| `backup_keep_daily` | `7` | Retention after every scheduled backup and in `vaf backup prune`: the newest backup of each of the last N days that have one. Admin-only. |
| `backup_keep_weekly` | `4` | ... of each of the last N ISO weeks. Admin-only. |
| `backup_keep_monthly` | `6` | ... and of each of the last N months (grandfather-father-son). The newest backup always stays, whatever the numbers. Admin-only. |
| `prompt_log_full_enabled` | `False` | Write the ENTIRE assembled system prompt (user profile, retrieved memories, working memory, contacts) into `prompt_*.log`. Debugging only: it is the richest plaintext copy of the user's data on the machine. Admin-only: it writes every account's decrypted memories to disk. |
| `cli_password_gate` | `True` | The interactive terminal (`vaf run`, the TUI), the whole `vaf session`, `inbox`, `outbox`, `secrets`, `ssh`, `ftp` and `env` groups and `vaf users list`, `kept`, `sessions` and `sign-out` ask for the admin password before running. Scripts, `-p`, the tray, the headless runner and automations never do - they run inside the shield. A command the agent started (`host_bash`, `python_exec`) is refused whatever this key says. Verified offline against a hash mirrored into the keyring, so a sleeping database does not lock you out. Admin-only. |
| `secure_store_kek_backend` | `"auto"` | Where the master key that opens the keyring is stored. `auto` picks per platform: the **OS keyring on Windows**, because `chmod` there cannot restrict read access to a key file and the Credential Manager is reachable from the user's Startup-folder autostart; an owner-only **file on Linux and macOS**, because `chmod` is real there and both OS keyrings can lock the app out (Linux: a supervisor-started tray has no session bus; macOS: a Keychain item is bound to the requesting binary, so an interpreter upgrade re-prompts). `file` and `keyring` force one. Reading finds the key wherever an earlier version put it, so changing this never relocates an existing key. Admin-only: it decides where the next master key is placed. |
| `allow_plaintext_at_rest` | `True` | Accept files WITHOUT the encryption header when reading. Needed while a store still holds pre-encryption records; the startup sweep turns it off automatically after a pass that found nothing plain left. Left on forever it is a downgrade path: anyone who can write into the store can replace a record with plaintext and the reader takes it. Admin-only. |
| `context_copy_sweep_done` | `False` | Set by the start-up sweep after its one-time repair of the chats: a chat whose saved context state (the compressed summary, decisions, goal and the files and errors noted) is identical to another chat's loses that entry, the transcript and everything else in the file stay. Earlier versions carried that state from the chat the agent served before into a new chat and saved it there. Stays `False` while a chat could not be rewritten or the file-store key was not available at that start, so the next start tries again. Never needs setting by hand. **Admin-only/global.** |
| `file_encryption_enabled` | `True` | Encrypt the file stores at rest (chats, context archives, handoff bundles, sub-agent queue, working memory) with the machine-held key from the data keyring. It decides what NEW writes look like; whether a file WITHOUT the header is still accepted on read is `allow_plaintext_at_rest` above. Switching this off reopens that tolerance even on a store the sweep has already enforced, because a store that writes plaintext by choice has to be able to read it - so nothing is stranded either way, and files already encrypted keep opening as long as the key is in the keyring. See [ENCRYPTION_AT_REST.md](../security/ENCRYPTION_AT_REST.md). Admin-only: it decides for everyone's chats. |
| `cross_chat_hint_enabled` | `True` | Cross Chat Hint: append pointers from this user's other chats below the retrieved memories. Lexical, reads the session files, needs no database. |
| `cross_chat_hint_k` | `2` | Max cross-chat hints per turn. `0` disables the lane without touching the switch. Admin-only. |
| `cross_chat_hint_min_terms` | `2` | Distinct query terms a chat must match to qualify; a single term that is rare across the scanned chats also qualifies. |
| `cross_chat_hint_min_score` | `0.45` | Min share of the question's informative terms a chat must cover. Raise it if hints feel loosely related, lower it for more recall. |
| `cross_chat_hint_max_age_days` | `30` | Chats not touched within this many days are not scanned. |
| `memory_hybrid_enabled` | `True` | Hybrid vector + lexical retrieval. |
| `memory_hybrid_lexical_k` | `20` | Lexical candidates. |
| `memory_hybrid_lexical_min_score` | `0.05` | Min lexical score. |
| `memory_hybrid_lexical_scan_limit` | `2000` | Lexical scan cap (clamped to 2000). Rows are scanned unordered, so a store larger than this cap gets an arbitrary partial lexical lane; the cap is a per-query decrypt+score cost ceiling. |
| `memory_profile_cache_chars` | `4000` | Admin-only. Ceiling on the `known_facts` block, the retrieved user-profile summary injected into every system prompt of the user's own turns. Measured before it existed: 9,471 characters, more than a third of the whole system message, growing 38% in 20 days with nothing bounding it. Cut at a line boundary and marked as cut, at the writer AND at the reader, so a cache from before the ceiling is bounded on the next turn rather than the next refresh. `0` turns the ceiling off. |
| `memory_hybrid_rrf_k` | `60` | Reciprocal-rank-fusion constant. |
| `memory_compaction_enabled` | `True` | Compact long histories. |
| `memory_compaction_interval` | `15` | Turns between compaction checks. `0`: after every turn. |
| `memory_compaction_max_tokens` | `4000` | Target size of a compaction summary. |
| `resume_compaction_enabled` | `True` | Compact on session resume. |
| `attachment_rag_*` | (12 keys) | Per-attachment RAG: `attachment_rag_enabled` (`True`), `attachment_rag_k` (`4`), `attachment_rag_threshold` (`0.28`), `attachment_rag_ttl_hours` (`24`), plus hierarchical/lexical/size tuning. See config.py. |
| `learn_document_max_pages` | `0` | PDF pages extracted for document learning; `0` = the whole document (deliberate default). A positive value is an opt-in spend cap; when it fires, the tool reply names it. Admin-only (spend control). |
| `learn_max_sections` | `0` | Sections stored per learned document; `0` = all. Positive = opt-in spend cap, named in the reply when it fires. Admin-only (spend control). |
| `learn_batch_pages` | `10` | Pages per learn batch (clamped 2-100): one batch = one progress tick and one DB commit, so a crash loses at most one batch. Admin-only (spend control). |
| `memory_document_extraction_max_tokens` | `1200` | Max tokens for each per-section extraction LLM call (clamped 400-4000). Admin-only (spend control). |
| `ocr_engine` | `"auto"` | OCR for scanned PDFs: `auto` (Tesseract if its binary answers, else the vision model when the vision lane resolves), `tesseract`, or `vision`. An explicit pick never silently runs the other engine. Admin-only (spend control: the vision engine is one model call per page). |
| `ocr_vision_max_pages_per_call` | `10` | Per-call page budget for vision OCR; when it cuts, the output names the key and the continuation page. The batched learn job stays under it by design. Admin-only (spend control). |

## Web search

| Key | Default | Meaning |
|-----|---------|---------|
| `web_search_cache_enabled` | `True` | Serve identical `web_search` queries from a short-lived cache. |
| `web_search_cache_ttl_seconds` | `900` | Cache lifetime (15 min). |
| `api_key_brave_search` | `""` | Brave Search key (used before scrape/DDG when set). |
| `api_key_google_search` | `""` | Google Programmable Search key. |
| `google_search_engine_id` | `""` | Google Programmable Search engine ID. |

## Git attribution

| Key | Default | Meaning |
|-----|---------|---------|
| `git_coauthor_enabled` | `True` | Append a `Co-authored-by` trailer to commits VAF authors itself (project versioning, coder final commit, GitHub file commits). User-initiated commits (`vaf git commit`) are never touched. An administrator toggles it from chat via the `set_git_coauthor` tool ("stop adding yourself as co-author"). |
| `git_coauthor_identity` | `VAF Agent <noreply@veyllo.app>` | Trailer identity in `Name <email>` form; an empty string disables the trailer. |

## MCP

| Key | Default | Meaning |
|-----|---------|---------|
| `mcp_native_tools_enabled` | `True` | Register each MCP server tool as a native tool at startup; off, `mcp_call` reaches no registered server either. Admin-only: it turns every account's MCP tools off. |
| `mcp_discovery_timeout_seconds` | `5` | Per-batch MCP discovery deadline. Admin-only. |
| `mcp_oauth_callback_base_url` | `""` | Override for the redirect_uri base of an MCP server's sign-in per account (`<base>/api/mcp/oauth/callback`). Empty = derive automatically, the same rule as the email and cloud sign-ins. Admin-only: it decides where every account's authorization code is sent. |

## Document tools (Librarian)

| Key | Default | Meaning |
|-----|---------|---------|
| `librarian_auto_chunk_large_files` | `True` | Auto-chunk large documents. |
| `librarian_max_doc_size_mb` | `20` | Max generic document size. |
| `librarian_max_excel_size_mb` | `30` | Max Excel size. |
| `librarian_max_pdf_size_mb` | `50` | Max PDF size. |
| `librarian_max_text_size_kb` | `500` | Max plain-text size. |
| `librarian_pdf_max_pages_preview` | `50` | PDF preview page cap (an explicit page range in the read request bypasses it). |
| `librarian_ocr_fallback_for_pdf` | `True` | OCR scanned PDFs in the librarian read path (the engine comes from `ocr_engine`). |
| `document_conversion_docker_url` | `http://localhost:5005` | Gotenberg (Office→PDF) endpoint. |
| `workbook_workers` | `"auto"` | Admin-only. Every Excel, Word and PowerPoint file is read in an isolated worker process with a memory and time limit, so a file that explodes takes down only its worker; this setting and the other `workbook_worker_*` and `workbook_min_free_mb` settings hold for all three kinds, which share one queue. The limits hold the reading in the worker: `read_workbook` and the streamed mode parse there only; for a full workbook (`read`, `edit`) the worker's load is a capped probe and the same load is then repeated in the VAF process WITHOUT the limit. On macOS the memory limit is a watchdog sampling the worker's resident size every 20 ms, not a limit the system enforces. This is how many run side by side, per process. `"auto"` sizes it by free memory: one while free memory is above `workbook_min_free_mb`, more while the memory above it holds `workbook_worker_memory_mb` plus 64 MB for every running worker and the new one, at most 8. An integer N allows at most N (and at most the 8 slots of the `workbook` queue) behind the floor. `0` reads workbooks, Word and PowerPoint files inside the VAF process with only the package checks in front, which REMOVES the guarantee (crafted files measured up to 3.8 GB there); for a host where no worker can start. Callers wait in the `workbook` queue at capacity: up to 15 s, then "workbook is busy: no free slot after waiting ..." ("document is busy" for Word and PowerPoint); refused at once ("requests are already waiting") when 12 already wait or 3 of the same person's do. Overridden by `VAF_WORKBOOK_WORKERS`. See [EXCEL_WORKBOOK.md](../documents/EXCEL_WORKBOOK.md#isolation-the-worker-process). |
| `workbook_worker_memory_mb` | `1024` | Admin-only. The memory reading one workbook, Word or PowerPoint file may add in its worker, the file's bytes included; past it the file is refused as "too large to open here (it needs more than N MB of memory)". At least 256. Also the reservation `"auto"` holds per worker. Overridden by `VAF_WORKBOOK_WORKER_MEMORY_MB`. |
| `workbook_worker_timeout_s` | `60` | Admin-only. How long one request to a worker may take (a load, a model, a batch of rows, the conversion of a Word or PowerPoint file); past it the file is refused as taking too long. A streamed workbook's worker also ends itself after this long without a request. At least 5. Overridden by `VAF_WORKBOOK_WORKER_TIMEOUT_S`. |
| `workbook_recalc` | `"auto"` | Admin-only. How formulas are recalculated after a workbook is saved, so a reader that does not calculate (the viewer, `read_file`, a downloaded copy on a phone) shows their values, and how a calculated read (the viewer and the agent's `read_file` and librarian reading a workbook whose formulas have no saved value, `calculate="on"`) calculates them without writing the file, so the same setting governs edits and reads: `"auto"` runs LibreOffice in a throwaway container of the document service's image (`gotenberg/gotenberg:8`: no network, its own memory cap of `workbook_worker_memory_mb`, read-only) and, without that image, a LibreOffice installed on this computer with a fresh profile; `"container"` only the container; `"host"` only the installed LibreOffice; `"off"` none, and formulas stay empty until Excel or LibreOffice opens the file. Any other value counts as `"auto"`. `"host"` looks for `soffice` or `libreoffice` on PATH, then in the default install folder (`/Applications/LibreOffice.app` on macOS, `LibreOffice\program` under `%ProgramFiles%` or `%ProgramFiles(x86)%` on Windows), so a default install is found; there is no setting for another path (put its `soffice` on PATH). With neither lane present the formulas stay empty and the agent is told why. The host lane is a local process with the VAF account's file and network access, not a sandbox: set `"container"` to keep LibreOffice from running on uploaded bytes outside a container; since calculated reads it runs for files that are only read too (an attachment opened, a workbook the agent reads). The Windows and macOS lanes are not measured on those systems. Overridden by `VAF_WORKBOOK_RECALC`. See [EXCEL_WORKBOOK.md](../documents/EXCEL_WORKBOOK.md#recalculation-recalculate_workbook). |
| `workbook_min_free_mb` | `512` | Admin-only. No new worker (for a workbook, a Word or a PowerPoint file) starts while free memory is below this; callers wait in the queue instead, and the wait still ends at the 15 s admission deadline with "workbook is busy": a load is admitted only if memory is freed before that. Overridden by `VAF_WORKBOOK_MIN_FREE_MB`. |

## Speech (STT / TTS)

| Key | Default | Meaning |
|-----|---------|---------|
| `stt_enabled` | `False` | Legacy STT toggle (ORed with `speech_stt_enabled`; admin-only: it turns on the shared speech service for every account). |
| `speech_stt_enabled` | `False` | Enable speech-to-text (canonical key). |
| `speech_stt_engine` | `"docker"` | `docker` or `local` (faster-whisper, `pip install vaf[speech]`). Read through `speech_api.resolve_stt_engine()`, never raw: only the literal `local` selects faster-whisper, anything else means `docker`, and a resolving `speech_stt_provider` outranks both. |
| `speech_stt_docker_url` | `http://localhost:5003` | STT container URL. |
| `speech_stt_whisper_model` | `"base"` | Local Whisper model size. |
| `speech_tts_enabled` | `False` | Enable text-to-speech. Admin-only: the voice is one for every account. |
| `speech_tts_engine` | `"docker"` | TTS engine. |
| `speech_tts_docker_url` | `http://localhost:5002` | Default TTS container URL. |
| `speech_tts_docker_url_de` | `http://localhost:5002` | German TTS URL (optional). |
| `speech_tts_docker_url_en` | `http://localhost:5004` | English TTS URL (optional). |
| `speech_tts_docker_url_fr` | `http://localhost:5006` | French TTS URL (optional). |
| `speech_tts_chatterbox_url` | `http://localhost:4123` | Chatterbox-style HTTP TTS server (engine `chatterbox`). |
| `speech_tts_provider` | `""` | Cloud TTS provider: `""` (use the local engine), `elevenlabs`, or `openai`. Takes precedence over `speech_tts_engine`; falls back to the local engine on API errors. |
| `speech_tts_api_model` | `""` | Model for the cloud TTS provider (`""` = default: ElevenLabs `eleven_flash_v2_5`, OpenAI `gpt-4o-mini-tts`). |
| `speech_tts_api_voice` | `""` | Voice for the cloud TTS provider: ElevenLabs voice ID or OpenAI voice name (`""` = default). |
| `speech_stt_provider` | `""` | Cloud STT provider: `""` (use the local engine), `veyllo`, `elevenlabs`, or `openai`. Takes precedence over `speech_stt_engine` when it resolves (known provider, STT-capable, key present); falls back to the Docker Whisper container on API errors, not to faster-whisper. Seeded to `veyllo` the first time a Veyllo key is added (onboarding OR later in Settings) while no STT provider was chosen (`Config.apply_veyllo_stt_default`); an explicit later choice overwrites it. |
| `speech_stt_api_model` | `""` | Model for the cloud STT provider (`""` = default: Veyllo `veyllo-transcribe`, ElevenLabs `scribe_v2`, OpenAI `whisper-1`). |
| `api_key_elevenlabs` | `""` | ElevenLabs API key (speech only, not an LLM provider). Kept in the encrypted store; redacted for non-admin reads. |
| `speaker_id_enabled` | `True` | Speaker identification kill-switch. Inert until a voice profile is enrolled (enrollment is the real opt-in; no model loads without a profile). |
| `speaker_id_threshold` | `0.60` | Cosine score at or above this labels the enrolled user. Lowering it moves BOTH bars (the unsure floor is `threshold - band`), so it makes it easier for a stranger to pass as the owner - tune it only against measured scores, which the `[SPEAKER_SCORE]` line in `backend_*.log` prints per turn when Debug Logs are on. |
| `speaker_id_band` | `0.05` | Band below the threshold labeled "unsure" (triggers confirmation). |
| `speaker_id_confirmation_enabled` | `true` | On "unsure": ask the owner to confirm (main messenger, else web card). "No, that's NAME" stores a named third-party profile. |
| `voice_awareness_activity` | `0.5` | Voice reflex chime-in dial, `0.0`..`1.0` (quiet..active); a single control for how readily the agent chimes in on interesting OVERHEARD talk during a call; at `0.0` it only takes notes and never interrupts. Admin-only: one value for every account's calls. See [docs/agents/VOICE_REFLEX.md](../agents/VOICE_REFLEX.md). |
| `voice_awareness_topics` | `[]` | The owner's interest topics (list of short strings). A proactive chime-in must embedding-match one of these to fire, so an empty list means the agent never chimes in unprompted (conservative default). Admin-only: one list for every account's calls. |
| `voice_semantic_endpoint_enabled` | `False` | Server-side semantic turn-end for voice calls: the browser streams mic PCM (16 kHz mono, ~43 kB/s while listening) and the server proposes the endpoint from prosody (Smart Turn v3, 8 MB int8 ONNX, CPU, BSD-2, downloaded on first use) instead of waiting out the fixed silence timer. Off (default) keeps the browser-only silence timer; the timer always remains as the fallback. Admin-only/global. |
| `speaker_id_adaptive_enabled` | `true` | Owner-approved adaptive learning: a YES answer to the confirmation (authenticated web/messenger channel) feeds the confirmed segment into the owner profile as an adaptive sample (similarity floor, 10-sample FIFO cap, enrollment centroid keeps 70% weight; re-enrollment resets all adaptive state). The voice itself can never trigger a profile write. |
| `tts_auto_speak` | `False` | Read replies aloud in the browser. Each account's own choice: a settings read answers this key with the effective value of the account that asks, and a save of it, an admin's too, is stored under that account in `tts_auto_speak_by_scope`. The value stored here is the default of every account that has not chosen; no save changes it, only an edit of `config.json` while VAF is stopped. It starts playback only; what it costs is bounded by the voice switch and the provider keys, which only an admin changes. |
| `tts_auto_speak_by_scope` | `None` | Each account's own `tts_auto_speak`: `{<scope>: bool}`. Read by `Config.own_auto_speak`, written by `Config.set_own_auto_speak` and only when the value differs from the effective one, because a page sends its whole copy with every save. Never sent to a client, and dropped from every body. |

## Network & server mode

See [docs/setup/SERVER_MODE.md](SERVER_MODE.md) and
[docs/setup/NETWORK_FEATURES.md](NETWORK_FEATURES.md).

| Key | Default | Meaning |
|-----|---------|---------|
| `server_mode` | `False` | Run as a standalone server. Route-owned: `vaf server provision` writes it, in a terminal on the machine; a settings save never changes it, for any caller (see "Locked Settings" in [SERVER_MODE.md](SERVER_MODE.md)). |
| `inference_profile` | `"local"` | What this installation runs itself. `local`: the chat model, the speech containers and the voice model may run here. `api`: none of them; chat and speech-to-text go to the providers set in Settings, text-to-speech to a provider, a TTS server run elsewhere (`speech_tts_engine = chatterbox`) or the macOS voice; no chat, voice-call or speech model is downloaded and the speech containers are not started (the memory's embedding model and the speaker recognition stay). The value is compared after trimming and ignoring case (` API ` is `api`); anything else means `local`. Set with `vaf profile`, `vaf server provision --profile`, the installers or the switch in Settings > AI & Model; a general Settings save ignores it. `VAF_NO_LOCAL_INFERENCE=1` in the environment makes it `api` for that process and its children, whatever this value is (it never widens). See [INSTALL_PROFILES.md](INSTALL_PROFILES.md). Admin-only. |
| `server_persistence_enabled` | `False` | Persist the server process. |
| `server_idle_timeout` | `15` | Idle minutes before idle handling. |
| `local_network_enabled` | `False` | Allow LAN access. |
| `local_network_force_enabled` | `False` | Force-enable LAN access. |
| `local_network_firewall_enabled` | `True` | Manage OS firewall rules. |
| `local_network_port` | `8001` | Backend API port. |
| `local_network_port_frontend` | `3000` | No listener: the backend serves the web interface on its own port. Kept as the firewall's second port (changing the pair would ask for a firewall password again) and as the port of the web interface's development server (`next dev`, see [WEB_UI.md](../web-ui/WEB_UI.md#development)). |
| `local_network_https_port` | `443` | HTTPS port. |
| `local_network_allowed_networks` | `[]` | Admin-only. Private networks (CIDR) admitted besides the local ones, e.g. `100.64.0.0/10` for Tailscale/NetBird. Public networks, `0.0.0.0/0` and IPv6 are refused and reported by `vaf doctor`. Read on every request; on a change the running VAF tries to re-apply the OS firewall where it can gain root (not the server's service: there `vaf server provision` does it), no restart. See [NETWORK_FEATURES.md](NETWORK_FEATURES.md#remote-access-over-a-vpn). |
| `local_network_vpn_only` | `False` | Admin-only. Admit the networks of the detected VPN interfaces instead of the local networks (plus the list above); the home network is locked out. `vaf server provision` turns it on when it first sets up a server that has a public IPv4 address (a re-run never changes it). |
| `local_network_tls_enabled` | `False` | Enable TLS. |
| `local_network_ssl_cert` / `_ssl_key` | `""` | Admin-only. Your own certificate (PEM, may carry the chain) and its private key; empty means VAF's own, issued by the local CA. VAF never writes them and never replaces a certificate they name; one that does not load is answered with VAF's own for that run, the keys untouched. Set through `vaf server cert set` or Settings, Local Network, Certificate, which check it first; the generic settings save cannot set them. See [NETWORK_FEATURES.md](NETWORK_FEATURES.md#your-own-certificate). |
| `local_network_jwt_secret` | `""` | Managed; JWT signing secret. Held in the data keyring, not in this file: a value left here by an older install is adopted on first use and the plaintext entry is then blanked. |
| `local_network_jwt_expiry_hours` | `720` | Admin-only. The longest a sign-in from another device lives, in hours (30 days); the window on this machine always gets 30 days and a token for programs the days it was made with. A stored `24`, the old default, is rewritten to `720` once (config format 3), any other value stays. |
| `local_network_session_idle_days` | `7` | Admin-only. A sign-in from another device ends after this many days without use (read as 1 to 365). Not the window on this machine and not tokens for programs. See [NETWORK_FEATURES.md](NETWORK_FEATURES.md#authentication-details). |
| `local_network_rate_limit_attempts` | `5` | Login attempts per window. |
| `local_network_rate_limit_window_minutes` | `15` | Rate-limit window. |
| `local_network_rate_limit_account_attempts` | `10` | Failed logins per account name in one window, from any number of addresses; a held name answers 429 to new addresses (the machine itself and addresses that signed in to the account within 30 days are not held). |

## Docker & system

| Key | Default | Meaning |
|-----|---------|---------|
| `use_docker` | `True` | Use Docker-backed services (DB/Redis/TTS/...). |
| `browser_pool_max` | `"auto"` | Admin-only. How many people may have a browser CONTAINER of their own at the same time, each with its own profile and its own container network. `"auto"` sizes the pool by free memory: a browser beyond the first two starts only while the memory above `browser_pool_min_free_mb` holds the 2 GB cap of every running browser plus the new one, never fewer than two while memory is above the floor (or cannot be read, as on macOS and Windows), at most 16. An integer N fixes the count at N, behind the floor only. `0` switches the pool off and sends everyone back to the one shared browser, where a lease and a handover scrub stand in for the partition. A stored `2` (the old default) becomes `"auto"` once, by config migration 4. Overridden by `VAF_BROWSER_POOL_MAX` (`auto` or a number). See [BROWSER_AGENT.md](../agents/BROWSER_AGENT.md#automatic-or-fixed). |
| `browser_pool_min_free_mb` | `2500` | Admin-only. Free-memory floor: below it no NEW instance is started and the caller falls back to the shared browser. Under `"auto"` a browser beyond the first two needs 2 GB above it for every running browser and for the new one, at zero too, so zero removes the floor only. With a number in `browser_pool_max` nothing is reserved: at zero that number is the only limit, and a high one starts browsers until the machine swaps. Raising `browser_pool_max` without headroom above this floor changes nothing, which is the usual reason a raised pool appears to do nothing. Overridden by `VAF_BROWSER_POOL_MIN_FREE_MB`. |
| `browser_pool_idle_seconds` | `900` | Admin-only. How long an unused instance stays up before it is stopped to give the RAM back. The container and its profile volume survive, so the person's history and logins come back with them. Minimum 60. Overridden by `VAF_BROWSER_POOL_IDLE_S`. |
| `browser_pool_strict` | `False` | Admin-only. Strict pool: a user who cannot get a DEDICATED browser instance (pool at capacity, low memory, docker trouble) is answered busy instead of silently sharing the fallback browser. Every fallback, strict or not, is recorded as a `browser_pool_fallback` security event. Off by default: a solo install would rather time-share than see busy. Overridden by `VAF_BROWSER_POOL_STRICT`. |
| `browser_image_max_age_days` | `14` | Admin-only. Freshness budget for the browser image: older than this, the next stack start pulls the Debian base into its local tag and rebuilds it with `--no-cache` so the unpinned Debian Chromium inside actually receives security updates (the ordinary cached `--build` never re-runs that layer). A failed fresh build never blocks the start; it is recorded as a `browser_image_stale` security event instead. `0` disables the gate. Overridden by `VAF_BROWSER_IMAGE_MAX_AGE_DAYS`. |
| `sandbox_env_image_max_age_days` | `14` | Admin-only. Freshness budget for the sandbox environment image (`vaf-sandbox-env`, built from the Dockerfile inside the package): older than this, the next build pulls the base image and skips the cache, so the Debian packages inside (the headless browser among them) receive their security updates. `0` disables it. Overridden by `VAF_SANDBOX_ENV_IMAGE_MAX_AGE_DAYS`. |
| `sandbox_env_max_per_user` | `3` | Admin-only. How many temporary and project sandbox environments one person may have at once; the scratch environment `python_sandbox` uses is not counted. A create beyond it is refused with the reason. Overridden by `VAF_SANDBOX_ENV_MAX_PER_USER`, like every key below. |
| `sandbox_env_memory_mb` | `1024` | Admin-only. Memory limit of an environment unless the caller asks for another value. |
| `sandbox_env_memory_max_mb` | `4096` | Admin-only. The most memory one environment may ask for. |
| `sandbox_env_cpus` | `1.0` | Admin-only. CPU cores per environment (`docker run --cpus`). |
| `sandbox_env_pids` | `512` | Admin-only. Process limit per environment (`--pids-limit`). |
| `sandbox_env_temp_ttl_hours` | `24` | Admin-only. A temporary environment (and the scratch one) is removed whole this long after its last use. |
| `sandbox_env_idle_stop_minutes` | `30` | Admin-only. A project environment with no process VAF started running inside is stopped (not removed) after this long without use. |
| `sandbox_env_min_free_mb` | `1500` | Admin-only. No new environment, and no restart of a stopped one, below this much free memory. Measured on Linux only; elsewhere the containers run in a VM with its own budget. |
| `sandbox_env_process_max_hours` | `8` | Admin-only. A background process in an environment (a dev server) is ended after this. |
| `sandbox_env_network_max` | `"open"` | Admin-only. The widest network an environment may ask for, in the order `none`, `registries`, `open`. The default lets the agent choose; a server for several people may cap it at `registries`. A value that is none of the three is read as `none`. |
| `sandbox_env_registry_hosts` | `["pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com", "github.com", "codeload.github.com", "objects.githubusercontent.com", "deb.debian.org", "security.debian.org"]` | Admin-only. The hosts the `registries` proxy lets through, matched exactly. The two Debian hosts are the environment image's own apt sources, for the coder's root lane. Changing the list recreates the proxy on the next use. |
| `web_ui_enabled` | `True` | Whether the tray opens the desktop window. Starts and stops nothing by itself: the backend always serves the web interface on its own port, and `vaf run --web` works with either value. |
| `web_ui_dir` | `""` | Admin-only. A folder holding a web interface you built yourself (an `index.html` at its top); the server serves it on its own address, with VAF's sign-in, instead of VAF's own (`web/out` in a source checkout, `vaf/web_ui` inside the package in a pip install). A `login.html` in the folder replaces VAF's sign-in page. Empty means VAF's own. Refused, and VAF's own served instead, when the path is not absolute, has no `index.html` inside it, lies in VAF's state or in the projects folder, or is or contains the home folder, the checkout (in a pip install: the installation folder), a state folder or the projects folder: every file in it is served to every admitted client, only the pages are gated. Not in a non-admin's config view (a host path). Read at every page load, so a change needs no restart. While it is set the agent's file tools, the coder and the sandbox mounts do not write into the folder ([SANDBOXING.md](../security/SANDBOXING.md#the-folder-set-as-the-web-interface)). Only `vaf server ui set` and `vaf server ui reset` write it; a settings save cannot (`Config.ROUTE_OWNED_KEYS`). See [WEB_UI.md](../web-ui/WEB_UI.md#serving-your-own-web-interface). |
| `tray_autostart` | `False` | Start the desktop tray on login. |
| `theme` | `vaf` | Terminal colour theme for both terminal lanes; catalog in `vaf/cli/themes.py`. The default is monochrome. Changed by `t` / `theme <name>` in the app, or the Theme row in `vaf settings`. |
| `tui_mode` | `app` | Terminal UI lane for `vaf run`: `app` (full-screen terminal app; it chats with the running VAF service, or runs an agent of its own when none runs or it cannot be reached), `modern` (prompt-toolkit lane), `classic` (plain prompt); these two always run the agent in the terminal. `vaf run --classic` overrides per invocation. |
| `ux_auto_open_links` | `False` | Auto-open `web_search` source links as browser tabs (skipped in automations and in non-interactive runs, `VAF_NONINTERACTIVE`). Admin-only. |
| `ux_auto_open_outputs` | `True` | Auto-open finished outputs: HTML reports in the browser, other output files via their folder in the file manager, created project folders (skipped in non-interactive runs). Admin-only. |
| `ux_auto_open_max_tabs` | `8` | Cap on browser tabs auto-opened per search; clamped to 1-20. Applies while `ux_auto_open_links` is on; "Maximum tabs per search" in Settings, Interface. Admin-only. |
| `ux_voice_review` | `False` | Terminal-app voice capture: `False` sends the transcript immediately (classic flow), `True` puts it into the input box for editing first. |
| `debug_logs_enabled` | `True` | Write the domain/debug log families (queue metrics, backend, rag, timeline, ...). No UI toggle; opt out by setting it to `false` in `config.json` (the Logs page's audit timeline depends on it, and its empty states name this key). Location resolves via `VAF_LOG_DIR`, then the platform data dir, then `~/.vaf/logs/`; the checkout's own `logs/` is a candidate only when `VAF_DEV_LOGS` is set, so logs stay under the same home as the other stores - see [DEBUGGING.md](../DEBUGGING.md). |
| `redis_enabled` | `True` | Use Redis (cache/queues). |
| `redis_url` | `redis://localhost:6379/0` | Redis DSN. |
| `gc_enabled` | `True` | Background garbage collection of stale data. Deleted chats past `deleted_chats_keep_days` are removed with it off too. Admin-only. |
| `gc_interval_hours` | `12` | GC interval. Admin-only. |
| `gc_max_age_hours` | `48` | Max age before GC. Admin-only: it is how long every account's session context and the dated logs are kept. |
| `deleted_chats_keep_days` | `30` | For how many days a deleted chat can be brought back ([Deleted chats](../memory/SESSION_MANAGEMENT.md#deleted-chats)); `0` deletes at once, at most `365`. A shorter time removes what is then too old as soon as it is saved, also from a terminal, where nothing asks first. A shorter number written into the file by hand counts once an administrator saves the setting. A value that is no whole number from 0 up counts as unreadable: chats are kept and none is removed. Applies with `gc_enabled` off too. Admin-only: it is one promise for everybody's chats. |
| `security_log_retention_days` | `14` | How long security logs are kept. They share the log directory and the dated-name convention with ordinary logs, so without this they were swept up by `gc_max_age_hours` after two days - an audit trail that erased itself. Admin-only: it is how long the audit trail survives. |
| `queue_policy` | `"legacy"` | Request queue policy (admin-only): `legacy` (one lane, by priority) or `weighted_fair` (lane fairness across interactive/automation/background). Both are fair per person inside every priority band (round robin: the next turn goes to the person served least recently). Recommended `weighted_fair` when `parallel_main_workers > 1`. |
| `queue_weight_interactive/automation/background` | `5` / `3` / `1` | Queue priorities. |
| `update_check_on_start` | `True` | One-line "update available" hint at startup. |
| `update_include_prereleases` | `null` | `vaf update` prerelease tracking. `null` = auto (track prereleases only when the installed build is itself a prerelease), `true` = always, `false` = stable-only. Also overridable per command via `vaf update --pre`/`--stable`. See [RELEASING.md](RELEASING.md). Admin-only: it decides which builds `vaf update` installs. |
| `config_format_version` | `1` | Bumped by config migrations. Admin-only: a lower value re-runs the migrations over the admin's settings (one of them raises the sign-in token's lifetime). |
| `default_language` | `""` | Fallback language for backend spoken/canned phrases (vocab book) when the user identity has no `preferred_language` (empty = `en` there). Also the live-call base language: `preferred_language` > `default_language` > UI locale, with per-turn STT language follow on top. Not a UI-language override. |

## Thinking mode (background idle reasoning)

See [docs/agents/Thinking-Mode.md](../agents/Thinking-Mode.md). All keys are `thinking_*`;
highlights:

| Key | Default | Meaning |
|-----|---------|---------|
| `thinking_enabled` | `True` | Master switch for background thinking. |
| `thinking_provider` | `"inherit"` | Provider for thinking runs; empty or `inherit` follows the main provider (resolved in `vaf/core/model_roles.py`). |
| `thinking_model` | `None` | Model override for a local thinking run; `None` = inherit. Not read for an API thinking provider, whose run uses `api_model_<provider>`: `vaf providers` and the settings overview report that as `thinking_model_ignored`. |
| `thinking_idle_minutes` | `10` | Idle time before a thinking pass. |
| `thinking_cooldown_minutes` | `110` | Cooldown between passes. |
| `thinking_max_duration_minutes` | `30` | Hard cap per pass. |
| `thinking_proactive_enabled` | `True` | Allow proactive follow-up questions. |
| `thinking_quiet_hours_enabled` | `False` | Suppress thinking during quiet hours. |
| `thinking_quiet_hours_start/end` | `23:00` / `07:00` | Quiet-hours window. |
| `thinking_question_dedup_enabled` | `True` | Semantic (embedding) de-duplication of proactive questions so they vary in topic instead of repeating the same subject. Kill-switch; reuses the existing embedding singleton, fail-open. |
| `thinking_question_similarity_percentile` | `90` | The reject cutoff is DERIVED per run: this percentile of the recent-question pool's own nearest-neighbour cosines. An absolute cutoff has no stable meaning across embedding models, and on an anisotropic one (all-MiniLM-L6-v2, the default `memory_embedding_model`) unrelated same-language questions all score high. Measured on a real 12-question pool: unrelated candidates `0.872`-`0.912`, pool self-similarity from `0.800` - so the previously fixed `0.80` rejected every question. |
| `thinking_question_similarity_threshold` | `0.80` | FLOOR for that derived cutoff, so a very broad pool cannot drag it down to where genuinely different questions get rejected. No longer a threshold on its own. |
| `thinking_question_similarity_max` | `0.97` | Absolute ceiling, checked before the pool-size stand-down: a cosine this high is near-identical TEXT in any model, which is the one property the narrow-cone effect does not distort. |
| `thinking_question_similarity_min_pool` | `3` | Below this many recent questions there is no distribution to calibrate against, so the derived half of the gate stands down and only the ceiling applies. A fresh user therefore gets no topic-level dedup for their first few questions; the text-based recent/declined prompts cover that window. |
| `thinking_question_similarity_runs` / `_max_compare` | `12` / `12` | How many recent questions are considered, and the hard cap on how many are embedded per turn. |
| `thinking_getto_max_attempts` | `3` | Dedup rejections allowed per RUN before the next question is delivered as it stands. Spent inside the gate, where the retry actually happens: the model re-calls `ask_user` within a single step, so a budget one level up never fired (a run once spent 12 tool turns on rejected questions). |
| `thinking_max_turns` | `8` | Outer run-loop turns. Turn 0 gathers, the rest walk the proactive ladder. Clamped to 1-10 and never below `thinking_no_progress_turns` + 2. |
| `thinking_max_tool_turns` | `15` | Tool-result cycles allowed inside ONE background step; the main chat uses a far higher cap (`max_tool_turns_per_step`). |
| `thinking_automation_review_enabled` | `true` | Ladder rung: once the user has several automations, a clear-floor run reviews the EXISTING ones instead of proposing another. Findings are computed in code from the stored record (never ran, no recent success, disabled and forgotten, slot collision, near-duplicate instructions, and repeated recorded errors once a run log exists); the model only phrases one and proposes a fix. It cannot edit an automation from this rung - `update/create/delete_automation` are refused there. |
| `thinking_automation_review_min_automations` | `3` | Enabled automations from which that rung takes over from "propose a new one". |
| `thinking_relevance_enabled` | `true` | Ladder rung: build a watchlist from what memory holds about the user's plans, commitments and interests, check ONE item with `web_search`, and speak only if the finding CHANGES something concrete for them. A news summary is a failure of this rung, not an output - falling through silently is its normal case. Its message is recorded as an FYI (`kind="relevance"`), so it is never nudged and never re-asked as an unanswered question. Health is deliberately not a watchlist category. |
| `thinking_relevance_cooldown_hours` | `6` | Minimum gap between two relevance notices - a FREQUENCY bound only. It is deliberately not what stops the same thing being reported twice: the declined-questions log (30 days), the semantic dedup gate (the rung delivers in mode `grounded`, and its comparison pool includes that log) and the self-disable below all do that already. At `72` this key was doing a job it does not have and doing it bluntly - a finding about tomorrow waits three days. The rung also disables itself once 2 of its last 10 notices were DECLINED. Declined, not merely unanswered: an FYI is never replied to, so counting silence as rejection would switch the rung off for good on exactly the behaviour it is designed for. |
| `thinking_followup_max` | `1` | How often an unanswered PROPOSAL (a question with a `proposed_action`) is re-asked as a pointed follow-up before the topic rests. Get-to-know questions, notices and offers are never followed up. `0` means never. Measured before the default came down from `3`: in one account all twelve newest questions went unanswered after four touches each. |
| `thinking_ask_backoff_hours` | `24` | Ask back-off, per account and derived from its request store: after a declined question, or one nobody answered once its chase is over, the run asks nothing new for this many hours, doubled for every further one within seven days (capped at `168`); an accepted question resets it. Notices and offers still go out. `0` turns the back-off off. |
| `thinking_getto_cooldown_hours` | `24` | At most one fact-free get-to-know question per this many hours. `0` means no cooldown. |
| `thinking_inbox_enabled` | `true` | Ladder rung, the first one: tell the user which chats and mails have been waiting a while for an answer. The inbox's own rules decide who waits (no groups, nothing done, no bulk mail, nothing read-only; mail passes the phishing filter), read as the run's own account. The model gets who waits and why, never a message preview; names and subjects are fenced as other people's words. A notice, so it runs during the ask back-off and while memory is unavailable. Each conversation is named once per newest message. Also needs `thinking_proactive_enabled`. |
| `thinking_inbox_cooldown_hours` | `6` | Minimum gap between two inbox notices. `0` means no cooldown. |
| `thinking_inbox_min_wait_minutes` | `120` | A conversation is named only once its newest message has waited this long, and never once it is older than seven days. |
| `thinking_memory_tidy_enabled` | `true` | Ladder rung: OFFER to merge near-duplicate memories and unify tag spellings of the user's general lane, found in code (`RagPipeline.find_near_duplicates`, `tag_variant_groups`). Never done unattended: only a chat agent has `memory_tidy`, and the main agent runs it on the user's clear yes, with calls built in code from the findings. An offer, so it runs during the ask back-off; it needs the memory store. Disables itself after two offers in a row that were declined or went unanswered. |
| `thinking_memory_tidy_cooldown_hours` | `72` | Minimum gap between two tidy offers. `0` means no cooldown. |
| `thinking_memory_dup_similarity` | `0.95` | Memory-level cosine from which two memories of one scope are offered as near-duplicates. On an anisotropic embedding model a high cosine cannot tell a duplicate from a contradiction, which is why the model is told to drop contradicting pairs and the user decides. |
| `thinking_reply_wait_ttl_hours` | `12` | How long a background question stays understandable: a waiting-for-reply latch older than this is expired at read time, so a stale question can never claim the user's next message as its "reply" long after the fact. This is the record's real lifetime - `thinking_wait_skip_minutes` only ends the CHASING (nudges/escalation), because the main agent still needs to know what a late answer is answering. `0` disables. |

(~16 more `thinking_*` tuning keys exist - see config.py.)

## Connections (messaging, email, cloud)

Most of these are populated by the setup wizard / Connections UI, not hand-edited. See
[docs/integrations/CONNECTIONS.md](../integrations/CONNECTIONS.md).

| Key | Default | Meaning |
|-----|---------|---------|
| `inbox_waits_threshold` | `0.6` | The inbox's "waits for you": an inbound message waits when its reply-expectation score (0 to 1, computed from the text without a model: a question mark or a request cue raises it, a thank-you, goodbye or acknowledgement lowers it, emoji do not count as words) is at or above this. Lower it and more chats wait, raise it and fewer do; see [INBOX.md](../integrations/INBOX.md). Not in the UI. |
| `telegram_config` | `None` | Telegram bot config (set via UI): `enabled`, `verified`; route-written, never by a settings save (`Config.ROUTE_OWNED_SUBKEYS`): `whitelist` (the pairing), `relay_whitelist` (relay contacts, one writer `channel_pairing.pair_telegram_relay` for a code the person sends to the bot and an admin's add by id, plus the remove route, and `channel_pairing.pair_telegram_account`, which drops the relay entry of an id it pairs as an owner; each entry records `paired_by`, `code` or `admin`), `bot_username` (a cache of the bot's `getMe`) and `chat_activity` (the bridge). The bot token is NOT kept here: a `bot_token` written into this block (by hand or by an older release) moves into the encrypted key ring on the next read, and the config API blanks it in what a browser receives (`vaf/core/channel_secrets.py`). |
| `discord_config` | `None` | Discord bot config (set via UI): `enabled` (the switch), `verified` (the setup window checked the bot), `admin_user_id` (the one Discord account the bot answers; a change is recorded as the security event `channel_paired` or `channel_unpaired`) and `admin_username` (its name as shown). Route-written, never by a settings save (`Config.ROUTE_OWNED_SUBKEYS`): `chat_activity` (the bridge, the newest 20 entries). The bot token is not kept here but in the encrypted key ring, as for `telegram_config`. Not in `DEFAULTS`: the key is absent until Discord is set up, and `None` after a disconnect. Admin-only. |
| `veyllo_app_config` | `{"enabled": true, "relay_enabled": true, "relay_api_base": "https://veyllo.app", "relay_instance_id": "", "device_idle_days": 90}` | The Veyllo App ([VEYLLO_APP.md](../integrations/VEYLLO_APP.md)). `enabled` is the channel's switch (one relay instance serves every account; admins ride it, every other account has its own switch under `connection_enabled_by_scope`, which a confirmed pairing turns on). `relay_enabled` is the admin's switch for the Veyllo relay: off closes the relay connection and stops relay QR codes, claims and push notices, and keeps the instance, its secret and the devices, so switching it on again needs no new pairing. `relay_enabled` changes only through the relay switch (`PUT /api/app-link/relay`, `vaf relay on/off`), never through a settings save. `relay_api_base` is where the relay's API lives; it comes from this block only, never from a QR code, the app or the model. `relay_instance_id` is learned at the first claim and cleared at a dissolve, never written by a settings save. `device_idle_days`: a device unused for this many days is removed. Only admins write the block (a non-admin save keeps only its own on/off, `Config.CONNECTION_CONFIG_KEYS`, derived from the channel registry). The relay secret is not kept here: it lives in the encrypted key ring (`vaf/core/channel_secrets.py`). |
| `telegram_debounce_seconds` | `5` | Telegram message debounce. |
| `telegram_idle_timeout` | `120` | Telegram session idle timeout. |
| `whatsapp_config` | `None` | WhatsApp bridge config (set via UI). Sub-keys: `enabled` (the local admin's own WhatsApp switch only; every other account's is under `connection_enabled_by_scope`, and none gates another account's process); `inbound_to_agent` (`True`; off stops every sender before the agent and closes the Front Office switch on WhatsApp with it, read in one place, `messaging_connections.whatsapp_inbound_to_agent`); `reply_window_hours` (`72`, `0` = off) which is DISPLAY ONLY: it says how long a conversation the agent started counts as live in the WhatsApp window and admits nobody, because a window that admitted the people the agent had written to answered them on channels the owner had closed; `chat_sync_interval_sec` (`600`); route-written, never by a settings save (`Config.ROUTE_OWNED_SUBKEYS`): `whitelist` (registered main-user numbers: `phone_number`, `user_scope_id`, `vaf_username`, filed under the account's own scope; a registration updates that scope's entry, though an older install can hold several per scope; written by `channel_pairing.pair_whatsapp_number` (the add route), `channel_pairing.refile_whatsapp_owner_numbers` (the bridge start), the remove route and `whatsapp_bridge._drop_self_number_from_whitelist`, and the linked account itself is the agent's number and is refused here), `lid_to_e164` (the shared LID map every account's bridge reads, `{"<lid>@lid": "+<number>"}`: an admin's LID assignment and an admin's own bridge write it), `lid_to_e164_by_scope` (`{<user_scope_id>: {"<lid>@lid": "+<number>"}}`, every other account's LID assignment, read by that account's own lane only, at most 1000 per account), `lid_learned_by_scope` (the same shape: what WhatsApp told the bridge of every other account, read by that account's own lane only, at most 1000 per account, the oldest goes first), `owner_control_by_scope` (`{"<user_scope_id>": {"<chat>": <unix time>}}`: when the person last answered a chat from that account's agent phone, which pauses that account's agent there for ten minutes; at most 50 chats per account, for 24 hours), `chat_activity`. A non-admin's config read carries only `enabled` (their own switch) and their own `whitelist` entries; the rest of the block names other accounts and stays with the admins. See [WHATSAPP_INTEGRATION.md](../integrations/WHATSAPP_INTEGRATION.md). |
| `email_config*` | `None` | Email account config: `email_config` (the local admin's), `email_config_by_scope`, `email_config_by_user` (legacy, by username). Changed only through the mail routes and the account helpers (`email_accounts.save_email_config`): both settings saves drop all three for every caller (`Config.ROUTE_OWNED_KEYS`), because a save sends the page's scoped view back. |
| `email_oauth_*_client_id` | `""` | Email OAuth client IDs (Google/Microsoft). |
| `email_oauth_*_client_secret` | `""` | Email OAuth client secrets (Google/Microsoft). Read-redacted for non-admins. |
| `email_allow_private_hosts` | `False` | SSRF guard for IMAP/SMTP. When false (default), VAF refuses to connect to a mail host that resolves to loopback, RFC-1918 private, or link-local addresses (incl. the `169.254.169.254` cloud-metadata endpoint); set true only to use a legitimate LAN / self-hosted mail server. Multicast/reserved addresses are always refused. Admin-only. |
| `egress_allow_private_hosts` | `True` | Destination guard for the agent's own fetches (`webfetch`, `download_file`, web search page reads, MCP servers, WebDAV): when true (default), a fetch may reach PRIVATE network addresses (RFC 1918, `100.64.0.0/10`, `198.18.0.0/15`, `fc00::/7`) and each such fetch is written to the `egress` log; when false, only internet addresses are fetched. Loopback (this machine, where VAF's own backend listens), link-local including the `169.254.169.254` cloud-metadata endpoint, multicast and reserved addresses are refused either way and logged as `egress_blocked`. Separate from `email_allow_private_hosts`, which also admits loopback for a mail bridge. Admin-only. See `vaf/network/egress.py`. |
| `email_agent_phishing_filter_enabled` | `True` | Hide suspicious (phishing-like) mail from the agent's mail tools while the Web UI still shows it with a warning (prompt-injection defense). Admin-only: it protects every account's agent. |
| `email_agent_phishing_score_threshold` | `3` | Risk score (1-10) at/above which a message is hidden from the agent. Admin-only. |
| `email_agent_trusted_sender_domains` | `None` | List of sender From-domains that bypass the phishing filter. Note: the From header is not authenticated; use sparingly. Admin-only. |
| `mail_engine_write_enabled` | `False` | Allow the mail engine to perform server-side writes (flags/move/append). The standalone safety valve for mailbox writes: the engine stays read-only against mailboxes until this is set. Admin-only. |
| `mail_case_lock_days` | `30` | Admin-only. The mail answering lane (Inbound on mail, [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#mail)): a verified reply into a closed case reopens it when the case closed less than this many days ago; a later reply opens a new case linked to the old one. |
| `mail_auto_reply_max_per_address_per_hour` | `3` | Admin-only. At most this many automatic mail answers to one address per hour; the rest of that address's mail waits for the owner (the autoresponder loop guard, independent of headers). `0` means no automatic answer at all: every mail waits for the owner. |
| `mail_auto_reply_max_per_address_per_day` | `10` | Admin-only. The same cap per day (`0` again means no automatic answer); reaching it writes `mail_auto_reply_capped` to the security log once per address and day. |
| `mail_body_retention_days` | `365` | How long cached message bodies are kept in the per-user mail store. Headers/envelopes are kept forever. Admin-only. |
| `mail_store_encryption_key` | `""` | AES key (Base64) for encrypting cached mail bodies at rest; held in the data keyring and auto-generated there on first use, with a value left here by an older install adopted once and the plaintext entry then blanked. Protected (never overwritten from the UI) and redacted for non-admins. Admin-only and secret. |
| `calendar_sync_interval_minutes` | `5` | Minutes between two sweeps of the calendar sync supervisor over every connected Google or Microsoft calendar account. Read per sweep, so a change needs no restart. Admin-only: the cadence is the instance's request volume against the providers. |
| `calendar_sync_past_days` | `30` | The pull window's reach into the past, in days from now. Events outside the window are neither pulled nor treated as deleted. Admin-only. |
| `calendar_sync_future_days` | `365` | The pull window's reach into the future, in days from now. Admin-only. |
| `calendar_sync_push_enabled` | `True` | Write VAF-created events, edits and deletions into the connected calendar (the account's primary calendar). When false the changes stay in the VAF calendar as pending and are pushed once the flag is on again. The kill switch for outbound calendar writes: admin-only. |
| `mail_composer_enabled` | `True` | Offer the Composer (draft / rewrite) in the compose box of every window that has one; named for the mail window, which had it first, and governing the messenger windows through the same shared lane (`vaf/core/composer_lane.py`). The lane is inert until a user clicks it, makes exactly one model call with NO tools, and only ever fills the textarea - it can never send. Admin-only. |
| `mail_composer_max_context_chars` | `12000` | Total budget for thread text handed to the Mail Composer, in characters (clamped to 2000-40000). Characters rather than tokens because no real tokenizer exists on this path; at the repo's 2.5-3.6 chars-per-token estimates this is roughly 3.5-4.5k tokens, well inside the 32768 `n_ctx` floor. Bounds how much attacker-controlled mail text reaches a prompt, so admin-only. |
| `mail_composer_max_message_chars` | `4000` | Per-message cap inside that budget; the message being replied to keeps at least 2000 characters regardless. Admin-only. |
| `mail_composer_max_messages` | `8` | Hard cap on how many thread messages are included in full. What does not fit degrades to a one-line summary rather than vanishing. Admin-only. |
| `mail_composer_max_output_tokens` | `2500` | Output cap for the Composer's single model call. On a thinking provider (Veyllo, DeepSeek) the model's reasoning counts against this cap as well, and a cap the reasoning alone exhausts leaves no reply, so it is sized well above the length of a message. Admin-only. |
| `mail_composer_memory_enabled` | `True` | Let the Mail Composer consult the user's own long-term memory when drafting. Retrieval is keyed on the user's instruction ONLY, never on mail content, so a message cannot steer what is retrieved; with no instruction nothing is retrieved. Set false where a drafted reply must never be able to repeat stored notes. Admin-only. |
| `mail_composer_mailbox_search_enabled` | `False` | Let the Mail Composer quote older mail from OTHER conversations when drafting, found by keyword over the local full-text index (no vector store, no second copy of the mailbox). Off by default because it widens what untrusted correspondence can reach a prompt from "the open thread" to "anything matching a word the user typed"; hits are phishing-filtered, capped at 4 snippets, and placed in the untrusted section of the prompt. The query is the user's instruction ONLY, never mail text. Admin-only. |
| `cloud_config` / `cloud_config_by_user` | `None` / `{}` | Cloud storage accounts: the local admin's list, and one list per other account name. Written only by the cloud routes (Settings, Connections, Cloud) and the sync worker; a settings save ignores both keys, for every caller. A non-admin receives only their own accounts (those recorded with their scope) and no `cloud_config`. |
| `cloud_oauth_*_client_id` | (shipped) / `""` | Cloud OAuth client IDs (Google Drive / OneDrive / Dropbox). Google Drive falls back to the email Google client. |
| `cloud_oauth_callback_base_url` | `""` | Override for the cloud OAuth redirect_uri base. Empty = derive automatically (effective HTTPS proxy port in network+TLS mode, else the local backend), same logic as email. |
| `cloud_sync_enabled` | `False` | Enable background cloud sync, one loop for every account. Admin-only, like every `cloud_sync_` key. |
| `cloud_sync_interval_minutes` | `15` | Cloud sync interval. Admin-only. |
| `cloud_sync_max_file_size_mb` | `100` | Max synced file size, for the background sync and the manual sync alike (`sync_engine.sync_settings`). Admin-only. |
| `cloud_sync_conflict_resolution` | `"last_write_wins"` | Conflict policy (`last_write_wins` or `keep_both`), for the background sync and the manual sync alike. Admin-only. |
| `channel_ingress_policy` | `{...}` | Inbound-channel pairing policy: `mode` (`paired_only`, the only value; it is the floor, not a choice), `throttle_seconds` (`60`) for the REJECT log lines, and per channel (`telegram`, `whatsapp`, `discord`, `email`) a `mode` (`inherit`) and `open_to_new_senders` (`False`); the `email` entry additionally carries `reply_mode` (`draft`: the agent's answer is held in the mail outbox for the owner's approval; `send`: it leaves at once) and `opened_at` (the moment the mail switch was turned on, stamped by the switch; mail dated before it is never answered). `open_to_new_senders` is the Front Office switch of that channel in Settings → Connections: it answers everybody the owner has not decided about, and only there (inert outside WhatsApp, Telegram, Discord and mail, and on mail only a sender the provider verified is answered, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#mail)). Who else gets in is the person's own state in the contact book (`assistant_access`), not a key here: the two expert doors that used to say the same thing (`permissive`, `allow_contact_fallback`) are gone, a stored `permissive` is read once and coerced to `paired_only`, and an open channel is what the security overview warns about now (`front_office_state` and `set_front_office` in `vaf/core/channel_ingress_policy.py`). Admin-only. |
| `connection_enabled_by_scope` | `None` | Per-scope connection toggles: `{<scope>: {<channel>: bool}}`, each account's own switch. Read by one rule, `messaging_connections.channel_enabled_for_scope`: on WhatsApp every account but the local admin (whose switch is `whatsapp_config.enabled`) needs its own; on Telegram nothing is on while the bot is off, admins ride the bot and every other account needs its own; Discord has no lane but the local admin's. A pairing by code turns the account's Telegram switch on. Never written as a whole by a settings save: `split_connection_toggles` drops it from every body and records only the saving account's own `enabled`. One writer, `Config.set_own_channel_switch` (the write twin of the reader), stores every account's own switch: the save step, the Telegram and Veyllo App pairings and `PUT /api/whatsapp/switch` call it, and on WhatsApp it writes the local admin's switch into `whatsapp_config.enabled`. A WhatsApp session that expired writes no switch. A non-admin reads only their own entry. |
| `front_office_contact_reply_require_approval` | `False` | Reserved: not read by any code at the moment, every messenger Front Office reply is sent directly; mail has its own review, `channel_ingress_policy.email.reply_mode` (see FRONT_OFFICE.md, Reply approval). Admin-only, so the switch is the admin's once it is read. |

## Read with an inline default (admin-only)

Outside `DEFAULTS`, and admin-only like every other key; declaring one in `DEFAULTS` later does
not open it.

| Key | Default | Description |
|---|---|---|
| `vaf_home` | `~/.vaf` | Folder the TLS directory (`ssl/`) is built from: the server key and the CA key live there. Admin-only. |
| `task_stuck_guard_enabled` | `True` | Auto-continue's guard against a step that makes no progress (nudge, then mark done). Admin-only: a guard of every account's turns. |
| `workflows_enabled` | `True` | `False` switches workflow selection off for every account. Admin-only. |
| `force_server` | `None` | Run the local model in the llama server instead of in-process (`None`: on Windows yes, elsewhere no). Admin-only. |
| `persist_server` | `False` | Keep the local model server running after the terminal exits. Admin-only. |
| `github_config`, `github_config_by_user` | `None` | The local admin's GitHub accounts and every other account's, by username, each with its `allow_write` switch. Route-owned: only the GitHub routes write them (`Config.ROUTE_OWNED_KEYS`), and a non-admin reads only their own entry. |

## Internal / managed (do not hand-edit)

These are secrets or identity values managed by VAF; setting them by hand can break auth or
decryption. In addition, these keys (and every other credential matched by
`Config.is_secret_config_key`: `api_key_*`, `*_client_secret`, `*_secret`,
`*_credentials_key`, `*_encryption_key`, `*_kek`, `*_password`, `memory_db_url`,
`memory_db_owner_url`, `redis_url`) are write-only through the config API: a non-admin's
`GET /api/config` (and the WebSocket config push) leaves them out, and an admin's carries
each as an empty string, never the value; the stored state of the UI-managed ones comes from
`GET /api/config/api-keys` as booleans and lossy hints. Like every other key they are
admin-only to write.

`secure_store_kek`, `memory_encryption_key`, `email_credentials_key`, `cloud_credentials_key`,
`local_network_jwt_secret`, `local_admin_scope_id`, `local_admin_username`, `local_admin_former`,
all `*_oauth_*_client_secret`, `cloud_credentials_key`, `cloud_oauth_callback_base_url`,
`email_oauth_callback_base_url`, `mcp_oauth_callback_base_url`.

`local_admin_former` (default `None`) is what VAF called the machine owner before the present
account: `names` (what is kept by name still has to move, `vaf/auth/owner_claim.py`; empty when
it has), `names_done` (names that are finished; the ids of a contact's chats still contain them,
so no new account gets one; a name another account had by then is not among them),
`scopes` (no account had them when they were written down),
`placeholder_taken`, true once an account has the placeholder scope, `earliest_done`, true once
the folder of the owner's very first name ("Local Admin") was moved or turned out to be an
account's, and `admin_done`, the same for what is kept under the name `admin`.
`former_owner_scopes()` in `vaf/core/config.py` reads it.

`local_admin_scope_id` and `local_admin_former` are not sent to non-admins either: they name
another account, and no page reads them. `local_admin_username` is, because the Connections page compares it with the
signed-in name.

---

For the exhaustive list with inline rationale, read `DEFAULTS` in
[vaf/core/config.py](../../vaf/core/config.py) directly - it is the single source of truth.
