# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Per-user API spend: an honest estimate, and a cap that can stop a turn.

VAF measured tokens per call and threw the number away. Nothing aggregated
them, nothing persisted them, and nothing could stop a run - while an instance
serves several LAN tenants plus automations and thinking runs on the owner's
API keys. A loop that starts at 2am ends when the bill says so.

Two deliberate properties:

- The number is an ESTIMATE and says so. `cost_known` is False when the model
  is not in the table, and an unknown model is priced HIGH on purpose, so a cap
  trips early rather than late. A cap that silently under-counts is worse than
  none, because it looks like protection.
- The ledger is per user (`<data_dir>/spend/<scope>.json`, local admin ->
  `default.json`, the shape reminders.py and thinking_workspace already use)
  and per day. One tenant cannot spend another's budget, and the owner can see
  who spent what without a database.

The cap is checked at the TURN BOUNDARY next to the wall-clock stop, never
mid-tool: stopping between a tool call and its result would break tool-call
adjacency (Rule 4.1).
"""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Tuple

from vaf.core import model_catalog as _model_catalog
from vaf.core.platform import Platform

SPEND_FORMAT = "spend-1-9c14f7"

# Distinguishes "caller passed None" from "caller passed nothing" for the two
# context-carried arguments, where None is itself a meaningful value (the local
# admin's ledger).
_UNSET = object()


# ─────────────────────────────────────────────────────────────────────────────
# PROMPT-CACHE USAGE: ONE SHAPE
# ─────────────────────────────────────────────────────────────────────────────
# Providers cache the leading tokens of a request and bill what they served from
# that cache at a fraction of the input price. Every one of them reports it under
# a different name, and some report nothing at all, so the numbers are normalised
# HERE, once, next to the pricing arithmetic that has to agree with them.
#
# `cache_measured` is the load-bearing key and it is a positive statement, not an
# absence. Without it a provider that reports nothing is indistinguishable from a
# provider that reported a genuine zero, and a hit rate averaged over both is a
# lie in the direction that hides the problem. An explicitly reported 0 IS a
# measurement (a cache miss) and counts as measured.
#
# Every key is ALWAYS present, and that is a fix rather than a style: the per-call
# dicts are overwritten key by key and never reset between calls, so a call that
# wrote nothing would silently inherit the previous call's cache numbers.


def _field(obj, name):
    """One read that works on an SDK model and on a raw JSON dict alike."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _first_reported(*values):
    """The first value a provider actually sent, where 0 is a value and None is not."""
    for value in values:
        if value is None:
            continue
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            continue
    return None


def cache_usage(read=None, write=None, *, in_input: bool = True) -> dict:
    """The four cache keys for one call. `None` means the provider said nothing.

    `in_input` records whether the two counts are already inside the provider's
    own prompt total. They are for OpenAI, DeepSeek and Google; they are NOT for
    Anthropic, whose `input_tokens` excludes both. That is a property of the
    RESPONSE, so it travels with the measurement instead of being parked in a
    price table keyed on the model, which would get an Anthropic model proxied
    through an OpenAI-shaped gateway backwards.
    """
    reported_read = _first_reported(read)
    reported_write = _first_reported(write)
    return {
        "cache_read_tokens": reported_read or 0,
        "cache_write_tokens": reported_write or 0,
        "cache_measured": reported_read is not None or reported_write is not None,
        "cache_in_input": bool(in_input),
    }


# Provider spellings for "the output limit ended this, not the model". OpenAI and
# every OpenAI-shaped gateway say "length", Anthropic says "max_tokens" (or
# "model_context_window_exceeded" when the window was full first), Google says
# "MAX_TOKENS". One set rather than a per-provider table, because the value
# is only ever read back: an unknown spelling degrades to "not truncated", which
# is the safe direction for a signal whose whole job is to be believed when it
# fires.
_TRUNCATED_REASONS = frozenset({"LENGTH", "MAX_TOKENS", "MODEL_CONTEXT_WINDOW_EXCEEDED"})


def was_truncated(finish_reason) -> bool:
    """True when the provider says its output limit cut the response short.

    Takes the raw value, including an SDK enum, because str() is what every one
    of them renders to. Never raises: this decides a log field, not a bill.
    """
    return _reason_word(finish_reason) in _TRUNCATED_REASONS


# How a model ends an answer itself: "stop" and "tool_calls" (OpenAI shape, with the older
# "function_call"), "end_turn", "tool_use" and "stop_sequence" (Anthropic), "STOP" (Google).
_MODEL_ENDINGS = frozenset({"STOP", "TOOL_CALLS", "FUNCTION_CALL", "END_TURN", "TOOL_USE",
                            "STOP_SEQUENCE"})


def ended_by_model(finish_reason) -> bool:
    """True when the model ended the answer itself. Everything else, no reason at all included,
    stopped it from outside (the output limit, a content filter, an error), and what is missing
    in it may simply not have arrived. An unknown word counts as stopped."""
    return _reason_word(finish_reason) in _MODEL_ENDINGS


def _reason_word(finish_reason) -> str:
    try:
        raw = str(getattr(finish_reason, "name", None) or finish_reason or "")
        # An SDK enum renders as "FinishReason.MAX_TOKENS"; a plain string does
        # not. Taking the last dot-segment reads both without asking which one
        # this provider hands back.
        return raw.strip().upper().rsplit(".", 1)[-1]
    except Exception:
        return ""


def blank_request_usage() -> dict:
    """The per-call usage shape, every key present and zeroed. Never raises.

    `finish_reason` is None until a provider reports one, and it is here rather
    than on an attribute of its own for the same reason the cache keys are: this
    dict is reset before every request, so a call the provider says nothing about
    cannot inherit the previous call's answer.
    """
    return {"input_tokens": 0, "output_tokens": 0, "finish_reason": None,
            **cache_usage()}


def cache_usage_from_openai(usage) -> dict:
    """Cache counts off an OpenAI-compatible `usage`, whatever the vendor calls them.

    One reader for every OpenAI-shaped provider, because the spellings differ but
    the meaning does not: `prompt_tokens_details.cached_tokens` is the documented
    OpenAI field that OpenRouter, Groq and xAI also use; DeepSeek documents only
    `prompt_cache_hit_tokens` and sometimes carries the standard one as well, so
    the standard field is tried first and its own name is the fallback; Mistral
    puts a bare `cached_tokens` on the usage object. None of them charges a
    cache-write premium except through the OpenRouter passthrough, so a zero
    write is the truth for most of them rather than a gap.
    """
    try:
        details = _field(usage, "prompt_tokens_details")
        read = _first_reported(
            _field(details, "cached_tokens"),
            _field(usage, "prompt_cache_hit_tokens"),
            _field(usage, "cached_tokens"),
        )
        write = _first_reported(
            _field(details, "cache_write_tokens"),
            _field(usage, "cache_write_tokens"),
        )
        return cache_usage(read, write, in_input=True)
    except Exception:
        return cache_usage()

