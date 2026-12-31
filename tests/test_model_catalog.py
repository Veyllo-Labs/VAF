# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The API model catalog (vaf/core/model_catalog.py) and everything derived from it.

One table decides which models each provider offers and what the spend estimate
bills for them. Before it, the dropdown list and the price table were two hand
copies that disagreed: four offered models priced at the unknown-model rate,
defaults on models their provider had shut down, and a TypeScript third copy.
These tests pin the table's own consistency, the views derived from it, the
estimate's per-model cache rate and long tier, the vision lookup, the
date-aware config migration, and a guard that refuses a model list or a price
anywhere else in the tree.
"""
import ast
import datetime as dt
import json
import re
from pathlib import Path

import pytest

from vaf.core import cost, model_catalog as mc
from vaf.core.config import Config
from vaf.core.cost import cache_usage, estimate_cost

REPO_ROOT = Path(__file__).resolve().parent.parent
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ── AC1: the catalog itself ───────────────────────────────────────────────────

def test_catalog_is_dated_sourced_and_imports_nothing_from_vaf():
    """MUTATION: import Config at the top of model_catalog.py (config.py builds
    its DEFAULTS from the catalog at load, so that is a cycle); or set the date
    to tomorrow."""
    assert _ISO.match(mc.CATALOG_AS_OF)
    assert dt.date.fromisoformat(mc.CATALOG_AS_OF) <= dt.date.today()
    for prov in mc.CATALOG.values():
        assert prov.source_url.startswith("https://"), prov.name
        assert _ISO.match(prov.checked_on), prov.name
        assert dt.date.fromisoformat(prov.checked_on) <= dt.date.today(), prov.name
    tree = ast.parse((REPO_ROOT / "vaf" / "core" / "model_catalog.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        assert not any(n == "vaf" or n.startswith("vaf.") for n in names), names


def test_every_id_is_unique_across_the_catalog():
    ids = mc.all_model_ids()
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    assert not dupes, f"ids named twice: {dupes}"


def test_entries_are_internally_consistent():
    for prov in mc.CATALOG.values():
        for e in prov.models:
            if e.priced:
                assert 0 < e.input and 0 < e.output, e.id
            if e.cached_input is not None:
                assert e.priced and 0 < e.cached_input <= e.input, e.id
            if e.long_context_from is not None:
                assert e.long_input and e.long_output, e.id
                assert e.long_input >= e.input and e.long_output >= e.output, e.id
            if e.shutdown_on:
                assert _ISO.match(e.shutdown_on), e.id
        r, w = prov.cache_read_multiplier, prov.cache_write_multiplier
        assert (r is None) == (w is None), prov.name
        for alias, targets in prov.aliases.items():
            assert set(targets) == {"fast", "pro"}, alias


# ── AC2: the old names are views of the catalog ───────────────────────────────

def test_the_old_tables_are_derived_and_no_literal_copy_is_left():
    """MUTATION: paste a literal provider entry back into config.py (a
    `"fallback": [` table) or a `PRICES.update` into cost.py."""
    assert Config.PROVIDER_MODELS == mc.provider_models()
    assert cost.PRICES == mc.flat_prices()
    assert cost.PROVIDER_PRICING == mc.provider_pricing()
    assert cost.PRICES_AS_OF == mc.CATALOG_AS_OF
    for rel in ("vaf/core/config.py", "vaf/core/cost.py"):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert '"fallback": [' not in src, rel
        assert "PRICES.update" not in src, rel


def test_the_panel_lists_current_models_in_panel_order():
    pricing = mc.provider_pricing()
    assert tuple(pricing) == mc.PANEL_ORDER
    for name, spec in pricing.items():
        listed = {m for m, _i, _o in spec["models"]}
        legacy = {e.id for e in mc.CATALOG[name].models if e.legacy}
        assert listed and not (listed & legacy), name


# ── AC3: defaults ─────────────────────────────────────────────────────────────

def test_defaults_are_pinned():
    """MUTATION: set the OpenAI default back to gpt-4o (shut down by OpenAI on
    2027-01-14)."""
    assert {p: info["default"] for p, info in Config.PROVIDER_MODELS.items()} == {
        "openai": "gpt-5.6-terra",
        "anthropic": "claude-sonnet-4-6",
        "deepseek": "deepseek-flash",
        "google": "gemini-3.5-flash-lite",
        "openrouter": "anthropic/claude-sonnet-4.6",
        "veyllo": "veyllo-chat",
    }
    for p in Config.PROVIDER_MODELS:
        assert Config.DEFAULTS[f"api_model_{p}"] == Config.PROVIDER_MODELS[p]["default"]


# ── AC4: everything a user can pick has a price ───────────────────────────────

# The provider's own numbers, typed from its price page on 2026-12-31 and not read back
# from the table: input, output, cached input, long tier (from, input, output).
_L = 272_000
_PRICES = {
    "gpt-6.3-astra": (8, 40, 0.40, _L, 16, 60),
    "gpt-6.2-astra": (8, 40, 0.40, _L, 16, 60),
    "gpt-6.2-sol": (2, 10, 0.10, _L, 4, 15),
    "gpt-6.1-terra": (1, 5, 0.05, _L, 2, 7.50),
    "gpt-6-sol": (2, 10, 0.20, _L, 4, 15),
    "gpt-6-luna": (0.10, 0.50, 0.01, _L, 0.20, 0.75),
    "gpt-6-astra": (10, 50, 1.00, _L, 20, 75),
    "gpt-6.1-sol": (2, 10, 0.10, _L, 4, 15),
    "gpt-5.6-sol": (5, 30, 0.50, _L, 10, 45),
    "gpt-5.6-terra": (2, 12, 0.20, _L, 4, 18),
    "gpt-5.6-luna": (0.20, 1.20, 0.02, _L, 0.40, 1.80),
    "gpt-5.5": (5, 30, 0.50, _L, 10, 45),
    # No cached rate on the page: the full input price.
    "gpt-5.5-pro": (30, 180, 30, _L, 60, 270),
    "gpt-5.4-pro": (30, 180, 30, _L, 60, 270),
    "gpt-5.2-pro": (21, 168, 21, None, None, None),
    "gpt-5.4": (2.50, 15, 0.25, _L, 5, 22.50),
    "gpt-5.4-mini": (0.75, 4.50, 0.075, None, None, None),
    "gpt-5.4-nano": (0.20, 1.25, 0.02, None, None, None),
    "gpt-5.2": (1.75, 14, 0.175, None, None, None),
    "gpt-5.1": (1.25, 10, 0.125, None, None, None),
    "gpt-4.1": (2, 8, 0.50, None, None, None),
    "gpt-4.1-mini": (0.40, 1.60, 0.10, None, None, None),
    "gpt-4o": (2.50, 10, 1.25, None, None, None),
    "gpt-4o-mini": (0.15, 0.60, 0.075, None, None, None),
    "claude-opus-4-1": (15, 75, 1.50, None, None, None),
    "claude-fable-5-2": (8, 40, 0.20, None, None, None),
    "claude-mythos-5-2": (8, 40, 0.20, None, None, None),
    "claude-fable-5-1": (10, 50, 0.25, None, None, None),
    "claude-mythos-5-1": (10, 50, 0.25, None, None, None),
    "claude-fable-5": (10, 50, 1.00, None, None, None),
    "claude-mythos-5": (10, 50, 1.00, None, None, None),
    "claude-opus-5-6": (4, 20, 0.20, None, None, None),
    "claude-opus-5-5": (4, 20, 0.20, None, None, None),
    "claude-opus-5": (5, 25, 0.50, None, None, None),
    "claude-opus-4-8": (5, 25, 0.50, None, None, None),
    "claude-opus-4-7": (5, 25, 0.50, None, None, None),
    "claude-opus-4-6": (5, 25, 0.50, None, None, None),
    "claude-opus-4-5": (5, 25, 0.50, None, None, None),
    "claude-sonnet-5-6": (2, 10, 0.10, None, None, None),
    "claude-sonnet-5-5": (2, 10, 0.10, None, None, None),
    "claude-sonnet-5": (2, 10, 0.20, None, None, None),
    "claude-sonnet-4-6": (3, 15, 0.30, None, None, None),
    "claude-sonnet-4-5": (3, 15, 0.30, None, None, None),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 100_000, 0.50, 2.50),
    "claude-haiku-4-5": (1, 5, 0.10, None, None, None),
    "gemini-4-carbon": (4, 20, 0.20, None, None, None),
    "gemini-4-argon": (4, 20, 0.20, None, None, None),
    "gemini-4-neon": (3, 15, 0.15, None, None, None),
    "gemini-helium": (1.50, 7.50, 0.075, None, None, None),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075, None, None, None),
    "gemini-3.8-flash": (1.50, 7.50, 0.15, None, None, None),
    "gemini-3.6-flash": (1.50, 7.50, 0.15, None, None, None),
    "gemini-3.5-flash-lite": (0.30, 2.50, 0.03, None, None, None),
    "gemini-3.1-pro-preview": (2, 12, 0.20, 200_000, 4, 18),
    "gemini-2.5-flash-lite": (0.10, 0.40, 0.01, None, None, None),
    "gemini-2.5-flash": (0.30, 2.50, 0.03, None, None, None),
    "gemini-2.5-pro": (1.25, 10, 0.125, 200_000, 2.50, 15),
    "deepseek-flash": (0.30, 1.20, 0.006, None, None, None),
    "deepseek-v4-pro": (1.32, 3.96, 0.044, None, None, None),
    "deepseek/deepseek-v4-pro": (1.30, 2.60, 0.10, None, None, None),
    "veyllo-chat": (0.90, 1.90, None, None, None, None),
    "veyllo-vision": (3.45, 20.70, None, None, None, None),
}


@pytest.mark.parametrize("model", sorted(_PRICES))
def test_prices_are_the_ones_on_the_providers_page(model):
    """MUTATION: gpt-5.6-sol back to 4/20 (its spend was shown up to a third too low)."""
    e = mc.find_model(model)[1]
    assert e.id == model
    assert (e.input, e.output, e.cached_input,
            e.long_context_from, e.long_input, e.long_output) == _PRICES[model]


# The day each provider switches a model off and what VAF uses instead, typed from the
# providers' own pages on 2026-12-31.
_SHUTDOWNS = {
    "gpt-4-turbo": ("2026-10-23", "gpt-5.6-sol"),
    "o3": ("2026-12-11", "gpt-5.6-terra"),
    "gpt-4o": ("2027-01-14", "gpt-5.6-terra"),
    "gpt-4o-mini": ("2027-01-14", "gpt-5.6-luna"),
    "gpt-4.1": ("2027-01-14", "gpt-5.6-terra"),
    "gpt-4.1-mini": ("2027-01-14", "gpt-5.6-luna"),
    "gpt-5.1": ("2027-04-01", "gpt-5.6-terra"),
    "gpt-5.4-nano": ("2027-04-01", "gpt-5.6-luna"),
    "claude-opus-4-1": ("2026-08-05", "claude-opus-4-8"),
    "claude-sonnet-4-5": ("2026-11-30", "claude-sonnet-4-6"),
    "claude-opus-4-5": ("2027-01-22", "claude-opus-4-8"),
    "deepseek-v4-flash": ("2026-09-10", "deepseek-flash"),
    "gemini-3.5-flash": ("2026-10-29", "gemini-3.6-flash"),
    "gemini-3.7-flash": ("2026-10-29", "gemini-3.8-flash"),
    "gemini-2.5-flash": ("2026-12-01", "gemini-3.5-flash-lite"),
    "gemini-2.5-pro": ("2026-12-01", "gemini-3.8-flash"),
    "gemini-4-argon": ("2026-12-15", "gemini-4-carbon"),
}
# Gone already and without a price of their own, so they move on every day.
_MOVED = {
    "openai": {"gpt-5": "gpt-5.6-terra", "gpt-5-pro": "gpt-5.6-terra",
               "gpt-5-mini": "gpt-5.6-luna", "gpt-5-nano": "gpt-5.6-luna"},
    "deepseek": {"deepseek-chat": "deepseek-flash", "deepseek-coder": "deepseek-flash",
                 "deepseek-reasoner": "deepseek-flash", "deepseek-r1": "deepseek-flash"},
    "openrouter": {"google/gemini-2.5-flash": "google/gemini-3.5-flash-lite"},
}


def test_shutdown_days_and_successors_are_the_ones_on_the_providers_pages():
    """MUTATION: remove the date of gpt-5.4-nano, or o3 back to gpt-5.6-sol."""
    rows = {e.id: (e.shutdown_on, e.replaced_by) for p in mc.CATALOG.values() for e in p.models
            if e.shutdown_on or e.replaced_by}
    assert rows == _SHUTDOWNS
    assert {p.name: dict(p.migrations) for p in mc.CATALOG.values() if p.migrations} == _MOVED


def test_every_priced_id_still_sold_is_in_the_pinned_table():
    """A new row needs its page number too. MUTATION: drop a row of _PRICES. Left out: ids
    that no price page lists any more, whose last known price stays for old ledgers."""
    gone = {"gpt-4-turbo", "o3", "deepseek-v4-flash", "gemini-3.5-flash", "gemini-3.7-flash",
            "gemini-3.1-pro"}
    assert set(mc.flat_prices()) - gone == set(_PRICES)


@pytest.mark.parametrize("model,window", [
    ("gpt-5.6-terra", 922_000), ("gpt-6-luna", 922_000), ("gpt-6.3-astra", 922_000),
    ("claude-sonnet-5-6", 1_000_000), ("claude-opus-5-6", 1_000_000),
    ("claude-haiku-5-5", 1_000_000), ("claude-haiku-4-5", 200_000),
    ("claude-sonnet-4-6", 1_000_000), ("gemini-3.5-flash-lite", 1_048_576),
    ("anthropic/claude-sonnet-4.6", 1_000_000),
])
def test_the_context_window_of_each_family(model, window):
    """For OpenAI it is the largest INPUT of the 1,050,000 window: that is what a history
    is held against. MUTATION: drop the `gpt-6` row of _CTX_TABLE."""
    from vaf.core.api_backend import APIBackendManager

    assert APIBackendManager.static_context_window(model) == window


def _offered():
    for p, info in Config.PROVIDER_MODELS.items():
        for m in dict.fromkeys([info["default"], *info["fallback"]]):
            yield p, m


@pytest.mark.parametrize("provider,model", list(_offered()))
def test_every_offered_model_has_a_price(provider, model):
    """MUTATION: drop the price of gemini-2.5-flash-lite (it was unpriced before
    the catalog); or drop the dotted-to-dashed step of find_model (the OpenRouter
    default goes unknown and is billed at 15/75); or drop the alias step of
    find_model (deepseek-auto goes unknown). The alias is asked for directly,
    not through its targets: the ledger books it whenever a call reaches no
    provider, and a test that checked only the targets let the alias itself
    stay at the unknown-model rate."""
    assert estimate_cost(provider, model, 1000, 1000).cost_known, model


# An alias is priced at its pro target, which is only an upper bound if pro is
# the dearer one. Pinned per alias and per rate.
@pytest.mark.parametrize("provider,alias", [(p, a) for p, prov in mc.CATALOG.items()
                                            for a in prov.aliases])
def test_an_alias_pro_target_is_the_dearer_one(provider, alias):
    """MUTATION: swap `fast` and `pro` in the deepseek-auto alias table."""
    targets = mc.CATALOG[provider].aliases[alias]
    fast = mc.find_model(targets["fast"], priced=True)[1]
    pro = mc.find_model(targets["pro"], priced=True)[1]
    assert pro.input >= fast.input, alias
    assert pro.output >= fast.output, alias
    assert (pro.cached_input or 0) >= (fast.cached_input or 0), alias


def test_an_alias_is_priced_at_its_dearer_target():
    """The tokens of a measured session: 802,815 tokens priced at the
    unknown-model rate came to 13.66, more than ten times DeepSeek's bill.
    Literals from the catalog's pro rates (1.32 in, 3.96 out, 0.044 cached).
    MUTATION: drop the alias step in find_model, or the `through_alias=True`
    in estimate_cost (back to 13.66, unknown)."""
    est = estimate_cost("deepseek", "deepseek-auto", 775_852, 26_963)
    assert est.cost_known is True
    assert est.usd == 1.130898
    assert est.usd != round((775_852 * cost.UNKNOWN_PRICE[0]
                             + 26_963 * cost.UNKNOWN_PRICE[1]) / 1_000_000, 6)
    cached = estimate_cost("deepseek", "deepseek-auto", 10_000, 400,
                           cache=cache_usage(9_000, None))
    assert cached.cost_known is True
    assert cached.usd == 0.0033


def test_the_alias_step_changes_nothing_but_aliases():
    """Exhaustive over every id the catalog names: the alias step only ever
    answers for an alias, and for an alias it answers with the pro target."""
    aliases = {a: (p, t) for p, prov in mc.CATALOG.items() for a, t in prov.aliases.items()}
    for mid in mc.all_model_ids():
        via = mc.find_model(mid, priced=True, through_alias=True)
        if mid in aliases:
            provider, targets = aliases[mid]
            assert via is not None and via[0] == provider, mid
            assert via[1].id == targets["pro"], mid
            assert mc.find_model(mid, priced=True) is None, mid
        else:
            assert via == mc.find_model(mid, priced=True), mid


# ── AC5: nothing offered is going away; replacements are real ─────────────────

def test_no_offered_model_is_deprecated_and_every_replacement_is_current():
    """MUTATION: mark gpt-4o offered again; or point a replaced_by at a legacy id."""
    for prov in mc.CATALOG.values():
        by_id = {e.id: e for e in prov.models}
        default = by_id[prov.default]
        assert not default.legacy and not default.shutdown_on, prov.name
        for e in prov.models:
            if e.offered:
                assert not e.legacy and not e.shutdown_on, e.id
            if e.replaced_by:
                target = by_id.get(e.replaced_by)
                assert target is not None and not target.legacy, (e.id, e.replaced_by)
        for old, new in prov.migrations.items():
            assert old not in by_id, old
            assert new in by_id and not by_id[new].legacy, (old, new)
        for alias, targets in prov.aliases.items():
            for t in targets.values():
                assert t in by_id and not by_id[t].legacy, (alias, t)


# ── AC6: the spellings providers put around an id ────────────────────────────

def test_ids_resolve_through_prefix_snapshot_and_dotted_version():
    """MUTATION: drop the snapshot-suffix step (the dated OpenAI id goes unknown);
    drop the vendor/`models/` step (the OpenRouter and Google spellings do)."""
    got = estimate_cost("openrouter", "anthropic/claude-sonnet-4.6", 1_000_000, 0)
    assert got.cost_known and got.usd == 3.00
    dated = estimate_cost("openai", "gpt-5.6-terra-2026-09-01", 100_000, 0)
    assert dated.cost_known and dated.usd == estimate_cost("openai", "gpt-5.6-terra", 100_000, 0).usd
    assert estimate_cost("anthropic", "claude-haiku-4-5-20251001", 1000, 0).cost_known
    assert estimate_cost("google", "models/gemini-2.5-flash", 1000, 0).cost_known


def test_a_vendors_cache_discount_applies_only_where_the_vendor_rate_is_billed():
    """OpenRouter publishes each vendor's cache rate as its own; a provider that
    merely serves another vendor's model has published nothing, so cached
    tokens pay its full input rate. MUTATION: apply the vendor's rates for
    every calling provider (the Veyllo case gets OpenAI's 0.1x)."""
    via_or = estimate_cost("openrouter", "anthropic/claude-sonnet-4.6", 100_000, 0,
                           cache=cache_usage(100_000, 0, in_input=True))
    assert via_or.usd == pytest.approx(0.30 / 10)
    elsewhere = estimate_cost("veyllo", "gpt-5.6-terra", 100_000, 0,
                              cache=cache_usage(100_000, 0, in_input=True))
    assert elsewhere.usd == pytest.approx(2.00 / 10)
    assert elsewhere.cache_saved == 0.0
    direct = estimate_cost("openai", "gpt-5.6-terra", 100_000, 0,
                           cache=cache_usage(100_000, 0, in_input=True))
    assert direct.usd == pytest.approx(0.20 / 10)


def test_openrouters_own_rate_is_billed_where_it_differs_from_the_vendors():
    """OpenRouter serves deepseek-v4-pro through third-party hosts at its own rate.
    Its cached price is above DeepSeek's, so the vendor entry would under-count it.
    MUTATION: drop the three prices of the OpenRouter entry."""
    got = estimate_cost("openrouter", "deepseek/deepseek-v4-pro", 1_000_000, 0)
    assert got.cost_known and got.usd == 1.30
    cached = estimate_cost("openrouter", "deepseek/deepseek-v4-pro", 1_000_000, 0,
                           cache=cache_usage(1_000_000, 0, in_input=True))
    assert cached.usd == pytest.approx(0.10)


# ── AC7: the model's own cache rate ───────────────────────────────────────────

@pytest.mark.parametrize("provider,model,per_1m", [
    ("openai", "gpt-4o", 1.25),          # 0.5x: the gpt-4o generation
    ("openai", "gpt-5.6-terra", 0.20),   # 0.1x
    ("deepseek", "deepseek-flash", 0.006),
    ("anthropic", "claude-sonnet-5-5", 0.10),  # 0.05x
])
def test_a_cache_hit_is_billed_at_the_models_own_cached_rate(provider, model, per_1m):
    """A provider-wide fraction was wrong in both directions: gpt-4o's cached
    tokens cost half the input price, not a tenth. MUTATION: ignore
    cached_input and use the provider multiplier (gpt-4o comes out at 0.25)."""
    shaped = provider != "anthropic"
    got = estimate_cost(provider, model, 100_000 if shaped else 0, 0,
                        cache=cache_usage(100_000, 0, in_input=shaped))
    assert got.usd == pytest.approx(per_1m / 10, abs=1e-9)


# ── AC8: the long-context tier ────────────────────────────────────────────────

def test_a_prompt_above_the_threshold_bills_the_whole_call_at_the_long_tier():
    """MUTATION: remove the tier (300K comes out at 2.00/12.00)."""
    long = estimate_cost("openai", "gpt-5.6-terra", 300_000, 1_000_000)
    assert long.usd == pytest.approx(0.3 * 4.00 + 18.00)
    short = estimate_cost("openai", "gpt-5.6-terra", 200_000, 1_000_000)
    assert short.usd == pytest.approx(0.2 * 2.00 + 12.00)


def test_the_threshold_counts_the_whole_prompt_including_anthropics_cached_span():
    """Anthropic's input_tokens leaves the cached span out, and Haiku 5.5's
    100K threshold counts it in. MUTATION: compare input_tokens instead of the
    whole prompt (90K alone is below the threshold)."""
    got = estimate_cost("anthropic", "claude-haiku-5-5", 90_000, 1000,
                        cache=cache_usage(20_000, 0, in_input=False))
    assert got.usd == pytest.approx((90_000 * 0.50 + 20_000 * 0.05 + 1000 * 2.50) / 1_000_000)


# ── AC9: vision from the catalog ──────────────────────────────────────────────

def _vision_entries():
    for prov in mc.CATALOG.values():
        for e in prov.models:
            if e.vision:
                yield prov.name, e.id


@pytest.mark.parametrize("provider,model", list(_vision_entries()))
def test_every_vision_entry_is_vision_capable(provider, model):
    """The substring rules knew gpt-4o and claude-3 only, so the new OpenAI
    default and the OpenRouter default read as blind. This pins every catalog
    flag against the predicate; the family patterns happen to cover the same
    ids, so the catalog lookup itself is pinned by the precedence test below.
    MUTATION: set vision_capable=False on the OpenAI ProviderSpec."""
    from vaf.core.provider_registry import model_supports_vision

    assert model_supports_vision(provider, model, probe_local=False) is True


def test_the_catalog_entry_decides_before_the_family_rule(monkeypatch):
    """A text-only model whose name matches a family fragment ("gpt-5") must
    answer from its entry. The family rules exist only for ids the catalog
    does not know. MUTATION: remove the catalog lookup from
    model_supports_vision (the substring rule says True)."""
    from vaf.core.provider_registry import model_supports_vision

    entry = mc.ModelEntry("gpt-5-text-only", 1.0, 1.0, vision=False)
    monkeypatch.setitem(mc._INDEX, entry.id, ("openai", entry))
    assert model_supports_vision("openai", "gpt-5-text-only", probe_local=False) is False
    assert model_supports_vision("openai", "gpt-5-something-new", probe_local=False) is True


@pytest.mark.parametrize("provider,model,expected", [
    ("openai", "gpt-4", False),                  # text only
    ("openai", "gpt-4-0613", False),
    ("openai", "gpt-3.5-turbo", False),
    ("openai", "gpt-4o-audio-preview", True),    # the gpt-4o family, as before
    ("openai", "gpt-4.5-preview", True),
    ("openai", "gpt-5.3", True),
    ("openai", "o4-mini", True),
    ("openai", "o3-mini", False),                # text only on OpenAI's model page
    ("openai", "o3-mini-2025-01-31", False),
    ("openai", "o1-mini", False),
    ("openai", "o1-preview", False),
    ("openai", "o1", True),
    ("openai", "o3-pro", True),
    ("openrouter", "openai/o3-mini-high", False),
    ("openrouter", "openai/o4-mini-high", True),
    ("openrouter", "anthropic/claude-2", False),
    ("openrouter", "anthropic/claude-instant-1", False),
    ("openrouter", "openai/gpt-4", False),
    ("openrouter", "anthropic/claude-3.5-sonnet", True),
    ("openrouter", "anthropic/claude-sonnet-4", True),
    ("openrouter", "openai/o3-pro", True),
    ("openrouter", "meta-llama/llama-3.1-405b-instruct", False),
])
def test_family_patterns_for_ids_the_catalog_does_not_name(provider, model, expected):
    """Only the families that take images, checked against OpenAI's model pages
    (o1-mini, o1-preview and o3-mini list text input only). MUTATION: widen the
    OpenAI pattern back to a plain "gpt-4" fragment, the OpenRouter one to
    "claude", or drop the o-series exclusion."""
    from vaf.core.provider_registry import model_supports_vision

    assert mc.find_model(model) is None, "the catalog names it; this test is for the patterns"
    assert model_supports_vision(provider, model, probe_local=False) is expected


def test_openrouter_vision_default_and_deepseek():
    from vaf.core.provider_registry import default_vision_model, model_supports_vision

    assert default_vision_model("openrouter") == Config.get_default_model("openrouter")
    assert model_supports_vision("openrouter", Config.get_default_model("openrouter")) is True
    assert model_supports_vision("openai", "openai/gpt-5.6-terra") is True
    # DeepSeek: flash takes images (probed live 2026-11-09: it named a red square and a blue
    # circle, also with thinking on and tools offered); pro is text only, and deepseek-auto,
    # which may send a turn to pro, gets none. MUTATION: drop vision=True on deepseek-flash,
    # or the deepseek rule in model_supports_vision - red.
    assert model_supports_vision("deepseek", "deepseek-flash") is True
    assert model_supports_vision("deepseek", "deepseek-v4-pro") is False
    assert model_supports_vision("deepseek", "deepseek-auto") is False
    assert default_vision_model("deepseek") == "deepseek-flash"
    # OpenRouter's DeepSeek is text only, and the entry says so.
    assert model_supports_vision("openrouter", "deepseek/deepseek-v4-pro") is False


# ── AC10: saved configs move to the successor, on the shutdown day ────────────

def test_migration_target_is_date_aware():
    """MUTATION: compare `<` instead of `<=` (the shutdown day itself stays)."""
    assert mc.migration_target("gpt-4o", today=dt.date(2027, 1, 13)) is None
    assert mc.migration_target("gpt-4o", today=dt.date(2027, 1, 14)) == "gpt-5.6-terra"
    assert mc.migration_target("deepseek-chat") == "deepseek-flash"
    assert mc.migration_target("gpt-5.6-terra") is None
    assert mc.migration_target("unsloth/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q4_K_M.gguf") is None
    assert mc.migration_target("") is None


def _load_with(monkeypatch, tmp_path, saved: dict, today: dt.date) -> tuple:
    from vaf.core import migrations

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"config_format_version": migrations.CONFIG_FORMAT_VERSION,
                                **saved}), encoding="utf-8")
    monkeypatch.setattr(Config, "CONFIG_FILE", path)
    monkeypatch.setattr(mc, "_today", lambda: today)
    monkeypatch.setattr("vaf.core.log_helper.append_domain_log", lambda *a, **k: None)
    loaded = Config.load()
    return loaded, json.loads(path.read_text(encoding="utf-8"))


