# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import copy
import os
import json
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from vaf.core import model_catalog as _model_catalog
from vaf.core.channels import CHAT_CHANNELS as _CHAT_CHANNELS
from vaf.core.channels import KNOWN_CHANNELS as _KNOWN_CHANNELS
from vaf.core.nesting import nesting_depth as _nesting_depth

# Single source of truth for legacy local-admin scope (before bootstrap sets real admin UUID)
LEGACY_LOCAL_ADMIN_SCOPE_ID = "00000000-0000-0000-0000-000000000001"

# Network settings whose change re-binds the servers: the tray restarts the backend and the
# proxy for them (vaf/tray.py on_config_changed and its file poll read this tuple).
NETWORK_RESTART_KEYS = (
    "local_network_enabled",
    "local_network_tls_enabled",
    "local_network_https_port",
    "local_network_port",
    "local_network_port_frontend",
)
# Network settings that change WHO is admitted. The access check reads them on every
# request; only the OS firewall has to be re-applied, so no restart.
NETWORK_ADMISSION_KEYS = (
    "local_network_allowed_networks",
    "local_network_vpn_only",
)


# ── Per-provider API models: derived from vaf/core/model_catalog.py ──────────
# `default` = used when the user hasn't picked a model; `fallback` = the static
# dropdown list shown when no live model fetch has happened (no key / offline /
# rate-limited). The live list (provider /v1/models) still takes precedence in the
# UI. The catalog is the one place a model or a price changes: this view, the
# web UI (GET /api/provider-models) and the spend estimate (cost.py) all read it.
# `local` is intentionally absent (GGUF models are discovered from disk).
PROVIDER_MODELS: dict[str, dict] = _model_catalog.provider_models()

# Config keys that hold an API model id. A saved id the provider has retired is
# moved to its successor on load (model_catalog.migration_target).
MODEL_ID_KEYS = tuple(f"api_model_{_p}" for _p in _model_catalog.CATALOG) + (
    "subagent_model",
    "thinking_model",
    "vision_model",
    "browser_agent_model",
    "voice_agent_model",
    "failover_backup_model",
)
# The provider each lane's model id is meant for: the lane's own provider key,
# where "" or "inherit" means the main `provider`.
MODEL_PROVIDER_KEYS = {
    "subagent_model": "subagent_provider",
    "thinking_model": "thinking_provider",
    "vision_model": "vision_provider",
    "browser_agent_model": "browser_agent_provider",
    "voice_agent_model": "voice_agent_provider",
    "failover_backup_model": "failover_backup_provider",
}
# The lane models read whenever they are set, on the provider their lane runs on, which
# is the main `provider` unless the lane has its own (`foreign_lane_models`). A switch of
# that provider leaves a model of the old one behind, which every read then drops with a
# warning, so the stored config is repaired instead. Named boundary, not in this list:
# `vision_model`, `voice_agent_model` and `failover_backup_model` are read as API models
# only with their own provider key set (and the local `voice_agent_model` is read with
# none, so a fit check against the main provider would reset a valid pick);
# `thinking_model` is read for the local model only, and a GGUF pick must survive a trip
# to an API provider and back. When their own provider changes, the Settings selects
# reset them.
LANE_MODEL_KEYS = ("subagent_model", "browser_agent_model")


def _same_json(a, b) -> bool:
    """Equal values of equal types, all the way down: ``==`` holds ``True == 1`` and
    ``0 == 0.0``, so a stored ``1`` would count as the ``True`` a body sent. Floats still
    compare by ``==``, so ``-0.0`` counts as ``0.0``.

    A value nested too deep to walk counts as changed rather than raising: a body may nest
    a value hundreds of levels deep (``json.loads`` accepts thousands), and the comparison
    runs on every save. The same object on both sides is equal without a walk, which is the
    case for every key a strip leaves alone."""
    try:
        return _same_json_walk(a, b)
    except RecursionError:
        return False


def _same_json_walk(a, b) -> bool:
    if a is b:
        return True
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same_json_walk(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same_json_walk(x, y) for x, y in zip(a, b))
    return a == b