# Prices per 1M tokens, from ONE table: vaf/core/model_catalog.py, which also
# feeds the model dropdowns, so a model a user can pick always has a price. A
# routing alias (deepseek-auto) is one of those: it has no entry of its own and
# is priced at its dearer target, so a call booked under it is an upper bound
# rather than the unknown-model rate.
# These three names are views of it with the shapes their readers expect:
# PROVIDER_PRICING for the comparison panel (current models, panel order),
# PRICES for the estimate (every priced id, retired ones included, so a ledger
# that names one is not repriced at the unknown-model rate).
#
# List prices, rounded up rather than down - this table decides when a cap
# trips, so erring low would be the expensive direction. Where a provider runs
# a dated promotion the catalog carries the regular rate. The estimate applies
# what each call reports and the provider bills per call: the model's own
# cache-read rate (the fraction differs by model generation, so it is per entry,
# with the provider multiplier only as the fallback), the cache-write premium,
# and the long-context tier when the whole prompt of the call is above the
# model's threshold. No batch, flex, priority or off-peak price: VAF sends none
# of those requests. DeepSeek is quoted at PEAK (off-peak is half).
#
# CURRENCY IS NOT CONVERTED. Veyllo publishes EUR, everyone else USD, and this
# module does not carry an exchange rate it would have to keep current - so the
# unit is reported per provider and the reader converts, rather than being shown
# a rate that was true on the day it was typed.
#
# PRICES_AS_OF is the day the catalog was checked against the providers' own
# pages. Shown wherever a price is, because a list price without a date is a
# claim about today that was true on some other day. It moves with any price,
# in the catalog, in the same change.
PRICES_AS_OF = _model_catalog.CATALOG_AS_OF
PROVIDER_PRICING = _model_catalog.provider_pricing()
PRICES = _model_catalog.flat_prices()
# What an unrecognised model costs. Deliberately at the expensive end of the
# table: an unknown model must not be able to run cheap under a cap.
UNKNOWN_PRICE = (15.00, 75.00)
# Local models cost no API money. They still burn electricity, which this
# module deliberately does not pretend to price.
FREE_PROVIDERS = frozenset({"local", ""})
# How many days a spend ledger keeps: enough to answer "who spent what", small
# enough to stay a file. Also the longest period an old amount can stay in view.
LEDGER_KEEP_DAYS = 60


@dataclass
class CostEstimate:
    usd: float
    cost_known: bool
    model: str = ""
    # The provider's OWN count for this call, carried so the ledger can total
    # tokens as well as money. Deliberately not re-derived here: a token count
    # VAF computes depends on which tokenizer it guessed, while this number is
    # what the provider billed. Money is the estimate; tokens are the fact.
    input_tokens: int = 0
    output_tokens: int = 0
    # The unit the PROVIDER publishes, carried per call because it cannot be
    # recovered later: Veyllo prices in EUR and everyone else in USD, so a
    # ledger that stored only a number was showing euros with a dollar sign,
    # and two providers' amounts could be added into a figure that means
    # nothing. The field name `usd` stays for ledgers written before this.
    currency: str = "USD"
    # What the provider served from its cache, and what it charged a premium to
    # put there. `cache_measured` False means the provider reported nothing, NOT
    # that nothing was cached, and the two must never be averaged together.
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_measured: bool = False
    # The complete prompt for this call, and the only honest denominator for a
    # hit rate: Anthropic's input_tokens excludes the cached span while everyone
    # else's includes it, so totalling raw input_tokens across providers adds two
    # different quantities together. Populated only when measured.
    cache_prompt_tokens: int = 0
    # What the discount was worth, in `currency`. Zero when the call was not
    # measured, or the provider publishes no cached rate.
    cache_saved: float = 0.0

    def cache_hit_percent(self) -> Optional[float]:
        """Share of THIS call's prompt that the provider served from its cache.

        `None` when the provider reported nothing, which is not the same as nought
        and must never be averaged with it: a lane that cannot report would
        otherwise drag an instance-wide figure down and hide the very thing the
        number exists to show.

        The denominator is `cache_prompt_tokens`, the whole prompt, and not
        `input_tokens`. Anthropic's input_tokens EXCLUDES the cached span while
        every OpenAI-shaped provider includes it, so dividing by input_tokens
        would compare two different quantities and, on Anthropic, report far more
        than a hundred per cent.
        """
        if not self.cache_measured or not self.cache_prompt_tokens:
            return None
        return round(self.cache_read_tokens * 100.0 / self.cache_prompt_tokens, 1)

    def as_text(self) -> str:
        sym = "€" if self.currency == "EUR" else "$"
        return f"~{sym}{self.usd:.4f}" + ("" if self.cost_known else " (estimate: unknown model)")


def _scope_key(user_scope_id: Optional[str]) -> str:
    """Canonical per-user key. Mirrors thinking_workspace._scope_key."""
    if user_scope_id is None or not str(user_scope_id).strip():
        return "default"
    try:
        from vaf.core.config import get_local_admin_scope_id
        if str(user_scope_id).strip() == str(get_local_admin_scope_id()).strip():
            return "default"
    except Exception:
        pass
    return str(user_scope_id).strip()


def _ledger_path(user_scope_id: Optional[str]) -> Path:
    return Platform.data_dir() / "spend" / f"{_scope_key(user_scope_id)}.json"


def _today() -> str:
    """The user's day, not UTC - a budget is a human period."""
    try:
        from vaf.core.user_time import user_now
        return user_now().strftime("%Y-%m-%d")
    except Exception:
        from datetime import datetime
        return datetime.now().strftime("%Y-%m-%d")


def _currency_for(provider: str) -> str:
    """The unit a provider publishes its list prices in. Unknown -> USD."""
    spec = PROVIDER_PRICING.get(str(provider or "").strip().lower())
    return str((spec or {}).get("currency") or "USD")