def test_config_load_moves_retired_ids_and_persists_them(monkeypatch, tmp_path):
    """MUTATION: drop subagent_model from Config's model-id key list."""
    gguf = "unsloth/gemma-4-E4B-it-GGUF/gemma-4-E4B-it-Q4_K_M.gguf"
    saved = {
        "provider": "deepseek",            # subagent and thinking lanes inherit it
        "api_model_deepseek": "deepseek-v4-flash",
        "api_model_openai": "gpt-4-turbo",
        "subagent_model": "deepseek-chat",
        "thinking_model": "deepseek-v4-flash",
        "vision_provider": "openai",
        "vision_model": "gpt-4o",
        "voice_agent_model": gguf,
    }
    loaded, raw = _load_with(monkeypatch, tmp_path, saved, dt.date(2027, 1, 13))
    for got in (loaded, raw):
        assert got["api_model_deepseek"] == "deepseek-flash"
        assert got["api_model_openai"] == "gpt-5.6-sol"
        assert got["subagent_model"] == "deepseek-flash"
        assert got["thinking_model"] == "deepseek-flash"
        assert got["vision_model"] == "gpt-4o"      # still answers until its shutdown day
        assert got["voice_agent_model"] == gguf      # a local model is never touched


def test_config_load_moves_only_ids_of_the_keys_own_provider(monkeypatch, tmp_path):
    """An id saved for one provider is not another provider's retired model,
    even when the strings match. MUTATION: drop the provider argument from the
    migration_target call in Config._migrate_retired_models."""
    saved = {
        "provider": "deepseek",
        "api_model_openai": "deepseek-chat",     # an OpenAI key, not DeepSeek's name
        "subagent_provider": "openai",
        "subagent_model": "deepseek-v4-flash",   # the lane is OpenAI's
        "thinking_model": "deepseek-chat",       # inherits deepseek: moves
    }
    loaded, raw = _load_with(monkeypatch, tmp_path, saved, dt.date(2027, 6, 1))
    for got in (loaded, raw):
        assert got["api_model_openai"] == "deepseek-chat"
        assert got["subagent_model"] == "deepseek-v4-flash"
        assert got["thinking_model"] == "deepseek-flash"
    assert mc.migration_target("deepseek-chat", provider="openai") is None
    assert mc.migration_target("deepseek-chat", provider="deepseek") == "deepseek-flash"
    assert mc.migration_target("gpt-4-turbo", provider="deepseek") is None


