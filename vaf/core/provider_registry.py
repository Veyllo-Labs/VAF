# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Single source of truth for the LLM provider set (docs/llm/PROVIDER_MODES.md).

Every place that used to keep its own copy of "which providers exist and what
are their endpoints" reads from here: the API-backend factory, the coder's
raw-HTTP endpoint map, live model discovery (sync and async copies), the
vision-capability predicate (previously three manually-synced copies that had
already diverged), and the CLI settings menus. The web Settings UI keeps its
TypeScript provider labels for rendering, guarded against this module by
tests/test_provider_registry_sync.py; its model lists come from the backend.

Deliberately import-light (dataclasses + typing only at module level; Config
is imported lazily inside functions) so any module - including small tools -
can import it without pulling heavy dependency chains. Provider-specific
BEHAVIOR (DeepSeek reasoning_content, OpenAI reasoning-param gating, Veyllo
synthetic-id downgrade, Anthropic/Google message conversion) intentionally
stays as gated code branches per PROVIDER_MODES.md's additive-and-gated
principle: this registry is the WHO/WHERE, not the HOW.

Adding a provider: add the ProviderSpec here AND its ProviderCatalog in
vaf/core/model_catalog.py (models, prices, default; Config.PROVIDER_MODELS is
derived from it), then follow the checklist the sync test enforces
(coder endpoint reachable, web UI lists, PROVIDER_MODES.md catalog row).
Which model ids belong to it follows from its catalog entries
(model_fits_provider): its ids must not start with another provider's family
name, and tests/test_model_fits_provider.py checks that every listed id fits
its own provider and no other.
"""
import re
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

# Provider class families the factory can build. New SDK-native providers
# need a new kind plus a factory branch; OpenAI-compatible ones are pure data.
KIND_OPENAI_COMPAT = "openai-compat"
KIND_ANTHROPIC_SDK = "anthropic-sdk"
KIND_GOOGLE_SDK = "google-sdk"


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    kind: str
    label: str
    needs_api_key: bool = True
    # SDK chat lane (APIBackendManager factory). None = the SDK's own default.
    sdk_base_url: Optional[str] = None
    sdk_base_url_config_key: Optional[str] = None  # config override wins over sdk_base_url
    dummy_api_key: Optional[str] = None  # sent when needs_api_key is False (llama-server ignores it)
    # Coder raw-HTTP lane: OpenAI-COMPATIBLE endpoint (differs from the SDK
    # lane for anthropic/google, which expose separate compat endpoints).
    coder_base_url: Optional[str] = None
    coder_base_url_config_key: Optional[str] = None
    # Live model discovery lane. None = no remote listing (local models come from disk).
    models_url: Optional[str] = None
    models_base_config_key: Optional[str] = None  # build "<config base>/models" (veyllo)
    models_auth: str = "bearer"  # "bearer" | "x-api-key" | "query-key"
    # Tool restriction WITHOUT rebuilding the tools array. Where a provider
    # supports it, the router's per-turn pick becomes a `tool_choice` restriction
    # and the array itself stays byte-identical, which is what keeps the
    # request's cached prefix alive: measured against a live account, swapping
    # the allowed subset costs nothing (99.3 per cent either way) while shrinking
    # the array to that same subset is a DIFFERENT array and pays full price.
    # Default False, and it stays False for every provider that has not been
    # PROBED: this is a vendor extension, and a gateway that does not know it
    # answers 400 on the chat lane, which breaks the turn rather than merely
    # costing money. Anthropic needs no flag for a different reason: a
    # tool_choice change there invalidates only the messages tier, never tools
    # or system.
    # PROBED 2026-08-24 against live endpoints, so nobody has to probe again:
    #   openai      accepts it, and swapping the allowed subset costs nothing.
    #   openrouter  answers 400 on every model tried. Stays off.
    #   veyllo      accepts the field and SILENTLY IGNORES IT. Probed with a
    #               single allowed tool and mode=required, then asked for the
    #               other one: it called the other one. That is worse than a 400,
    #               because a caller that believes the restriction holds gets no
    #               signal at all. It also forwards no cache figures, so there
    #               would be nothing to gain either. Stays off, and the reason is
    #               correctness rather than caching.
    #   deepseek    unreachable at probe time (no balance on the account). Its
    #               own API documents no such parameter and caches automatically
    #               without one, so there is nothing to arm.
    # anthropic needs no flag because a tool_choice change there invalidates only
    # the messages tier, and google uses a different SDK entirely.
    supports_allowed_tools: bool = False
    # Whether the chat lane may FORCE a tool call (`tool_choice="required"`, or the
    # `allowed_tools` dict with mode "required" where the flag above holds). Read by the
    # model-health re-run (vaf/core/model_health.py), which forces one generation when a
    # stuck model announced work and called nothing. Default False: a provider that refuses
    # the form answers 400 and loses the turn, and one that accepts and ignores it gives no
    # signal at all, so only a measured provider is on.
    #   openai      True: documents and honours "required".
    #   anthropic   False: VAF runs adaptive thinking by default (`anthropic_thinking`), and
    #               Anthropic refuses forced tool use while thinking is on.
    #   deepseek    False: answers 400 to every forcing form (measured; api_backend.py
    #               downgrades it to "auto" for every caller).
    #   google, openrouter
    #               False: not probed.
    #   veyllo      False: accepts a tool restriction and ignores it (probed above).
    #   local       False: the agent's local lane is the server lane, not this backend,
    #               and `Agent._can_force_tool_call` decides it there (vLLM and llama-server
    #               both accept "required").
    forces_tool_calls: bool = False
    # Whether every answer of this provider's API names the key's request window
    # (x-ratelimit-remaining-requests / -reset-requests, retry-after on a 429), so
    # VAF holds requests while it is closed instead of retrying into it
    # (vaf/core/rate_limit_gate.py). Default False: the gate trusts these headers
    # as the per-key window, which only a provider's own contract can promise.
    #   veyllo      True: the backend sends them on every API answer, streams and
    #               the 429 included (backend contract of 2026-11-06).
    #   openai      False: not requested, and its token windows (TPM) are not what
    #               a request gate models; the reactive 429 budget covers it.
    #   others      False: no such contract.
    request_limit_headers: bool = False
    # Vision
    vision_capable: bool = False
    vision_default_model: Optional[str] = None  # None + capable -> Config.get_default_model(name)


# Order matters: must match Config.PROVIDER_MODELS key order (CI-guarded),
# because UI dropdown fallbacks and default enumerations derive from it.
PROVIDER_SPECS: Dict[str, ProviderSpec] = {
    spec.name: spec
    for spec in (
        ProviderSpec(
            name="openai",
            kind=KIND_OPENAI_COMPAT,
            label="OpenAI",
            coder_base_url="https://api.openai.com/v1",
            models_url="https://api.openai.com/v1/models",
            supports_allowed_tools=True,  # probed on gpt-4o-mini: subset swap costs nothing
            forces_tool_calls=True,
            vision_capable=True,
        ),
        ProviderSpec(
            name="anthropic",
            kind=KIND_ANTHROPIC_SDK,
            label="Anthropic (Claude)",
            coder_base_url="https://api.anthropic.com/v1",
            models_url="https://api.anthropic.com/v1/models",
            models_auth="x-api-key",
            vision_capable=True,
        ),
        ProviderSpec(
            name="deepseek",
            kind=KIND_OPENAI_COMPAT,
            label="DeepSeek",
            sdk_base_url="https://api.deepseek.com/v1",
            coder_base_url="https://api.deepseek.com/v1",
            # Discovery deliberately has NO /v1 (api.deepseek.com/models).
            models_url="https://api.deepseek.com/models",
            # deepseek-flash takes images (OpenAI image_url parts); deepseek-v4-pro does
            # not, so the per-model answer comes from the catalog's `vision` flag.
            vision_capable=True,
            vision_default_model="deepseek-flash",
        ),
        ProviderSpec(
            name="google",
            kind=KIND_GOOGLE_SDK,
            label="Google (Gemini)",
            coder_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            models_url="https://generativelanguage.googleapis.com/v1beta/models",
            models_auth="query-key",
            vision_capable=True,
        ),
        ProviderSpec(
            name="openrouter",
            kind=KIND_OPENAI_COMPAT,
            label="OpenRouter",
            sdk_base_url="https://openrouter.ai/api/v1",
            coder_base_url="https://openrouter.ai/api/v1",
            models_url="https://openrouter.ai/api/v1/models",
            vision_capable=True,
        ),
        ProviderSpec(
            name="veyllo",
            kind=KIND_OPENAI_COMPAT,
            label="Veyllo",
            sdk_base_url="https://api.veyllo.app/v1",
            sdk_base_url_config_key="veyllo_base_url",
            coder_base_url="https://api.veyllo.app/v1",
            coder_base_url_config_key="veyllo_base_url",
            models_base_config_key="veyllo_base_url",
            request_limit_headers=True,
            vision_capable=True,
        ),
        ProviderSpec(
            name="local",
            kind=KIND_OPENAI_COMPAT,
            label="Local (GGUF)",
            needs_api_key=False,
            dummy_api_key="ollama",
            sdk_base_url_config_key="local_api_url",  # fallback: VAF's own llama-server
            vision_capable=True,  # honest capability decided by the mmproj probe below
        ),
    )
}

VEYLLO_DEFAULT_BASE = "https://api.veyllo.app/v1"


def get_spec(provider: str) -> Optional[ProviderSpec]:
    return PROVIDER_SPECS.get((provider or "").lower())


def api_provider_names() -> List[str]:
    """The API providers, in Config.PROVIDER_MODELS order (local excluded)."""
    return [n for n in PROVIDER_SPECS if n != "local"]


def resolve_sdk_base_url(provider: str, config: Optional[dict] = None) -> Optional[str]:
    """Base URL for the SDK chat lane. None = use the SDK default."""
    spec = get_spec(provider)
    if spec is None:
        return None
    cfg = config or {}
    if spec.sdk_base_url_config_key:
        override = cfg.get(spec.sdk_base_url_config_key, "")
        if override:
            return override
        if spec.name == "local":
            # VAF's own llama-server (port 8080, Docker/env-aware) - NOT
            # Ollama's 11434, which is nothing in a stock install.
            from vaf.core.config import Config

            return Config.get_llama_server_url("/v1")
    return spec.sdk_base_url


def coder_endpoints(config: Optional[dict] = None) -> Dict[str, Dict[str, str]]:
    """The coder's OpenAI-compatible endpoint map: {provider: {base, model}}.

    Covers every API provider by construction (the historic Veyllo gap - a
    provider added centrally but missing here - cannot recur).
    """
    from vaf.core.config import Config

    cfg = config or {}
    out: Dict[str, Dict[str, str]] = {}
    for name in api_provider_names():
        spec = PROVIDER_SPECS[name]
        base = spec.coder_base_url or ""
        if spec.coder_base_url_config_key:
            base = cfg.get(spec.coder_base_url_config_key) or Config.get(
                spec.coder_base_url_config_key, ""
            ) or base
        out[name] = {"base": base.rstrip("/"), "model": Config.get_default_model(name)}
    return out


def models_discovery(provider: str, config: Optional[dict] = None) -> Optional[Tuple[str, str]]:
    """(url, auth_kind) for live model listing, or None when unsupported.

    Exact-key lookup on purpose (no case normalization): the web handler's
    provider string is client-controlled, and the pre-registry code returned
    an empty list for non-canonical spellings without firing any request -
    that behavior is preserved.
    """
    spec = PROVIDER_SPECS.get(provider)
    if spec is None or spec.name == "local":
        return None
    if spec.models_base_config_key:
        from vaf.core.config import Config

        cfg = config or {}
        base = cfg.get(spec.models_base_config_key) or Config.get(
            spec.models_base_config_key, ""
        ) or VEYLLO_DEFAULT_BASE
        return (base.rstrip("/") + "/models", spec.models_auth)
    if spec.models_url:
        return (spec.models_url, spec.models_auth)
    return None


# Veyllo lists its audio models (STT: veyllo-transcribe today, TTS later) on the
# SAME GET /v1/models endpoint as veyllo-chat. Those are NOT chat models and must
# never appear in a chat-model dropdown. Single source of truth for that filter,
# used by BOTH live-listing copies (api_backend.list_models + web_server
# get_api_models). Audio-model ids carry one of these markers.
_VEYLLO_NON_CHAT_MARKERS = ("transcribe", "tts", "speech")


def is_veyllo_chat_model(model_id: str) -> bool:
    """False for a Veyllo audio model id (e.g. 'veyllo-transcribe'), True otherwise."""
    mid = (model_id or "").lower()
    return not any(marker in mid for marker in _VEYLLO_NON_CHAT_MARKERS)


# The o-series takes images except the variants OpenAI's model pages list as
# text-only input: o1-mini, o1-preview and o3-mini (OpenRouter's o3-mini-high
# is o3-mini at high effort).
_OPENAI_VISION = re.compile(
    r"gpt-4o|gpt-4\.1|gpt-4\.5|gpt-4-turbo|gpt-4-vision|gpt-[56]"
    r"|(?:^|/)(?!o1-mini|o1-preview|o3-mini)o[134](?:-|$)"
)
_CLAUDE_VISION = re.compile(r"claude-(?:3|(?:sonnet|opus|haiku|fable|mythos)-\d)")


def model_supports_vision(provider: str, model: str, probe_local: bool = True) -> bool:
    """Whether (provider, model) accepts image input.

    THE shared implementation - previously three manually-synced copies
    (vision_infer.py / agent.py / browser_agent.py) that had diverged
    (two of them did not know veyllo). Model-substring rules are capability
    facts, not behavior, so they live with the registry.
    """
    provider = (provider or "").lower()
    model = (model or "").lower()
    spec = get_spec(provider)
    if spec is not None and not spec.vision_capable:
        return False
    if provider != "local":
        # A model the catalog knows answers from its entry; the substring rules
        # below are for ids it does not know (live listings, newer releases).
        from vaf.core.model_catalog import find_model

        hit = find_model(model)
        if hit is not None:
            return hit[1].vision
    if provider in ("anthropic", "google", "veyllo"):
        return True
    if provider == "deepseek":
        # Only the catalog's flash entries take images. An id it does not name -
        # deepseek-auto, which may send a turn to the text-only pro model - gets none.
        return False
    # Family patterns for ids the catalog does not name. Only the families that
    # take image input: plain gpt-4 (gpt-4-0613), gpt-3.5 and claude-2 are text.
    if provider == "openai":
        return bool(_OPENAI_VISION.search(model))
    if provider == "openrouter":
        return bool(_OPENAI_VISION.search(model) or _CLAUDE_VISION.search(model)) or any(
            k in model for k in ("gemini", "vision", "vl", "llava", "pixtral")
        )
    if provider == "local":
        # Honest capability: with vision_provider=local the llama server is
        # launched with the mmproj projector and reports image support on
        # /v1/models. Probe defensively; an unreachable server counts as
        # capable so the normal lazy-load/error path stays intact.
        # probe_local=False skips the HTTP probe entirely (returns True):
        # the agent/browser hot paths run this check on every LLM round trip
        # and historically treated local as capable without a network call.
        if not probe_local:
            return True
        try:
            import requests as _rq

            r = _rq.get("http://127.0.0.1:8080/v1/models", timeout=2)
            if r.status_code == 200:
                return "multimodal" in r.text.lower() or "image" in r.text.lower()
        except Exception:
            pass
        return True
    return True  # unknown: let the model decide


def is_local_model_id(model: str) -> bool:
    """Whether a model id names a LOCAL model: the local default ``auto``, a GGUF
    file or repo (``gguf`` anywhere, so ``unsloth/Qwen3.5-4B-GGUF`` too), or the
    VQ-1 family (``Veyllo/VQ-1_Instruct-q4_k_m``). No API provider serves one."""
    m = str(model or "").strip().lower()
    return (m == "auto" or "gguf" in m or "vq-1" in m or "instruct-q" in m
            or m.startswith("veyllo/"))


def _api_model_holders(model: str, config) -> List[str]:
    """The API providers whose ``api_model_<provider>`` in ``config`` is ``model``."""
    if not config:
        return []
    want = str(model or "").strip().lower()
    out = []
    for name in api_provider_names():
        try:
            held = str(config.get(f"api_model_{name}") or "").strip().lower()
        except Exception:
            held = ""
        if held and held == want:
            out.append(name)
    return out


def model_fits_provider(provider: str, model: str, config: Optional[dict] = None) -> bool:
    """Whether ``model`` is one of ``provider``'s models, so it may be sent to it.

    A model id saved for one provider and read on another (a lane model left
    over after the main provider was switched) used to be sent as it was, and
    the provider answered 400 on every call. This is the one place that decides
    it; ``APIBackendManager`` asks it for every explicit model on every API call.

    Decided in this order:

    1. blank: no.
    2. ``local``: a local model name (``is_local_model_id``), or any id the model
       catalog does not LIST for an API provider (a vLLM Hugging Face repo id, a
       name like deepseek-r1-distill-qwen). Families do not count here: a local
       model is often named after the one it was distilled from.
    3. a provider without a registry entry: yes, it decides itself.
    4. a local model name: no.
    5. the catalog says yes (``model_catalog.catalog_fit``): an id it lists, or
       of a family it lists (``model_catalog.model_owner``), for this provider.
    6. this provider's own ``api_model_<p>`` in ``config`` holds it: yes. That
       value is sent whenever no model is named, so a gateway behind an
       OpenAI-compatible provider that serves another vendor's names (a
       LiteLLM-style ``api_model_openai = claude-...``) keeps its model.
    7. the catalog says no: no. A bare id is never OpenRouter's and a
       ``vendor/model`` id never anyone else's.
    8. an id the catalog cannot place belongs to whichever ``api_model_<p>`` in
       ``config`` holds it: a custom id set for one provider (a gateway behind
       ``veyllo_base_url``) does not fit another. Held by none: yes. An id
       nobody can place is the choice of whoever set it, and the provider's own
       answer is the only authority on it.

    ``config`` is anything with a ``get(key, default)``: a config dict, or the
    ``Config`` class for the installation's. It is read only from step 6 on,
    so an id the catalog places on this provider costs no config read.

    Named boundaries:

    - Not on the ``vaf`` facade. The guarantee is enforced inside
      ``APIBackendManager``, so an embedder calls nothing; a settings screen that
      wants to mark a stored value asks this function (one caller outside the
      core today, the admin settings route ``GET /api/config/model-fit``).
    - A gateway's other names: an explicit model of another vendor's family on
      such a gateway (a tool model ``gemini-...`` while ``api_model_openai``
      says ``claude-...``) is treated as foreign and dropped with a warning.
      Only the provider's own ``api_model_<p>`` vouches for a name.
    """
    m = str(model or "").strip()
    if not m:
        return False
    p = str(provider or "").strip().lower()
    from vaf.core.model_catalog import catalog_fit, model_owner

    if p == "local":
        return is_local_model_id(m) or (
            model_owner(m, by_family=False) is None and not _api_model_holders(m, config))
    if p not in PROVIDER_SPECS:
        return True
    if is_local_model_id(m):
        return False
    verdict = catalog_fit(p, m)
    if verdict is True:
        return True
    held = _api_model_holders(m, config)
    if p in held:
        return True
    if verdict is False:
        return False
    return not held


# (source, provider digest, model digest) already reported by this process. Digests, not
# the values: the model and the provider come from a stored config value or an embedder's
# `config=`, and a set of whole values grows by whatever size they choose to write.
_foreign_noted: set = set()
# Longest model value or provider label the warning quotes; the rest is left out of its middle.
_FOREIGN_SHOWN_CHARS = 200
_foreign_lock = threading.Lock()

# Where a person changes the value a source names, for the warning line.
_FOREIGN_FIX = {
    "subagent_model": ("Change it in Settings > AI & Model > Sub-Agents > Tool / Workflow model "
                       "(if it already shows \"Same as main chat\", restart VAF: this process "
                       "read the setting before it was reset)."),
}


def provider_label(provider: str) -> str:
    """The provider's display name ("DeepSeek"), or ``provider`` itself when
    neither the model catalog nor the registry knows it."""
    spec = get_spec(provider)
    from vaf.core.model_catalog import provider_catalog

    cat = provider_catalog(provider)
    return cat.label if cat else (spec.label if spec else str(provider))


def provider_label_line(provider: str) -> str:
    """``provider_label`` for a line of text: one line and at most a few hundred
    characters. An unknown provider is its own label, and that value is a stored setting
    or an embedder's ``config=``: a line break in it would start a second line, a bidi
    control would reorder how the line reads in the log file, and its length is whatever
    was written. `terminal_text` removes escape sequences, the controls, the bidi controls
    and lone surrogates; `one_line` turns the line breaks left (and the clip's own) into
    spaces."""
    from vaf.core.security_events import one_line
    from vaf.core.terminal_text import terminal_text
    from vaf.core.tool_dispatch import clip_middle

    return one_line(terminal_text(clip_middle(provider_label(provider), _FOREIGN_SHOWN_CHARS,
                                              marker="... ({left_out} chars left out) ...")))


def note_foreign_model(provider: str, model: str, source: str) -> bool:
    """Report once per process that ``model`` (read from ``source``) is not a
    ``provider`` model and is ignored. Returns True on the first sighting only.

    One terminal line and one backend log line: the value is dropped on every
    call, and a line per call would bury the terminal the way the 400s did.

    Both lines stay one line: the model is quoted with repr (a line break or an escape in
    it reads as ``\\n`` / ``\\x1b``, so it cannot start a forged log line), and the label
    is ``provider_label_line``."""
    import hashlib

    def digest(value: str) -> str:
        # surrogatepass: "replace" made a lone surrogate and a "?" one value.
        return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()

    key = (str(source), digest(str(provider or "").lower()), digest(str(model or "")))
    with _foreign_lock:
        if key in _foreign_noted:
            return False
        _foreign_noted.add(key)
    from vaf.core.tool_dispatch import clip_middle

    label = provider_label_line(provider)
    shown = clip_middle(str(model or ""), _FOREIGN_SHOWN_CHARS,
                        marker="... ({left_out} chars left out) ...")
    msg = (f"{source} {shown!r} is not one of {label}'s models and is ignored; "
           f"{label}'s own model is used instead.")
    if source in _FOREIGN_FIX:
        msg += " " + _FOREIGN_FIX[source]
    try:
        from vaf.core.narration import Narration as UI

        UI.event("Backend", msg, style="warning")
    except Exception:
        pass
    try:
        from vaf.core.log_helper import append_domain_log

        append_domain_log("backend", f"[FOREIGN_MODEL] {msg}")
    except Exception:
        pass
    return True


def default_vision_model(provider: str) -> Optional[str]:
    """Safe default vision model for an explicit vision provider without a model."""
    spec = get_spec(provider)
    if spec is None or not spec.vision_capable or spec.name == "local":
        return None
    if spec.vision_default_model:
        return spec.vision_default_model
    from vaf.core.config import Config

    return Config.get_default_model(spec.name)