def _cache_split(cache, input_tokens: int) -> Tuple[int, int, int, int]:
    """Split a prompt into (full-price, cache-read, cache-write, whole-prompt).

    `cache_in_input` decides the arithmetic, and it is a property of the response
    rather than of the model: for OpenAI, DeepSeek and Google the cached span is
    already inside the provider's prompt total and has to be SUBTRACTED before
    the rest is charged at full price, while Anthropic reports it alongside and
    it has to be ADDED to get the whole prompt. Backwards in either direction is
    a wrong bill, so it is done once, here.
    """
    _in = max(0, int(input_tokens))
    if not cache or not cache.get("cache_measured"):
        return _in, 0, 0, _in
    read = max(0, int(cache.get("cache_read_tokens") or 0))
    write = max(0, int(cache.get("cache_write_tokens") or 0))
    if cache.get("cache_in_input", True):
        return max(0, _in - read - write), read, write, _in
    return _in, read, write, _in + read + write


def estimate_cost(provider: str, model: str, input_tokens: int,
                  output_tokens: int, *, cache: Optional[dict] = None) -> CostEstimate:
    """What this call probably cost. Never raises.

    Without `cache` the arithmetic is exactly what it was before cached input was
    priced at all, so every existing caller keeps its number.
    """
    try:
        prov = str(provider or "").strip().lower()
        _full, _read, _write, _prompt = _cache_split(cache, input_tokens)
        measured = bool(cache and cache.get("cache_measured"))
        if prov in FREE_PROVIDERS:
            # No money, but the tokens are real and still belong in the ledger:
            # dropping them here made the estimate lie about the call it
            # describes, and a usage view would show 0 for work that happened.
            return CostEstimate(0.0, True, str(model or ""),
                                max(0, int(input_tokens)), max(0, int(output_tokens)),
                                currency=_currency_for(prov),
                                cache_read_tokens=_read, cache_write_tokens=_write,
                                cache_measured=measured,
                                cache_prompt_tokens=_prompt if measured else 0)
        name = str(model or "").strip()
        price = PRICES.get(name)
        # The catalog entry behind the id, through the spellings providers put
        # around it: a vendor prefix, a snapshot date, OpenRouter's dotted Claude
        # versions. It carries the per-model cache rate and the long tier. A
        # routing alias answers with its dearer target.
        hit = _model_catalog.find_model(name, priced=True, through_alias=True)
        entry = hit[1] if hit else None
        if price is None and entry is not None:
            price = (entry.input, entry.output)
        known = price is not None
        pin, pout = price or UNKNOWN_PRICE
        _out = max(0, int(output_tokens))
        # A model this table cannot price gets no discount either. Same reasoning
        # as UNKNOWN_PRICE above: an unrecognised model must not be able to run
        # cheap under a cap, and a discount is a way of running cheap.
        # The cache rates are the model's vendor's when the vendor is the one
        # billing, or a reseller that publishes the vendor's rates as its own
        # (OpenRouter). Any other provider serving the model is priced at its
        # own rates, and without published ones a cached token pays full input.
        vendor = _model_catalog.provider_catalog(hit[0]) if hit else None
        caller = _model_catalog.provider_catalog(prov)
        vendor_rates = vendor is not None and (
            vendor.name == prov or (caller is not None and caller.passes_vendor_cache_rates))
        spec = PROVIDER_PRICING.get(prov) or {}
        if vendor_rates:
            spec = {k: v for k, v in (("cache_read_multiplier", vendor.cache_read_multiplier),
                                      ("cache_write_multiplier", vendor.cache_write_multiplier))
                    if v is not None}
        mread = float(spec.get("cache_read_multiplier", 1.0)) if known else 1.0
        mwrite = float(spec.get("cache_write_multiplier", 1.0)) if known else 1.0
        if (known and vendor_rates and entry is not None and entry.cached_input is not None
                and entry.input):
            mread = float(entry.cached_input) / float(entry.input)
        # Long-context tier: the provider bills the WHOLE call at the higher rate
        # once the prompt passes the threshold, and the prompt is the one
        # _cache_split measured (Anthropic's cached span included, which its
        # input_tokens leaves out). The cached rate scales with the base rate.
        if (known and entry is not None and entry.long_context_from
                and _prompt > entry.long_context_from
                and entry.long_input is not None and entry.long_output is not None):
            pin, pout = entry.long_input, entry.long_output
        usd = (_full * pin + _read * pin * mread + _write * pin * mwrite
               + _out * pout) / 1_000_000
        saved = (_read * pin * (1.0 - mread)) / 1_000_000
        return CostEstimate(round(usd, 6), known, name,
                            max(0, int(input_tokens)), _out,
                            currency=_currency_for(prov),
                            cache_read_tokens=_read, cache_write_tokens=_write,
                            cache_measured=measured,
                            cache_prompt_tokens=_prompt if measured else 0,
                            cache_saved=round(max(0.0, saved), 6))
    except Exception:
        return CostEstimate(0.0, False, str(model or ""))


_LANE: "ContextVar[str]" = ContextVar("vaf_usage_lane", default="main")
_SCOPE: "ContextVar[Optional[str]]" = ContextVar("vaf_usage_scope", default=None)


@contextmanager
def usage_context(lane: Optional[str] = None, scope: Any = _UNSET):
    """Name the lane (and optionally the account) for the calls made inside.

    Accounting has to happen where the tokens ARRIVE - one place in the backend -
    but only the caller knows whether this is a chat turn, a coder run or a
    memory compaction. So the caller labels, the backend records. Nested lanes
    restore the outer one, and a lane that is never set reads as ``main``.
    """
    lane_token = _LANE.set(str(lane)) if lane else None
    scope_token = None if scope is _UNSET else _SCOPE.set(None if scope is None else str(scope))
    try:
        yield
    finally:
        if lane_token is not None:
            _LANE.reset(lane_token)
        if scope_token is not None:
            _SCOPE.reset(scope_token)