def test_the_write_back_holds_the_config_lock(monkeypatch, tmp_path):
    """config.json is written by several processes; a save between the read and
    the write would be undone without the lock. MUTATION: drop the
    `with cls._locked():` around the write-back."""
    import contextlib

    state = {"held": False, "written_under_lock": None}

    @contextlib.contextmanager
    def _fake_lock(cls=None):
        state["held"] = True
        try:
            yield
        finally:
            state["held"] = False

    real_write = Config._write_config_file.__func__

    def _write(cls, data):
        state["written_under_lock"] = state["held"]
        return real_write(cls, data)

    monkeypatch.setattr(Config, "_locked", classmethod(lambda cls: _fake_lock()))
    monkeypatch.setattr(Config, "_write_config_file", classmethod(_write))
    _load_with(monkeypatch, tmp_path, {"api_model_deepseek": "deepseek-chat"}, dt.date(2027, 6, 1))
    assert state["written_under_lock"] is True


def test_the_write_back_decides_again_on_what_is_on_disk(monkeypatch, tmp_path):
    """Another process can move the lane to another provider between the first
    read and the lock; the write-back must not apply a decision made for the
    old provider. MUTATION: write the target computed from the first read."""
    import contextlib

    path = tmp_path / "config.json"

    @contextlib.contextmanager
    def _lock_after_a_concurrent_save():
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["subagent_provider"] = "openai"        # the other process's save
        path.write_text(json.dumps(raw), encoding="utf-8")
        yield

    monkeypatch.setattr(Config, "_locked", classmethod(lambda cls: _lock_after_a_concurrent_save()))
    loaded, raw = _load_with(monkeypatch, tmp_path,
                             {"provider": "deepseek", "subagent_model": "deepseek-chat"},
                             dt.date(2027, 6, 1))
    assert loaded["subagent_model"] == "deepseek-flash"   # this read's decision
    assert raw["subagent_provider"] == "openai"
    assert raw["subagent_model"] == "deepseek-chat"       # not written for the OpenAI lane


