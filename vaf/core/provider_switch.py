# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Switch the installation's main provider (``local`` or an API provider), once.

``switch_provider`` is the one implementation behind the terminal app (its model
picker and settings, through ``AgentBridge.apply_provider_change``; attached to the VAF
service through ``ServiceBridge.apply_provider_change``, which then sends the written
values to the service, whose agents live there), `vaf settings` and `vaf models config
provider`. Each of them used to write ``provider`` and
``api_model_<p>`` by hand with its own key check and its own idea of applying it:
the terminal app refused a keyless provider and reloaded, `vaf settings` refused and
did not reload, `vaf models config` wrote any name without asking.

The order, and why:

1. The name is checked against the provider registry (``local`` or
   ``provider_registry.api_provider_names``); ``local`` is refused under the
   ``api`` inference profile with the profile's own sentence.
2. An API provider needs a key. A typed key is checked first, with one real request
   that carries it (``verify``, ``check_key`` by default), and stored after: the running
   agents and the service read the store, so until the check has answered they keep the key
   that works, and a crash in between loses nothing. A key the provider REJECTS is not
   stored, and neither the key stored before nor the provider changes. When the provider
   refuses the request with this key for a reason of its own (a 403: a region, a limit),
   the key is stored, so nobody types it twice, the provider stays where it was, and the
   text does not blame the key; the same holds when no request could be made at all. A
   request that failed for another reason (no connection, a rate limit, no credit, an
   unknown model) says nothing against the key: it is stored, the switch goes on and the
   result's ``note`` says what happened. Without a typed key nothing is checked: re-testing
   a stored key would spend a request on every switch.
3. ``provider`` and the model are written through ``Config.set`` (so the change
   observers fire) under one hold of the config lock, together with the read that
   names the lane models the new provider resets. The reset itself is
   ``Config.save``'s rule, applied on every write path; this module never writes a
   lane model. ``before_write`` is asked right before: the key check can take seconds,
   and a caller whose agents may have started a reply meanwhile refuses here.
4. ``reload_all_api_backends(force=True)`` moves every live agent of this process.
   ``force``: a key or model may have changed while the provider name stayed.

The key never reaches a result text.

Named boundaries, each deliberate:

- **Not on the facade.** The provider here is the installation's, like
  ``local_engine.apply`` and ``inference_profile.apply``: an embedder's agent with its
  own config is skipped by ``reload_all_api_backends``, and docs/EMBEDDING.md tells an
  embedder to build a new agent instead. No embedder has needed this switch.
- **The web Settings save stays on its own lane** (``RELOAD_CONFIG`` and
  ``on_config_changed``): it saves the whole page, keys from the same payload
  included, and answers ``requires_refresh``. Moving it here would change that
  contract. It also stores a key first and asks the provider afterwards: both of its save
  routes take the keys out of the page they are sent (``api_keys.absorb_config_keys``), and
  only then does the page ask for the check, which reads the stored key. So a rejected key
  replaces the stored one there, and the key field says that it was rejected.
- **`vaf setup` keeps its own write** (``_store_veyllo_key``): it writes the key,
  ``provider`` and ``vision_provider`` exactly as the web wizard does, runs before any
  agent exists, and holds the key it writes.
- **The engine and then the provider** ("from an API to vLLM") has one caller, the
  terminal app (``AgentBridge.apply_engine(..., make_local=True)``); a second caller
  would earn a ``switch_to_local(engine)`` here.
- **The prompt-toolkit and classic terminal lanes** still rebuild their agent after
  their settings menu; their writes go through this function, the rebuild is theirs.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple

LOCAL = "local"

# What a refusal is, by code: the result's text says it in English.
REFUSALS = ("unknown_provider", "profile_api", "no_key", "key_unavailable", "key_unverified",
            "busy")

# What a terminal says before a typed key is checked.
CHECKING_KEY_NOTE = "Checking the API key ..."

# The verdicts of ``check_key`` after which a typed key is not stored; plain False is one too.
# After those of ``_KEY_REFUSALS`` it is stored and only the switch is refused. Every other one
# but ``ok`` becomes the result's ``note``.
_REJECTED_KEY = (False, "rejected")
_KEY_REFUSALS = {
    "forbidden": "The API key for {label} was saved, but {label} refused the request with it, so "
                 "the provider was not changed. The reason it gave stands above.",
    # With a typed key nothing about the key can cause it: the client itself could not be made.
    "no_backend": "The API key for {label} was saved but not checked: VAF could not make a "
                  "request, for example because of a proxy address it cannot use. The provider "
                  "was not changed.",
}
_KEY_NOTES = {
    "unreachable": "The API key could not be checked: {label} could not be reached.",
    "rate_limited": "The API key could not be checked: {label} takes no more requests right now.",
    "failed": "The API key could not be checked: the test request to {label} ended in an error.",
    "no_credit": "{label} says that the account has no credit left. Messages fail until you add some.",
    "unknown_model": "{label} does not offer the model {model} for this key. Choose another "
                     "model.",
}