def usage_lane(name: str):
    """Label every model call made inside the decorated function.

    A decorator rather than a ``with`` block at each site, because the lanes
    that need labelling are whole functions whose bodies would otherwise have to
    be reindented - a diff nobody can review for the one thing it changes. The
    generator branch matters: a lane that streams does its work while the caller
    consumes it, so wrapping only the call that BUILDS the generator would leave
    the label off every token it later yields.
    """
    def decorate(fn):
        import functools
        import inspect

        if inspect.isasyncgenfunction(fn):
            @functools.wraps(fn)
            async def agen(*args, **kwargs):
                with usage_context(lane=name):
                    async for item in fn(*args, **kwargs):
                        yield item
            return agen
        if inspect.isgeneratorfunction(fn):
            @functools.wraps(fn)
            def gen(*args, **kwargs):
                with usage_context(lane=name):
                    yield from fn(*args, **kwargs)
            return gen
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def acall(*args, **kwargs):
                with usage_context(lane=name):
                    return await fn(*args, **kwargs)
            return acall

        @functools.wraps(fn)
        def call(*args, **kwargs):
            with usage_context(lane=name):
                return fn(*args, **kwargs)
        return call
    return decorate


def set_usage_context(lane: Optional[str] = None, scope: Any = _UNSET) -> None:
    """Set the label without a scope to leave, for a turn that has no block.

    The turn loop cannot wrap itself in a context manager without reindenting
    the whole of chat_step, and it does not need to: each turn sets the label
    again before it calls anything, so a stale one is always overwritten rather
    than read. Lanes that DO nest - a coder run inside a chat turn - use
    ``usage_context`` so the outer label comes back.
    """
    if lane:
        _LANE.set(str(lane))
    if scope is not _UNSET:
        _SCOPE.set(None if scope is None else str(scope))


def current_lane() -> str:
    return _LANE.get()


def _spawned_for() -> Optional[str]:
    """The account this process was spawned to work for: VAF_USER_SCOPE_ID, the identity a
    sub-agent spawn hands its child as data (coder, librarian, browser, learn job). None in
    the main process, which never sets it in its own environment. Read per call, never
    cached: it is the child's whole identity, fixed for the life of the process.
    NAMED BOUNDARY: research_agent and document_agent spawn without any identity, so their
    calls still read as unlabelled (and as the machine owner's)."""
    raw = str(os.environ.get("VAF_USER_SCOPE_ID") or "").strip()
    return raw or None



# Word/symbol count as a stand-in for a tokenizer. Deliberately crude: a real
# tokenizer would have to be loaded per provider and run on every call, for a
# number that is only ever used when the provider told us nothing. Words plus
# punctuation lands within a small factor of the truth for prose, which is what
# a fallback needs - it is not trying to be right, it is trying to stop a hole.
_WORDISH = re.compile(r"\w+|[^\w\s]", re.UNICODE)


def estimate_tokens_roughly(text: str) -> int:
    """Approximate token count for text, when nobody reported a real one."""
    if not text:
        return 0
    return len(_WORDISH.findall(str(text)))


def record_call(provider: str, model: str, input_tokens: int, output_tokens: int,
                *, lane: Optional[str] = None, user_scope_id: Any = _UNSET,
                session_id: Optional[str] = None, reported: bool = True,
                estimated: bool = False, cache: Optional[dict] = None,
                finish_reason: Optional[str] = None) -> CostEstimate:
    """Record ONE model call: the ledger entry, the lane total, and a log line.

    THE entry point for accounting. Everything that reaches a model goes through
    it, so a new lane costs nothing to account for and cannot be forgotten - the
    reason the per-turn hook that used to live in the agent is gone rather than
    joined by a tenth copy. Never raises: accounting must not break a call.

    THE LEDGER IS THE RECORD; THE LOG IS A COPY. The per-day, per-user, per-lane
    totals in the spend files are what every report, the budget cap and the
    Usage view read. `usage_log` is a per-call trace written beside them for a
    human reading over the machine's shoulder - which call, which lane, which
    model - and NOTHING may be built on it. Logs get rotated, swept by the age
    GC, and deleted by anyone tidying a disk; a total that had to be re-derived
    from them would lose history the moment that happened. If a future reader
    needs per-call detail as data, it belongs in the ledger, not in a parser
    pointed at these lines.

    `finish_reason` is the provider's own word for why the response stopped. It
    is recorded rather than acted on: until it is measured, nothing here knows
    how often a reply is cut short by the output limit, because the one branch
    that sees it writes to a terminal and to no file at all.
    """
    est = estimate_cost(provider, model, input_tokens, output_tokens, cache=cache)
    lane_name = str(lane or _LANE.get() or "main")
    # A label the caller set wins; without one, the account the process was spawned for. A
    # sub-agent child labels nothing, so every coder, librarian and browser call it made was
    # booked to the machine owner - in the totals, the Usage view and the budget cap alike.
    scope = (_SCOPE.get() or _spawned_for()) if user_scope_id is _UNSET else user_scope_id
    try:
        record_spend(scope, est, lane=lane_name, provider=provider,
                     reported=reported, estimated=estimated)
    except Exception:
        pass
    try:
        from vaf.core.log_helper import append_usage_log

        append_usage_log((
            f"lane={lane_name} provider={provider or '?'} model={model or '?'} "
            f"in={est.input_tokens} out={est.output_tokens}"
            + (f" cut={finish_reason}" if was_truncated(finish_reason) else "")
            + (f" cache_read={est.cache_read_tokens} cache_write={est.cache_write_tokens}"
               f" cache_hit={est.cache_hit_percent():.1f}%"
               if est.cache_measured else "")
            + (f" saved={est.cache_saved:.6f}" if est.cache_saved else "")
            + f" usd={est.usd:.6f}"
            f"{'' if reported else (' usage=estimated' if estimated else ' usage=none')}"
            f"{'' if est.cost_known else ' price=unknown'}"
            f" scope={_scope_key(scope)}"
            + (f" session={session_id}" if session_id else "")
        ))
    except Exception:
        pass
    return est


@contextmanager
def _ledger_lock(path: Path):
    """Serialise one ledger's read-modify-write across processes.

    This is a read, a merge and a write on a file that several writers share:
    the web worker threads, the tray, the headless runner and every coder
    subprocess all book into the same file for the same account. Two writers that
    read the same starting point both write their own total and the later one
    wins, so a call disappears - and a torn file reads back as an empty ledger,
    which resets the day and disarms the spend cap until the next write.

    Not hypothetical: during the round that added the cache counters, a manual
    correction to this file was silently reverted by a process that had read it
    before the correction and wrote afterwards.

    Per LEDGER, not global: two accounts have no reason to block each other, and
    the config lock next door guards a different file. Degrades to unlocked on
    timeout or when filelock is unavailable, on the same reasoning the config
    lock states: a late write beats no write, and accounting must never break a
    call.
    """
    lock = None
    try:
        from filelock import FileLock
        lock = FileLock(str(path) + ".lock")
        lock.acquire(timeout=10)
    except Exception:
        lock = None
    try:
        yield
    finally:
        try:
            if lock is not None:
                lock.release()
        except Exception:
            pass