def test_an_unwritable_config_logs_its_migration_once(monkeypatch, tmp_path):
    """Config.load runs on every Config.get; a migration that cannot be written
    back repeats each time and must not fill the log. MUTATION: drop the
    already-logged check."""
    logged = []

    def _fail(cls, data):
        raise OSError("read-only")

    monkeypatch.setattr(Config, "_migration_logged", set())
    monkeypatch.setattr(Config, "_write_config_file", classmethod(_fail))
    _load_with(monkeypatch, tmp_path, {"api_model_deepseek": "deepseek-chat"}, dt.date(2027, 6, 1))
    monkeypatch.setattr("vaf.core.log_helper.append_domain_log", lambda *a, **k: logged.append(a))
    for _ in range(3):
        assert Config.load()["api_model_deepseek"] == "deepseek-flash"
    assert logged == []


def test_a_failing_migration_does_not_turn_the_load_into_defaults(monkeypatch, tmp_path):
    """Config.load answers DEFAULTS on any exception, which would drop every
    saved setting for the call. MUTATION: remove the try around the
    _migrate_retired_models call in Config.load."""
    def _boom(cls, result):
        raise RuntimeError("broken migration")

    monkeypatch.setattr(Config, "_migrate_retired_models", classmethod(_boom))
    loaded, _raw = _load_with(monkeypatch, tmp_path,
                              {"api_model_openai": "gpt-5.6-sol", "temperature": 0.3},
                              dt.date(2027, 6, 1))
    assert loaded["api_model_openai"] == "gpt-5.6-sol"
    assert loaded["temperature"] == 0.3