@dataclass(frozen=True)
class ProviderSwitch:
    """What ``switch_provider`` did.

    ``status`` is ``done`` or ``refused``. ``code``: ``switched`` (a live agent of this
    process moved) or ``stored`` (written, no live agent moved) when done, else one of
    ``REFUSALS``. ``changed`` counts the agents that moved; ``resets`` names the lane
    models ``Config.save`` reset with the switch (key -> (old value, lane provider)).
    ``note`` is what the check of a typed key could not settle, or "".
    """

    status: str
    code: str
    text: str
    provider: str
    model: str = ""
    changed: int = 0
    resets: Dict[str, Tuple[Any, str]] = field(default_factory=dict)
    note: str = ""


def check_key(provider: str, model: str = "", key: str = "") -> str:
    """One real request against ``provider`` with ``key`` (else its stored one), on ``model``;
    the verdict of ``APIBackendManager.check_connection``. Stores nothing.

    It performs a chat completion, so a UI calls it off its own thread.
    """
    from vaf.core.api_backend import APIBackendManager
    return APIBackendManager.check_connection(provider, model, key)


def _label(provider: str) -> str:
    try:
        from vaf.core.provider_registry import provider_label
        return provider_label(provider)
    except Exception:
        return provider


def _refused(code: str, text: str, provider: str) -> ProviderSwitch:
    return ProviderSwitch("refused", code, text, provider)


def _reload_live_agents() -> int:
    """Move every live agent of this process. An agent exists only once vaf.core.agent
    is imported, so a one-shot command that never loaded it has none to move and does
    not pay for the import."""
    agent_mod = sys.modules.get("vaf.core.agent")
    if agent_mod is None:
        return 0
    return int(agent_mod.reload_all_api_backends(force=True) or 0)


def switch_provider(provider: str, model: str = "", *, new_key: str = "",
                    verify: Optional[Callable[[str, str, str], Any]] = check_key,
                    before_write: Optional[Callable[[], str]] = None) -> ProviderSwitch:
    """Make ``provider`` the main provider (and ``model`` its API model), then move the
    live agents of this process onto it. See the module docstring for the order.

    ``new_key`` is a key the person just typed: checked with ``verify``, which is given the
    provider, the model the switch leads to and the key (a verdict of ``check_key``, or a
    plain bool; None skips the check), then stored unless it was rejected. ``before_write``
    returns why the switch may not be written now, or "". ``model`` is ignored for ``local``,
    whose model is the engine's (``model`` / ``vllm_model``).
    """
    from vaf.core import inference_profile
    from vaf.core.config import Config

    name = str(provider or "").strip().lower()
    chosen = str(model or "").strip()
    typed = str(new_key or "").strip()
    note = ""

    if name == LOCAL:
        if not inference_profile.local_inference_allowed():
            return _refused("profile_api", inference_profile.refusal("the local model"), name)
        chosen = ""
    else:
        from vaf.core.provider_registry import api_provider_names
        names = api_provider_names()
        if name not in names:
            return _refused(
                "unknown_provider",
                f"Unknown provider '{str(provider or '').strip()}': choose local or one of "
                f"{', '.join(names)}.", name)
        label = _label(name)
        from vaf.core.api_keys import ApiKeyUnavailable
        stored = unreadable = ""
        try:
            stored = Config.get_api_key(name)
        except ApiKeyUnavailable as exc:
            unreadable = str(exc)
        if typed:
            verdict = "ok"
            if verify is not None:
                # The model the switch leads to, read once: what is asked for and what the note
                # names.
                asked = (chosen or str(Config.get(f"api_model_{name}", "") or "")
                         or Config.get_default_model(name))
                verdict = verify(name, asked, typed)
                if verdict in _REJECTED_KEY:
                    return _refused("key_unverified",
                                    f"{label} did not accept this API key, so it was not saved. "
                                    + ("The key you had before is still in use. " if stored else "")
                                    + "The provider was not changed. Check the key and try again.",
                                    name)
                note = _KEY_NOTES.get(verdict, "").format(label=label, model=asked)
            Config.set_api_key(name, typed)
            if verdict in _KEY_REFUSALS:
                return _refused("key_unverified", _KEY_REFUSALS[verdict].format(label=label), name)
        elif unreadable:
            return _refused("key_unavailable", f"{unreadable} The provider was not changed.", name)
        elif not stored:
            return _refused("no_key",
                            f"There is no API key for {label}, so the provider was not "
                            f"changed. Add the key in vaf settings first.", name)

    busy = before_write() if before_write is not None else ""
    if busy:
        return _refused("busy", busy + (" The API key is saved." if typed else ""), name)

    updates = {"provider": name}
    if chosen:
        updates[f"api_model_{name}"] = chosen
    with Config._locked():
        # Read at call time from the module, the reader Config.save applies.
        from vaf.core.config import foreign_lane_models
        resets = foreign_lane_models({**Config.load(), **updates})
        for key, value in updates.items():
            Config.set(key, value)

    changed = _reload_live_agents()
    shown = _label(name) + (f" ({chosen})" if chosen else "")
    if changed:
        return ProviderSwitch("done", "switched", f"Switched to {shown}.", name, chosen,
                              changed, resets, note)
    return ProviderSwitch("done", "stored", f"The provider is set to {shown}.", name, chosen,
                          0, resets, note)