def record_spend(user_scope_id: Optional[str], estimate: CostEstimate,
                 *, lane: Optional[str] = None, provider: Optional[str] = None,
                 reported: bool = True, estimated: bool = False) -> float:
    """Add an estimate to today's ledger and return the new day total.

    Best-effort: a ledger that cannot be written must never break a turn.
    """
    try:
        path = _ledger_path(user_scope_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _ledger_lock(path):
            return _record_spend_locked(path, estimate, lane=lane, provider=provider,
                                        reported=reported, estimated=estimated)
    except Exception:
        return 0.0


def _record_spend_locked(path: Path, estimate: CostEstimate,
                         *, lane: Optional[str] = None, provider: Optional[str] = None,
                         reported: bool = True, estimated: bool = False) -> float:
    """The read-modify-write itself. Called only with the ledger lock held."""
    from vaf.core.secure_store import read_past_a_writer
    try:
        day = _today()
        data = {}
        if path.exists():
            try:
                data = json.loads(read_past_a_writer(path))
            except FileNotFoundError:
                data = {}
            except OSError:
                raise           # there, but in use: this one call goes unrecorded, not all days
            except Exception:
                data = {}
        days = data.get("days") or {}
        entry = days.get(day) or {"usd": 0.0, "calls": 0, "unknown_model_calls": 0}
        entry["usd"] = round(float(entry.get("usd") or 0.0) + estimate.usd, 6)
        # Kept BESIDE `usd`, not instead of it: existing ledgers have no
        # currencies map, and the daily cap still reads `usd`. Amounts are only
        # ever summed within one currency here.
        _cur = getattr(estimate, "currency", "USD") or "USD"
        _curs = entry.get("currencies") or {}
        _curs[_cur] = round(float(_curs.get(_cur) or 0.0) + estimate.usd, 6)
        entry["currencies"] = _curs
        entry["calls"] = int(entry.get("calls") or 0) + 1
        # A call the provider never reported usage for. Counted rather than
        # estimated: the gap against an invoice is then a number the reader can
        # see and locate, instead of a percentage somebody added to be safe.
        if not reported:
            entry["no_usage_calls"] = int(entry.get("no_usage_calls") or 0) + 1
            if estimated:
                # The tokens are in the total so the figure is not short, and
                # counted here as well so the total can say how much of itself
                # was estimated. A number that hides its own provenance is the
                # thing this whole lane exists not to produce.
                entry["estimated_tokens"] = int(entry.get("estimated_tokens") or 0) \
                    + max(0, int(estimate.input_tokens)) + max(0, int(estimate.output_tokens))
        # Tokens are added beside the money rather than replacing it: the money
        # is an estimate from a price table that ages, the tokens are what the
        # provider reported. A ledger written before this existed simply has no
        # token keys, and the reader treats a missing key as zero.
        entry["input_tokens"] = int(entry.get("input_tokens") or 0) + max(0, int(estimate.input_tokens))
        entry["output_tokens"] = int(entry.get("output_tokens") or 0) + max(0, int(estimate.output_tokens))
        # Cache counters, and a SEPARATE denominator beside them. A hit rate over
        # `input_tokens` would divide by a total that mixes two conventions and
        # includes every provider that reports nothing, so the only calls that
        # can honestly appear in a ratio are counted here on their own.
        if estimate.cache_measured:
            entry["cache_read_tokens"] = int(entry.get("cache_read_tokens") or 0) + max(0, int(estimate.cache_read_tokens))
            entry["cache_write_tokens"] = int(entry.get("cache_write_tokens") or 0) + max(0, int(estimate.cache_write_tokens))
            entry["cache_measured_calls"] = int(entry.get("cache_measured_calls") or 0) + 1
            entry["cache_measured_input_tokens"] = int(entry.get("cache_measured_input_tokens") or 0) + max(0, int(estimate.cache_prompt_tokens))
            if estimate.cache_saved:
                _sv = entry.get("cache_saved") or {}
                _sv[_cur] = round(float(_sv.get(_cur) or 0.0) + estimate.cache_saved, 6)
                entry["cache_saved"] = _sv
        if not estimate.cost_known:
            entry["unknown_model_calls"] = int(entry.get("unknown_model_calls") or 0) + 1
        # Per-lane totals, so the report can say what the coder cost versus the
        # chat rather than only what the account cost.
        if lane:
            lanes = entry.get("lanes") or {}
            slot = lanes.get(lane) or {"tokens": 0, "calls": 0, "usd": 0.0}
            slot["tokens"] = int(slot.get("tokens") or 0) + max(0, int(estimate.input_tokens)) + max(0, int(estimate.output_tokens))
            slot["calls"] = int(slot.get("calls") or 0) + 1
            slot["usd"] = round(float(slot.get("usd") or 0.0) + estimate.usd, 6)
            _lc = slot.get("currencies") or {}
            _lc[_cur] = round(float(_lc.get(_cur) or 0.0) + estimate.usd, 6)
            slot["currencies"] = _lc
            lanes[lane] = slot
            entry["lanes"] = lanes
        # Per provider AND model, because the product runs several at once: the
        # chat on one, vision on another, sub-agents and the thinker on a third,
        # any of them local. "What did this cost" is unanswerable without saying
        # WHERE it ran, and the price differs by an order of magnitude between
        # them. Keyed provider/model so a provider switch does not hide behind
        # one row.
        _pkey = f"{provider or 'unknown'}/{estimate.model or '?'}"
        _provs = entry.get("providers") or {}
        _pslot = _provs.get(_pkey) or {"tokens": 0, "calls": 0, "usd": 0.0, "currencies": {}}
        _pslot["tokens"] += max(0, int(estimate.input_tokens)) + max(0, int(estimate.output_tokens))
        _pslot["calls"] = int(_pslot.get("calls") or 0) + 1
        _pslot["usd"] = round(float(_pslot.get("usd") or 0.0) + estimate.usd, 6)
        _pc = _pslot.get("currencies") or {}
        _pc[_cur] = round(float(_pc.get(_cur) or 0.0) + estimate.usd, 6)
        _pslot["currencies"] = _pc
        if estimate.cache_measured:
            _pslot["cache_read_tokens"] = int(_pslot.get("cache_read_tokens") or 0) + max(0, int(estimate.cache_read_tokens))
            _pslot["cache_write_tokens"] = int(_pslot.get("cache_write_tokens") or 0) + max(0, int(estimate.cache_write_tokens))
            _pslot["cache_measured_calls"] = int(_pslot.get("cache_measured_calls") or 0) + 1
            _pslot["cache_measured_input_tokens"] = int(_pslot.get("cache_measured_input_tokens") or 0) + max(0, int(estimate.cache_prompt_tokens))
        _provs[_pkey] = _pslot
        entry["providers"] = _provs
        days[day] = entry
        for stale in sorted(days)[:-LEDGER_KEEP_DAYS]:
            days.pop(stale, None)
        data = {"format": SPEND_FORMAT, "days": days}
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
        return float(entry["usd"])
    except Exception:
        return 0.0


def spent_today(user_scope_id: Optional[str]) -> float:
    from vaf.core.secure_store import read_past_a_writer
    try:
        path = _ledger_path(user_scope_id)
        if not path.exists():
            return 0.0
        data = json.loads(read_past_a_writer(path))
        return float(((data.get("days") or {}).get(_today()) or {}).get("usd") or 0.0)
    except Exception:
        return 0.0



def _merge_currencies(target: dict, entry: dict) -> None:
    """Add one record's amounts into `target`, per currency, losing nothing.

    Records written before the currency was stored have only a bare number.
    They cannot be attributed honestly - the field was called `usd` while a
    Veyllo call in it was euros - so they go into `"?"` rather than being
    guessed into a real currency or, worse, dropped. Dropping was the live
    defect: a period holding both kinds displayed only the new amounts, which
    silently hid almost the entire total.
    """
    known = entry.get("currencies") or {}
    total = float(entry.get("usd") or 0.0)
    for cur, val in known.items():
        target[cur] = round(float(target.get(cur) or 0.0) + float(val or 0.0), 6)
    # A record can be PART old: the day the currency started being stored holds
    # calls from before it as well, so its map covers only some of its total.
    # The remainder is as unattributable as a fully old record, and it has to be
    # carried rather than dropped - dropping it is what hid nine tenths of a
    # month behind a three-cent figure.
    rest = round(total - sum(float(v or 0.0) for v in known.values()), 6)
    if rest > 0.000001:
        target["?"] = round(float(target.get("?") or 0.0) + rest, 6)


def alias_rows_priced_as_unknown(providers: dict) -> list:
    """The ``provider/alias`` rows of a usage breakdown whose amount is above
    anything that alias costs at today's prices. Never raises.

    Earlier versions booked a call under the routing alias (``deepseek-auto``),
    which then had no price, so it paid the unknown-model rate. Those amounts
    stay as recorded (a slot keeps total tokens and an amount, not the in/out
    split or which model served, so nothing could reprice them), and a reader
    needs to tell them from what is booked under the alias now: a call that
    reached no provider, priced at the alias's dearer target. That target's
    highest rate times the row's tokens is the most any such call can cost; each
    call is rounded to six decimals, hence the allowance per call. The
    unknown-model rate is several times above it, so the old rows clear it.
    """
    out = []
    try:
        for key, row in (providers or {}).items():
            prov, _, model = str(key).partition("/")
            catalog = _model_catalog.provider_catalog(prov)
            if catalog is None or model.strip().lower() not in catalog.aliases:
                continue
            hit = _model_catalog.find_model(model, priced=True, through_alias=True)
            tokens = int((row or {}).get("tokens") or 0)
            if hit is None or tokens <= 0:
                continue
            entry = hit[1]
            top = max(r or 0.0 for r in (entry.input, entry.output,
                                         entry.long_input, entry.long_output))
            ceiling = tokens * top / 1_000_000 + int(row.get("calls") or 0) * 1e-6
            if float(row.get("usd") or 0.0) > ceiling:
                out.append(str(key))
    except Exception:
        return out
    return sorted(out)


def usage_totals(days: int = 30) -> dict:
    """What the instance spent, per user, over the last *days* days.

    Tokenizer-independent by construction, and that is the whole point: every
    number here was reported by the PROVIDER for a call it billed, never
    counted by a tokenizer of ours. Two providers can disagree about what a
    token is and this total still matches the invoices, because it is the sum
    of what each of them said. The money beside it stays an estimate from the
    price table above, which is why the two are reported separately rather
    than as one figure.

    Reads every ledger in the spend directory, so it is an ADMIN view: one
    tenant must never see another's line. Callers enforce that.
    """
    from datetime import datetime, timedelta

    from vaf.core.secure_store import read_past_a_writer
    out = {"days": max(1, int(days or 1)), "users": [], "daily": [], "totals": {
        "input_tokens": 0, "output_tokens": 0, "tokens": 0,
        "usd": 0.0, "currencies": {}, "calls": 0, "providers": {},
        "no_usage_calls": 0, "estimated_tokens": 0, "estimated_usd_incomplete": False,
        "cache_read_tokens": 0, "cache_write_tokens": 0, "cache_measured_calls": 0, "cache_measured_input_tokens": 0, "cache_saved": {}}}
    try:
        base = Platform.data_dir() / "spend"
        if not base.is_dir():
            return out
        span = max(1, int(days or 1))
        cutoff = (datetime.now() - timedelta(days=span - 1)).strftime("%Y-%m-%d")
        # Every day in the window, including the ones nobody used: a chart that
        # silently drops quiet days makes a burst look like steady traffic.
        by_day = {(datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d"):
                  {"tokens": 0, "calls": 0, "usd": 0.0, "currencies": {}, "lanes": {}, "providers": {}}
                  for n in range(span)}
        rows = []
        for path in sorted(base.glob("*.json")):
            try:
                data = json.loads(read_past_a_writer(path))
            except Exception:
                continue  # a corrupt ledger must not hide every other user
            scope = path.stem
            agg = {"input_tokens": 0, "output_tokens": 0, "usd": 0.0, "currencies": {},
                   "calls": 0, "unknown_model_calls": 0, "no_usage_calls": 0,
                   "estimated_tokens": 0, "last_active": "",
                   "cache_read_tokens": 0, "cache_write_tokens": 0, "cache_measured_calls": 0, "cache_measured_input_tokens": 0, "cache_saved": {}}
            for day, entry in (data.get("days") or {}).items():
                if str(day) < cutoff:
                    continue
                try:
                    _din = int(entry.get("input_tokens") or 0)
                    _dout = int(entry.get("output_tokens") or 0)
                    _dusd = float(entry.get("usd") or 0.0)
                    _dcalls = int(entry.get("calls") or 0)
                    agg["input_tokens"] += _din
                    agg["output_tokens"] += _dout
                    agg["usd"] += _dusd
                    _merge_currencies(agg["currencies"], entry)
                    agg["calls"] += _dcalls
                    agg["unknown_model_calls"] += int(entry.get("unknown_model_calls") or 0)
                    agg["no_usage_calls"] += int(entry.get("no_usage_calls") or 0)
                    agg["estimated_tokens"] += int(entry.get("estimated_tokens") or 0)
                    for _ck in ("cache_read_tokens", "cache_write_tokens",
                                "cache_measured_calls", "cache_measured_input_tokens"):
                        agg[_ck] += int(entry.get(_ck) or 0)
                    for _cc, _cv in (entry.get("cache_saved") or {}).items():
                        agg["cache_saved"][_cc] = round(
                            float(agg["cache_saved"].get(_cc) or 0.0) + float(_cv or 0.0), 6)
                except Exception:
                    continue
                if str(day) in by_day:
                    slot = by_day[str(day)]
                    slot["tokens"] += _din + _dout
                    slot["calls"] += _dcalls
                    slot["usd"] = round(slot["usd"] + _dusd, 6)
                    _merge_currencies(slot["currencies"], entry)
                    # Per-lane, summed across accounts: the day's bar answers
                    # "how much", and the only useful follow-up is "on what".
                    for _pk, _ps in (entry.get("providers") or {}).items():
                        _pa = slot["providers"].setdefault(
                            str(_pk), {"tokens": 0, "calls": 0, "usd": 0.0, "currencies": {},
                                       "cache_read_tokens": 0, "cache_write_tokens": 0, "cache_measured_calls": 0, "cache_measured_input_tokens": 0})
                        try:
                            _pa["tokens"] += int(_ps.get("tokens") or 0)
                            _pa["calls"] += int(_ps.get("calls") or 0)
                            _pa["usd"] = round(_pa["usd"] + float(_ps.get("usd") or 0.0), 6)
                            for _ck in ("cache_read_tokens", "cache_write_tokens",
                                        "cache_measured_calls", "cache_measured_input_tokens"):
                                _pa[_ck] = int(_pa.get(_ck) or 0) + int(_ps.get(_ck) or 0)
                            _merge_currencies(_pa["currencies"], _ps)
                        except Exception:
                            continue
                    for _lane, _ls in (entry.get("lanes") or {}).items():
                        _agg = slot["lanes"].setdefault(
                            str(_lane), {"tokens": 0, "calls": 0, "usd": 0.0, "currencies": {}})
                        try:
                            _agg["tokens"] += int(_ls.get("tokens") or 0)
                            _agg["calls"] += int(_ls.get("calls") or 0)
                            _agg["usd"] = round(_agg["usd"] + float(_ls.get("usd") or 0.0), 6)
                            _merge_currencies(_agg["currencies"], _ls)
                        except Exception:
                            continue
                if str(day) > agg["last_active"]:
                    agg["last_active"] = str(day)
            if not agg["calls"]:
                continue
            agg["tokens"] = agg["input_tokens"] + agg["output_tokens"]
            agg["usd"] = round(agg["usd"], 4)
            agg["scope"] = scope
            agg["username"] = _display_name(scope)
            # A ledger written before tokens were recorded still has calls and
            # money. Saying so beats showing a confident 0 tokens.
            agg["tokens_recorded"] = bool(agg["tokens"])
            rows.append(agg)
        rows.sort(key=lambda r: (r["tokens"], r["usd"]), reverse=True)
        out["users"] = rows
        for r in rows:
            out["totals"]["input_tokens"] += r["input_tokens"]
            out["totals"]["output_tokens"] += r["output_tokens"]
            out["totals"]["usd"] += r["usd"]
            _merge_currencies(out["totals"]["currencies"], r)
            out["totals"]["calls"] += r["calls"]
            out["totals"]["no_usage_calls"] += int(r.get("no_usage_calls") or 0)
            out["totals"]["estimated_tokens"] += int(r.get("estimated_tokens") or 0)
            for _ck in ("cache_read_tokens", "cache_write_tokens",
                        "cache_measured_calls", "cache_measured_input_tokens"):
                out["totals"][_ck] += int(r.get(_ck) or 0)
            for _cc, _cv in (r.get("cache_saved") or {}).items():
                out["totals"]["cache_saved"][_cc] = round(
                    float(out["totals"]["cache_saved"].get(_cc) or 0.0) + float(_cv or 0.0), 6)
            if r["unknown_model_calls"]:
                out["totals"]["estimated_usd_incomplete"] = True
        out["totals"]["tokens"] = out["totals"]["input_tokens"] + out["totals"]["output_tokens"]
        out["totals"]["usd"] = round(out["totals"]["usd"], 4)
        out["daily"] = [{"day": d, **by_day[d]} for d in sorted(by_day)]
        for _d in out["daily"]:
            for _pk, _ps in (_d.get("providers") or {}).items():
                _t = out["totals"]["providers"].setdefault(
                    _pk, {"tokens": 0, "calls": 0, "usd": 0.0, "currencies": {},
                          "cache_read_tokens": 0, "cache_write_tokens": 0,
                          "cache_measured_calls": 0, "cache_measured_input_tokens": 0})
                _t["tokens"] += int(_ps.get("tokens") or 0)
                _t["calls"] += int(_ps.get("calls") or 0)
                _t["usd"] = round(_t["usd"] + float(_ps.get("usd") or 0.0), 6)
                for _ck in ("cache_read_tokens", "cache_write_tokens",
                            "cache_measured_calls", "cache_measured_input_tokens"):
                    _t[_ck] = int(_t.get(_ck) or 0) + int(_ps.get(_ck) or 0)
                _merge_currencies(_t["currencies"], _ps)
        # Share of the instance's tokens per account, so "who used the most" is
        # a number rather than a comparison the reader has to do by eye. Falls
        # back to the call share while a legacy ledger has no token counts.
        _tok = out["totals"]["tokens"]
        _cal = out["totals"]["calls"]
        for r in rows:
            r["token_share"] = round(100.0 * r["tokens"] / _tok, 1) if _tok else 0.0
            r["call_share"] = round(100.0 * r["calls"] / _cal, 1) if _cal else 0.0
    except Exception:
        pass  # a reporting view must never raise into a request
    return out


def price_catalog() -> list:
    """Every priced model per provider, for "what would this have cost elsewhere".

    The whole catalogue rather than one representative model, because the panel
    quotes each provider at its CHEAPEST model for the usage being compared, and
    which model that is depends on the input/output ratio - a provider can be
    cheapest on a read-heavy month and not on a write-heavy one. The caller does
    that arithmetic with the real token counts; this returns the prices and the
    unit they are quoted in. Order is deliberate, not alphabetical: Veyllo is
    this product's own API and stays first.
    """
    catalog = []
    for provider, spec in PROVIDER_PRICING.items():
        catalog.append({
            "provider": provider,
            "label": spec["label"],
            "currency": spec["currency"],
            "models": [{"model": m, "input_per_1m": pin, "output_per_1m": pout}
                       for m, pin, pout in spec["models"]],
            # Present only where the provider publishes a cached rate, so a
            # panel can say which discount it applied and stay silent rather
            # than imply one where there is none.
            **({"cache_read_multiplier": spec["cache_read_multiplier"],
                "cache_write_multiplier": spec["cache_write_multiplier"]}
               if "cache_read_multiplier" in spec else {}),
        })
    return catalog


def _display_name(scope_key: str) -> str:
    """Account name for a ledger file name. Falls back to the key itself."""
    if scope_key == "default":
        try:
            from vaf.core.config import get_local_admin_username
            return str(get_local_admin_username() or "admin")
        except Exception:
            return "admin"
    try:
        from vaf.core.config import resolve_caller_username
        return str(resolve_caller_username(None, scope_key, allow_lookup=True) or scope_key)
    except Exception:
        return scope_key


def budget_exceeded(user_scope_id: Optional[str]) -> Tuple[bool, float, float]:
    """(exceeded, spent_today, budget). Budget 0 means no cap - the default."""
    try:
        from vaf.core.config import Config
        budget = float(Config.get("spend_budget_usd_per_day", 0) or 0)
    except Exception:
        budget = 0.0
    if budget <= 0:
        return False, spent_today(user_scope_id), 0.0
    spent = spent_today(user_scope_id)
    return (spent >= budget), spent, budget


# Where the daily reference rate is cached. One file, one line of JSON: the ECB
# publishes once per business day, so fetching per page view would be pointless
# traffic on somebody else's free server.
_FX_CACHE = "fx_rates.json"
# Frankfurter serves the ECB's own reference rates under an MIT licence. The ECB
# is the SOURCE and is named wherever a converted figure appears - their terms
# ask for attribution, and a converted number without its origin and date is not
# checkable anyway.
_FX_URL = "https://api.frankfurter.dev/v1/latest"


def fx_rate(base: str = "EUR", quote: str = "USD", *, max_age_hours: int = 20) -> Optional[dict]:
    """The ECB reference rate, cached on disk. None when it cannot be had.

    None rather than a stale number on failure: a conversion is only honest if
    the reader can see WHICH rate produced it and when it was published, so a
    figure with no rate behind it must not be offered at all. The cached entry
    carries its own date for exactly that reason, and the caller shows it.
    """
    import time

    from vaf.core.secure_store import read_past_a_writer
    path = Platform.data_dir() / _FX_CACHE
    key = f"{base}{quote}".upper()
    cached = {}
    try:
        if path.exists():
            cached = json.loads(read_past_a_writer(path)) or {}
            entry = cached.get(key)
            if entry and (time.time() - float(entry.get("fetched_at") or 0)) < max_age_hours * 3600:
                return entry
    except Exception:
        cached = {}
    try:
        import requests

        resp = requests.get(_FX_URL, params={"base": base, "symbols": quote}, timeout=6)
        if not resp.ok:
            return cached.get(key) or None
        data = resp.json() or {}
        rate = (data.get("rates") or {}).get(quote.upper())
        if not rate:
            return cached.get(key) or None
        entry = {"base": base.upper(), "quote": quote.upper(), "rate": float(rate),
                 "date": str(data.get("date") or ""), "source": "European Central Bank",
                 "fetched_at": time.time()}
        try:
            cached[key] = entry
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cached), encoding="utf-8")
        except Exception:
            pass
        return entry
    except Exception:
        # Offline, or the service is down. A previously cached rate is still a
        # real published rate and carries its own date, so the reader can judge
        # its age; inventing one would not be.
        return cached.get(key) or None