def test_config_load_moves_a_deprecated_id_on_its_shutdown_day(monkeypatch, tmp_path):
    loaded, raw = _load_with(monkeypatch, tmp_path, {"api_model_openai": "gpt-4o"},
                             dt.date(2027, 1, 14))
    assert loaded["api_model_openai"] == raw["api_model_openai"] == "gpt-5.6-terra"


@pytest.mark.parametrize("key,saved,day,target", [
    ("api_model_google", "gemini-2.5-flash", dt.date(2026, 12, 1), "gemini-3.5-flash-lite"),
    ("api_model_google", "gemini-2.5-pro", dt.date(2026, 12, 1), "gemini-3.8-flash"),
    ("api_model_anthropic", "claude-sonnet-4-5", dt.date(2026, 11, 30), "claude-sonnet-4-6"),
    ("api_model_anthropic", "claude-sonnet-4-5-20250929", dt.date(2026, 11, 30),
     "claude-sonnet-4-6"),
    ("api_model_openai", "gpt-4o", dt.date(2027, 1, 14), "gpt-5.6-terra"),
    ("api_model_openai", "gpt-5.1", dt.date(2027, 4, 1), "gpt-5.6-terra"),
])
def test_a_saved_model_moves_on_its_shutdown_day_and_not_before(
        monkeypatch, tmp_path, key, saved, day, target):
    """MUTATION: remove the shutdown_on of gemini-2.5-flash, or the `bare` lookup in
    migration_target (Anthropic's own models list hands out the dated spelling)."""
    before, raw = _load_with(monkeypatch, tmp_path, {key: saved}, day - dt.timedelta(days=1))
    assert before[key] == raw[key] == saved
    after, raw = _load_with(monkeypatch, tmp_path, {key: saved}, day)
    assert after[key] == raw[key] == target