class Config:
    # In Docker mode, use dedicated config volume (NOT VAF-Space!)
    # VAF-Space = User data (NAS-like storage)
    # VAF-Config = System secrets (encryption keys, JWT) - admin only
    _docker_mode = os.environ.get("VAF_DOCKER_MODE", "").lower() == "true"
    _config_dir = os.environ.get("VAF_CONFIG_DIR", "/vaf-config")
    
    if _docker_mode and os.path.exists(_config_dir):
        APP_DIR = Path(_config_dir)
    else:
        APP_DIR = Path.home() / ".vaf"
    
    CONFIG_FILE = APP_DIR / "config.json"
    
    DEFAULTS = {
        "config_format_version": 1,  # bumped by vaf/core/migrations.py when the config format changes
        "update_check_on_start": True,  # one-line "update available" hint at startup (vaf update)
        "update_include_prereleases": None,  # `vaf update` prerelease tracking: None=auto (track prereleases iff the installed build is itself a prerelease), True=always, False=stable-only
        "web_search_cache_enabled": True,        # serve identical web_search queries from a short-lived cache
        "web_search_cache_ttl_seconds": 900,     # 15 minutes
        "git_coauthor_enabled": True,            # Co-authored-by trailer on commits VAF authors (project versioning, coder final commit, GitHub file commits); toggled from chat via set_git_coauthor
        "git_coauthor_identity": "VAF Agent <noreply@veyllo.app>",  # trailer identity; empty string disables the trailer like git_coauthor_enabled=False
        "model": "auto",  # "auto" = VRAM-adaptive local default: Qwen3.5-4B (<=10 GB VRAM) or Qwen3.5-9B (>10 GB), unsloth GGUF, quant auto-picked. Or set an explicit "repo/file.gguf".
        "provider": "local",
        "gpu_layers": -1,
        "auto_install_gpu": True,  # On an NVIDIA GPU without CUDA, auto-install CUDA llama-cpp-python (no terminal prompt). Set false to stay on CPU.
        "model_health_guard_enabled": True,  # Per-chat stuck-model score (vaf/core/model_health.py): one re-run with a forced tool call when a model keeps announcing work it never does, then an honest note. Admin-only (GLOBAL_CONFIG_KEYS).
        "empty_response_retry_enabled": False,  # Local "Empty response detected -> snapshot and retry". OFF by default (noisy + false positives from messy <think>, esp. in background thinking runs). API empty-handling is unaffected.
        "action_tag_enabled": False,  # The <Action> declaration tag (model announces the tool before calling it; UI Action panel). OFF by default: not needed currently, and small local models (e.g. Qwen/Gemma 4B) tend to emit the <Action> block and then stop instead of calling the tool. Soft/optional convention -- nothing breaks when off (code + parser stay). See docs/agents/ACTION_TAG.md.
        "n_ctx": 32768,  # Minimum supported context window; load() clamps lower values up to this.
        "n_parallel": 0, # 0 = Auto-detect based on VRAM (1 or 2); Set to 1 to force sequential if crashing
        "llama_cache_ram": 4096,  # Prompt cache size in MB. 0 = disabled. -1 = auto (40% free RAM, cap 8192).
        "temperature": 0.7,
        # Local-generation sampling (llama-server). A repetition penalty + top_p/top_k prevent degenerate
        # loops where a reasoning model repeats the same text until it fills the context. Cloud APIs ignore
        # these (they are sent only on the local path).
        "repeat_penalty": 1.1,
        "top_p": 0.95,
        "top_k": 40,
        "max_generation_tokens": 10000,  # per-call output cap on local generation; bounds a runaway loop
        # The same cap for the API lanes, which had it hardcoded three times over
        # at a value no setting could reach. A reasoning model spends this budget
        # on thinking before it writes a word, so a cap sized for an answer cuts
        # the answer off. A provider that refuses the figure is retried once at a
        # safe one, so raising this cannot break a model that caps lower.
        "api_max_response_tokens": 16384,


        # AI Provider Settings
        # Options: "local", "veyllo", "openai", "anthropic", "deepseek", "google", "openrouter"
        "provider": "local",
        # Base URL for the Veyllo API (OpenAI-compatible). Overridable for staging/self-host.
        "veyllo_base_url": "https://api.veyllo.app/v1",

        # API Keys (Base64 encoded for basic obfuscation - NOT encryption!)
        # For production, consider using system keyring for API keys and tokens.
        "api_key_veyllo": "",  # Veyllo API server coming later
        "api_key_openai": "",
        "api_key_anthropic": "",
        "api_key_deepseek": "",
        "api_key_google": "",
        "api_key_openrouter": "",
        # ElevenLabs: speech only (TTS/STT via speech_api.py). NOT an LLM
        # provider - never add it to PROVIDER_MODELS or the LLM provider UI.
        "api_key_elevenlabs": "",
        # Web Search API Keys (optional; when set, used before scrape/DDG)
        "api_key_brave_search": "",
        "api_key_google_search": "",
        "google_search_engine_id": "",
        
        # API Model Selection per Provider
        # Defaults derive from PROVIDER_MODELS (single source of truth — see top of file).
        "api_model_veyllo": PROVIDER_MODELS["veyllo"]["default"],
        "api_model_openai": PROVIDER_MODELS["openai"]["default"],
        "api_model_anthropic": PROVIDER_MODELS["anthropic"]["default"],
        "api_model_deepseek": PROVIDER_MODELS["deepseek"]["default"],
        "api_model_google": PROVIDER_MODELS["google"]["default"],
        "api_model_openrouter": PROVIDER_MODELS["openrouter"]["default"],

        # Vision provider: who turns images into text (vaf/core/model_roles.py resolves it).
        # Admin-only, like every `vision_` key (prefix in GLOBAL_CONFIG_KEY_PREFIXES).
        # Empty = the main provider when it can read images, else no vision at all: nothing
        # falls back to another vendor by itself. Example: primary = deepseek (no vision)
        # -> vision_provider = google / openai / anthropic.
        "vision_provider": "",   # "veyllo"/"google"/"openai"/"anthropic"/"openrouter", or "local":
                                 # the llama server is launched with the model's mmproj projector
                                 # (backend.resolve_mmproj_for) and sees images itself.
        "vision_model": "",      # e.g. "gemini-2.5-flash", "gpt-5.6-terra"; empty = provider default
        # Local vision projector ref "owner/repo/file.gguf"; empty = derived from the
        # model's known repo (mmproj-F16.gguf). Admin-only: it is a server LAUNCH argument.
        "vision_local_mmproj": "",
        # Browser-agent LLM lane - vision_provider pattern: "" = ride the main
        # provider and its model. Any API provider id = browser runs use that
        # provider (with browser_agent_model, empty = that provider's default)
        # regardless of the chat model. The browser loop needs strict
        # structured output on every step and gains more from NATIVE vision
        # than chat does (scrolling and layout are spatial decisions): a
        # dedicated strong vision model here upgrades browser work without
        # changing what the person chats with. Vision-capable lane model =
        # the run sees screenshots (use_vision auto); otherwise the run
        # degrades gracefully: vision_provider describes screenshots on
        # demand, and with no vision at all it continues DOM-only. Admin-only
        # (`browser_agent_` prefix in GLOBAL_CONFIG_KEY_PREFIXES).
        "browser_agent_provider": "",
        "browser_agent_model": "",
        # Voice-agent LLM lane (live call first layer) - vision_provider pattern:
        # "" = ride the main provider (local main = time-share the one llama server);
        # "local" = a DEDICATED local GGUF for the call (the one server SWAPS models:
        #           voice model during the call, main model while a delegated task runs
        #           - never two servers, never two concurrent inferences);
        # any API provider id = the call runs on that API regardless of the main provider.
        # Owner-approved adaptive voice learning: a YES to "was that your
        # voice?" (authenticated web/messenger answer) feeds the confirmed
        # segment into the owner profile (speaker_id.add_owner_sample:
        # similarity floor, sample cap, enrollment-weighted blend). The
        # voice itself can never trigger this. Kill switch, default on.
        "speaker_id_adaptive_enabled": True,
        "voice_agent_provider": "",
        # For "local": a downloaded model filename from models/, picked in
        # Settings > Voice (empty = the recommended default, see voice_model.py;
        # fetched on selection). A full HF ref "owner/repo/file.gguf" is still
        # accepted (back-compat). For an API provider: model name (empty = provider default).
        "voice_agent_model": "",
        # Image downscaling before send: full-res photos make providers 500 and waste tokens.
        # Only images whose longest edge exceeds max_edge are shrunk (small images untouched).
        "vision_image_max_edge": 2000,      # px; OpenAI internally caps high-detail at ~2048
        "vision_image_jpeg_quality": 85,    # re-encode quality when downscaling
        # Vision strategy for chat images (token-efficient by default):
        #   "description_tool" — the main model is TEXT-ONLY. An attached image is run once
        #       through the vision backend → a base description that is injected as text; the
        #       model calls the analyze_image tool to inspect the image on demand. No raw bytes
        #       are ever re-sent to the main model. Works even with non-vision main providers.
        #   "inline_multimodal" — legacy: send the raw image straight to a multimodal main model.
        "vision_mode": "description_tool",
        "vision_description_max_tokens": 1024,  # output bound for the base description + analyze_image

        # OpenAI-compatible request resilience (openai/deepseek/openrouter/local).
        "api_retry_attempts": 2,            # VAF-level retries on transient 5xx/timeout (atop the SDK's own)
        "api_timeout_connect": 20.0,        # s — bound connect so a huge upload can't hang
        "api_timeout_write": 120.0,         # s — bound the upload (request body) phase
        "api_timeout_read": 600.0,          # s — KEEP generous: reasoning models stream for minutes
        "api_timeout_pool": 20.0,           # s — connection-pool acquire
        "api_retry_after_max": 30,          # s — cap honored on a 429 Retry-After header (avoid huge sleeps)
        "api_rate_limit_wait_max": 60,      # s - total wall-clock a 429 (rate limit) may spend waiting+retrying before the error surfaces; 0 disables 429 retries. Distinct from api_retry_attempts, which counts 5xx/timeout retries: a rate-limit window drains on its own schedule, so it is budgeted in seconds, not attempts

        # Provider failover (Settings → Advanced → Failover). Off by default → no behaviour change.
        # On a failure BEFORE the first token, the request is retried down a provider chain.
        "failover_level": "off",            # "off" | "basic" (→local) | "balanced" (→backup→local) | "maximum"
        "failover_backup_provider": "",     # provider id for the backup API link (e.g. "anthropic"); "" = none
        "failover_backup_model": "",        # model for the backup link; "" = that provider's default
        "failover_local_model": "",         # GGUF filename for the local link; "" = auto
        "failover_timeout_s": 30,           # s — first-token deadline before failing over (0 = no extra deadline)
        "failover_triggers": [],            # subset of ["timeout","rate_limit","server_error"]; [] = any error
        "failover_return_to_primary": True, # prefer the primary again on the next request after a failover
        "failover_recheck_after_s": 300,     # s - a link that just failed is SKIPPED for this long, then
                                             # retried once by the next ordinary request (0 = never skip)

        # Sub-Agent Provider Configuration
        "subagent_provider": "inherit",  # Options: "inherit", or any provider name
        "subagent_use_separate_provider": False,
        "subagent_model": "",  # Hybrid mode: model for tools/workflows (empty = same as main chat)
        # Global kill-switch for the chat-while-subagent-runs behavior (the SUB-AGENT ACTIVE
        # prompt block + UI hint). Renders only in API mode regardless (code gate: the MAIN
        # provider must not be "local" AND api_backend must be initialized — on local the
        # single llama server would serve two inferences at once). Admin-only via the
        # "subagent_" prefix in GLOBAL_CONFIG_KEY_PREFIXES.
        "subagent_concurrent_chat_enabled": True,
        
        # Auto-start the local engine's server (disable if only using APIs)
        "auto_start_local_server": True,
        # The engine of provider "local" (vaf/core/local_engine.py): "llama" = llama.cpp with a
        # GGUF, "vllm" = the VAF-managed vLLM (installed with `vaf engine vllm`). Every vllm_
        # key is a launch argument of that server, so all of them are admin-only.
        "local_engine": "llama",
        "vllm_model": "auto",                  # Hugging Face repo id; auto = by VRAM (Qwen3-4B-AWQ / Qwen3-8B-AWQ)
        "vllm_tool_call_parser": "",           # --tool-call-parser; empty = from the model family
        "vllm_reasoning_parser": "",           # --reasoning-parser; empty = from the model family, "none" = off
        "vllm_gpu_memory_utilization": 0,      # GPU memory share for vLLM; 0 = computed from free VRAM at launch

        # Tool Router cap — max number of tools passed to the agent per turn.
        # list_tools and search_tools are always included on top of this limit.
        # Lower = faster LLM inference + less context pollution. Range: 1–100.
        "router_max_tools": 12,

        # Terminal colour theme, shared by both terminal lanes. The catalog is
        # vaf/cli/themes.py; `t` in the app and `theme <name>` write this key.
        "theme": "vaf",

        # Terminal UI lane for `vaf run`: "app" opens the full-screen terminal
        # app, "modern" the prompt-toolkit lane, "classic" the plain prompt.
        # The `vaf run --classic` flag overrides this per invocation.
        "tui_mode": "app",

        # UX toggles (opt-in; off by default – user must enable)
        # Auto open web search source links in the user's default browser (tabs)
        "ux_auto_open_links": False,
        # Auto open created output folders/files (file explorer / browser for html)
        "ux_auto_open_outputs": True,
        # Safety cap for tabs opened automatically
        "ux_auto_open_max_tabs": 8,
        # Voice capture in the terminal app: False = the transcript is sent
        # immediately (the classic flow); True = it lands in the input box for
        # editing first. A ux_ key on purpose - per-user preference, not an
        # admin-gated speech_stt_* engine setting.
        "ux_voice_review": False,
        # Run each sub-agent in its own terminal window
        "sub_agents_in_separate_terminals": True,
                # Sub-Agent timeout settings
                "subagent_timeout_enabled": True,      # Enable/disable timeout for sub-agents
                "subagent_timeout_minutes": 120,       # Legacy IPC zombie-cleanup window (NOT the in-line wait)
                # Bounded tool execution: hard wall-clock limits for a single in-line
                # tool/sub-agent call so one blocking call can never freeze the worker.
                # Enforced by vaf.core.bounded_run.run_bounded.
                "tool_timeout_seconds": 120,           # generic in-process tool call
                "subagent_timeout_seconds": 300,       # research/coding/document sub-agent step
                "workflow_generation_timeout_seconds": 30,   # create_automation: bound the inline workflow-gen Agent (fast-fail to prompt-based; was 90s, too slow on reasoning providers)
                # Prompt-based automation runs: bound the whole turn (runaway guard). 180 was
                # unrealistic for real tasks (mails + searches + coder + delivery need minutes)
                # and produced timeout-then-double-delivery incidents; on timeout the runner now
                # waits a bounded grace for the abandoned worker before giving up honestly.
                "automation_run_timeout_seconds": 600,
                "librarian_timeout_seconds": 60,       # filesystem agent — should be fast
                "browser_timeout_seconds": 1800,       # worst-case hard cap (30 min); liveness is the real guard
                "tool_stop_poll_seconds": 0.5,         # how often the bounded wait checks stop/deadline
                # Liveness, not hard caps: a spawned sub-agent pulses a heartbeat every ~3 s.
                # If none arrives for this long, it's dead/stuck → kill the child + fail fast
                # (don't wait out the hard cap). This is the primary guard; the timeouts above
                # are only the worst-case ceiling.
                "subagent_liveness_timeout_seconds": 60,

                # Per-step workflow output validation: an opt-in LLM check that a content/agent
                # step's output actually fulfils the step's goal, retried with a correction hint
                # up to N times, then the last version is accepted and the workflow continues.
                "workflow_step_validation_enabled": True,      # global kill-switch
                "workflow_step_validation_max_retries": 3,     # retries before accepting the result

                # Result grounding: catch a reply that claims a concrete tool OUTCOME (succeeded /
                # failed / saved / "N results" / a specific error) the turn's actual tool results do
                # not support — including a result for a tool that was never run this turn. On a
                # mismatch the reply is bounced back for correction (capped, then it proceeds).
                "result_grounding_enabled": True,              # global kill-switch
                "result_grounding_max_retries": 2,             # unsupported verdicts per reply before the fixed note (N-1 corrections)

                # An outward message the agent prepares on the person's own web chat turn waits
                # for that person: a mail is parked as a draft, a WhatsApp message with an
                # explicit number is parked as a call, and both appear as a card to send or
                # discard. Only calls that can reach somebody else are held, and only on the web
                # chat: automations, workflows, channel turns and the Front Office lane send as
                # before, because nobody is there to click. Off means the old direct send.
                "outward_send_hold": True,

                # Current-step reminder: each turn, surface the agent's current plan step (the first
                # pending task in working memory) with the index to mark it done, so any model
                # follows its plan step by step instead of skipping or abandoning it. Silent when no
                # pending task exists (no nagging on plain chat).
                "plan_step_reminder_enabled": True,            # global kill-switch

                # Plan gate (main agent only): a state-changing tool (permission_level write or
                # dangerous, except python_sandbox) is blocked until a plan exists in working memory
                # — "explore freely (read/search), plan before you act". Satisfied in the same turn
                # by calling update_working_memory(plan=[...]) first; after plan_gate_max_blocks
                # consecutive blocks it proceeds anyway so nothing hard-locks. Sub-agents are never
                # gated (their own loops are untouched).
                "plan_gate_enabled": True,                     # global kill-switch
                "plan_gate_max_blocks": 3,                     # blocks before proceeding without a plan

                # Team-await note (main agent): when a reply claims the task is complete while a
                # sub-agent is genuinely still running (fresh heartbeat), the reply is KEPT as-is
                # (a streamed answer is never erased or regenerated) and a system note is appended
                # so the next turn does not build on a false "done". Crashed/stale sub-agents are
                # reaped first (check_zombies) so they never trigger the note.
                "team_await_enabled": True,                    # global kill-switch for the note

                # Anti-spin guard (main agent): a weak model can churn the bookkeeping tools
                # (update_working_memory / update_intent / add_task) over and over — re-planning
                # the same task with slightly varying text — without ever calling the tool that
                # does the actual work. The redundant-call block needs EXACT args and the emergency
                # breaker needs <5s, so neither catches this slow near-duplicate planning spin. We
                # count CONSECUTIVE bookkeeping calls (any other tool resets it): nudge at the
                # threshold, then disable tools for one turn so the model must act or answer.
                "anti_spin_enabled": True,                     # global kill-switch
                "anti_spin_max_planning_calls": 4,             # consecutive plan/intent calls before nudging
                "nonprogress_max_turns": 6,                    # consecutive read-only/verify-only tool turns before nudging then forcing an answer (catches the "verify forever" loop)
                # A2A rooms: two agents in one room wake each other on every frame, so two
                # polite models can keep thanking each other. This REPORTS and never stops -
                # halting unattended but legitimate work only moves the damage, and the hard
                # ceiling already exists as spend_budget_usd_per_day, per user and per day.
                # Counted PER ROOM and reset by a message from a real person; a timer or an
                # automation is not one.
                "room_unattended_report_enabled": True,        # global kill-switch
                "room_unattended_report_every_turns": 20,      # room-driven turns for ONE room without a human between messages to the owner (20, 40, 60, ...); work continues either way
                "a2a_room_ping_minutes": 60,                   # a room checks in on a member that has neither read nor written for this long (0 = never). Per PEER, addressed to that one, so a check-in never costs the whole room a turn. Host-side: the timer runs on the machine that holds the room.
                "a2a_room_invite_directory": True,             # room invite picker lists the other accounts' names for every signed-in account (False: admins only)
                "chat_step_wall_clock_seconds": 3600,          # MAIN-loop wall-clock BACKSTOP (1h): a single user turn can never grind past this (checked at each tool-turn boundary), independent of tool count/provider speed. Deliberately generous — the no-progress guard + per-tool timeouts stop the common case far earlier; this only catches a true infinite/zombie loop without ever aborting legitimate long work. Configurable.
                "max_tool_turns_per_step": 75,                 # Hard stop: tool turns ONE user turn may use before the loop protection ends it. The soft goal-reminder keeps its distance below it (min(50, cap-3)). Admin-only: a tenant must not raise their own budget.
                "tool_loop_unlimited": False,                  # Switch: disable the hard stop AND the wall-clock backstop entirely (spend budget still applies). Read by the agent loop since the loop-protection round but never registered; registered here so it is documented, admin-only and visible to Settings.

                # WHICH tools the coding agent is offered. The built-in whitelist lives in
                # vaf/core/coder_tools.py (CODER_ALLOWED_TOOLS) and is what these two keys
                # tune. Empty allowlist = use the built-in set; a non-empty one REPLACES it.
                # `_extra` is always added on top. Comma-separated tool names.
                # Both admin-only: which tools a build step may reach for is a capability
                # decision (the list deliberately excludes mail, messengers and calendars),
                # and `coder_` carries no admin gate of its own.
                "coder_tool_allowlist": "",
                "coder_tool_allowlist_extra": "",

                # Code audit inside the coding agent's loop (vaf.core.code_audit): after the
                # run's tasks are done the coder commits, reviews its own change with its own
                # model and works every verified problem as one more task, round after round,
                # until a round is clean, only findings it already tried remain, or this many rounds
                # ran. Both admin-only: every round is a set of model calls the instance
                # pays for.
                "coder_audit_enabled": True,
                "coder_audit_max_rounds": 50,

                # Out-of-order drift nudge: when the agent marks a later task done while an earlier
                # one is still pending, update_working_memory appends a soft "did you skip it?" hint
                # to its result (a reminder, never a block).
                "plan_drift_nudge_enabled": True,              # global kill-switch

                # Plan-without-tasks reminder: plan = the high-level approach, tasks = the concrete
                # tracked steps (steps never belong in the plan). When the agent has a plan but no
                # tasks, a per-turn line tells it to break the plan into tasks so each step is tracked
                # and enforced. Silent once any task exists (the current-step reminder takes over) or
                # when there is no plan (plain chat).
                "plan_without_tasks_reminder_enabled": True,   # global kill-switch

                # Pending-task auto-continue (main agent): when the model gives a final text answer
                # but still has pending tasks in working memory, re-inject the current-step nugget as a
                # system "continue" message and keep working INSIDE the same user turn instead of
                # yielding (otherwise the nugget only re-fires on the next user message and the task
                # list sits unworked). Shares the tool_turn_count budget (soft 50 / hard 75) — no
                # parallel counter. Brakes: a genuine question to the user (answer ends with "?"),
                # background thinking pass, and this kill-switch.
                "autocontinue_pending_tasks_enabled": True,    # global kill-switch
                # Stage-3 brake for the above: in the foreground Web UI a clarifying question is plain
                # text (no tool signal), so a tiny validation LLM judges whether the reply is a
                # blocking question to the user before auto-continuing. Off -> last-line "?" heuristic.
                "autocontinue_question_classifier_enabled": True,

                # Incident 2026-07-13 gates (both kill-switches, default on):
                # (a) a reply to a tracked background question that is not a CLEAR
                # affirmative must not mutate stored state or delegate destructive work;
                "proactive_reply_mutation_gate_enabled": True,
                # (c) once the agent's reply asked the user a blocking question, synthetic
                # drain turns must not launch new write-level tools until the user answers.
                "ask_first_drain_gate_enabled": True,

                # Task-overwrite guard: replacing the whole task list (tasks=[...]) while steps are
                # still pending can silently drop work in progress. The first such replace is bounced
                # once with the pending steps listed ("are you sure?"); a re-call within the window
                # confirms and proceeds. Never a hard lock.
                "task_overwrite_guard_enabled": True,          # global kill-switch
                "task_overwrite_confirm_window_seconds": 120,  # re-call within this window = confirmed

                # MCP native tools: discover the tools of servers in mcp_servers.json at startup and
                # register each as a native tool (mcp_<server>_<tool>). The raw mcp_call tool stays
                # available regardless. Discovery is parallel with a per-server timeout; a slow/hung
                # server is skipped and never blocks startup.
                "mcp_native_tools_enabled": True,              # global kill-switch
                "mcp_discovery_timeout_seconds": 5,            # per-batch discovery deadline
                # Override for the redirect_uri base of an MCP server's sign-in (e.g. behind a
                # reverse proxy); empty = the same rule as the email and cloud sign-ins.
                "mcp_oauth_callback_base_url": "",

                # Voice / STT Settings
                "stt_enabled": False,                  # Legacy STT toggle (kept: ORed with speech_stt_enabled in speech.py)
                "speech_stt_enabled": False,           # Enable Speech-to-Text (canonical; admin-only via speech_stt_ prefix)
                "speech_stt_engine": "docker",         # STT engine: "docker" (default) or "local" (faster-whisper)
                "speech_stt_docker_url": "http://localhost:5003",  # When engine=docker; STT container port 5003 (maps to 9000)

                # Cloud STT provider lane (mirrors vision_provider). "" = local engine above.
                # Consulted BEFORE speech_stt_engine; on API failure (402/429/timeout)
                # the local lane is used automatically (speech_api.py never raises).
                "speech_stt_provider": "",             # "" | "elevenlabs" | "openai"
                "speech_stt_api_model": "",            # "" = provider default (scribe_v2 / whisper-1)

                # STT (Whisper) - only when engine=local; keep "base" to avoid 20GB+ spikes
                "speech_stt_whisper_model": "base",    # faster-whisper: tiny, base, small, medium, large-v3

                # TTS Settings (Web UI uses Docker TTS by default; piper=local, system=pyttsx3, docker=HTTP in Docker)
                "speech_tts_enabled": False,           # Enable Text-to-Speech
                "speech_tts_engine": "docker",         # TTS engine: "docker" (default), "piper", or "system"
                "speech_tts_docker_url": "http://localhost:5002",  # Default/fallback TTS URL
                "speech_tts_docker_url_de": "http://localhost:5002",   # German voice (optional)
                "speech_tts_docker_url_en": "http://localhost:5004",   # English voice (optional)
                "speech_tts_docker_url_fr": "http://localhost:5006",   # French voice (optional)
                "speech_tts_chatterbox_url": "http://localhost:4123",  # When engine=chatterbox (HTTP TTS server)

                # Speaker identification (enroll-and-verify, sherpa-onnx local lane).
                # ON by default as a kill-switch only: the REAL opt-in is the explicit
                # enrollment - without a stored voice profile this flag is inert and
                # no model is ever loaded (fail-closed per profile, not per flag).
                "speaker_id_enabled": True,            # Master gate for voice-profile labeling
                "speaker_id_threshold": 0.60,          # Cosine score >= threshold -> the enrolled user
                "speaker_id_band": 0.05,               # Uncertainty band below threshold -> "unsure"
                "speaker_id_confirmation_enabled": True,  # Ask the owner on "unsure" (messenger/web card)

                # Voice reflex awareness (docs/agents/VOICE_REFLEX.md). User-writable
                # preferences (not admin/billing/security): they only scale a LOCAL
                # policy threshold and never redirect inference or spend API quota.
                "voice_awareness_activity": 0.5,       # ONE dial 0..1 (quiet..active): how readily the agent chimes in on interesting overheard talk. At 0 it only takes notes (never interrupts).
                "voice_awareness_topics": [],          # The owner's interest topics; a proactive chime-in must embedding-match one of these (empty = the agent never chimes in unprompted)
                "voice_semantic_endpoint_enabled": False,  # Server-side semantic turn-end (Smart Turn v3 ONNX, CPU): the browser streams mic PCM during a call and the server proposes the endpoint from prosody instead of a fixed silence timer. Off = today's browser timer only.

                # Cloud TTS provider lane (mirrors vision_provider). "" = local engine above.
                "speech_tts_provider": "",             # "" | "elevenlabs" | "openai"
                "speech_tts_api_model": "",            # "" = provider default (eleven_flash_v2_5 / gpt-4o-mini-tts)
                "speech_tts_api_voice": "",            # "" = provider default (ElevenLabs Rachel / OpenAI alloy)
                "tts_auto_speak": False,               # Auto-speak agent responses in browser
                
                # Librarian Agent settings
                "librarian_max_pdf_size_mb": 50,       # Max PDF size in MB (default: 50)
        "librarian_max_doc_size_mb": 20,       # Max Word/PowerPoint size in MB (default: 20)
        "librarian_max_excel_size_mb": 30,     # Max Excel size in MB (default: 30)
        "librarian_max_text_size_kb": 500,     # Max text file size in KB (default: 500)
        "document_conversion_docker_url": "http://localhost:5005",  # Gotenberg: DOCX/XLSX/PPTX → PDF (LibreOffice in Docker)
        "librarian_auto_chunk_large_files": True,  # Auto-chunk large files (default: True)
        "librarian_pdf_max_pages_preview": 50, # Max pages to show in preview (default: 50)
        "librarian_ocr_fallback_for_pdf": True,  # OCR scanned PDFs in the librarian read path (engine via ocr_engine: tesseract or the vision model)
        # Excel, Word and PowerPoint files are read in an isolated worker process each, all
        # under these four settings (vaf/core/workbook_pool.py, which holds the same defaults
        # for an embedder without a config file; a guard test pins the two together).
        # Admin-only by the `workbook_` prefix: the count and the memory are the machine's RAM
        # budget, and 0 removes the isolation for everyone.
        # Each has a VAF_WORKBOOK_* environment override.
        "workbook_workers": "auto",                                # Workers side by side ("auto" by free memory, N, or 0 = in this process, no limit)
        "workbook_worker_memory_mb": 1024,                         # Memory one load may add in its worker (at least 256)
        "workbook_worker_timeout_s": 60,                           # One request (a load, a model, a batch of rows), in seconds (at least 5)
        "workbook_min_free_mb": 512,                               # No new worker below this free memory
        # How formulas are recalculated after a workbook is saved (vaf/core/workbook_recalc.py,
        # DEFAULT_RECALC pinned by the same guard): "auto" (LibreOffice in a throwaway
        # container of the document service's image, else a LibreOffice installed here),
        # "container", "host" or "off". Admin-only by the prefix: the host lane runs a second
        # program on uploaded bytes outside a container, which an admin may forbid.
        "workbook_recalc": "auto",                                 # Recalculate formulas after a save: auto, container, host or off

        # System Settings
        "server_mode": False,                  # True = server installation (LAN always on, no desktop UI controls)
        "inference_profile": "local",          # local = models and speech containers may run here; api = none, everything via providers (vaf/core/inference_profile.py)
        "web_ui_enabled": True,                # False: the tray opens no desktop window; the web server serves the pages either way
        "web_ui_dir": "",                      # A folder of your own built web interface the server serves instead of VAF's own (web/out in a checkout, vaf/web_ui in a pip install); "" = VAF's own. Only `vaf server ui set|reset` writes it
        "server_persistence_enabled": False,   # Keep server running after exit
        "tray_autostart": False,               # Auto-start tray on OS login
        "debug_logs_enabled": True,            # Write domain logs, timeline and queue.log; ON by default (the log GC bounds disk use). No UI toggle - user opt-out via config.json.
        "parallel_main_workers": 1,            # Main headless workers (1=legacy serialized, 2=weighted-fair parallel)
        "queue_policy": "legacy",              # legacy | weighted_fair
        "queue_weight_interactive": 5,         # Used when queue_policy=weighted_fair
        "queue_weight_automation": 3,          # Used when queue_policy=weighted_fair
        "queue_weight_background": 1,          # Used when queue_policy=weighted_fair
        # Per-provider hard cap on effective concurrent workers (clamps parallel_main_workers by provider).
        "max_parallel_api_workers": 5,         # API providers: up to N users' turns run at once
        "max_parallel_local_workers": 2,       # local llama.cpp: keep <= server --parallel slots (VRAM safety)
        "server_idle_timeout": 15,             # Unload local model after idle seconds (Web UI / CLI)
        "telegram_idle_timeout": 120,          # Keep model loaded this long after last Telegram prompt when no Web connections (seconds)
        "telegram_debounce_seconds": 5,        # Wait this long for follow-up messages; combine into one prompt per chat

        # Thinking mode: background reflection when user idle
        "thinking_enabled": True,                              # Enable thinking mode when idle
        "thinking_idle_minutes": 10,                           # Start after this many minutes without activity
        "thinking_max_idle_age_hours": 168,                    # Upper bound: skip scope IDs silent longer than this (default 7 days). Filters stale/orphan web-session UUIDs that would otherwise run forever. 0 disables the cap.
        "thinking_check_interval_seconds": 60,                 # How often to check for idle users
        "thinking_automation_buffer_minutes": 10,              # Do not start if automation runs within this many minutes
        "thinking_max_duration_minutes": 30,                  # Max duration per thinking run (then release lock)
        "thinking_wait_nudge_minutes": 30,                     # If user does not reply to a question: send nudge after this many minutes
        "thinking_followup_max": 1,                            # Re-ask an unanswered PROPOSAL up to N times (pointed follow-up), then let the topic rest. 0 = never. Get-to-know questions, notices and offers are never followed up
        "thinking_ask_backoff_hours": 24,                      # After a declined or unanswered question: no new question for this long, doubled per further one within 7 days (capped at 168). 0 = no back-off
        "thinking_getto_cooldown_hours": 24,                   # At most one get-to-know question per this many hours. 0 = no cooldown
        "thinking_inbox_enabled": True,                        # Ladder rung: tell the user which chats and mails have waited a while for an answer (the inbox's own "waits" rule; no groups, no bulk mail). Runs during the ask back-off
        "thinking_inbox_cooldown_hours": 6,                    # Minimum gap between two inbox notices. 0 = no cooldown
        "thinking_inbox_min_wait_minutes": 120,                # A conversation is named only once its newest message has waited this long (and never after 7 days)
        "thinking_memory_tidy_enabled": True,                  # Ladder rung: OFFER to merge near-duplicate memories and unify tag spellings (never done unattended; the main agent runs memory_tidy on the user's yes)
        "thinking_memory_tidy_cooldown_hours": 72,             # Minimum gap between two tidy offers. 0 = no cooldown
        "thinking_memory_dup_similarity": 0.95,                # Memory-level cosine from which two memories of one scope are offered as near-duplicates
        "default_language": "",                                # Fallback language for backend canned phrases (vocab book) when the user has no preferred_language; empty -> 'en'
        "thinking_wait_skip_minutes": 40,                     # If still no reply after this many minutes: stop CHASING (no more nudges/escalation). The question record is kept for the main agent until thinking_reply_wait_ttl_hours
        "thinking_reply_wait_ttl_hours": 12,                  # How long a background question stays understandable: a waiting-for-reply latch older than this is expired at read time, so a stale one cannot claim a later message as its reply; 0 disables
        "workflow_agent_step_timeout_seconds": 1800,          # Worst-case hard cap for a heavy agent step (coder/research/document) INSIDE a workflow; dead children are caught much earlier by heartbeat liveness
        "workflow_identity_injection": "declared",           # Who a workflow's tools think is calling. 'declared' (default) = they pass the real one, distributed by each tool's identity_kwargs; 'legacy' = the four consumers that never passed an identity keep passing none, i.e. a saved workflow runs as the machine owner whoever started it. Only 'legacy' and 'off' count as a rollback - any other value means 'declared', because 'as before' is the leaky state. NOT a boolean: the three lanes that always passed an identity are unaffected either way
        "thinking_nudge_activity_minutes": 5,                # Do not nudge if user was active on any channel in the last N minutes
        "thinking_provider": "inherit",                      # AI provider for thinking mode ('inherit' or e.g. 'openai', 'local')
        "thinking_model": None,                              # Specific model for thinking mode (None = use provider default)
        "thinking_cooldown_minutes": 110,                    # After a thinking run completes: wait this many minutes before starting another
        "thinking_gc_hours": 12,                              # GC deletes thinking-mode sessions older than this many hours
        "thinking_quiet_hours_enabled": False,               # Do not run thinking mode during quiet hours (local time)
        "thinking_quiet_hours_start": "23:00",                # Quiet period start (HH:MM, 24h); e.g. 23:00 = 11 PM
        "thinking_quiet_hours_end": "07:00",                 # Quiet period end (HH:MM, 24h); e.g. 07:00 = 7 AM (overnight span supported)
        "thinking_gate_enabled": True,                       # Completion gate: nudge once if a captured note/todo is still unhandled before thinking_done
        "thinking_read_cap_enabled": True,                   # Block excessive read/gather tool calls in a thinking run (memory_search/web_search spin etc.)
        "thinking_read_cap_per_tool": 3,                     # Nth call of a read tool (memory_search/web_search/list_*) within one step is blocked
        "thinking_no_progress_turns": 5,                     # After this many turns with no decisive (act/ask/clear) tool, force a single-tool decision
        "thinking_max_turns": 8,                             # Outer run-loop turns: turn 0 gathers, the rest walk the proactive ladder (clamped 1-10, and never below thinking_no_progress_turns + 2)
        "thinking_max_tool_turns": 15,                        # Tool-result cycles allowed inside ONE background step (the main chat uses a far higher cap)
        "thinking_automation_review_enabled": True,          # Ladder rung: once the user has several automations, review the EXISTING ones instead of proposing another
        "thinking_automation_review_min_automations": 3,     # Enabled automations from which the review rung takes over from "propose a new one"
        "thinking_relevance_enabled": True,                  # Ladder rung: check whether anything current CHANGES a plan the user has stated (impact, never a news digest)
        # Minimum gap between two relevance notices. FREQUENCY ONLY - it is not what stops the same
        # thing being reported twice. Three mechanisms already do that, and none of them is a clock:
        # the declined-questions log (30 days, injected as "DO NOT ask these again"), the semantic
        # dedup gate (the rung delivers in mode "grounded", and _recent_question_texts feeds it BOTH
        # recent requests and that declined log), and the self-disable after 2 declined of the last
        # 10. Sized at 72h this key was doing a job it does not have, and doing it far too bluntly:
        # a finding about tomorrow would have waited three days. Six hours bounds a burst while
        # keeping a genuinely time-critical finding same-day.
        "thinking_relevance_cooldown_hours": 6,
        "model_unload_idle_minutes": 30,                     # Desktop only: unload the local model after the user is really away (no message) this long, once thinking is idle. Server/headless never unloads.
        "thinking_proactive_enabled": True,                  # When the floor (notes/todos) is clear, run a proactive memory-mined suggestion scan (Stufe 2)
        "thinking_proactive_evidence_min_chars": 24,         # Evidence-gate (LOCAL/weak model): a proactive suggestion's message/details must quote >= this many chars verbatim from real retrieved memory/history
        "thinking_proactive_evidence_min_chars_api": 12,     # Evidence-gate when the thinking run uses a HOSTED/strong model (fabricates rarely -> lenient bar); selected automatically by provider
        "thinking_proactive_min_runs": 6,                    # DEPRECATED: rate-limiting no longer silences runs (silence is never the goal); repeats are prevented by the recent/declined dedup prompts. Unused.
        "thinking_proactive_memory_k": 4,                    # Per-query top-K when the proactive step pre-fetches real memories to hand the model (it may also memory_search once itself)
        # Semantic de-duplication of proactive questions: text-based "don't repeat" only blocks the same wording,
        # so the model kept re-asking the SAME topic reworded (always "work/VAF"). This embeds the candidate
        # question and rejects it when it is too similar to a recently asked/declined one, forcing the model to
        # pick a genuinely different area. Reuses the SAME embedding singleton the run already uses every run
        # (no new vector lane); fail-open; a per-run rejection budget guarantees a question still lands.
        # The cutoff is DERIVED from the pool's own nearest-neighbour distribution, not fixed: an absolute
        # cosine has no stable meaning across embedding models, and on an anisotropic one every pair of
        # same-language questions scores high regardless of topic. Measured with all-MiniLM-L6-v2 on a real
        # 12-question pool: unrelated candidates 0.872-0.912, pool self-similarity minimum 0.800 - a fixed
        # 0.80 therefore rejected everything. `memory_embedding_model` is configurable, so a fixed number
        # would break the same way on the next model swap.
        "thinking_question_dedup_enabled": True,             # Master kill-switch for the semantic question-dedup (also requires memory_enabled)
        "thinking_question_similarity_threshold": 0.80,      # FLOOR for the derived cutoff (keeps a very broad pool from rejecting genuinely different questions)
        "thinking_question_similarity_percentile": 90,       # Cutoff = this percentile of the pool's nearest-neighbour similarities
        "thinking_question_similarity_max": 0.97,            # Absolute ceiling: at/above this it is near-identical TEXT in any model -> always reject
        "thinking_question_similarity_min_pool": 3,          # Below this many recent questions there is nothing to calibrate against -> gate stands down
        "thinking_question_similarity_runs": 12,             # Compare against questions asked within this many recent runs
        "thinking_question_similarity_max_compare": 12,      # Hard cap on how many recent questions are embedded/compared per turn (leak/cost bound)
        "thinking_getto_max_attempts": 3,                    # Dedup rejections allowed per RUN before the next question is delivered as-is (spent inside the gate, where the retry happens)

        # Garbage Collector Settings
        "gc_enabled": True,                    # Enable automatic temp file / log cleanup
        "gc_interval_hours": 12,               # Run GC every N hours
        "gc_max_age_hours": 48,                # Delete files older than N hours
        # Security logs are an AUDIT TRAIL, so they outlive ordinary logs by a wide
        # margin. They share the app log directory and the dated-name convention, so
        # without their own retention the 48-hour rule swept them up - measured: not a
        # single security_events_*.jsonl survived on this machine. A trail that erases
        # itself after two days cannot answer "what happened last week".
        "security_log_retention_days": 14,     # Security logs are kept this long (audit trail)

        # Cloud Storage Sync Settings
        "cloud_sync_enabled": False,                               # Enable cloud storage sync feature
        "cloud_sync_interval_minutes": 15,                         # Background sync interval
        "cloud_sync_max_file_size_mb": 100,                        # Max file size to sync (MB)
        "cloud_sync_conflict_resolution": "last_write_wins",       # "last_write_wins" or "keep_both"
        "cloud_oauth_google_client_id": "827949283932-0l83lmf1ip671vqta9d6m9k2fa4gii42.apps.googleusercontent.com",  # Built-in client ID for developers; UI shows empty so users aren't confused
        "cloud_oauth_google_client_secret": "",                    # Optional — Desktop apps don't require a secret
        "cloud_oauth_microsoft_client_id": "",                     # OneDrive OAuth client ID
        "cloud_oauth_microsoft_client_secret": "",                 # OneDrive OAuth client secret
        "cloud_oauth_dropbox_client_id": "",                       # Dropbox OAuth app key
        "cloud_oauth_dropbox_client_secret": "",                   # Dropbox OAuth app secret
        "cloud_credentials_key": "",                               # AES-256 key for cloud credential fallback (auto-generated)
        "cloud_oauth_callback_base_url": "",                       # Override redirect_uri base (e.g. for proxy)
        "cloud_config": None,                                      # Cloud account list (local admin)
        "cloud_config_by_user": {},                                # Per-user cloud account lists

        # Memory System Settings (RAG + Vector Search)
        "memory_enabled": True,                                    # Enable memory system
        "memory_rag_refine_query": True,                           # Refine vague queries (e.g. "who am I") for better RAG hits
        "memory_rag_k": 5,                                        # Max RAG snippets per query (1-20); applies to chat, gateway, automation
        "memory_rag_threshold": 0.3,                               # Min relevance score (0.0-1.0); only snippets >= this % are in RAG results. 0.3 = 30%
        # At-rest encryption of the file stores (chats, context archives, handoff
        # bundles, sub-agent queue, working memory). Reading always tolerates BOTH
        # forms, so older plaintext chats keep opening and turning this off does not
        # strand the files already encrypted. Embedders set it per deployment.
        "cli_password_gate": True,                                 # Interactive terminal (vaf run / TUI) asks for the admin password. Scripts, -p, tray and automations never do
        "secure_store_kek_backend": "auto",                        # Where the master key lives: "auto" (keyring on Windows where chmod protects nothing, file elsewhere), "file" (0600), or "keyring" (OS keyring)
        "allow_plaintext_at_rest": True,                           # Accept files WITHOUT the encryption header on read. Needed while migrating; the sweep turns it off after a clean pass
        "context_copy_sweep_done": False,                          # Set by the start-up sweep after its one pass that drops a chat's saved context state shared with another chat (vaf/core/at_rest_migration.py)
        "file_encryption_enabled": True,
        "backup_dir": "",                                          # Where `vaf backup` writes its encrypted backups ("" = <data dir>/backups). Held owner-only
        "backup_schedule": "",                                     # Backups by themselves: "daily", "weekly" (Sunday), "off"; "" = never chosen (off; `vaf server provision` makes it daily). vaf/core/backup_schedule.py
        "backup_time": "03:00",                                    # Time of day (HH:MM) of the scheduled backup, in the admin's own timezone
        "backup_keep_daily": 7,                                    # Retention after each scheduled backup: the newest backup of each of the last N days ...
        "backup_keep_weekly": 4,                                   # ... of the last N ISO weeks ...
        "backup_keep_monthly": 6,                                  # ... and of the last N months (grandfather-father-son); the newest backup always stays
        "prompt_log_full_enabled": False,                          # Log the ENTIRE assembled system prompt (profile, retrieved memories, contacts) to prompt_*.log. Debug only
        "context_archive_max_age_days": 14,                        # Age sweep for pre-compression conversation snapshots (0 = keep forever)
        "context_compress_tokens": 45000,                          # "Context effort": API providers only: compress the history once it exceeds this token budget, instead of waiting for the model window. Pay-per-token bill grows with EVERY resent token, so the window (128k) is the wrong ceiling. Settings offer it as fixed rungs from 8000 up to the model's real window (vaf/core/context.py). 0 = window-based only
        "cross_chat_hint_enabled": True,                           # Cross Chat Hint: pointers from this user's OTHER chats, below the RAG snippets
        "cross_chat_hint_k": 2,                                    # Max cross-chat hints per turn (0 disables the lane entirely)
        "cross_chat_hint_min_terms": 2,                            # Distinct query terms a chat must match; a single rare term also qualifies
        "cross_chat_hint_min_score": 0.45,                         # Min share of the question's informative terms a chat must cover (0.0-1.0)
        "cross_chat_hint_max_age_days": 30,                        # Chats older than this are not scanned
        "memory_hybrid_enabled": True,                             # Long-term RAG: enable vector+lexical hybrid fusion (RRF)
        "memory_hybrid_rrf_k": 60,                                 # RRF denominator constant (typical default: 60)
        "memory_hybrid_lexical_k": 20,                             # Max lexical candidates retained before fusion
        # Max lexical rows scanned for hybrid retrieval. Rows come UNORDERED,
        # so a store larger than this cap gets an arbitrary partial lexical
        # lane: measured 2026-08-19 on a 1017-chunk store, the old cap of 400
        # cost 6 of 26 golden questions (hit@1 12->18 when lifted). 2000 is
        # the clamp ceiling in rag.py; per-query cost is decrypt+score, a few
        # ms per thousand rows.
        "memory_hybrid_lexical_scan_limit": 2000,
        "memory_profile_cache_chars": 4000,                        # Admin-only. Ceiling on the `known_facts` block, the retrieved user-profile summary that is injected into EVERY system prompt. Measured 2026-09-03: it stood at 9,471 characters and had grown 38% in 20 days with nothing bounding it, more than a third of the whole system message. Cut at a line boundary at the writer AND at the reader, so an oversized cache from before the ceiling is bounded on the next turn rather than on the next refresh. 0 = no ceiling (vaf/memory/rag.py, vaf/core/system_prompt.py)
        "memory_hybrid_lexical_min_score": 0.05,                   # Min lexical score (0.0-1.0) before fusion; 0.05 filters zero-overlap noise conservatively
        "memory_auto_capture": False,                               # DISABLED: Auto-capture causes memory spikes (investigating)
        "memory_compaction_enabled": True,                          # Session compaction: prompt to store durable memories every N turns
        "memory_compaction_interval": 15,                           # Run compaction every N user/assistant turns
        "memory_compaction_max_tokens": 4000,                       # Max tokens for compaction LLM reply (more MEMORY: lines; API/local/server)
        "resume_compaction_enabled": True,                          # Append deterministic resume block after context compression/checkpoint
        "memory_db_url": "postgresql://vaf:vaf_dev_secret@localhost:5432/vaf_memory",  # App DATA connection (per-user). At the RLS cutover this becomes the non-superuser role.
        "memory_db_owner_url": "",                                  # Owner/superuser DSN for DDL/migrations/global stats. Empty -> falls back to memory_db_url (correct before cutover); at cutover set this to the OWNER dsn while memory_db_url switches to the non-super role.
        "memory_encryption_key": "",                               # AES-256 key (Base64). Minted once when a CLEANLY-PARSED config genuinely lacks it; an unreadable config refuses to mint (vaf/memory/crypto.py)
        # Multilingual by default; the reembed startup hook migrates existing
        # stores and PINS the previous model until every row is re-embedded,
        # so flipping this default never mixes vector spaces (vaf/memory/reembed.py).
        "memory_embedding_model": "intfloat/multilingual-e5-small",
        "memory_auto_connect_threshold": 0.7,                      # Cosine similarity threshold for auto-connections
        "memory_chunk_size": 512,                                  # Chunk size in tokens
        "memory_chunk_overlap": 50,                                # Chunk overlap in tokens
        "memory_db_echo": False,                                   # Enable SQL query logging (debug)
        # Attachment RAG lane (session-scoped, ephemeral, isolated from long-term memory lane)
        "attachment_rag_enabled": True,                             # Attachment lane enabled by default after staged stability validation
        "attachment_rag_k": 4,                                      # Top-k attachment snippets per query (1-12)
        "attachment_rag_threshold": 0.28,                           # Min similarity for attachment snippet retrieval
        "attachment_rag_lexical_min_score": 0.05,                   # Min lexical score for attachment lexical retrieval (safe mode + hybrid lexical candidates)
        "attachment_rag_ttl_hours": 24,                             # TTL for ephemeral attachment index
        "attachment_rag_max_chars_per_doc": 24000,                 # Max chars per attached doc indexed into ephemeral lane
        "attachment_rag_snippet_chars": 900,                        # Max chars per retrieved attachment snippet inserted into prompt
        "attachment_rag_max_rss_gb": 4.0,                           # Hard guard: kill attachment lane when process RSS exceeds this limit
        # Hierarchical document indexing (two-tier: section summaries → chunks)
        "attachment_rag_hierarchical_enabled": True,                # On by default: build section index for large structured docs (vector mode only)
        "attachment_rag_hierarchical_min_chars": 4000,              # Min doc length to activate hierarchical indexing (chars)
        "attachment_rag_hierarchical_max_sections": 15,             # Max sections to index per document (2-50)
        "attachment_rag_hierarchical_coarse_k": 3,                  # Top-k sections selected in Tier 1 retrieval (1-10)

        # Document learning (learn_document + attachment transfer). Deliberate:
        # the DEFAULT is to learn EVERYTHING - a cap is opt-in (0 = no cap), and
        # when a cap bites, the tool's reply names the key and reports "X of Y"
        # instead of a bare success count. These keys existed only as inline
        # fallbacks before (silent 200 pages / 40 sections = 3.9% of a 1000-page
        # book learned and reported as success).
        "learn_document_max_pages": 0,                              # PDF pages extracted for learning; 0 = all pages
        "learn_max_sections": 0,                                    # Sections stored per document; 0 = all sections
        "learn_batch_pages": 10,                                    # Pages per learn batch (clamped 2-100): one progress tick + one DB commit
        "memory_document_extraction_max_tokens": 1200,              # Max tokens per per-section extraction LLM call (clamped 400-4000 in agent.py)

        # OCR for scanned PDFs (resolver: pdf_extract.resolve_ocr_engine).
        "ocr_engine": "auto",                                       # "auto" (tesseract if present, else vision model), "tesseract", or "vision"
        "ocr_vision_max_pages_per_call": 10,                        # Vision OCR = one model call PER PAGE; per-call cost guard, named in the output when it cuts

        # Redis Cache Settings
        "redis_url": "redis://localhost:6379/0",                   # Redis connection URL
        "redis_enabled": True,                                     # Enable Redis caching
        
        # Local Admin Settings (for localhost without login)
        # user_identity.json and RAG/memory scope use these when no auth (local only)
        "local_admin_scope_id": LEGACY_LOCAL_ADMIN_SCOPE_ID,  # Set to admin UUID by bootstrap; fallback for fresh installs
        "local_admin_username": "admin",  # Username for ~/.vaf/users/<this>/user_identity.json when local (WebSocket + HTTP API)

        # Local Network Settings
        "local_network_enabled": False,                            # Enable local network access (LAN only)
        "local_network_force_enabled": False,                      # If True, always keep local_network_enabled=True (cannot be turned off by UI/API)
        "local_network_port": 8001,                                # Backend port for local network
        "local_network_port_frontend": 3000,                       # No listener: the firewall's second port and the `next dev` port
        "local_network_firewall_enabled": True,                    # Enable OS firewall rules
        "local_network_jwt_secret": "",                            # JWT secret (auto-generated if empty)
        "local_network_jwt_expiry_hours": 720,                     # Admin-only. A network sign-in's lifetime at most, in hours (30 days); the window on this machine always gets 30 days
        "local_network_session_idle_days": 7,                      # Admin-only. A sign-in from another device ends after this many days without use (1..365); not the window on this machine, not tokens for programs
        "local_network_rate_limit_attempts": 5,                    # Max failed login attempts
        "local_network_rate_limit_window_minutes": 15,             # Rate limit window in minutes
        "local_network_rate_limit_account_attempts": 10,           # Failed logins per account name, any address
        "local_network_tls_enabled": False,                       # Serve backend over HTTPS/WSS (need cert + key)
        "local_network_ssl_cert": "",                             # Path to PEM certificate file (e.g. cert.pem)
        "local_network_ssl_key": "",                              # Path to PEM private key file (e.g. key.pem)
        "local_network_https_port": 443,                           # Port for integrated HTTPS proxy (no Nginx); 8443 if 443 needs admin
        "local_network_allowed_networks": [],                      # Admin-only. Extra private networks (CIDR) admitted besides the local ones, e.g. 100.64.0.0/10 for Tailscale/NetBird; public networks are refused (vaf/network/binding.py inbound_policy)
        "local_network_vpn_only": False,                           # Admin-only. Admit the networks of the detected VPN interfaces instead of the local networks (plus the list above)
        
        # Docker Settings (Desktop Mode only)
        # Note: CLI mode (vaf run) always runs natively with full host access
        # Docker mode is only for Desktop/Tray mode for isolation
        "use_docker": True,                                        # Desktop: Run backend/frontend in Docker

        # Per-user browser pool: how many people may have a browser CONTAINER of
        # their own at the same time. Each instance is a real partition (own
        # profile volume, own docker network), so two users browse in parallel
        # instead of time-sharing one Chromium behind a lease and a scrub.
        # "auto" sizes the pool by free memory (each instance reserves its 2 GB
        # cap above the floor, two while memory is above the floor, at most 16);
        # an integer fixes the count; 0 turns the pool off and sends everyone
        # back to the shared container. The matching VAF_BROWSER_POOL_* environment variables
        # override these, so a deployment can pin them without writing the
        # config file.
        "browser_pool_max": "auto",                                # Concurrently running per-user browsers ("auto", N, or 0 = off)
        "browser_pool_min_free_mb": 2500,                          # Refuse a NEW instance below this free-memory floor
        "browser_pool_idle_seconds": 900,                          # Stop an unused instance after this long (data kept)
        "browser_pool_strict": False,                              # Refuse (busy) instead of falling back to the shared browser
        "browser_image_max_age_days": 14,                          # Rebuild the browser image with a fresh base beyond this age (0 = off)
        "sandbox_env_image_max_age_days": 14,                      # Rebuild the sandbox environment image with a fresh base beyond this age (0 = off)
        # Sandbox environments (vaf/core/environments.py, which holds the same defaults
        # for an embedder without a config file; a guard test pins the two together).
        "sandbox_env_max_per_user": 3,                             # Temporary + project environments one person may have (scratch not counted)
        "sandbox_env_memory_mb": 1024,                             # Memory per environment unless asked otherwise
        "sandbox_env_memory_max_mb": 4096,                         # The most memory one environment may ask for
        "sandbox_env_cpus": 1.0,                                   # CPU cores per environment
        "sandbox_env_pids": 512,                                   # Process limit per environment
        "sandbox_env_temp_ttl_hours": 24,                          # A temporary environment is removed this long after its last use
        "sandbox_env_idle_stop_minutes": 30,                       # A project environment with no running process is stopped after this
        "sandbox_env_min_free_mb": 1500,                           # No new environment below this much free memory (Linux)
        "sandbox_env_process_max_hours": 8,                        # A background process in an environment is ended after this
        "sandbox_env_network_max": "open",                         # The widest network an environment may ask for: none, registries, open
        "sandbox_env_registry_hosts": [                            # Hosts the registries proxy lets through
            "pypi.org", "files.pythonhosted.org",
            "registry.npmjs.org", "registry.yarnpkg.com",
            "github.com", "codeload.github.com", "objects.githubusercontent.com",
            "deb.debian.org", "security.debian.org",
        ],

        # Connections: Telegram (bot token, whitelist per user_scope_id)
        "telegram_config": None,                                   # { enabled, verified?, whitelist: [...] }; the bot token lives in the key ring (channel_secrets)
        # Connections: the Veyllo App (vaf/core/app_link). `enabled` is the channel's switch,
        # `relay_enabled` the admin's switch for the Veyllo relay (on from the factory; off
        # closes the relay connection and stops claims and push notices), `relay_api_base`
        # where the relay's API lives (admin-only through this block, never from a QR, the
        # app or the model), `relay_instance_id` the installation's relay instance (learned
        # at the first claim), `device_idle_days` after how many days without use a device
        # is removed. The relay secret lives in the key ring (channel_secrets).
        "veyllo_app_config": {"enabled": True, "relay_enabled": True,
                              "relay_api_base": "https://veyllo.app", "relay_instance_id": "",
                              "device_idle_days": 90},
        # Connections: WhatsApp (Baileys via Node, per-user auth). The linked account is the
        # AGENT's number; `whitelist` holds the numbers users chat FROM (main user per VAF
        # account), never the linked number itself. `reply_window_hours`: a number the agent
        # wrote to may answer for this long without being a contact (0 = off).
        "inbox_waits_threshold": 0.6,                                # Inbox: an inbound message waits for the person when its reply-expectation score (0..1, from the text, no model: question marks and request cues raise it, a thank-you or goodbye lowers it) reaches this. Lower = more chats wait, higher = fewer.
        "whatsapp_config": None,                                   # { enabled, inbound_to_agent, reply_window_hours (72), chat_sync_interval_sec (600), whitelist: [{ phone_number, user_scope_id, vaf_username }], lid_to_e164: {}, lid_to_e164_by_scope: { <scope>: {} }, lid_learned_by_scope: { <scope>: {} }, owner_control_by_scope: { <scope>: {} }, chat_activity: [] }
        # Per-user connection toggles (sliders). Only non-admins use this; admin uses global telegram/whatsapp/discord_config.enabled.
        "connection_enabled_by_scope": None,                       # { "<user_scope_id>": { "telegram": bool, "whatsapp": bool, "discord": bool } }
        # Channel ingress policy (default-deny / explicit pairing). `mode` has one value,
        # "paired_only": it is the floor, not a choice. Who else gets in is answered by the
        # channel's own `open_to_new_senders` (the Front Office switch) and by the owner's
        # decision about the person in the contact book. A stored "permissive" is read once
        # and coerced to the floor; the per-channel `allow_contact_fallback` said the same
        # thing as the contact's own decision, in a place nobody looked, and is gone.
        "channel_ingress_policy": {
            "mode": "paired_only",
            "throttle_seconds": 60,
            # One closed door per chat channel of the registry (vaf/core/channels.py).
            **{ch: {"mode": "inherit", "open_to_new_senders": False} for ch in _CHAT_CHANNELS},
            # Mail: an ingress-only Front Office channel (no bridge, no send tool). reply_mode
            # draft holds every answer for the owner's approval; opened_at is stamped by the
            # switch so mail from before it is never answered.
            "email": {"mode": "inherit", "open_to_new_senders": False,
                      "reply_mode": "draft", "opened_at": 0},
        },

        # Messaging-channel tool access. By default, channel sessions (Telegram/WhatsApp/Discord)
        # cannot use channel-restricted tools (browser_agent, python_exec, …) and have no
        # interactive confirmation path. When True, channel sessions get the SAME tools as the
        # main agent — channel restrictions and per-call confirmations are lifted — gated only by
        # the channel whitelist and the per-user admin check (admin_only tools still need an admin
        # session). Admin-only setting; default ON - channel sessions get the same tools as the main
        # agent, gated by the channel whitelist (paired_only) + the per-user admin check.
        "channel_tools_unrestricted": True,
        "tool_confirmation_bypass_admins": False,
        "spend_budget_usd_per_day": 0,                      # 0 = no cap (default). Per USER per day, estimated from token usage; the estimate is always recorded so you can measure before capping
           # hands-off for admins: skip the confirmation dialog (never the authorization stages); every bypass emits a gate_bypassed event


        # Periodic skill re-scan (post-install tamper detection): every N hours the security
        # scanner re-checks ALL installed skills on disk and updates their manifest scan blocks;
        # a worsened level raises a security event on the Overview dashboard. 0 disables.
        "skills_rescan_interval_hours": 5,

        # Arriving content (chat attachments, workspace and room uploads, messenger files,
        # mail attachments, cloud downloads) is hashed and checked against the machine-wide
        # known-bad list in vaf/core/threat_db.py. A hit is refused outright. False turns the
        # lookup off everywhere at once; the list itself is untouched.
        "upload_threat_scan_enabled": True,
        # The second, non-binding half: the static scanner's opinion on arriving text
        # (dynamic execution, pipe-to-shell, embedded keys, hidden bidi characters). It NEVER
        # blocks - it raises an `upload_flagged` event so an admin can decide. False silences it.
        "upload_scan_advisory_enabled": True,

        # Front Office: when True, replies to contacts (from_contact) require explicit approval in Web UI before sending.
        # Default False: contacts you added with "Can reach your assistant" get replies directly; set True to review each reply first.
        "front_office_contact_reply_require_approval": False,

        # Email connections: accounts only (no passwords/tokens in config).
        # Credentials stored in OS keyring or encrypted file (see vaf.core.credential_store).
        "email_config": None,  # { "accounts": [ { "account_id", "provider", "email", "enabled", "imap_host?", "imap_port?", "smtp_host?", "smtp_port?" } ] }
        "email_config_by_scope": None,  # { "<user_scope_id_uuid>": { "accounts": [...] } } — UUID-based per-user config (preferred)
        "email_config_by_user": None,  # { "<username>": { "accounts": [...] } } — legacy per-username config
        "email_credentials_key": "",  # AES key (Base64) for fallback encrypted file; auto-generated if empty
        "secure_store_kek": "",  # Key-encryption-key (Base64) for credential fallback when no master passphrase is set; auto-generated. See vaf.core.secure_store
        # SSRF guard for IMAP/SMTP: when False (default), refuse mail hosts resolving to
        # loopback/RFC-1918/link-local addresses. Admin-only (GLOBAL_CONFIG_KEYS).
        "email_allow_private_hosts": False,
        # Destination guard for the agent's own fetches (webfetch, download_file, web
        # search page reads, MCP, WebDAV): may they reach PRIVATE (LAN) addresses? On by
        # default - a home network is where a personal agent works - and every such fetch
        # is logged. Loopback and the cloud metadata service are refused regardless.
        # Admin-only (GLOBAL_CONFIG_KEYS). See vaf/network/egress.py.
        "egress_allow_private_hosts": True,
        # Agent-facing phishing filter (prompt-injection defense): suspicious mail is hidden
        # from mail tools while the Web UI still shows it with a warning. Instance-global,
        # admin-only (email_agent_ prefix in GLOBAL_CONFIG_KEY_PREFIXES). See vaf/tools/mail_utils.py.
        "email_agent_phishing_filter_enabled": True,
        "email_agent_phishing_score_threshold": 3,  # 1-10; messages at/above are hidden from the agent
        "email_agent_trusted_sender_domains": None,  # list[str] of From-domains that bypass the filter
        # Mail engine (vaf/mail/, docs/integrations/EMAIL_CLIENT.md). The write
        # flag and retention are instance-wide resource policy: admin-only.
        "mail_engine_write_enabled": False,  # allow server-side writes (flags/move/append) - separate switch by design
        # The mail answering lane (vaf/mail/inbound.py, FRONT_OFFICE.md): instance policy,
        # admin-only via GLOBAL_CONFIG_KEYS. A closed case reopens on a reply inside the
        # lock window and forks a linked new case after it; the caps bound how many
        # automatic answers one address can draw, whatever headers an autoresponder sends.
        "mail_case_lock_days": 30,
        "mail_auto_reply_max_per_address_per_hour": 3,
        "mail_auto_reply_max_per_address_per_day": 10,
        "mail_body_retention_days": 365,  # cached-body retention (headers are kept forever)
        "mail_store_encryption_key": "",  # AES key (Base64) for mail.db body blobs; auto-generated (PROTECTED)
        # Calendar sync (vaf/core/calendar_sync.py, docs/integrations/CALENDAR_INTEGRATION.md):
        # the sweep cadence and window decide the provider request volume for the whole
        # instance and the push flag whether VAF writes into connected calendars at all,
        # so all four are instance policy: admin-only via GLOBAL_CONFIG_KEYS.
        "calendar_sync_interval_minutes": 5,   # minutes between two sweeps of the calendar accounts
        "calendar_sync_past_days": 30,         # pull window: this many days back from now
        "calendar_sync_future_days": 365,      # pull window: this many days ahead
        "calendar_sync_push_enabled": True,    # write VAF-created changes into the connected calendar
        # Mail Composer (vaf/mail/composer.py): drafts and rewrites text in the mail
        # window's compose box. Draft only - it never sends. The budget keys bound how
        # much attacker-controlled thread text reaches a prompt, so they are policy,
        # not preference: admin-only via GLOBAL_CONFIG_KEYS.
        "mail_composer_enabled": True,
        "mail_composer_max_context_chars": 12000,  # total thread budget (clamped 2000-40000)
        "mail_composer_max_message_chars": 4000,   # per-message cap inside that budget
        "mail_composer_max_messages": 8,           # hard message-count cap
        # Output cap for the single call. On a thinking provider the reasoning counts
        # against it too (Veyllo spent 790 tokens deciphering one typo-ridden
        # instruction and had none left for the reply), so it is sized for that.
        "mail_composer_max_output_tokens": 2500,
        # Let the Composer consult the user's own long-term memory. Retrieval is keyed
        # on the USER's instruction only (never on mail text), so a mail cannot steer
        # what is pulled; the residual risk is disclosure INTO a draft the user then
        # sends, hence a switch. See _composer_knowledge in mail_routes.py.
        "mail_composer_memory_enabled": True,
        # Let the Composer quote older mail from OTHER threads, found by keyword over
        # the local FTS index. Default OFF: it widens what untrusted correspondence can
        # reach a prompt from "the thread you have open" to "anything matching a word
        # you typed", so it stays a deliberate choice. See _composer_related.
        "mail_composer_mailbox_search_enabled": False,
        # OAuth2: callback base URL must point to this backend (default http://127.0.0.1:8001). Set if behind proxy or different port.
        "email_oauth_callback_base_url": "",
        # OAuth2 client IDs (register app in Google Cloud Console / Azure; redirect_uri = {email_oauth_callback_base_url or http://127.0.0.1:PORT}/api/email/oauth/callback)
        "email_oauth_google_client_id": "",
        "email_oauth_google_client_secret": "",
        "email_oauth_microsoft_client_id": "",
        "email_oauth_microsoft_client_secret": "",
    }

    # Per-provider model metadata (single source — see module-level PROVIDER_MODELS).
    PROVIDER_MODELS = PROVIDER_MODELS

    @classmethod
    def get_default_model(cls, provider: str) -> str:
        """Default model id for an API provider (empty for local / unknown)."""
        return cls.PROVIDER_MODELS.get(provider, {}).get("default", "")

    @classmethod
    def get_fallback_models(cls, provider: str) -> list:
        """Static fallback model list for an API provider (used when no live fetch)."""
        return list(cls.PROVIDER_MODELS.get(provider, {}).get("fallback", []))

    # ── Config-file write safety ────────────────────────────────────────────
    # config.json is read and written by several processes at once (server,
    # tray, subagent children). A plain open("w") leaves a window in which a
    # concurrent reader sees a truncated file; load() then degrades to
    # DEFAULTS, and a caller like the memory-crypto key loader sees "no key"
    # on a LIVE installation (live incident: the memory encryption key was
    # silently re-minted and every already-encrypted row orphaned).
    # tmp+fsync+os.replace makes every read see either the old or the new
    # complete file; the file lock closes the read-modify-write lost-update
    # race between processes (precedent: vaf/core/secure_store.py).
    # The replace goes through secure_store._replace_with_retry: on Windows,
    # MoveFileEx refuses to replace config.json while any reader holds it open
    # (Python's open() never grants FILE_SHARE_DELETE), and every Config.get
    # opens it, so a bare os.replace failed a settings save with "Access is
    # denied" whenever another thread or process read the config at that
    # instant. The readers are transient; the bounded retry outlasts them and
    # a permanent denial still raises.
    # The other way round, a reader is refused in the last moment of a replace.
    # load() took that for a broken file and answered DEFAULTS, and a caller that
    # changed one key of them and saved wrote all defaults over the settings
    # (measured: provider, model and the sign-in secret gone). So a refused read
    # is waited out, then answered with what this process last read or wrote, and
    # a save writes nothing while the file cannot be read (_read_config_file).

    _filelock = None  # lazy singleton; filelock is reentrant per (instance, thread)
    # Guards the singleton's creation. Two first users at once each made a FileLock and the
    # later assignment replaced the earlier, so the thread holding the first one blocked on
    # its own flock in a nested _locked() (Config.save) until the timeout, and both went on
    # unlocked (measured: 10 s waits, then a lost update; tests/test_config_lock_first_use.py).
    _filelock_init = threading.Lock()

    @classmethod
    @contextmanager
    def _locked(cls):
        """Cross-process lock for config read-modify-write spans. set() ->
        save() nests cleanly (reentrant). Degrades to unlocked on timeout or
        when filelock is unavailable - a late write beats no write.

        The observers of a save made inside are called once the outermost span has let
        go of the lock: an observer is anybody's code, and one that waits for another
        thread's config write would stop every writer for as long as the lock is tried."""
        held = cls._held
        depth = getattr(held, "depth", 0)
        held.depth = depth + 1
        lk = None
        try:
            if cls._filelock is None:
                with cls._filelock_init:
                    if cls._filelock is None:
                        from filelock import FileLock
                        cls.APP_DIR.mkdir(parents=True, exist_ok=True)
                        cls._filelock = FileLock(str(cls.CONFIG_FILE) + ".lock")
            lk = cls._filelock
            lk.acquire(timeout=10)
        except Exception:
            lk = None
        try:
            yield
        finally:
            if lk is not None:
                try:
                    lk.release()
                except Exception:
                    pass
            held.depth = depth
            if not depth:
                waiting, held.changes = getattr(held, "changes", None) or [], []
                for change in waiting:
                    cls.notify_observers(*change)

    # Per thread: how many `_locked()` spans it is in, and the changes its saves have still to
    # tell the observers.
    _held = threading.local()

    @classmethod
    def _write_config_file(cls, data: dict) -> None:
        """Atomic write: mkstemp in the SAME directory as the target (0600
        from birth, and the replace stays on one filesystem - atomic on POSIX
        and Windows). Readers never see a partial file; secrets never sit
        world-readable before hardening. The replace retries a transient
        Windows sharing violation (see the block comment above)."""
        # Lazy: secure_store imports Config at module level.
        from vaf.core.secure_store import _replace_with_retry
        target_dir = Path(cls.CONFIG_FILE).parent
        target_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=4).encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=str(target_dir), prefix=".config-", suffix=".json.tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            _replace_with_retry(tmp, cls.CONFIG_FILE)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        with cls._last_known_lock:
            cls._writes += 1
            cls._last_known = (str(cls.CONFIG_FILE), payload.decode("utf-8"))

    # (file, its text) as this process last read or wrote it, for a read that is refused.
    _last_known: Tuple[str, str] = ("", "")
    # How many writes this process made: a read that began before one must not replace what
    # that write left in _last_known.
    _writes = 0
    _last_known_lock = threading.Lock()
    # The file a process that knows nothing of it yet has waited half a second for, in vain.
    _waited_in_vain: str = ""
    # In the settings load() answers when config.json is there and cannot be read: they are
    # DEFAULTS and must never be saved. A key and not a flag beside them, because the callers
    # copy, merge and send the settings on before they save ({**cfg}, dict(cfg), the web
    # page, which sends all of them back), and a key goes along each time.
    UNREAD_KEY = "_settings_could_not_be_read"
    UNREAD_TEXT = ("config.json could not be read when these settings were loaded, so they are "
                   "only the defaults. Load them again (reload the page, start the command again) "
                   "and repeat the change. If this comes back, give the account VAF runs as read "
                   "access to the file")

    @classmethod
    def _read_config_file(cls, *, last_good: bool) -> dict:
        """What config.json holds. A read Windows refuses while another process replaces the
        file is waited out (secure_store.read_past_a_writer, 75 ms at most). Refused after
        that, `last_good` answers what this process read or wrote last. A process that knows
        nothing of the file yet waits as long as a writer does (half a second), once and not on
        every Config.get; then the error is raised, as it is at once without `last_good`."""
        path = Path(cls.CONFIG_FILE)
        writes = cls._writes

        def read() -> str:
            with open(path, "r") as f:
                return f.read()

        try:
            raw = read()
        except FileNotFoundError:
            raise
        except OSError:
            # Lazy: secure_store imports Config at module level.
            from vaf.core.secure_store import _retry_sharing_violation, read_past_a_writer
            try:
                raw = read_past_a_writer(path, read)
            except FileNotFoundError:
                raise
            except OSError:
                if not last_good:
                    raise
                if cls._last_known[0] == str(path):
                    return json.loads(cls._last_known[1])
                if cls._waited_in_vain == str(path):
                    raise
                try:
                    raw = _retry_sharing_violation(read)
                except OSError:
                    cls._waited_in_vain = str(path)
                    raise
        data = json.loads(raw)
        with cls._last_known_lock:
            if cls._writes == writes:
                cls._last_known = (str(path), raw)
        cls._waited_in_vain = ""
        return data

    @classmethod
    def _refuse_if_unreadable(cls, config: Optional[dict] = None) -> None:
        """Before a write: a file that is there and cannot be read now is not written over,
        because what it holds would be gone. Neither is it by a `config` that is only the
        defaults, answered while the file could not be read (UNREAD_KEY), however long ago. The
        error is the caller's, as a refused write is. A file that is not JSON is replaced, as
        it always was."""
        if config is not None and cls.UNREAD_KEY in config:
            raise PermissionError(cls.UNREAD_TEXT + ".")
        if cls.CONFIG_FILE.exists():
            try:
                cls._read_config_file(last_good=False)
            except (FileNotFoundError, ValueError):
                pass

    @classmethod
    def load(cls) -> dict:
        if not cls.CONFIG_FILE.exists():
            return cls.DEFAULTS.copy()
        try:
            data = cls._read_config_file(last_good=True)
            result = {**cls.DEFAULTS, **data}
            # Ordered, additive config migrations (vaf/core/migrations.py). The
            # stored version is read from the RAW file (missing -> 1) so an old
            # config is not mistaken for current via the DEFAULTS merge. No-op
            # until a migration is registered.
            try:
                from vaf.core import migrations as _mig
                _stored_ver = int(data.get("config_format_version", 1) or 1)
                if _stored_ver < _mig.CONFIG_FORMAT_VERSION:
                    result, _applied = _mig.run_config_migrations(result, _stored_ver)
                    result["config_format_version"] = _mig.CONFIG_FORMAT_VERSION
                    if _applied:
                        # Persist against the sparse raw file (don't write all defaults).
                        # From the file itself and not from `data`, which is what this process
                        # knew last when the read was refused: another one may have changed it.
                        try:
                            _disk = cls._read_config_file(last_good=False)
                            _disk_ver = int(_disk.get("config_format_version", 1) or 1)
                            if _disk_ver < _mig.CONFIG_FORMAT_VERSION:
                                _raw, _ = _mig.run_config_migrations(_disk, _disk_ver)
                                _raw["config_format_version"] = _mig.CONFIG_FORMAT_VERSION
                                cls._write_config_file(_raw)
                        except Exception:
                            pass
            except Exception:
                pass
            # Apply defaults when saved value is missing or empty (so UI/API always get valid URLs)
            for key in ("speech_tts_docker_url", "speech_tts_docker_url_de", "speech_tts_docker_url_en", "speech_tts_docker_url_fr", "speech_stt_docker_url"):
                if key in cls.DEFAULTS and not (result.get(key) or "").strip():
                    result[key] = cls.DEFAULTS[key]
            # Saved model ids the provider has retired move to their successor
            # (vaf/core/model_catalog.py): a retired name answers 404 or is served
            # by another model, and the user never sees why. Exact ids only, and a
            # deprecated model moves on its shutdown day, not before. Isolated: a
            # failure here must skip the migration, not turn this load into DEFAULTS.
            try:
                cls._migrate_retired_models(result)
            except Exception:
                pass
            # A lane model of another provider than its lane's (left behind by a switch)
            # is reset to empty and written back. After the migration, so it decides on
            # the id that is stored after it. Isolated for the same reason as the
            # migration.
            try:
                cls._repair_foreign_lane_models(result)
            except Exception:
                pass
            # Hard lock for hosting mode (server appliance deployments):
            # when enabled, Local Network Hosting cannot be disabled via UI/API saves.
            if bool(result.get("local_network_force_enabled", False)):
                result["local_network_enabled"] = True
            # Security invariant: local network hosting must always run with TLS enabled.
            if bool(result.get("local_network_enabled", False)):
                result["local_network_tls_enabled"] = True
            # Enforce the minimum context window. VAF needs >= 32768 (system prompt ~5.5k +
            # tool schemas ~6k + conversation headroom); sub-32k values are raised here so every
            # reader sees one consistent, supported floor instead of an ad-hoc per-call clamp.
            try:
                result["n_ctx"] = max(int(result.get("n_ctx") or 32768), 32768)
            except (TypeError, ValueError):
                result["n_ctx"] = 32768
            return result
        except FileNotFoundError:
            return cls.DEFAULTS.copy()
        except OSError:
            return {**cls.DEFAULTS, cls.UNREAD_KEY: True}
        except Exception:
            return cls.DEFAULTS.copy()

    @staticmethod
    def _model_key_provider(key: str, result: dict) -> str:
        """The provider a model-id key is saved for."""
        if key.startswith("api_model_"):
            return key[len("api_model_"):]
        lane = str(result.get(MODEL_PROVIDER_KEYS.get(key, "")) or "").strip().lower()
        if lane in ("", "inherit"):
            lane = str(result.get("provider") or "").strip().lower()
        return lane

    # (key, old, new) rewrites already logged by this process: a config that
    # cannot be written back is migrated again on every load, and the log
    # should say so once, not on every Config.get.
    _migration_logged: set = set()

    @classmethod
    def _migrate_retired_models(cls, result: dict) -> None:
        """Rewrite retired model ids in ``result`` and, where the raw file still
        holds the old value, on disk, so the stale id never comes back."""
        moved = {}
        for key in MODEL_ID_KEYS:
            saved = result.get(key)
            if not isinstance(saved, str):
                continue
            target = _model_catalog.migration_target(
                saved, provider=cls._model_key_provider(key, result))
            if target and target != saved:
                result[key] = target
                moved[key] = (saved, target)
        if not moved:
            return
        cls._write_back_repair(
            moved, lambda key, old, disk: _model_catalog.migration_target(
                old, provider=cls._model_key_provider(key, disk)) or None)
        try:
            from vaf.core.log_helper import append_domain_log
            for key, (old, new) in moved.items():
                if (key, old, new) in cls._migration_logged:
                    continue
                cls._migration_logged.add((key, old, new))
                append_domain_log("backend", f"[MODEL_MIGRATION] {key}: {old} -> {new} (retired by the provider)")
        except Exception:
            pass

    @classmethod
    def _write_back_repair(cls, changes: dict, decide: Callable[[str, Any, dict], Any]) -> None:
        """Persist a repair ``load`` made in memory. ``changes`` maps each key to
        ``(old, new)``; a key is written only where the raw file still holds ``old``,
        with ``decide(key, old, disk)`` (None = leave it). Best effort."""
        try:
            # The same lock every other read-modify-write of the file takes
            # (reentrant, so a load() inside save()/set() nests): without it a
            # concurrent save between the read and the write would be undone.
            with cls._locked():
                _raw = cls._read_config_file(last_good=False)
                # Decided again on what is on disk now: another process may have
                # changed the value or the lane's provider since the first read.
                _disk = {**cls.DEFAULTS, **_raw}
                changed = False
                for key, (old, _new) in changes.items():
                    if _raw.get(key) != old:
                        continue
                    target = decide(key, old, _disk)
                    if target is not None and target != old:
                        _raw[key] = target
                        changed = True
                if changed:
                    cls._write_config_file(_raw)
        except Exception:
            pass

    # (key, value digest, provider) resets already logged by this process: an
    # unwritable config is repaired again on every load, and the log should say so
    # once. A digest, not the value: a lane model can still come from a hand edit of the
    # file or an embedder's code, and a set of whole values grows by whatever size they
    # choose to write.
    _lane_reset_logged: set = set()
    # Longest value the log line quotes; the rest is left out of its middle.
    _LANE_RESET_LOG_CHARS = 200

    @classmethod
    def reset_foreign_lane_models(cls, config: dict) -> Dict[str, Tuple[Any, str]]:
        """Reset each lane model in ``config`` (IN PLACE) that is not one of its
        lane's provider's models (``foreign_lane_models``) to empty, the provider's
        own model. Returns what it reset, ``{key: (value, lane provider)}``.

        The runtime already ignores such a value on every read, with a warning
        once per process, and a sub-agent is a new process, so the warning came
        back on every run while the stored value stayed. ``save`` calls this on
        the dict it writes and ``load`` on the dict it returns, so no write path
        (web, REST, CLI, terminal app, setup) can keep one. Best effort: never
        blocks a save or a load."""
        try:
            resets = foreign_lane_models(config)
        except Exception:
            return {}
        if not resets:
            # The common case on every load: the log block's imports cost more than
            # the check itself.
            return resets
        for key in resets:
            config[key] = cls.DEFAULTS.get(key, "")
        try:
            import hashlib

            from vaf.core.log_helper import append_domain_log
            from vaf.core.provider_registry import provider_label
            from vaf.core.tool_dispatch import clip_middle
            for key, (value, lane) in resets.items():
                # surrogatepass: "replace" made a lone surrogate and a "?" one value.
                seen = (key, hashlib.sha256(str(value).encode("utf-8", "surrogatepass")).hexdigest(),
                        lane)
                if seen in cls._lane_reset_logged:
                    continue
                # Recorded before the write: the log may read the config, and that
                # load must not log the same reset again. The value is quoted with
                # repr, so a line break in a hand-edited one cannot forge a log line.
                cls._lane_reset_logged.add(seen)
                shown = clip_middle(str(value), cls._LANE_RESET_LOG_CHARS,
                                    marker="... ({left_out} chars left out) ...")
                label = provider_label(lane)
                append_domain_log(
                    "backend",
                    f"[LANE_MODEL_RESET] {key}: {shown!r} is not one of {label}'s models, "
                    f"the provider this lane runs on; reset to empty ({label}'s own model)")
        except Exception:
            pass
        return resets

    @classmethod
    def _repair_foreign_lane_models(cls, result: dict) -> None:
        """``reset_foreign_lane_models`` on a loaded config, written back where
        the raw file still holds the reset value and its lane still refuses it."""
        resets = cls.reset_foreign_lane_models(result)
        if resets:
            cls._write_back_repair(
                {key: (value, "") for key, (value, _lane) in resets.items()},
                lambda key, old, disk: "" if key in foreign_lane_models(disk) else None)

    # Keys that should never be overwritten when saving from frontend
    # These are auto-generated secrets that would break auth if lost
    PROTECTED_KEYS = [
        "local_network_jwt_secret",
        "email_credentials_key",
        "cloud_credentials_key",
        "secure_store_kek",
        "mail_store_encryption_key",
        # Losing this one orphans every encrypted memory row (live incident:
        # a save without it plus the silent first-run mint rotated the key).
        "memory_encryption_key",
    ]

    # Keys (and prefixes) that only admins can change. Non-admins can change user-scoped
    # settings (e.g. language, interface) but not backend/network/API config. Every key
    # outside DEFAULTS is admin-only as well (`is_global_config_key`); these lists name the
    # DEFAULTS keys that are, plus undeclared ones that must stay so if declared later.
    # Named boundary: the web saves (PATCH /api/config, the WebSocket `save_config`) ask this
    # list; the terminal writers (`vaf models config`, `vaf settings`, the terminal app,
    # `vaf setup`) consult it for no key, because they run as the OS account that owns the
    # config file and could edit it directly.
    GLOBAL_CONFIG_KEY_PREFIXES = (
        "local_network_",
        "api_key_",
        "api_model_",
        "email_oauth_",
        # Phishing-filter policy is instance-global prompt-injection defense: a
        # non-admin LAN user must not be able to disable it or trust a domain
        # for everyone's agent.
        "email_agent_",
        "cloud_oauth_",
        # Background cloud sync is one loop for every account: its switch, interval, size
        # limit and conflict policy apply to the whole instance.
        "cloud_sync_",
        "github_oauth_",
        "speech_stt_",
        "speech_tts_",
        "speaker_id_",
        # Voice-agent LLM lane: redirecting the call's inference (or burning the
        # admin's API quota) must never be possible for a non-admin LAN user.
        "voice_agent_",
        # Vision lane: which provider and model turn images into text, and every per-image
        # and per-call budget of that lane (output bound, downscale edge, re-encode quality,
        # inline image mode). They run on the instance's API key and every account reads them
        # from the one config file, so a non-admin's choice would move everyone's lane.
        # `vision_local_mmproj` is also a llama-server LAUNCH argument.
        "vision_",
        # Browser-agent LLM lane: its provider and model, the same reason.
        "browser_agent_",
        # The OpenAI-compatible client's connect, write, read and pool bounds: one client
        # configuration for every account's API calls (a read bound of a second cuts every
        # reasoning stream; an hour holds a worker per hung call).
        "api_timeout_",
        "subagent_",
        "thinking_",
        "librarian_",
        "document_conversion_",
        # Excel workers: how many, how much memory each, how long a request may take, the
        # free-memory floor. The machine's RAM budget, and 0 switches the isolation off.
        "workbook_",
        "failover_",
        # MCP is one set of servers for the whole instance: the kill switch that turns every
        # account's MCP tools off, the discovery deadline, and the base of the sign-in's
        # redirect address (which decides where every account's authorization code is sent).
        "mcp_",
        # Sandbox environments: per-person limits, the network a person's code may reach,
        # the hosts the registries proxy lets through. One policy for the whole instance.
        "sandbox_env_",
        # Backups: where every backup of the instance lands and who it is encrypted to. A
        # per-user write would send the encrypted copy of everyone's data where they choose.
        "backup_",
        # The vLLM engine: every key is a launch argument of the one local model server.
        "vllm_",
        # The garbage collector: whether it runs, how often, and the age at which it deletes
        # every account's session context directories and the dated logs (the timeline among
        # them); `gc_max_age_hours` is that retention, for everyone.
        "gc_",
    )
    GLOBAL_CONFIG_KEYS = frozenset([
        "provider", "model", "n_ctx", "gpu_layers", "n_parallel", "llama_cache_ram",
        # What the installation runs itself: switching it starts or stops containers and
        # decides whether models are downloaded, for every account at once.
        "inference_profile",
        # Which engine runs the local model: a server launch for every account at once.
        "local_engine",
        "auto_start_local_server", "tray_autostart", "web_ui_enabled", "server_persistence_enabled",
        # The folder the server serves as the web interface, to every account and, with Local
        # Network on, to every admitted device without a sign-in for its assets.
        "web_ui_dir",
        "debug_logs_enabled", "server_idle_timeout", "telegram_idle_timeout", "telegram_debounce_seconds",
        "redis_url", "redis_enabled", "use_docker",
        "local_admin_scope_id", "local_admin_username",
        "channel_ingress_policy", "channel_tools_unrestricted",
        # Skipping the confirmation dialog is an instance-wide safety decision:
        # a non-admin LAN user must never be able to turn it on for themselves.
        "tool_confirmation_bypass_admins",
        # The same decision for what LEAVES: with the outward hold off, a send the agent
        # prepares on a chat turn goes out without anybody seeing it. There is one config
        # file, so a non-admin write would switch it off for every account on the machine -
        # a guard its own subject can disable is not a guard.
        "outward_send_hold",
        # Server-side semantic turn-end: arming it makes every call stream
        # microphone PCM to the backend and downloads/loads a model there, for
        # the whole instance. Documented admin-only in CONFIG_SCHEMA.md, and the
        # doc was the only thing enforcing it (the voice_agent_ prefix does not
        # cover this spelling).
        "voice_semantic_endpoint_enabled",
        # A spend cap is instance money: a LAN user must not be able to raise
        # their own (precedent: the learn_ spend keys below).
        "spend_budget_usd_per_day",
        # The room report is the same kind of decision one layer out: a notice its own
        # subject can silence is not a notice, and the thing it reports on is the
        # instance's tokens and, from the cross-machine step on, a second machine.
        "room_unattended_report_enabled", "room_unattended_report_every_turns",
        # The check-in spends the instance's tokens on somebody else's idleness, and
        # it is emitted by this machine to peers that may not be on it - the same
        # kind of decision, one layer out.
        "a2a_room_ping_minutes",
        # Whether every signed-in account may see the NAMES of the other accounts in
        # the room invite picker. A directory of who has an account on this machine
        # is the operator's call, not a per-user preference.
        "a2a_room_invite_directory",
        # Loop-protection budgets: a limit its own subject can raise is not a limit.
        "max_tool_turns_per_step", "tool_loop_unlimited",
        # The model-health guard changes what the agent sends to the provider (a forced
        # tool call) for every account at once: one config file serves them all.
        "model_health_guard_enabled",
        # Which tools the coding agent may reach for. The built-in list deliberately
        # leaves out mail, messengers, calendars and contacts; a non-admin LAN user
        # who could add them back would be granting a build step the ability to act
        # in the outside world under the instance's credentials. `coder_` is not a
        # global prefix, so both spellings need an explicit entry.
        "coder_tool_allowlist", "coder_tool_allowlist_extra",
        # Every audit round is model calls on the instance's account: a spend decision.
        "coder_audit_enabled", "coder_audit_max_rounds",
        # How long one reply may be is measured in tokens the instance pays for, so
        # it belongs beside the other spend decisions rather than in a per-user
        # preference (the api_ prefix carries no admin gate of its own).
        "api_max_response_tokens",
        # The context budget is the same decision measured in tokens: raising it
        # makes EVERY later round-trip resend more history on the instance's API
        # key. There is one config file, so a non-admin write would not even be
        # "their own" budget - it would move everybody's.
        "context_compress_tokens",
        # The same decision measured in characters, on the other half of what is sent:
        # `known_facts` rides in EVERY system prompt, so its ceiling moves every user's
        # per-turn cost on the instance's key, out of the one config file.
        "memory_profile_cache_chars",
        # Concurrency + rate-limit resilience: system-wide, admin-only (a LAN user must not change them).
        "parallel_main_workers", "queue_policy", "max_parallel_api_workers", "max_parallel_local_workers",
        "api_retry_attempts", "api_retry_after_max", "api_rate_limit_wait_max",
        # Per-user browser pool: every instance is a container with a 2 GB memory
        # cap, so the count and the free-memory floor ARE the machine's RAM
        # budget - a LAN user raising either (or lowering the floor to zero)
        # could start browsers until the host swaps. The idle timeout decides how
        # long that memory stays committed. browser_ is NOT a global prefix, so
        # these need explicit entries (precedent: the learn_ spend keys below).
        "browser_pool_max", "browser_pool_min_free_mb", "browser_pool_idle_seconds",
        # Strict mode decides whether users may ever SHARE the fallback
        # browser; only an admin weighs that isolation-vs-availability trade.
        # The image-age budget decides how stale the browser ENGINE may run,
        # and a rebuild costs minutes of shared startup time: admin decisions.
        "browser_pool_strict", "browser_image_max_age_days",
        # Legacy STT toggle: enables the shared backend STT service for everyone
        # (soon a metered cloud lane), so it must not be user-writable. The
        # canonical speech_stt_enabled is already covered by the prefix list.
        "stt_enabled",
        # SSRF guard for mail hosts: flipping it opens IMAP/SMTP connects to
        # loopback/RFC-1918/metadata addresses for the whole instance - a LAN
        # user must never be able to do that.
        "email_allow_private_hosts",
        # Same reasoning for the agent's fetches: switching the LAN off (or on) is a
        # decision about the instance's network position, never one account's.
        "egress_allow_private_hosts",
        # Mail engine write flag + retention: instance-wide policy.
        "mail_engine_write_enabled",
        "mail_case_lock_days",
        "mail_auto_reply_max_per_address_per_hour",
        "mail_auto_reply_max_per_address_per_day",
        "mail_body_retention_days",
        # Calendar sync: cadence and window are the instance's request volume against the
        # providers, the push flag is the kill switch for outbound calendar writes.
        "calendar_sync_interval_minutes",
        "calendar_sync_past_days",
        "calendar_sync_future_days",
        "calendar_sync_push_enabled",
        # Mail Composer: the budget keys decide how much untrusted mail text reaches
        # a model prompt, and the enable flag decides whether that happens at all -
        # a per-user write would let a LAN user raise both for the instance.
        "mail_composer_enabled",
        "mail_composer_max_context_chars",
        "mail_composer_max_message_chars",
        "mail_composer_max_messages",
        "mail_composer_max_output_tokens",
        "mail_composer_memory_enabled",
        "mail_composer_mailbox_search_enabled",
        # Document-learning spend keys: pages/sections/batch size decide how many
        # LLM calls one learn_document run makes, the token key how large each
        # one is - a per-user write would let a LAN user multiply instance spend
        # (precedent: the mail_composer_max_* budget keys above). learn_ is NOT
        # a global prefix, so these need explicit entries.
        "learn_document_max_pages",
        "learn_max_sections",
        "learn_batch_pages",
        "memory_document_extraction_max_tokens",
        # OCR spend keys: the vision engine is one model call PER PAGE, so the
        # engine choice and its per-call budget are instance spend.
        "ocr_engine",
        "ocr_vision_max_pages_per_call",
        # At-rest protection and the doors in front of it. Every one of these is
        # instance-wide security policy, and a per-user write is a way to switch
        # the protection off from the LAN: `file_encryption_enabled` decides
        # whether new chats are ciphertext at all, `allow_plaintext_at_rest`
        # whether a swapped-in plaintext record is still accepted on read,
        # `cli_password_gate` whether the terminal asks for the password,
        # `prompt_log_full_enabled` whether the entire assembled prompt (with
        # decrypted memories) is written to disk, and `secure_store_kek_backend`
        # where the next master key is placed. `context_archive_max_age_days` is
        # the retention of conversation snapshots - raising it keeps everyone's
        # history on disk longer. None of them is a personal preference.
        "file_encryption_enabled",
        "allow_plaintext_at_rest",
        # The one-time repair's done flag: set back to false, the next start rewrites
        # every chat that shares a saved context state with another one, everyone's.
        "context_copy_sweep_done",
        "cli_password_gate",
        "prompt_log_full_enabled",
        "secure_store_kek_backend",
        "context_archive_max_age_days",
        # Provider request policy. These five are read with an inline default
        # instead of from DEFAULTS, so no prefix covers them and each needs an
        # explicit entry (precedent: the learn_ spend keys above).
        # `local_api_url` decides WHERE the API-backend consumers (browser agent,
        # local vision, cloud-to-local failover) send their prompts, which makes
        # it an egress decision rather than a preference. The three toggles change
        # what every request on the instance sends, and therefore what everyone's
        # requests cost: thinking tokens are billed, and the prompt cache is the
        # difference between a cached and a full-price input token.
        "local_api_url",
        "anthropic_prompt_cache",
        "anthropic_thinking",
        "google_thinking",
        # Same reason, one step further: `max` thinks longer than DeepSeek's default and
        # bills the extra output tokens on every DeepSeek call of the instance.
        "deepseek_reasoning_effort",
        # Where every Veyllo request goes (chat, vision, the browser lane, speech, the key
        # check), each one carrying the instance's Veyllo key as a Bearer token: whoever
        # sets the address receives the key. Every base-URL key a provider spec names is
        # held to this set by a test.
        "veyllo_base_url",
        # The config's format version: a lower value re-runs the migrations on the next
        # load, over every key the admin set since (one of them raises the login token
        # lifetime).
        "config_format_version",
        # Run-time bounds of every account's work: a tool call without its own budget, a
        # browser run, an automation run, a workflow's generation and its agent steps, and
        # one chat turn (`chat_step_wall_clock_seconds`, a timeout in all but name). Raised,
        # one account's run holds a shared worker for hours; lowered, everyone's runs are
        # cut off. The `api_timeout_` prefix covers the API client's bounds.
        "tool_timeout_seconds",
        "browser_timeout_seconds",
        "automation_run_timeout_seconds",
        "workflow_generation_timeout_seconds",
        "workflow_agent_step_timeout_seconds",
        "chat_step_wall_clock_seconds",
        # Controls that defend every account. `server_mode` is the installation kind (the
        # LAN lock, provisioning); the two upload scans check every account's files; the
        # security log retention is how long the audit trail survives (a day, and the
        # collector deletes it); the contact-reply approval is reserved (no reader yet) and
        # would decide whether outward replies wait for review, so it is gated before it is
        # wired; `memory_db_echo` writes every memory query, other accounts' among them,
        # into the log (the bound parameters are hidden, vaf/memory/database.py, but a value
        # written into the SQL text itself is not); `auto_install_gpu` and
        # `update_include_prereleases` decide which code the machine installs.
        "server_mode",
        "upload_threat_scan_enabled",
        "upload_scan_advisory_enabled",
        "security_log_retention_days",
        "front_office_contact_reply_require_approval",
        "memory_db_echo",
        "auto_install_gpu",
        "update_include_prereleases",
        # Who a workflow runs as: `legacy` or `off` makes `identity_for_engine` return
        # nothing, so a saved template runs as the machine owner whoever started it, and the
        # per-step funnel (hard policy, the account's tool allowlist) is not built at all.
        "workflow_identity_injection",
        # The agent loop's guardrails, read for every account's turns: the Security
        # dashboard reports the first three (`collect_guardrails_status`), and the task
        # overwrite guard and its window bounce a replace of a task list with steps still
        # pending until it is repeated inside the window.
        # Switched off by one account, they are off for the admin too.
        "plan_gate_enabled",
        "plan_gate_max_blocks",
        "proactive_reply_mutation_gate_enabled",
        "ask_first_drain_gate_enabled",
        "task_overwrite_guard_enabled",
        "task_overwrite_confirm_window_seconds",
        # The periodic threat rescan of the installed skills: 0 switches it off for the
        # whole instance.
        "skills_rescan_interval_hours",
        # Read with an inline default, outside DEFAULTS, so admin-only already by the rule
        # in `is_global_config_key`; named here so that registering one in DEFAULTS later
        # cannot open it. `vaf_home` is where the TLS directory lives (`ssl_utils`): pointed
        # at an account's own folder, the tray wrote the server key and the CA key there,
        # where that account's file tools read them. `task_stuck_guard_enabled` is a loop
        # guard of every account's turns; `workflows_enabled` switches the workflow engine
        # off for everyone; `force_server` and `persist_server` decide how the one local
        # model server runs and whether it outlives the terminal.
        "vaf_home",
        "task_stuck_guard_enabled",
        "workflows_enabled",
        "force_server",
        "persist_server",
    ])

    # Keys a settings save never writes, for ANY caller, each with the one lane that does.
    # A save sends the whole page, so a page loaded before that lane ran writes the old value
    # back, and a non-admin's page holds a scoped VIEW of the per-account lists (written back
    # whole, it removed the other accounts' entries). A save on either lane (PATCH /api/config, the
    # WebSocket `save_config`) passes `without_route_owned_keys`; it replaced five hand-written
    # strips of the same shape, one per owner. The messenger blocks cannot join this table
    # whole: an admin edits `enabled` and other fields of the same block in Settings, so
    # their route-written sub-keys sit in `ROUTE_OWNED_SUBKEYS` below.
    ROUTE_OWNED_KEYS = {
        # `inference_profile.apply` also stops or starts the speech containers.
        "inference_profile": "inference_profile.apply",
        # `local_engine.apply` installs, downloads, stops a server and checks the fit; every
        # `vllm_` key rides it (ROUTE_OWNED_PREFIXES).
        "local_engine": "local_engine.apply",
        # The own certificate pair: only the checked route behind a second factor
        # (`ssl_utils.install_certificate`), or a stolen session points them at a file it
        # planted.
        "local_network_ssl_cert": "ssl_utils.install_certificate",
        "local_network_ssl_key": "ssl_utils.install_certificate",
        # The folder the server serves as the web interface: only `vaf server ui set`, in a
        # terminal on this machine, which checks it first. A stolen session would point it at a
        # folder of its choice, whose pages every account then opens with its cookie.
        "web_ui_dir": "vaf server ui",
        # Server mode locks the network keys (SERVER_MODE_LOCKED_KEYS below) and is set up in a
        # terminal on the machine, together with the network it needs. Switched on by a save it
        # locked a desktop installation's network, and only editing config.json undid that.
        "server_mode": "vaf server provision",
        # The per-account connection lists: the cloud routes and the sync worker, the mail
        # routes (`email_accounts.save_email_config`), the GitHub routes
        # (`github_routes._save_github_config`). A body could otherwise point another
        # account's mail host at a server that receives its password, or turn on
        # `allow_write` for another account's GitHub token.
        "cloud_config": "cloud routes",
        "cloud_config_by_user": "cloud routes",
        "email_config": "email_accounts.save_email_config",
        "email_config_by_scope": "email_accounts.save_email_config",
        "email_config_by_user": "email_accounts.save_email_config",
        "github_config": "github_routes._save_github_config",
        "github_config_by_user": "github_routes._save_github_config",
    }
    ROUTE_OWNED_PREFIXES = {
        "vllm_": "local_engine.apply",
    }
    # Sub-keys inside a messenger block that only their routes and bridges write, each with
    # that lane: `{block: {sub_key: lane}}`. A save sends the page's copy of the whole block,
    # so a page loaded before a pairing was removed wrote the pairing back (measured: all ten
    # route-written sub-keys returned on both lanes, for the local admin and a second admin).
    # A settings field inside one of these blocks must not take one of these names: a save
    # would ignore it. Which CALLER may drive each route that writes one of them (admin, own
    # entries, own lane) is pinned per route by tests/test_channel_route_write_rights.py.
    ROUTE_OWNED_SUBKEYS = {
        "telegram_config": {
            "whitelist": "channel_pairing.pair_telegram_account",
            "relay_whitelist": "channel_pairing.pair_telegram_relay, channel_pairing.pair_telegram_account (drops the relay entry of an id it pairs as an owner) and the telegram relay-whitelist-remove route",
            # A cache of the bot's `getMe` answer.
            "bot_username": "telegram_routes._get_bot_username",
            "chat_activity": "messaging_connections.append_channel_activity",
        },
        "whatsapp_config": {
            "whitelist": "channel_pairing.pair_whatsapp_number (the add route), "
                         "channel_pairing.refile_whatsapp_owner_numbers (the bridge start), the whatsapp "
                         "whitelist-remove route and whatsapp_bridge._drop_self_number_from_whitelist",
            # The shared map applies to every account: an admin's assignment and an admin's bridge.
            "lid_to_e164": "whatsapp lid-assign route (admin) and contacts_store.learn_whatsapp_lid",
            # Everybody else's assignment and what their own bridge learned, keyed by scope,
            # read by their own lane only.
            "lid_to_e164_by_scope": "whatsapp lid-assign route",
            "lid_learned_by_scope": "contacts_store.learn_whatsapp_lid",
            "owner_control_by_scope": "whatsapp_bridge._note_owner_answered",
            "chat_activity": "messaging_connections.append_channel_activity",
        },
        "discord_config": {
            "chat_activity": "messaging_connections.append_channel_activity",
        },
        "veyllo_app_config": {
            # The relay switch: `PUT /api/app-link/relay` and `vaf relay on/off`.
            "relay_enabled": "app_link.relay.set_relay_enabled",
            # Learned at a claim, cleared at a dissolve.
            "relay_instance_id": "app_link.relay._set_instance",
        },
    }

    # How deeply a settings save may nest, counting containers (the body is level 1). The
    # deepest value the code itself stores is a mail account list as the page sends it back
    # (body, `email_config_by_scope`, scope, `accounts`, account: 5, measured through the
    # account helper, the channel timelines and the relay switch); DEFAULTS nests 3 at most.
    # This is more than ten times that, and about four times below the first walk that
    # breaks on the way back out: the response serializer (pydantic-core) stops at 254
    # levels, which turned one account's deep `theme` into a 500 on every account's
    # GET /api/config; `copy.deepcopy` gives up at about 500.
    MAX_SAVE_DEPTH = 64

    @staticmethod
    def require_save_object(body) -> None:
        """Refuse a settings save that is not a JSON object (``TypeError``). Every step of
        the save path reads the body as one; ``dict(body)`` on a list of ``[key, value]``
        pairs builds a dict from it, and that dict has passed none of the steps before.
        Measured over the WebSocket `save_config`: an admin's stale page brought back every
        messenger pairing, and a non-admin replaced another account's mail host.

        The steps after the strip check this only, never the depth: the strip puts stored
        values back into the body, and those are not the caller's to answer for."""
        if not isinstance(body, dict):
            raise TypeError(f"a settings save must be a JSON object, not {type(body).__name__}")

    @classmethod
    def require_save_body(cls, body) -> None:
        """Refuse what a caller sends as a settings save: not a JSON object (``TypeError``,
        ``require_save_object``), nested deeper than ``MAX_SAVE_DEPTH``, or holding text
        UTF-8 cannot encode, or carrying ``UNREAD_KEY`` (all ``ValueError``). Both lanes call it
        first and answer either refusal as an error; the strip calls it again before it restores
        anything. The key is refused here because a non-admin's save drops every key it does not
        know, this one with them, and the defaults beside it would be saved.

        The depth is measured without recursion (`nesting.nesting_depth`): a value nested a
        few hundred levels deep was saved, and every account's config read failed on it
        afterwards. A lone UTF-16 surrogate (a JSON ``\\ud800`` escape) did the same, because
        the read is sent as UTF-8; the body is encoded once to find one, after the depth
        bound keeps that walk short."""
        cls.require_save_object(body)
        if cls.UNREAD_KEY in body:
            raise ValueError(cls.UNREAD_TEXT)
        if _nesting_depth(body, cls.MAX_SAVE_DEPTH) > cls.MAX_SAVE_DEPTH:
            raise ValueError(f"a settings save may nest at most {cls.MAX_SAVE_DEPTH} levels")
        try:
            json.dumps(body, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as e:
            raise ValueError("a settings save may hold only text UTF-8 can encode") from e

    @classmethod
    def is_route_owned_key(cls, key: str) -> bool:
        """True for a key only its own lane writes (``ROUTE_OWNED_KEYS``)."""
        return key in cls.ROUTE_OWNED_KEYS or any(
            str(key).startswith(prefix) for prefix in cls.ROUTE_OWNED_PREFIXES)

    @classmethod
    def without_route_owned_keys(cls, payload, *, stored):
        """A settings save without what other lanes own, for every caller. The same object
        back when nothing changes.

        - The top-level route-owned keys (``ROUTE_OWNED_KEYS``, ``ROUTE_OWNED_PREFIXES``)
          leave the payload.
        - In a messenger block the payload sends as an object, every sub-key of
          ``ROUTE_OWNED_SUBKEYS`` is put back to its value in ``stored`` (the config the lane
          loaded), and one the stored block does not hold is left out: a save never creates
          it. A page loaded before a route ran sends its old copy of the whole block, and the
          merge replaces a block whole.

        ``stored`` is required: treated as empty, the sub-keys would be wiped by the merge;
        treated as "skip", the old copy would be written back. A block sent as ``None`` is
        left alone (the merge keeps the stored block). Named boundary: a block sent as
        anything else that is not an object is left alone too; the block as a whole stays an
        admin's to set, and every reader treats a block that is not an object as absent.
        Neither argument is changed.

        The payload is checked first (``require_save_body``: an object, not too deep, text
        UTF-8 can encode); passed through, a list of ``[key, value]`` pairs became a dict in
        the next step and skipped this strip. The stored values it puts back are not."""
        cls.require_save_body(payload)
        out = payload
        if any(cls.is_route_owned_key(k) for k in payload):
            out = {k: v for k, v in payload.items() if not cls.is_route_owned_key(k)}
        for block, owned in cls.ROUTE_OWNED_SUBKEYS.items():
            sent = out.get(block)
            if not isinstance(sent, dict):
                continue
            held = stored.get(block) if isinstance(stored, dict) else None
            if not isinstance(held, dict):
                held = {}
            restored = {k: v for k, v in sent.items() if k not in owned}
            for sub in owned:
                if sub in held:
                    try:
                        restored[sub] = copy.deepcopy(held[sub])
                    except RecursionError:
                        # Too deep to copy (a store an older save wrote from a body): the
                        # lane loaded `stored` for this save alone, so sharing it is safe.
                        restored[sub] = held[sub]
            if _same_json(restored, sent):
                continue
            if out is payload:
                out = dict(payload)
            out[block] = restored
        return out

    @classmethod
    def is_global_config_key(cls, key: str) -> bool:
        """True if this config key may only be written by an admin (backend/network/API).

        An allowlist, not a list of forbidden names: a key outside ``DEFAULTS`` is one. Code
        reads keys that ``DEFAULTS`` does not declare (an inline default), and a denylist let
        every one of them through: measured, a non-admin save of ``vaf_home`` moved the TLS
        directory into their own folder, where the tray then wrote the server key and the CA
        key. A key a person may set is declared in ``DEFAULTS`` first.

        Every secret (`is_secret_config_key`) is one too: a value nobody but an admin may
        read is not one anybody may write. Without it the encryption keys, the KEK and the
        memory database's address were writable by any signed-in account, which would
        move every account's memory to a server of their choice on the next start."""
        if (key not in cls.DEFAULTS or key in cls.GLOBAL_CONFIG_KEYS
                or cls.is_secret_config_key(key)):
            return True
        return any(key.startswith(prefix) for prefix in cls.GLOBAL_CONFIG_KEY_PREFIXES)

    # Secret config values that must NEVER be returned to a non-admin client.
    # This is a READ-redaction list and is intentionally NARROWER than the
    # admin-only write set above (`is_global_config_key`): keys like api_model_* or non-secret
    # local_network_* are admin-only to *write* but safe for any user to *read*
    # (the UI needs them), whereas the entries below are credentials/keys
    # (API keys, OAuth client secrets, the JWT secret, encryption keys, DB URLs
    # that may embed passwords).
    SECRET_CONFIG_KEY_SUFFIXES = (
        "_client_secret",
        "_secret",
        "_credentials_key",
        "_encryption_key",
        "_kek",
        "_password",
        "_passwd",
    )
    SECRET_CONFIG_KEY_PREFIXES = ("api_key_",)
    SECRET_CONFIG_KEYS = frozenset({
        "secure_store_kek",
        # The memory database DSNs (`db_credentials._DSN_KEYS`, held to this set by a
        # test): each may carry a password, the owner's that of the superuser role.
        "memory_db_url",
        "memory_db_owner_url",
        "redis_url",
    })

    @classmethod
    def is_secret_config_key(cls, key: str) -> bool:
        """True if this config value is a credential/secret that must never be sent
        to a non-admin client. Narrower than is_global_config_key (which also covers
        non-secret admin-only settings the UI legitimately reads)."""
        if key in cls.SECRET_CONFIG_KEYS:
            return True
        if any(key.startswith(p) for p in cls.SECRET_CONFIG_KEY_PREFIXES):
            return True
        return any(key.endswith(s) for s in cls.SECRET_CONFIG_KEY_SUFFIXES)

    # Connection config keys that only admin may write (enabled/whitelist etc.). Non-admins write to connection_enabled_by_scope instead.
    # Derived from the channel registry: a hand list missed a new channel's block, which a
    # non-admin save could then rewrite (the Veyllo App's relay address among it).
    CONNECTION_CONFIG_KEYS = frozenset(f"{c}_config" for c in _KNOWN_CHANNELS)

    # Secrets a person MANAGES through Settings - the OAuth client secrets - as opposed to
    # infrastructure secrets (the KEK, the JWT signing secret, DB URLs) that no UI has any
    # business displaying, hinting at, or deleting. This is the allowlist behind the
    # stored-state listing and the explicit-delete endpoint: `is_secret_config_key` decides
    # what never TRAVELS, this decides the far smaller set a UI may ask ABOUT. A hint of the
    # KEK would be a leak with no user need behind it; deleting the JWT secret from a
    # settings page would be an outage button. CI-guarded: every entry here must also be
    # classified secret, so the two sets cannot drift into contradiction.
    UI_MANAGED_SECRET_KEYS = frozenset({
        "email_oauth_google_client_secret",
        "cloud_oauth_google_client_secret",
        "email_oauth_microsoft_client_secret",
        "cloud_oauth_microsoft_client_secret",
        "cloud_oauth_dropbox_client_secret",
        "github_oauth_client_secret",
    })

    @classmethod
    def filter_for_non_admin(cls, config: dict) -> dict:
        """Return a copy of config with only keys non-admins are allowed to write (user-scoped settings)."""
        return {k: v for k, v in config.items() if not cls.is_global_config_key(k)}

    @classmethod
    def extract_connection_toggles_for_scope(
        cls, body: dict, user_scope_id: Optional[str]
    ) -> tuple[dict, dict]:
        """
        For non-admin save: extract telegram/whatsapp/discord enabled from body into connection_enabled_by_scope entry,
        and return (body_without_connection_configs, { scope_id: { telegram, whatsapp, discord } }).
        The caller (`split_connection_toggles`) writes each returned switch through `set_own_channel_switch`
        and merges body_filtered into config (so global connection configs are not overwritten).
        """
        # The connection blocks leave a non-admin's body in EVERY case. They used to leave
        # only when an `enabled` toggle came with them: a block without one (or a caller
        # without a scope) passed through untouched, and since the blocks are not
        # admin-only keys, the save then replaced the channel's global config. Measured: a
        # non-admin PATCH replaced the Telegram whitelist with their own entry, making them
        # the bot's owner, and replaced the bot token. The only thing a non-admin may say
        # about a channel is their own on/off, which is what the toggles carry.
        cls.require_save_object(body)
        scope_str = str(user_scope_id).strip() if user_scope_id else ""
        toggles = {}
        body_filtered = dict(body)
        for key in cls.CONNECTION_CONFIG_KEYS:
            if key not in body_filtered:
                continue
            val = body_filtered.pop(key)
            if scope_str and isinstance(val, dict) and "enabled" in val:
                toggles[key[: -len("_config")]] = bool(val["enabled"])
        return body_filtered, ({scope_str: toggles} if toggles else {})

    @classmethod
    def split_connection_toggles(cls, existing: dict, body: dict, user_scope_id: Optional[str], *,
                                 is_admin: bool) -> dict:
        """The step of a settings save (`apply_settings_save`) before the merge: it takes out what
        is the saving account's OWN switch, writes it into
        `existing["connection_enabled_by_scope"]`, and returns the body to merge.

        - A non-admin: `extract_connection_toggles_for_scope` and `filter_for_non_admin` (the
          connection blocks leave the body in every case, their on/off stays).
        - An admin who is not the local admin: on a channel where every account has its own
          connection (`Channel.accounts == "each"`, WhatsApp) the global `enabled` is the local
          admin's own switch, so a second admin's `enabled` becomes their switch and the
          stored global value is kept. It used to replace the global one: measured, a second
          admin turning their WhatsApp off turned the local admin's off, and their own never
          started. On a shared bot (Telegram) the global `enabled` IS the admin's switch: the
          bot, which they control and ride.
        - The local admin: unchanged.
        - Every caller: `connection_enabled_by_scope` leaves the body; what an account's own
          switch says is written by `set_own_channel_switch`, called here, by the pairings
          and by the WhatsApp switch route.

        The two save lanes used to carry the non-admin half by hand, one copy each.
        """
        from vaf.core.channels import CHANNEL_ACCOUNTS
        cls.require_save_object(body)
        scope_str = str(user_scope_id).strip() if user_scope_id else ""
        body = dict(body)
        # Every account's own switches change only here (below, from the `enabled` a save
        # carries) and in the pairings, never as a whole: a body's copy of the map is the
        # page's view, written back by every save. Merged, it replaced the switch this step
        # just wrote, and a non-admin's map turned another account's lanes on.
        body.pop("connection_enabled_by_scope", None)
        scope_toggles: dict = {}
        if not is_admin:
            body_filtered, scope_toggles = cls.extract_connection_toggles_for_scope(body, scope_str or None)
            body = cls.filter_for_non_admin(body_filtered)
        elif not is_local_admin_lane(scope_str or None):
            own = {}
            for channel, kind in CHANNEL_ACCOUNTS.items():
                key = f"{channel}_config"
                block = body.get(key)
                if kind != "each" or not isinstance(block, dict) or "enabled" not in block:
                    continue
                own[channel] = bool(block["enabled"])
                stored = existing.get(key) if isinstance(existing, dict) else None
                body[key] = {**block, "enabled": bool(stored.get("enabled", False)) if isinstance(stored, dict) else False}
            scope_toggles = {scope_str: own} if own else {}
        for scope_id, toggles in scope_toggles.items():
            for channel, on in toggles.items():
                cls.set_own_channel_switch(existing, scope_id, channel, on)
        return body

    @classmethod
    def set_own_channel_switch(cls, config: dict, user_scope_id: Optional[str], channel: str,
                               on: bool) -> bool:
        """Write one account's own switch of one channel into `config`: the write twin of
        `messaging_connections.channel_enabled_for_scope`, and the one writer of
        `connection_enabled_by_scope` (the save step, the Telegram and Veyllo App pairings and
        the WhatsApp switch route call it; `tests/test_channel_switch_one_writer.py` refuses a
        hand-written store anywhere else).

        - On a channel where every account has its own connection (`Channel.accounts ==
          "each"`, WhatsApp), the local admin's switch IS the global `<channel>_config.enabled`
          (a copy of the block is written, created when absent).
        - Every other case: `connection_enabled_by_scope[<scope>][<channel>]`.

        True when the stored value changed. The caller holds `Config._locked()` from its load
        to its save, and saves. An empty scope or a channel the registry does not know raises
        ValueError: a switch written under no account would be read as the local admin's.
        """
        from vaf.core.channels import CHANNEL_ACCOUNTS
        name = str(channel or "").strip().lower()
        scope = str(user_scope_id or "").strip()
        if not scope:
            raise ValueError("an account's own switch needs the account's scope")
        if name not in CHANNEL_ACCOUNTS:
            raise ValueError(f"no channel {channel!r} in the channel registry")
        value = bool(on)
        if CHANNEL_ACCOUNTS[name] == "each" and is_local_admin_lane(scope):
            key = f"{name}_config"
            stored = config.get(key)
            if isinstance(stored, dict) and stored.get("enabled") is value:
                return False
            config[key] = {**(stored if isinstance(stored, dict) else {}), "enabled": value}
            return True
        by_scope = config.get("connection_enabled_by_scope")
        by_scope = by_scope if isinstance(by_scope, dict) else {}
        mine = by_scope.get(scope) if isinstance(by_scope.get(scope), dict) else {}
        if mine.get(name) is value:
            return False
        config["connection_enabled_by_scope"] = {**by_scope, scope: {**mine, name: value}}
        return True

    @classmethod
    def config_for_user(cls, config: dict, user_scope_id: Optional[str], role: str,
                        username: Optional[str] = None) -> dict:
        """
        Return a copy of config safe to send to a given user. Admins get the full config with
        every secret VALUE blanked.

        Non-admins get no secret and no other account's identifier (scope id, phone number,
        WhatsApp ID, chat id, login, mail address), and of every per-account list only their
        own part: mail by ``user_scope_id``, GitHub by ``username``, cloud by the scope each
        entry records, their own channel switches. Every messenger block is built from an
        allowlist of fields, never spread from the stored block, because the bridges and
        routes keep runtime data about every account in it (WhatsApp's ID-to-number map, its
        owner-control map keyed by number, every account's chat activity). A registry channel
        without a view of its own here reads as the account's own switch, so a channel added
        to `vaf.core.channels` later fails closed.

        Named boundaries: installation settings that hold no account's data stay readable
        (scalar settings, and the structured ones `tests/test_config_member_view.py` lists
        with their reasons), because the pages render from them; ``local_admin_username``
        stays, because the Connections page compares it with the signed-in name to pick the
        local admin's GitHub and cloud lists. Not on the facade: one implementation, and its
        three callers are the harness's config emits to a browser (GET and PATCH
        ``/api/config``, the WebSocket ``get_config``); an embedder's agent reads settings
        server-side through ``Config.get`` and has no per-account browser view to project.
        """
        # The profile as every choke point reads it (inference_profile.current: trimmed, any
        # case, anything else is local), not the raw value: the settings compare it with
        # "api", and a hand-written " API " showed them the full profile on a lean server.
        if "inference_profile" in config:
            from vaf.core import inference_profile
            config = {**config, "inference_profile": inference_profile.current(config)}
        if (role or "").lower() == "admin":
            # Full config MINUS every secret VALUE - for admins too. Secrets are WRITE-ONLY
            # through the config API: state travels as booleans and lossy hints via
            # `GET /api/config/api-keys`, never as values. This started as an `api_key_`
            # carve-out and was widened to the `is_secret_config_key` classifier the same
            # day, because the narrow cut was an enumeration bought one incident at a time:
            # the api_key echo had already poisoned a stored key (the browser echoed the
            # estate value into a save, and it was stored AS the key), and the OAuth client
            # secrets were still travelling by the identical mechanism, one save away from
            # the identical damage. One classifier, one rule, instead of a prefix list that
            # grows a member per incident. Measured before widening: no web surface reads
            # any secret value - the client-id fields are not secrets, and the secret
            # fields are exactly the ones being converted to stored-state display. Blanked
            # rather than popped, so client code reading `config.<key>` keeps getting a
            # defined empty string.
            out = dict(config)
            for k in [k for k in out if cls.is_secret_config_key(k)]:
                out[k] = ""
            # The same rule one level down: a channel's login token lives in its config
            # block (`telegram_config.bot_token`), which the key classifier above cannot
            # see. It left config.json for the key ring, and a copy still sitting here
            # (hand-pasted, or written by an older release) must not reach the browser
            # before the next read moves it.
            from vaf.core.channel_secrets import redact_channel_secrets
            out = redact_channel_secrets(out)
            # A second admin's switch on a channel where every account has its own connection
            # is theirs, not the global one (the local admin's); `split_connection_toggles` is
            # the write side of the same rule.
            if not is_local_admin_lane(user_scope_id):
                from vaf.core.channels import CHANNEL_ACCOUNTS
                by_scope = config.get("connection_enabled_by_scope") or {}
                own = by_scope.get(str(user_scope_id).strip(), {}) if isinstance(by_scope, dict) else {}
                own = own if isinstance(own, dict) else {}
                for channel, kind in CHANNEL_ACCOUNTS.items():
                    block = out.get(f"{channel}_config")
                    if kind == "each" and isinstance(block, dict):
                        out[f"{channel}_config"] = {**block, "enabled": bool(own.get(channel, False))}
            return out
        out = dict(config)
        scope_str = str(user_scope_id).strip() if user_scope_id else None

        # Strip credentials/secrets: non-admins must never receive API keys, OAuth
        # client secrets, the JWT secret, encryption keys or DB URLs. (The wizard's
        # OAuth-config read is admin-only; non-admins read connection *state* from
        # dedicated status endpoints, not raw secrets.)
        for k in [k for k in out if cls.is_secret_config_key(k)]:
            out.pop(k, None)
        # The local admin's scope id names another account, and the data directory and the
        # web interface's folder are host paths that may carry the machine owner's home folder
        # name; no page of a non-admin reads any of them.
        out.pop("local_admin_scope_id", None)
        out.pop("vaf_home", None)
        out.pop("web_ui_dir", None)

        # Email: only this user's accounts (email_config_by_scope[user_scope_id])
        by_scope = config.get("email_config_by_scope") or {}
        if isinstance(by_scope, dict) and scope_str:
            out["email_config_by_scope"] = {scope_str: by_scope.get(scope_str, {"accounts": []})}
        else:
            out["email_config_by_scope"] = {}

        # Legacy email_config / email_config_by_user: non-admin should not see other users; expose only empty or own
        out["email_config"] = None
        out["email_config_by_user"] = {}

        # GitHub: the local admin's list is `github_config`, every other account's is its entry
        # in `github_config_by_user`, keyed by username (`github_routes`). Each names a GitHub
        # login and its write permission, so a non-admin gets only their own entry.
        out["github_config"] = None
        gh_by_user = config.get("github_config_by_user") or {}
        name = str(username or "").strip()
        own_gh = gh_by_user.get(name) if isinstance(gh_by_user, dict) and name else None
        out["github_config_by_user"] = {name: own_gh} if isinstance(own_gh, dict) else {}

        # Cloud: only the accounts this user connected, recognised by the scope the connect
        # route records in each entry. The owner's list and other accounts' lists name
        # their connected addresses. An entry without a recorded scope drops out of this
        # view only; /api/cloud/accounts still lists it for its account.
        out["cloud_config"] = None
        own_cloud = {}
        cloud_by_user = config.get("cloud_config_by_user") or {}
        if isinstance(cloud_by_user, dict) and scope_str:
            for name, ucfg in cloud_by_user.items():
                accounts = ucfg.get("accounts") if isinstance(ucfg, dict) else None
                mine = [a for a in (accounts if isinstance(accounts, list) else [])
                        if isinstance(a, dict)
                        and str(a.get("user_scope_id") or "").strip() == scope_str]
                if mine:
                    own_cloud[name] = {**ucfg, "accounts": mine}
        out["cloud_config_by_user"] = own_cloud

        # Per-user connection toggles (new users = all off)
        by_scope = config.get("connection_enabled_by_scope") or {}
        if not isinstance(by_scope, dict):
            by_scope = {}
        user_toggles = by_scope.get(scope_str or "", {}) if scope_str else {}
        if not isinstance(user_toggles, dict):
            user_toggles = {}
        # Only the account's own switches: the map is keyed by every account's scope.
        out["connection_enabled_by_scope"] = {scope_str: user_toggles} if scope_str else {}

        # Every registry channel's block reads as the account's own switch, unless a view of
        # its own follows below. A block that passed through whole carried what its bridge
        # and routes store about every account (measured on WhatsApp, and Slack's block went
        # out as stored), so a channel added to the registry later shows nothing else either.
        for channel in _KNOWN_CHANNELS:
            key = f"{channel}_config"
            if key in config:
                out[key] = ({"enabled": bool(user_toggles.get(channel, False))}
                            if isinstance(config.get(key), dict) else None)

        # Telegram: do not expose full whitelist to non-admin; enabled = per-user toggle (default False for new user)
        tc = config.get("telegram_config") or {}
        if isinstance(tc, dict):
            out["telegram_config"] = {
                "enabled": user_toggles.get("telegram", False),
                "verified": tc.get("verified", False),
                "bot_username": tc.get("bot_username"),
                "whitelist": [],
            }
        else:
            out["telegram_config"] = None

        # WhatsApp: the account's own switch and its own registered numbers, nothing else. The
        # block also holds the WhatsApp-ID-to-number map, the owner-control map keyed by
        # number and every account's chat activity with its scope; the dashboards read those
        # server-side. A whitelist that is not a list (hand-edited) reads as empty instead of
        # failing every non-admin's config read.
        wc = config.get("whatsapp_config") or {}
        if isinstance(wc, dict):
            whitelist = wc.get("whitelist")
            whitelist = whitelist if isinstance(whitelist, list) else []
            if scope_str:
                my_entries = [e for e in whitelist if isinstance(e, dict) and str(e.get("user_scope_id")) == scope_str]
            else:
                my_entries = []
            out["whatsapp_config"] = {"enabled": user_toggles.get("whatsapp", False), "whitelist": my_entries}
        else:
            out["whatsapp_config"] = None

        # Discord: single-tenant; enabled = per-user toggle (default False for new user)
        dc = config.get("discord_config") or {}
        if isinstance(dc, dict):
            out["discord_config"] = {
                "enabled": user_toggles.get("discord", False),
                "verified": dc.get("verified", False),
                "configured": bool(dc.get("verified") and dc.get("admin_user_id")),
                "chat_activity": [],
            }
        else:
            out["discord_config"] = None

        # Veyllo App: the account's own switch and whether the relay is on; the relay's
        # address, the instance and any credential stay with the admins.
        vc = config.get("veyllo_app_config") or {}
        if isinstance(vc, dict):
            out["veyllo_app_config"] = {"enabled": bool(user_toggles.get("veyllo_app", False)),
                                        "relay_enabled": bool(vc.get("relay_enabled", True))}
        else:
            out["veyllo_app_config"] = None

        return out

    @classmethod
    def merge_preserving_nonempty_sensitive(cls, existing: dict, incoming: dict) -> dict:
        """
        Merge config updates while preventing accidental destructive overwrites.

        Safety rules:
        - Keep existing API keys if incoming value is empty/blank.
        - Keep existing connection configs if incoming value is None.
        """
        merged = dict(existing or {})
        if not isinstance(incoming, dict):
            return merged

        for key, value in incoming.items():
            # EVERY secret, not only api_key_*: since the admin view blanks secret values,
            # every save echoes "" for every secret the form did not retype - and with the
            # old api_key_-only guard that echo would have WIPED the OAuth client secrets
            # from config.json on the first unrelated settings save. Blank means "not
            # re-sent" for all of them; removal is an explicit endpoint, never an empty
            # field. (api_key_ is a secret prefix, so this deletes the special case rather
            # than adding a second one beside it.)
            if cls.is_secret_config_key(key):
                if isinstance(value, str) and not value.strip():
                    if (existing or {}).get(key):
                        continue
                if value is None and (existing or {}).get(key):
                    continue

            if key in cls.CONNECTION_CONFIG_KEYS:
                if value is None and isinstance((existing or {}).get(key), dict):
                    continue

            merged[key] = value

        return merged

    # What an installation in server mode never changes through a settings save: the network
    # is the only way to reach it.
    # Whether it is in server mode at all is `ROUTE_OWNED_KEYS`' business.
    SERVER_MODE_LOCKED_KEYS = frozenset({"local_network_enabled", "local_network_tls_enabled"})

    @classmethod
    def apply_settings_save(cls, body: dict, *, user_scope_id: Optional[str], is_admin: bool,
                            username: Optional[str] = None) -> Tuple[dict, dict]:
        """A settings save, whole: the ONE way both lanes (``PATCH /api/config``, the WebSocket
        ``save_config``) turn a body into a written config. Returns ``(before, merged)``, the
        config as loaded and as saved, for what a lane does about a change; both are
        unfiltered, so neither goes to a client (``config_for_user`` does).

        First, outside the lock because it reaches the key ring: the credentials leave the body
        for the encrypted store (``api_keys.absorb_config_keys``). Then under one ``_locked()``
        from load to save, so a write in between is neither lost nor undone: the keys server
        mode holds, the keys only their own lane writes, the account's own channel switches,
        the sub-agent gate, a channel without a login, the merge. A Discord admin who changed is
        recorded in the security log last, under `username`, the account that saved.

        Raises, with nothing of the settings written: ``TypeError`` or ``ValueError`` for a body
        ``require_save_body`` refuses, ``OSError`` when config.json cannot be read or written,
        and what the encrypted store raises when it refuses a credential. A credential stored
        before a refused write stays stored."""
        from vaf.core.api_keys import absorb_config_keys
        cls.require_save_body(body)
        # A save that brings a Veyllo key while no speech provider is chosen may be the first key
        # (an admin's: from anybody else no key is stored).
        maybe_first_key = is_admin and bool(body.get("api_key_veyllo")) and not cls.load().get("speech_stt_provider")
        body = absorb_config_keys(body, is_admin=is_admin)
        with_login = cls._blocks_with_a_login(body)
        with cls._locked():
            cls._refuse_if_unreadable()     # load() would answer the last good read, an older one
            before = cls.load()
            # The step that writes the account's own switches writes them into what it is
            # given (replacing the blocks, never changing one in place); `before` stays as loaded.
            current = dict(before)
            if before.get("server_mode", False):
                body = {k: v for k, v in body.items() if k not in cls.SERVER_MODE_LOCKED_KEYS}
            body = cls.without_route_owned_keys(body, stored=before)
            body = cls.split_connection_toggles(
                current, body, str(user_scope_id) if user_scope_id else None, is_admin=is_admin)
            body = pair_subagent_provider(before, body)
            body = {k: v for k, v in body.items()
                    if k in with_login or not cls._needs_a_login(k, before)}
            merged = cls.merge_preserving_nonempty_sensitive(current, body)
            if (maybe_first_key and before.get("speech_stt_provider") == "veyllo"
                    and "speech_stt_provider" in body and not body["speech_stt_provider"]):
                # Storing the key has just set the speech default, and a whole page still carries
                # the empty value from before it. Decided by the one rule (the key itself is in
                # the store, so its place is marked here): the local engine chosen in the same
                # save wins, as a provider in it does. A save without this field keeps what is stored.
                merged["speech_stt_provider"] = cls.apply_veyllo_stt_default({}, {
                    **merged, "api_key_veyllo": "present", "speech_stt_provider": ""})["speech_stt_provider"]
            cls.save(merged)
        merged = cls._without_blocks_that_lost_their_login(merged, with_login)
        from vaf.core.channel_pairing import note_discord_admin_change
        note_discord_admin_change(before, merged, username)
        return before, merged

    @classmethod
    def _without_blocks_that_lost_their_login(cls, merged: dict, with_login: frozenset) -> dict:
        """The other half of `_blocks_with_a_login`, after the save: the config as it is now.

        For a channel that was not set up, a disconnect removes the login and finds no block. One
        that lands between that question and the save would leave the block this save writes: a
        bot shown as connected that has no login. So the login is asked for once more, for the
        blocks that were saved on its word. Asked again under the lock before a block goes: a
        login stored since then belongs to a new setup, whose block is still to come or this
        one. That reaches the key ring under the lock, only in this case.

        Lock order: this takes the config lock and then the key ring's; a ring operation that
        moves an old key out of config.json takes them the other way round. The two can only wait
        for each other until a lock timeout ends it, and the questions before the lock have
        normally made that move already."""
        from vaf.core.channel_secrets import may_hold_channel_secret
        for key in with_login:
            channel = key[: -len("_config")]
            if not isinstance(merged.get(key), dict) or may_hold_channel_secret(channel):
                continue
            try:
                with cls._locked():
                    if may_hold_channel_secret(channel):
                        continue
                    cls._refuse_if_unreadable()
                    now = cls.load()
                    now[key] = None
                    cls.save(now)
            except OSError as e:        # the settings are saved; only this block stays behind
                import logging
                logging.getLogger(__name__).warning("The settings of the disconnected %s stay stored: %s", channel, e)
                continue
            merged = {**merged, key: None}
        return merged

    @classmethod
    def _needs_a_login(cls, key: str, stored: dict) -> bool:
        """True for the block of a channel that runs on a login (a bot token) while none is
        stored for it: never set up, or disconnected. A channel VAF ships a block for
        (``DEFAULTS``: the Veyllo App, whose relay is optional) works without one."""
        from vaf.core.channels import CHANNEL_SECRETS
        return (key.endswith("_config") and key[: -len("_config")] in CHANNEL_SECRETS
                and not isinstance(cls.DEFAULTS.get(key), dict)
                and not isinstance(stored.get(key), dict))

    @classmethod
    def _blocks_with_a_login(cls, body: dict) -> frozenset:
        """The channel blocks of this save that set a channel up: nothing is stored for the
        channel and its login is in the key ring, where this same save has just put it or an
        earlier one left it. Any other block for a channel without one is the copy of a page
        loaded before a disconnect, and saved it would show the bot as connected again.

        Asked before the lock is taken, because the key ring can be slow. A disconnect that
        lands in between clears the login first and the block last: a block that was still stored
        here is gone under the lock, and for one that was not
        `_without_blocks_that_lost_their_login` asks again after the save."""
        from vaf.core.channel_secrets import may_hold_channel_secret
        stored = None
        found = set()
        for key, value in body.items():
            if not key.endswith("_config") or not isinstance(value, dict):
                continue
            stored = cls.load() if stored is None else stored
            if cls._needs_a_login(key, stored) and may_hold_channel_secret(key[: -len("_config")]):
                found.add(key)
        return frozenset(found)

    @classmethod
    def apply_veyllo_stt_default(cls, existing: dict, merged: dict) -> dict:
        """Default `speech_stt_provider` to `veyllo` the FIRST time a Veyllo API key
        is added (absent -> present) while no STT provider was chosen yet. Owner
        product decision: when a Veyllo key exists and the user never picked a
        specific STT provider, hosted Veyllo STT is the default; the always-local
        fallback still covers offline / empty credits, and an explicit later choice
        (local, OpenAI, ElevenLabs) overwrites it. Covers the onboarding key entry,
        a key added later in Settings, AND the CLI provider menu, because `save()`
        calls this centrally (one place, every write path - so a new key-write path
        can never silently miss it or consume the transition without seeding).

        Fires only on the absent->present transition (never on key rotation or a
        re-sent key). "No STT provider chosen" means an empty `speech_stt_provider`
        AND a default/empty `speech_stt_engine`: an explicit local pick also stores
        an empty provider, but `local_whisper` sets `speech_stt_engine='local'`
        (non-default), which is an unambiguous explicit-local signal that MUST block
        the seed so a deliberate local opt-out is never flipped to the metered cloud.
        (`local_docker`/unset both leave the default engine `docker`, genuinely
        indistinguishable, so that pristine-default case is seeded.) `api_key_` is
        admin-only, so this only runs for admin saves - consistent with the
        admin-gated `speech_stt_` keys it writes. Best-effort: never blocks a save."""
        try:
            had_key = bool((existing or {}).get("api_key_veyllo"))
            has_key = bool((merged or {}).get("api_key_veyllo"))
            provider_chosen = str((merged or {}).get("speech_stt_provider") or "").strip()
            engine = str((merged or {}).get("speech_stt_engine") or "").strip().lower()
            explicit_local = engine not in ("", "docker")  # e.g. 'local' = local_whisper picked
            if has_key and not had_key and not provider_chosen and not explicit_local:
                merged["speech_stt_provider"] = "veyllo"
        except Exception:
            pass
        return merged

    @classmethod
    def get(cls, key: str, default=None):
        return cls.load().get(key, default if default is not None else cls.DEFAULTS.get(key))

    # A config value is not always the type its key implies: `config.json` is
    # hand-editable, the HTTP save passes JSON through, and an installer can
    # write "true" as a string. Four call sites had hand-rolled the same
    # coercion, so one bad spelling of it would have silently turned a switch
    # off for one lane and left it on for the others.
    _TRUTHY = ("1", "true", "yes", "on")

    @classmethod
    def get_bool(cls, key: str, default: bool = False) -> bool:
        """A config flag as a bool, whether it was stored as one or as text.

        A real bool is returned as it is. Anything else is compared against
        `_TRUTHY` after stripping and lowercasing, so `"true"`, `"On"` and `1`
        all read as on and everything else, including `None`, reads as off.
        Environment variables are a different source and are not read here.
        """
        value = cls.get(key, default)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in cls._TRUTHY

    @classmethod
    def set(cls, key: str, value):
        # Locked read-modify-write: without it, two processes saving at once
        # lose one of the two updates (server + tray + subagent children all
        # write this file).
        with cls._locked():
            cls._refuse_if_unreadable()     # load() would answer the last good read, an older one
            config = cls.load()
            config[key] = value
            cls.save(config)
    
    @classmethod
    def set_api_key(cls, provider: str, api_key: str):
        """Store an API key in the ENCRYPTED store. A thin adapter, kept logic-free.

        It used to base64-encode into `config.json` under a docstring claiming to "securely
        store" it - a label the mechanism did not carry, in a module that says "NOT
        encryption!" twenty lines higher. Both the encoding and the claim are gone; the one
        decision about where a key lives is in `vaf/core/api_keys.py`.
        """
        if not api_key:
            return
        from vaf.core.api_keys import store_api_key
        store_api_key(provider, api_key)

    @classmethod
    def get_api_key(cls, provider: str) -> str:
        """Retrieve an API key. A thin adapter over the shared resolver.

        IT MUST STAY LOGIC-FREE. Thirteen call sites reach a provider key through this name,
        and the reason they used to disagree with an embedder's key is that this method
        answered the question by itself, from the file, as a classmethod no caller config
        could influence. If a lane ever needs an answer the resolver cannot give, that shape
        belongs in the resolver - or the design behind it is wrong.

        Raises `ApiKeyUnavailable` when a key IS stored and cannot be read; "" still means
        "nothing configured". Those two used to be the same value, which is why a corrupt
        store looked exactly like an unconfigured one.
        """
        from vaf.core.api_keys import resolve_api_key
        return resolve_api_key(provider)
    
    @classmethod
    def mask_api_key(cls, api_key: str) -> str:
        """
        Best Practice: Mask API key for display (show first 8 chars + ...)
        
        Args:
            api_key: Full API key
            
        Returns:
            Masked key string
        """
        if not api_key:
            return "(not set)"
        
        if len(api_key) <= 8:
            return "***"
        
        return f"{api_key[:8]}...{api_key[-4:]}"    
    @classmethod
    def is_docker_mode(cls) -> bool:
        """
        Check if running inside Docker container.
        
        Returns:
            True if running in Docker, False otherwise
        """
        return os.environ.get("VAF_DOCKER_MODE", "").lower() == "true"
    
    @classmethod
    def get_llama_server_url(cls, endpoint: str = "") -> str:
        """
        Get the correct llama-server URL based on environment.
        
        In Docker mode, llama-server runs on the HOST (for GPU access),
        so we need to use 'host.docker.internal' to reach it from the container.
        
        In native mode, llama-server runs on localhost.
        
        Args:
            endpoint: Optional API endpoint (e.g., "/v1/chat/completions", "/health")
            
        Returns:
            Full URL to llama-server
        """
        # Check environment variables first (highest priority)
        llama_url = os.environ.get("LLAMA_SERVER_URL")
        if llama_url:
            return f"{llama_url.rstrip('/')}{endpoint}"
        
        # Build URL from host/port env vars
        host = os.environ.get("LLAMA_SERVER_HOST")
        port = os.environ.get("LLAMA_SERVER_PORT", "8080")
        
        if host:
            return f"http://{host}:{port}{endpoint}"
        
        # Fallback based on Docker mode
        if cls.is_docker_mode():
            # In Docker, use host.docker.internal to reach host machine
            return f"http://host.docker.internal:8080{endpoint}"
        else:
            # Native mode, llama-server runs locally
            return f"http://127.0.0.1:8080{endpoint}"
    
    @classmethod
    def get_llama_server_host(cls) -> str:
        """Get just the host portion of llama-server address."""
        if os.environ.get("LLAMA_SERVER_HOST"):
            return os.environ.get("LLAMA_SERVER_HOST")
        return "host.docker.internal" if cls.is_docker_mode() else "127.0.0.1"
    
    @classmethod
    def get_llama_server_port(cls) -> int:
        """Get the llama-server port."""
        return int(os.environ.get("LLAMA_SERVER_PORT", "8080"))

    # Observer Pattern Implementation
    _observers = []
    _observers_lock = threading.Lock()

    @classmethod
    def add_observer(cls, callback):
        """
        Add a callback function to be notified of configuration changes.
        Callback signature: callback(key: str, new_value: Any)
        """
        with cls._observers_lock:
            if callback not in cls._observers:
                cls._observers.append(callback)

    @classmethod
    def notify_observers(cls, key: str, value, old_value=None):
        """Notify all observers of a change. Optional old_value for provider etc."""
        if cls._observers_lock is None:
            # Should already be init by add_observer or safe execution
            return

        # Copy observers to avoid issues if callback modifies list
        with cls._observers_lock:
            observers_copy = list(cls._observers)
        
        for callback in observers_copy:
            try:
                callback(key, value, old_value)
            except Exception as e:
                print(f"[Config] Observer callback failed: {e}")

    @classmethod
    def save(cls, config: dict):
        if not cls.APP_DIR.exists():
            cls.APP_DIR.mkdir(parents=True, exist_ok=True)

        # Locked read-modify-write + atomic replace: see the block comment at
        # _locked/_write_config_file for the incident this prevents.
        with cls._locked():
            cls._refuse_if_unreadable(config)
            # Load existing to detect changes
            existing_config = cls.load()

            # Preserve protected keys from existing config
            for key in cls.PROTECTED_KEYS:
                if key in existing_config and key not in config:
                    config[key] = existing_config[key]

            # Central seed point for the Veyllo-key -> default-STT rule (see the method
            # docstring). Runs here so EVERY write path is covered - web REST/WS, the CLI
            # provider menu, and any future key-writer - and no path can consume the
            # absent->present transition without seeding.
            cls.apply_veyllo_stt_default(existing_config, config)

            # A lane model the new state's provider would drop (after a switch of
            # `provider` or of the sub-agent provider) is reset in the dict being
            # written, IN PLACE, so a caller answering from it shows the stored value.
            cls.reset_foreign_lane_models(config)

            # Hosting lock: keep Local Network Hosting enabled if lock is active.
            force_network = bool(
                config.get("local_network_force_enabled", existing_config.get("local_network_force_enabled", False))
            )
            if force_network:
                config["local_network_enabled"] = True
            # Security invariant: it must not be possible to persist network mode with TLS disabled.
            if bool(config.get("local_network_enabled", False)):
                config["local_network_tls_enabled"] = True

            cls._write_config_file(config)

        # config.json holds secrets (KEK, JWT secret, base64 API keys): owner-only.
        # Lazy import avoids a circular dependency (secure_store imports Config).
        try:
            from vaf.core.secure_store import harden_dir, harden_path
            harden_dir(cls.APP_DIR)
            harden_path(cls.CONFIG_FILE)
        except Exception:
            pass

        # Detect and notify changes for critical keys
        # local_network_* for server restart; provider for tray VRAM load/unload; model for llama-server reload
        critical_keys = [
            *NETWORK_RESTART_KEYS,
            *NETWORK_ADMISSION_KEYS,
            "provider",
            "n_ctx",
            "gpu_layers",
            "model",
            # API keys: a key change (e.g. onboarding) must also re-apply the live provider.
            "api_key_veyllo",
            "api_key_openai",
            "api_key_anthropic",
            "api_key_deepseek",
            "api_key_google",
            "api_key_openrouter",
        ]
        
        for key in critical_keys:
            old_val = existing_config.get(key)
            new_val = config.get(key)
            if old_val != new_val:
                if getattr(cls._held, "depth", 0):
                    cls._held.changes = [*(getattr(cls._held, "changes", None) or []),
                                         (key, new_val, old_val)]
                else:
                    cls.notify_observers(key, new_val, old_val)


def get_local_admin_scope_id() -> str:
    """Return the local admin user_scope_id (UUID). Use this instead of Config.get('local_admin_scope_id', ...)."""
    return str(Config.get("local_admin_scope_id", LEGACY_LOCAL_ADMIN_SCOPE_ID) or LEGACY_LOCAL_ADMIN_SCOPE_ID).strip()


def is_admin_identity(role: Optional[str], user_scope_id: Optional[str]) -> bool:
    """Return True if this identity has admin rights.

    Two halves, and neither is redundant:
    - ``role == "admin"`` covers every admin account. VAF supports more than one admin
      (user management refuses to delete the LAST one), and a second admin carries their
      OWN scope UUID - a scope-only check would treat them as an ordinary user.
    - the local-admin scope covers the machine owner when there is no DB role at all:
      the tokenless desktop, the CLI and automations resolve to ``local_admin_scope_id``
      with no role claim, so a role-only check would lock the owner out.

    The role is only ever read from a signature-verified JWT claim (issued from
    ``LocalUser.role`` at login), never from client- or model-supplied input. Callers that
    receive tool arguments MUST overwrite the role from their trusted context rather than
    honoring whatever a model passed in.
    """
    if str(role or "").strip().lower() == "admin":
        return True
    if user_scope_id is None:
        return False
    return str(user_scope_id).strip() == str(get_local_admin_scope_id())


def is_admin_account(user_scope_id: Optional[str]) -> bool:
    """Whether the ACCOUNT behind a scope has admin rights, for a lane that has only the
    scope: a bridge routing a paired sender, a pairing written by a bot. The machine owner's
    scope is an admin without a lookup; any other scope is looked up in the account directory
    the application registered (`set_account_directory_resolver`, its optional `role`), and
    the answer is `is_admin_identity` over that role. An account the directory does not know,
    an inactive one, or no directory at all is not an admin: the restrictive answer.

    A lookup, not free: the harness's directory is a database query. Callers ask it last,
    after the cheap answers (the owner's scope, an explicit switch)."""
    scope = str(user_scope_id or "").strip()
    if not scope:
        return False
    if scope == str(get_local_admin_scope_id() or "").strip():
        return True
    try:
        from vaf.core.tool_dispatch import resolve_account_directory
        for row in resolve_account_directory():
            if row["user_scope_id"] == scope:
                return bool(row.get("active", True)) and is_admin_identity(row.get("role"), scope)
    except Exception:
        return False
    return False


def is_local_admin_lane(user_scope_id: Optional[Any]) -> bool:
    """Whether this scope's messenger lane is the local admin's: the configured local-admin
    scope, or no scope at all. A missing scope is the owner's here, as it has always been
    for the WhatsApp switch, because it is what the Discord bridge enqueues its turns with
    (`{"user_scope_id": None, "username": "admin"}`, identity_binding) and what the
    tokenless desktop resolves to; the username cannot decide it, since the bridge's
    literal "admin" is not the owner's name on an install whose owner registered as
    somebody else. Deliberately not `is_admin_identity`: a second admin has admin RIGHTS,
    but the WhatsApp number behind the global switch and the Discord account the bot
    answers are the local admin's own (`channels.Channel.accounts`)."""
    scope_str = str(user_scope_id).strip() if user_scope_id is not None else ""
    return not scope_str or scope_str == str(get_local_admin_scope_id() or "").strip()


def is_local_admin_name(name: Optional[str], admin_name: Optional[str] = None) -> bool:
    """Whether a name stands for the local admin: empty, the literal "admin" (what the Discord
    bridge enqueues and what a lane without a name has always been read as), or the local
    admin's own name; stripped, and compared casefolded and by `path_jail.portable_name_key`
    (NFC, casefolded, NFC again), so "ADMIN", a decomposed spelling of the owner's name and
    "Straße" for an owner named "strasse" all count. The one copy of this set: the WhatsApp
    endpoint reader, its whitelist attribution and its name-key rule ask here, so does
    `account_name_for_scope` before it hands a scope a folder name, and account creation
    refuses every such name for anybody but the first admin (`user_admin.create_local_user`).

    `admin_name` is the local admin's name when the caller has already read it. Reading it
    (`get_local_admin_username`) loads the config file, so a caller that asks once per
    whitelist entry reads it once and passes it in: asked per entry, a read with 1,000
    entries without a scope took 544 ms instead of 6.6 ms, quadratic in the entries.

    Named boundary: an account created before the account store compared names this way can
    carry such a name ("Straße" next to an owner "strasse", or an ordinary account literally
    named "admin"). Here it decides only a request or an entry WITHOUT a scope, which VAF does
    not write for an account. Where VAF writes or moves a SCOPED entry by a name (the WhatsApp
    owner-number route and its refile at the bridge start), the name goes through
    `account_for_username` instead: the exact name decides, and a casefolded match counts only
    when exactly one account has it."""
    from vaf.core.path_jail import portable_name_key
    raw = str(name or "").strip()
    admin = str((get_local_admin_username() if admin_name is None else admin_name) or "").strip()
    low = raw.casefold()
    if low in ("", "admin") or low == admin.casefold():
        return True
    key = portable_name_key(raw)
    return key == "admin" or (bool(admin) and key == portable_name_key(admin))


def messenger_lane_identity(
    user_scope_id: Optional[Any],
    username: Optional[str],
) -> Optional[Tuple[Any, Optional[str]]]:
    """Whose messenger lane a send request is, as the (scope, name) it is delivered under, or
    None when it cannot be routed. Never raises, and never looks an account up.

    - A scope `is_local_admin_lane` reads as the local admin's (the admin's own, none, or a
      blank one) with a name `is_local_admin_name` holds: the local admin's own
      (`get_local_admin_scope_id()`, `get_local_admin_username()`). That is the Discord
      bridge's turn (`{"user_scope_id": None, "username": "admin"}`, `identity_binding`),
      a reminder or automation saved without a scope by an older version, and the admin's
      scope with the literal "admin" or no name.
    - Any other scoped request: returned unchanged, so scoped behaviour does not move.
    - No scope with any other name: None. A name that is another account's is that
      account's text without its scope, and an unknown name is nobody's; neither can be
      routed safely, and no record VAF writes today produces one. Deliberately no
      `scope_id_for_username`: it would put a database query on every send to answer a
      question whose answer is "refuse" either way.

    The literal "admin" without a scope is the local admin's even when an ordinary account
    is named "admin" (possible while the admin registered under another name): the
    username cannot decide a scopeless lane (`is_local_admin_lane`). That account keeps its
    own scoped lane. Read by name instead, a scopeless WhatsApp send went out through that
    account's process (measured: 8 of 8 shapes where it had no whitelist entry, and both
    Inbound states where the admin's entry was filed under "admin"), and the admin's lanes
    shared its endpoint key, so the two lanes reset each other's saved chat on every read
    (12 security events in 10 alternations). Deliberately not `is_admin_identity`: a second
    admin has admin rights, not the local admin's own number and process.

    Named boundary: this is `vaf.core`, not the facade. No messenger lane is facade surface
    today; this joins the facade together with the first one that is."""
    try:
        if is_local_admin_lane(user_scope_id):
            admin_name = get_local_admin_username()
            if is_local_admin_name(username, admin_name):
                return get_local_admin_scope_id(), admin_name
    except Exception:
        pass  # the admin's identity unreadable: a scoped request still stands as given
    if user_scope_id is not None and str(user_scope_id).strip():
        return user_scope_id, username
    return None


def get_local_admin_username() -> str:
    """Return the local admin username. Use for display and paths when no JWT."""
    return (Config.get("local_admin_username") or "admin").strip()


def resolve_caller_username(
    username: Optional[str],
    user_scope_id: Optional[str] = None,
    *,
    allow_lookup: bool = False,
) -> str:
    """Who is calling, expressed as a NAME, for the stores that key on one.

    A NAMELESS CALLER IS NOT AUTOMATICALLY THE OWNER, and that is the whole reason this exists.
    Seven owner-branches across the stores read `if not username or username == local_admin` and
    answer with the machine owner's data, so a missing name and the owner's name are the same
    key - "no name" cannot be expressed by passing None. The question a caller with no name has
    to answer is therefore not "what is my name" but "am I the owner", and only the SCOPE can
    say. No scope, or the owner's scope, means single-user or the owner, and the owner's name is
    right. A DIFFERENT scope means a tenant whose name simply is not in the session metadata,
    and handing them the owner's name hands them the owner's data.

    Measured on a live installation before this was written: of 3238 stored sessions 24 carry a
    username, and of the rest 3208 carry a NON-OWNER scope while 0 carry the owner's. So the
    nameless case is overwhelmingly a tenant, not the owner - a number that was counted right
    and read wrong once already.

    Three stores make the ownership decision on the NAME ALONE, which is why the name matters
    this much: `github_tools._get_github_account_for_user` (which accepts `user_scope_id` and
    never references it), `cloud_routes._get_cloud_config` and
    `cloud_storage._get_cloud_accounts`. For those the owner's name IS the owner's data.

    The synthetic `scope_<hex>` for an unknown tenant is not invented here: `automation` and
    `thinking_mode` both resolved it that way, correctly, and wrote down why. What they could
    not do was make the DISPATCHER agree, because it had its own naive answer - which is how a
    rule that existed twice still failed at the one place every tool passes through.

    `allow_lookup` costs one read of the account directory the application registered
    (`tool_dispatch.set_account_directory_resolver`; VAF's resolver asks its auth store and
    does not ask a store it could not reach again for 30 seconds), shared only inside an
    `account_directory_once()` block, so it is off by default and must stay off on the
    per-dispatch path. Without it a tenant addresses a stable, isolated bucket of their own
    rather than their real account name - safe, and still better than the shared literal,
    which pooled every nameless tenant into ONE bucket.
    """
    given = str(username or "").strip()
    if given:
        return given
    try:
        scope = str(user_scope_id or "").strip()
        if not scope or scope == str(get_local_admin_scope_id() or "").strip():
            return get_local_admin_username()
        if allow_lookup:
            try:
                from vaf.core.thinking_mode import _resolve_username_for_scope
                resolved = _resolve_username_for_scope(scope)
                if resolved and str(resolved).strip():
                    return str(resolved).strip()
            except Exception:
                pass
        return "scope_" + scope.replace("-", "")[:8]
    except Exception:
        # Cannot tell whose scope this is -> must not answer with the owner's name.
        return get_local_admin_username() if not user_scope_id else "scope_unknown"


def scope_id_for_username(username: str) -> Optional[str]:
    """The scope an account NAME resolves to, or None when there is no such account.

    The reverse of `resolve_caller_username`, for the places that are handed a name
    by a person - "invite bob" - and need the tenant the stores key on. The local
    admin resolves from the config without a lookup, like the forward direction;
    anybody else is found in the account directory the application registered
    (`set_account_directory_resolver`) - never by reading an auth store from here,
    which is the import the resolver exists to keep out of the framework. The exact
    name decides first; a case-insensitive match counts only when exactly one account
    has it (`account_for_username`).

    Never invents: a name that matches no account answers None, and the caller says
    so, because inviting a synthetic scope would admit nobody and tell the inviter it
    had. An embedder with no directory registered gets None for every name but the
    owner's, which is the safe answer for a door.
    """
    account = account_for_username(username)
    return account[0] if account else None


def account_for_username(username: str) -> Optional[Tuple[str, str]]:
    """`(scope, name as the account stores it)` for an account NAME, or None: the one lookup
    `scope_id_for_username` answers with, for a caller that also writes the name down (a
    WhatsApp number registered for "ALICE" is filed under "alice"). Never raises.

    The exact name (stripped) decides first: the local admin's from the config without a
    lookup, everybody else from the directory. Without an exact match, a casefolded match
    counts only when exactly ONE account has it. The account store used to keep names unique
    with `lower()` only, so "Straße" and "strasse" (or "Weiß" and "weiss") created before it
    compared casefolded can both exist, and the directory lists accounts in no fixed order:
    taking the first casefolded match filed a number under whichever twin came first. An ambiguous name, an inactive account (an exact
    match included: its twin is not what was typed) and an unknown name are None.
    """
    name = str(username or "").strip()
    if not name:
        return None
    admin_name = admin_scope = ""
    try:
        admin_name = str(get_local_admin_username() or "").strip()
        admin_scope = str(get_local_admin_scope_id() or "").strip()
    except Exception:
        pass
    if admin_scope and name == admin_name:
        return admin_scope, admin_name
    try:
        from vaf.core.tool_dispatch import account_directory_index
        index = account_directory_index()
        row = index.first_by_name.get(name)
        named = index.by_name.get(name.casefold(), ())
    except Exception:
        row, named = None, ()
    if row is not None:
        return (row["user_scope_id"], row["username"]) if row.get("active", True) else None
    found = _accounts_named_casefolded(name, named, admin_name, admin_scope)
    if len(found) != 1:
        return None
    scope, (stored, active) = next(iter(found.items()))
    return (scope, stored) if active else None


def _accounts_named_casefolded(name: str, named, admin_name: str,
                               admin_scope: str) -> Dict[str, Tuple[str, bool]]:
    """Every account whose name casefolds to `name`'s, by scope: `{scope: (name as stored,
    active)}`. `named` are the directory rows under that casefolded name
    (`AccountDirectoryIndex.by_name`); the local admin from the config counts too. A name
    stands for an account only when exactly one scope is in here, so the scan stops at the
    second (`account_for_username`)."""
    wanted = name.casefold()
    found: Dict[str, Tuple[str, bool]] = {}
    if admin_scope and admin_name.casefold() == wanted:
        found[admin_scope] = (admin_name, True)
    for row in named:
        if row["username"].casefold() == wanted:
            found.setdefault(row["user_scope_id"], (row["username"], bool(row.get("active", True))))
            if len(found) > 1:
                break     # ambiguous already; the rows left cannot make it one account again
    return found


def account_name_for_scope(user_scope_id: Optional[str]) -> Optional[str]:
    """The account NAME the registered directory gives a scope, or None when it gives none
    that only this account can have. The forward direction of `account_for_username`, for
    work that starts with a scope and no name (a scheduled automation, a thinking run, the
    facade's `user_scope`); the caller falls back to the synthetic `scope_<8 hex>`.

    The name becomes the per-user folder (`users/<name>/`) and a display name, so a
    directory row is taken only when ALL of these hold, and None answers otherwise:
    - it is one entry name that opens only itself on Linux, Windows and macOS
      (`path_jail.portable_entry_name`: no separator, not `.` or `..`, no trailing dot, no
      control or format character, composed Unicode, no Windows device name or 8.3
      short-name shape, at most 255 UTF-8 bytes), unchanged by that check;
    - it is not the local admin's (`is_local_admin_name`: the literal "admin" or the
      owner's name, casefolded or by `portable_name_key`), and does not carry the synthetic
      names' `scope_` prefix;
    - exactly one scope in the directory carries it, compared by `portable_name_key` (NFC,
      casefolded, NFC again), and that scope is this one: two scopes never get names that one of
      those file systems opens as one folder.
    VAF's auth store refuses a new name whose `portable_name_key` another account or the
    owner already has (`user_admin.username_taken`); rows created before it compared that
    way can still collide, and for those these decide. A directory an embedder registers is
    bound by none of it. The
    scope compares stripped and case-insensitively, as the UUID column did; `active` is
    not asked (whether a deactivated account may run is `revocation.account_stands`'s
    question). The owner's scope answers the owner's name from the config without a
    lookup, compared as `resolve_caller_username` compares it. Any error answers None.

    Named boundaries:
    - It decides the name, not every store keyed on one. A store that reduces the name
      further before using it as a key can still map two accepted names to one key
      (`front_office_profile._safe_username` and `contacts_store._safe_username` keep only
      letters, digits, `_` and `-`).
    - On an installation whose config still holds the legacy owner scope while the admin
      signs in with the account's real one (docs/platform/UUID.md, Problem 3), work under
      the real scope gets the synthetic name.
    """
    try:
        scope = str(user_scope_id or "").strip()
        if not scope:
            return None
        admin_scope = str(get_local_admin_scope_id() or "").strip()
        admin_name = str(get_local_admin_username() or "").strip()
        if admin_scope and scope == admin_scope:
            return admin_name or None
        from vaf.core.path_jail import portable_entry_name, portable_name_key
        from vaf.core.tool_dispatch import account_directory_index
        index = account_directory_index()
        rows = index.by_scope.get(scope.lower())
        if not rows:
            return None
        name = rows[0]["username"]
        if portable_entry_name(name) != name:
            return None
        key = portable_name_key(name)
        if key.startswith("scope_") or is_local_admin_name(name, admin_name):
            return None
        if index.scopes_by_key.get(key) != frozenset([scope.lower()]):
            return None
        return name
    except Exception:
        return None


def config_reader(config: Optional[Mapping] = None) -> Callable[..., Any]:
    """A ``get(key, default=None)`` over ``config``, or over the installation's
    configuration when ``config`` is None.

    None returns ``Config.get`` itself, looked up at call time, so a test that
    patches it (or replaces ``Config``) is seen. A mapping is read with
    ``Config.get``'s own default rule: a missing key gives the caller's default,
    else ``Config.DEFAULTS``. The resolvers that take an optional config dict
    (``model_roles``, the speech and OCR lanes) all read through this one helper.
    """
    if config is None:
        return Config.get

    def _get(key: str, default: Any = None) -> Any:
        if key in config:
            return config[key]
        return default if default is not None else Config.DEFAULTS.get(key)

    return _get


# The two keys of the sub-agent provider choice: the name and its gate. Exported as a
# pair so a reader that needs both names (the draft allowlist of model_roles) takes
# them from here instead of spelling the gate out.
SUBAGENT_PROVIDER_KEYS = ("subagent_provider", "subagent_use_separate_provider")


def _subagent_choice(name: Any) -> str:
    """The stored form of a sub-agent provider name: "inherit" for empty or None."""
    return str(name or "inherit").strip() or "inherit"


def _as_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in Config._TRUTHY


def pair_subagent_provider(existing: Mapping, incoming: dict) -> dict:
    """``incoming`` (a settings save) with the sub-agent gate derived from the name.

    A save path that writes ``subagent_provider`` alone leaves the choice inert
    (``subagent_provider_override``); the web settings select did exactly that, so
    a provider picked there never reached a sub-agent. Called by the settings save
    (``Config.apply_settings_save``) after the admin-only
    keys of a non-admin were dropped, so it can never create a gate its caller was
    not allowed to write.

    Only a CHANGE is paired: a new name sets the gate to "name is not inherit"; a
    changed gate with the same name is kept, but cannot switch on "inherit".
    Unchanged values are left alone, because every web save sends the whole form,
    and pairing those would silently switch on an inert name stored by an older
    version, with money involved. The web select shows such a name as "inherit" (it reads
    the gate) and writes the name and the gate together, so picking the provider there is a
    changed gate that switches it on; ``set_subagent_provider`` (``vaf settings``) writes
    both keys as well.
    """
    name_key, gate_key = SUBAGENT_PROVIDER_KEYS
    if not isinstance(incoming, dict) or (name_key not in incoming and gate_key not in incoming):
        return incoming
    old_name = _subagent_choice(existing.get(name_key))
    old_gate = _as_flag(existing.get(gate_key, False))
    name = _subagent_choice(incoming.get(name_key, old_name))
    gate = _as_flag(incoming.get(gate_key, old_gate))
    if name != old_name:
        gate = name != "inherit"
    elif gate != old_gate:
        gate = gate and name != "inherit"
    else:
        return incoming
    out = dict(incoming)
    if name_key in incoming:
        out[name_key] = name
    out[gate_key] = gate
    return out


def subagent_provider_override(config: Optional[dict] = None) -> Optional[str]:
    """The provider a sub-agent must run on, or None when it inherits the main one.

    TWO KEYS, ONE DECISION, and that is the whole reason this exists.
    `subagent_provider` names the choice, `subagent_use_separate_provider` gates
    it, and the gate defaults to False - so a name written WITHOUT the gate is
    silently inert. Nothing raises, nothing warns, the sub-agent simply keeps
    the main provider.

    Measured before this was written: SIX places derived the pair by hand, in
    two byte-identical blocks. Four spawn sites - `tools/coder.py`,
    `tools/librarian.py`, `tools/research_agent.py`, `tools/document_agent.py` -
    turned it into a `VAF_PROVIDER` environment entry; two more,
    `core/headless_runner.py` and `core/platform.py`, resolved it against the
    main provider. A seventh caller, the terminal app's settings row, wrote only
    the NAME, reported success, and changed nothing for any of the six.

    Returns the override or None; never the string "inherit", which is a stored
    sentinel and not a provider anyone can run on. ``config`` reads that mapping
    (a manager's snapshot, an embedder's dict) instead of the installation's.
    """
    try:
        _get = config_reader(config)
        if not _get("subagent_use_separate_provider", False):
            return None
        name = str(_get("subagent_provider", "inherit") or "inherit").strip()
        return name if name and name != "inherit" else None
    except Exception:
        # A sub-agent that cannot read the config inherits; it must not fail to spawn.
        return None


def subagent_model_for(provider: Optional[str] = None,
                       config: Optional[dict] = None) -> Optional[str]:
    """The tool / workflow model (``subagent_model``) to use on ``provider``, or
    None for "the provider's own model".

    The ONLY reader of the key. Four places used to read it by hand, each with
    its own ``!= "deepseek-auto"`` test and none asking which provider the call
    goes to, so after a switch of the main provider a model of the OLD provider
    was sent to the new one and every workflow step answered 400.

    None when the value is empty; when it is ``deepseek-auto`` (the alias routes
    through DeepSeek's own auto mode, which as a tool model means "same as main
    chat"); and when it is not one of ``provider``'s models
    (``provider_registry.model_fits_provider``). ``provider=None`` means the
    sub-agent lane: ``subagent_provider_override()`` or the main ``provider``.
    The ignored value is reported once per process, but only when it was
    meant for ``provider``: with a separate sub-agent provider, the main
    provider not taking the lane's model is the expected case.
    """
    from vaf.core.provider_registry import model_fits_provider, note_foreign_model

    _get = config.get if config is not None else Config.get
    try:
        value = str(_get("subagent_model", "") or "").strip()
        lane = subagent_provider_override(config) or str(_get("provider", "local") or "local")
    except Exception:
        return None
    if not value or value.lower() == "deepseek-auto":
        return None
    target = str(provider or lane).strip().lower()
    if model_fits_provider(target, value, config=config if config is not None else Config):
        return value
    if target == lane.strip().lower():
        note_foreign_model(target, value, "subagent_model")
    return None


def lane_model_provider(key: str, config: Mapping) -> str:
    """The provider the lane of ``key`` (one of ``LANE_MODEL_KEYS``) runs on, read
    from ``config``: ``subagent_model`` on ``subagent_provider_override``, else the
    main ``provider``; ``browser_agent_model`` on ``model_roles.browser_lane``'s
    provider, else the main ``provider``. The same readers the lanes ask, so the
    rule cannot place a lane elsewhere than the runtime does. A missing ``provider``
    is read as ``Config.load`` reads it."""
    _get = config_reader(config)
    if key == "subagent_model":
        lane = subagent_provider_override(config) or ""
    elif key == "browser_agent_model":
        from vaf.core.model_roles import browser_lane
        lane = browser_lane(config)[0]
    else:
        raise KeyError(key)
    return str(lane or _get("provider", "local") or "local").strip().lower()


def foreign_lane_models(config: Mapping) -> Dict[str, Tuple[Any, str]]:
    """The lane models in ``config`` that their lane's provider would drop:
    ``{key: (stored value, lane provider)}`` for each key of ``LANE_MODEL_KEYS``
    whose value is set and is not one of ``lane_model_provider``'s models
    (``provider_registry.model_fits_provider``, the predicate every reader asks).

    ``config`` is read as ``Config.load`` would return it (over ``DEFAULTS``). A
    settings screen with its own store can ask this for a draft; ``Config.save``
    and ``Config.load`` apply it to the machine configuration
    (``Config.reset_foreign_lane_models``).
    """
    # Config.load asks this on every call: with both keys empty (the default, and
    # DEFAULTS holds "" for both) nothing can be foreign, so no copy is built.
    if not any(str(config.get(key) or "").strip() for key in LANE_MODEL_KEYS):
        return {}
    from vaf.core.provider_registry import model_fits_provider

    # A dict, never the Config class: model_fits_provider reads `config.get`, and
    # Config.get loads, which repairs, which would ask this again.
    view = {**Config.DEFAULTS, **dict(config)}
    out: Dict[str, Tuple[Any, str]] = {}
    for key in LANE_MODEL_KEYS:
        value = view.get(key)
        if not str(value or "").strip():
            continue
        lane = lane_model_provider(key, view)
        if not model_fits_provider(lane, str(value), config=view):
            out[key] = (value, lane)
    return out


def tool_model_for(provider: str) -> Optional[str]:
    """``VAF_TOOL_MODEL`` (the tool model a workflow run exports) when it is one
    of ``provider``'s models, else None. Silent: the source value was already
    reported by ``subagent_model_for``, and an in-process reader on the main
    provider that does not take a separate sub-agent lane's model is the
    expected case."""
    from vaf.core.provider_registry import model_fits_provider

    value = os.environ.get("VAF_TOOL_MODEL", "").strip()
    if value and model_fits_provider(provider, value, config=Config):
        return value
    return None


def set_subagent_provider(name: Optional[str]) -> None:
    """Record the sub-agent provider AND its gate, so the pair cannot drift.

    "inherit", an empty value or None all mean the same thing: clear the gate
    and let sub-agents follow the main agent. Written through `Config.set` so
    the change observers fire exactly as they did when callers set both keys by
    hand.
    """
    chosen = _subagent_choice(name)
    Config.set("subagent_provider", chosen)
    Config.set("subagent_use_separate_provider", chosen != "inherit")