def stamp_legacy_currency(currency: str, *, user_scope_id: Optional[str] = None) -> dict:
    """Attribute amounts recorded before the currency was stored, once.

    The ledger cannot know what those entries were billed in - the field was
    called `usd` while a Veyllo call inside it was euros - so the software will
    not guess. The OPERATOR knows which provider they were running, and this is
    how they say so: an explicit, one-time statement, not an inference.

    Only fills what is missing. An entry that already records its currency is
    never touched, and neither is the part of a straddling day that does - the
    remainder between a day's total and its recorded amounts is exactly what is
    unattributed, and exactly what gets stamped. A backup is written beside the
    ledger first, because this rewrites the record every report reads.
    """
    import shutil

    from vaf.core.secure_store import read_past_a_writer
    cur = str(currency or "").strip().upper()
    if cur not in {"EUR", "USD"}:
        return {"error": f"unsupported currency: {currency}"}
    base = Platform.data_dir() / "spend"
    if not base.is_dir():
        return {"files": 0, "days": 0, "amount": 0.0, "currency": cur}
    targets = ([_ledger_path(user_scope_id)] if user_scope_id is not None
               else sorted(base.glob("*.json")))
    files = days = 0
    total = 0.0
    for path in targets:
        if not path.exists():
            continue
        try:
            data = json.loads(read_past_a_writer(path))
        except Exception:
            continue
        changed = False
        for _day, entry in (data.get("days") or {}).items():
            known = entry.get("currencies") or {}
            rest = round(float(entry.get("usd") or 0.0)
                         - sum(float(v or 0.0) for v in known.values()), 6)
            if rest <= 0.000001:
                continue
            known[cur] = round(float(known.get(cur) or 0.0) + rest, 6)
            entry["currencies"] = known
            total = round(total + rest, 6)
            days += 1
            changed = True
        if changed:
            try:
                shutil.copy2(path, path.with_suffix(".json.bak"))
                path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                files += 1
            except Exception:
                continue
    return {"files": files, "days": days, "amount": total, "currency": cur}