def test_saved_models_without_a_known_price_move_too(monkeypatch, tmp_path):
    """Shut down and off the price page. MUTATION: drop the migrations of OpenAI or of
    OpenRouter."""
    for key, saved, target in [
            ("api_model_openai", "gpt-5", "gpt-5.6-terra"),
            ("api_model_openai", "gpt-5-mini", "gpt-5.6-luna"),
            ("api_model_openrouter", "google/gemini-2.5-flash", "google/gemini-3.5-flash-lite")]:
        loaded, raw = _load_with(monkeypatch, tmp_path, {key: saved}, dt.date(2026, 12, 31))
        assert loaded[key] == raw[key] == target


def test_config_load_does_not_write_a_default_into_a_sparse_file(monkeypatch, tmp_path):
    loaded, raw = _load_with(monkeypatch, tmp_path, {"provider": "openai"}, dt.date(2027, 6, 1))
    assert loaded["api_model_openai"] == "gpt-5.6-terra"
    assert "api_model_openai" not in raw


# ── AC12: a tool without a configured model uses the provider default ─────────

def test_query_llm_falls_back_to_the_catalog_default_for_every_provider(monkeypatch):
    """The hand list covered three providers; Veyllo, DeepSeek and OpenRouter
    users had every tool query skipped. MUTATION: restore the three-provider
    if-chain in BaseTool.query_llm."""
    from vaf.tools.base import BaseTool

    class _Probe(BaseTool):
        name = "probe"
        description = "probe"

        def run(self, **kwargs):
            return ""

    seen = {}
    monkeypatch.setattr(Config, "load", classmethod(
        lambda cls: {"provider": "veyllo", "api_model_veyllo": "", "model": ""}))
    monkeypatch.delenv("VAF_TOOL_MODEL", raising=False)
    monkeypatch.setattr("vaf.core.completion.complete",
                        lambda messages, **kw: seen.update(kw) or "ok")
    assert _Probe().query_llm([{"role": "user", "content": "hi"}]) == "ok"
    assert seen["model"] == "veyllo-chat"


# ── AC14: the CLI says when the prices were checked ───────────────────────────

def test_usage_show_prints_the_price_date(monkeypatch):
    """MUTATION: delete the date line from `vaf usage show`."""
    from typer.testing import CliRunner

    from vaf.cli.cmd import usage as usage_cmd

    monkeypatch.setattr(cost, "usage_totals", lambda days=30: {
        "days": days, "totals": {"tokens": 10, "calls": 1, "usd": 0.01, "currencies": {"USD": 0.01}},
        "users": []})
    result = CliRunner().invoke(usage_cmd.app, ["show"])
    assert result.exit_code == 0, result.output
    assert f"as of {mc.CATALOG_AS_OF}" in result.output


def test_usage_show_says_when_the_estimate_is_an_upper_bound(monkeypatch):
    """The web tab and the export mark a period that holds a call priced at
    the unknown-model rate; the CLI said nothing. MUTATION: delete the note
    line from `vaf usage show`, or print it unconditionally."""
    from typer.testing import CliRunner

    from vaf.cli.cmd import usage as usage_cmd

    def _show(flag):
        monkeypatch.setattr(cost, "usage_totals", lambda days=30: {
            "days": days, "totals": {"tokens": 10, "calls": 1, "usd": 13.66,
                                     "currencies": {"USD": 13.66},
                                     "estimated_usd_incomplete": flag},
            "users": []})
        result = CliRunner().invoke(usage_cmd.app, ["show"])
        assert result.exit_code == 0, result.output
        return " ".join(result.output.split())

    note = "so the cost estimate is an upper bound"
    assert note in _show(True)
    assert note not in _show(False)


def test_usage_show_explains_the_old_alias_rows(monkeypatch):
    """Rows booked under deepseek-auto before it had a price paid the
    unknown-model rate and are kept as recorded, so the total stays high until
    they age out. The CLI says so, but only for such rows: a call booked under
    the alias today (it reached no provider) is priced at the pro target and
    must not trigger the line. MUTATION: delete the line, print it for every
    alias row (drop the ceiling in `alias_rows_priced_as_unknown`), or take the
    ceiling from the fast target (the fallback row trips the line)."""
    from typer.testing import CliRunner

    from vaf.cli.cmd import usage as usage_cmd

    # 802,815 tokens at the unknown-model rate came to 13.66 over 72 calls.
    old = {"tokens": 802_815, "calls": 72, "usd": 13.66, "currencies": {"USD": 13.66}}
    # 4 calls of 2,000 in / 900 out at the pro rates: 0.006204 each.
    fallback = {"tokens": 11_600, "calls": 4, "usd": 0.024816, "currencies": {"USD": 0.024816}}
    flash = {"tokens": 31_200, "calls": 3, "usd": 0.002502, "currencies": {"USD": 0.002502}}

    def _show(providers, *args):
        monkeypatch.setattr(cost, "usage_totals", lambda days=30: {
            "days": days, "totals": {"tokens": 1, "calls": 1, "usd": 1.0,
                                     "currencies": {"USD": 1.0},
                                     "estimated_usd_incomplete": True,
                                     "providers": providers},
            "users": []})
        result = CliRunner().invoke(usage_cmd.app, ["show", *args])
        assert result.exit_code == 0, result.output
        return " ".join(result.output.split())

    line = ("Amounts recorded under deepseek/deepseek-auto by earlier versions are kept "
            "as they were, not repriced. They leave this view once they are 30 days old. "
            "New calls are priced at the model that answered.")
    assert line in _show({"deepseek/deepseek-auto": old, "deepseek/deepseek-flash": flash})
    assert "earlier versions" not in _show({"deepseek/deepseek-auto": fallback,
                                            "deepseek/deepseek-flash": flash})
    assert "earlier versions" not in _show({"deepseek/deepseek-flash": flash})
    # The period shown, but never longer than the ledger keeps a day.
    assert "once they are 7 days old" in _show({"deepseek/deepseek-auto": old}, "--days", "7")
    assert "once they are 60 days old" in _show({"deepseek/deepseek-auto": old}, "--days", "90")


def test_the_old_alias_rows_note_is_left_to_rich_to_wrap(monkeypatch):
    """A hard break mid-sentence re-wraps into an orphan line on a terminal
    narrower than that line (measured at 60 columns: "versions are kept" alone).
    The note is one paragraph rich wraps, with its only break before the last
    sentence. MUTATION: put the break after "are kept" back."""
    from typer.testing import CliRunner

    from vaf.cli.cmd import usage as usage_cmd
    from vaf.cli.ui import UI

    printed = []
    monkeypatch.setattr(UI.console, "print", lambda *a, **kw: printed.append(str(a[0]) if a else ""))
    monkeypatch.setattr(cost, "usage_totals", lambda days=30: {
        "days": days, "totals": {"tokens": 1, "calls": 1, "usd": 13.66,
                                 "currencies": {"USD": 13.66},
                                 "providers": {"deepseek/deepseek-auto": {
                                     "tokens": 802_815, "calls": 72, "usd": 13.66}}},
        "users": []})
    result = CliRunner().invoke(usage_cmd.app, ["show"])
    assert result.exit_code == 0, result.output
    note = [t for t in printed if "earlier versions" in t]
    assert len(note) == 1
    head, tail = note[0].split("\n")
    assert head.endswith("30 days old.") and tail.startswith("New calls")


def test_an_alias_row_at_todays_ceiling_is_not_taken_for_an_old_one():
    """The boundary: every token billed at the dearest pro rate (output, 3.96),
    rounded per call, is still a row booked today. MUTATION: drop the per-call
    rounding allowance and compare with `>=`."""
    tokens, calls = 1_000_001, 3
    at_ceiling = {"tokens": tokens, "calls": calls,
                  "usd": round(tokens * 3.96 / 1_000_000, 6) + calls * 5e-7}
    assert cost.alias_rows_priced_as_unknown({"deepseek/deepseek-auto": at_ceiling}) == []
    above = dict(at_ceiling, usd=at_ceiling["usd"] + calls * 1e-6 + 1e-6)
    assert cost.alias_rows_priced_as_unknown({"deepseek/deepseek-auto": above}) == [
        "deepseek/deepseek-auto"]
    # Not an alias, or an alias of another provider's name: never.
    assert cost.alias_rows_priced_as_unknown({
        "deepseek/brand-new": {"tokens": 10, "calls": 1, "usd": 99.0},
        "openai/deepseek-auto": {"tokens": 10, "calls": 1, "usd": 99.0}}) == []


# ── AC15: the docs name the catalog defaults ─────────────────────────────────

def test_config_schema_default_table_matches_the_catalog():
    """MUTATION: leave gpt-4o in the CONFIG_SCHEMA table."""
    text = (REPO_ROOT / "docs" / "setup" / "CONFIG_SCHEMA.md").read_text(encoding="utf-8")
    start = text.index("Default API models")
    rows = re.findall(r"^\| (\w+) \| `([^`]+)` \|$", text[start:start + 1200], re.M)
    assert dict(rows) == {p: i["default"] for p, i in Config.PROVIDER_MODELS.items()}


# ── The guard: no model list and no price outside the catalog ────────────────

# Substring heuristics that rank model NAMES, not lists of models to offer or
# prices to bill. Each entry is a file and the reason it may name catalog ids.
_ALLOWED = {
    # Teacher-tier ranking by name fragment, with its own override key.
    "vaf/whare_wananga/teacher.py",
}


def _violations_in(tree: ast.AST, ids: set) -> list:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            elts = node.elts
            named = [e.value for e in elts if isinstance(e, ast.Constant) and e.value in ids]
            if len(named) >= 2:
                out.append((node.lineno, f"model list {named}"))
            nums = [e for e in elts if isinstance(e, ast.Constant)
                    and isinstance(e.value, float)]
            if named and len(nums) >= 2:
                out.append((node.lineno, f"price for {named}"))
        elif isinstance(node, ast.Dict):
            parts = [k for k in node.keys if k is not None] + list(node.values)
            named = [e.value for e in parts if isinstance(e, ast.Constant) and e.value in ids]
            if len(named) >= 2:
                out.append((node.lineno, f"model table {named}"))
    return out


def test_no_model_list_or_price_outside_the_catalog():
    """A second list is how the dropdown and the price table drifted apart.
    MUTATION: put a `{"deepseek-chat": "deepseek-v4-flash"}` migration dict back
    into config.py, or a `("gpt-4o", 2.50, 10.00)` price anywhere under vaf/."""
    ids = set(mc.all_model_ids())
    found = []
    for path in sorted((REPO_ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel == "vaf/core/model_catalog.py" or rel in _ALLOWED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found += [f"{rel}:{line} {what}" for line, what in _violations_in(tree, ids)]
    for sub in ("components", "lib", "app"):
        for path in sorted((REPO_ROOT / "web" / sub).rglob("*.ts*")):
            text = path.read_text(encoding="utf-8")
            named = sorted(i for i in ids if re.search(rf"""['"`]{re.escape(i)}['"`]""", text))
            if len(named) >= 2:
                found.append(f"{path.relative_to(REPO_ROOT).as_posix()} quotes {named}")
    assert not found, "model lists or prices outside vaf/core/model_catalog.py:\n" + "\n".join(found)


def test_the_guard_sees_what_it_is_meant_to_see():
    """The guard's own detector, on the three shapes it exists for."""
    ids = set(mc.all_model_ids())
    assert _violations_in(ast.parse('X = ["gpt-4o", "gpt-4o-mini"]'), ids)
    assert _violations_in(ast.parse('X = {"deepseek-chat": "deepseek-flash"}'), ids)
    assert _violations_in(ast.parse('X = ("gpt-4o", 2.50, 10.00)'), ids)
    # A behavior gate on a family prefix is not a list of models.
    assert not _violations_in(ast.parse('X = ("gemini-2.5", "gemini-3")'), ids)


# ── The vision sentence names the setting that has to change ─────────────────

def test_the_vision_sentence_names_the_setting_that_has_to_change():
    """A model is not a provider: "switch the primary provider to `gpt-5.6-terra`"
    names the wrong setting. Where the provider takes images the model has to
    change; DeepSeek's provider has to. MUTATION: say "primary provider" in the
    branch for a provider that has vision models."""
    from vaf.core.agent import _vision_switch_sentence

    lead = "To use vision, go to Settings → AI & Model and configure a Vision Model"
    assert _vision_switch_sentence("deepseek") == (
        f"{lead}, or switch the primary provider to Anthropic (model `claude-sonnet-4-6`, "
        "`claude-opus-4-8` or `claude-haiku-4-5`) or OpenAI (model `gpt-5.6-terra`, "
        "`gpt-5.6-luna` or `gpt-5.6-sol`).")
    assert _vision_switch_sentence("openai") == (
        f"{lead}, or switch the model in the same place to `gpt-5.6-terra`, "
        "`gpt-5.6-luna` or `gpt-5.6-sol`.")
    assert _vision_switch_sentence("veyllo") == (
        f"{lead}, or switch the model in the same place to `veyllo-chat`.")
    assert _vision_switch_sentence("local") == (
        f"{lead}, or switch the primary provider to one that accepts images.")
