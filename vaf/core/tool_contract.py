# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Declarative Tool Contract
=========================

Centralized metadata + policy evaluation layer for tools.
Every tool declares its contract as class attributes on BaseTool; this module
reads those attributes and decides — before the tool runs — whether to:

  - BLOCK the call entirely (channel restriction or admin_only violation)
  - CONFIRM with the user (dangerous permission level or legacy gate)
  - ALLOW immediately (everything else)

Contract fields (all defined on BaseTool):

  permission_level  — "read" | "write" | "dangerous" | "system"
  channel_restrictions — sources where the tool is hard-blocked
  side_effect_class — "none" | "reversible" | "irreversible"
  admin_only        — True → blocked for non-admin sessions
  category          — which bundle the tool appears under in tool lists

Evaluation order inside evaluate_tool_policy():
  1. admin_only check  (hard block — role-based)
     then, on the account holder's own device (a holder-device channel): a tool that names
     that channel in its restrictions is refused in the lane that asks a person, and, with
     the holder present, a tool kept off chats by the "channel" sentinel is put to the holder
     on every call;
     then, on a messaging channel: a dangerous tool restricted on channels is refused in
     the lane that would ask a person; after that `channel_tools_unrestricted` may lift
     2-4 for the rest
  2. channel_restrictions check  (hard block — source-based)
  3. permission_level == "dangerous"  → confirmation required
  4. permission_level == "system"     → skip legacy confirmation gate
  5. Legacy risky-tool gate (fallback for tools that predate the contract)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

from vaf.core.trust import explain_gate, should_gate_tool

PermissionLevel = Literal["read", "write", "dangerous", "system"]
SideEffectClass = Literal["none", "reversible", "irreversible"]

ALLOWED_PERMISSION_LEVELS = {"read", "write", "dangerous", "system"}
ALLOWED_SIDE_EFFECT_CLASSES = {"none", "reversible", "irreversible"}
# BaseTool.agent_request: how a tool answers a turn another agent asked for.
AGENT_REQUEST_KINDS = ("allow", "refuse_work", "refuse_standing", "refuse_person", "hold")
# BaseTool.agent_request_for: the same five for ONE call, and "refuse_write" for a call that
# writes files - what every call of a `file_access = "write"` tool gets, for a tool whose
# writing depends on its arguments (`cloud_storage`: save and download write, browse reads).
AGENT_REQUEST_CALL_KINDS = AGENT_REQUEST_KINDS + ("refuse_write",)
# BaseTool.agent_request_confirm_kind: what a "refuse_work"/"refuse_standing" tool becomes in a
# request of the Veyllo App's agent when the user can confirm the very call on the phone
# (vaf/core/agent_origin.py). The kinds of the app's confirmation card; "" is no card.
AGENT_REQUEST_CONFIRM_KINDS = ("coder", "automation", "workflow", "skill", "identity")

# Human-facing bundles for tool lists (the web tools window, the CLI table, the
# TUI overlay, list_tools). The order is the display order.
#
# The four messaging keys are the KNOWN_CHANNELS literals from
# vaf/core/messaging_connections.py. They are repeated rather than imported so
# this module keeps its import surface; the subset relation is pinned by
# tests/test_tool_category_registry_sync.py, which fails if the two drift.
#
# This vocabulary is OPEN at runtime: resolve_tool_contract keeps a value it has
# never seen. Closing it would mean an MCP server or a third-party tool could
# never form a bundle of its own, which is exactly the capability the attribute
# exists for. The guard pins the IN-TREE declarations only.
TOOL_CATEGORIES = (
    "web", "files", "documents", "memory", "context", "code", "git", "github",
    "workflows", "skills", "automations", "timers", "calendar", "contacts",
    "mail", "whatsapp", "telegram", "discord", "veyllo_app", "slack", "messaging", "rooms",
    "tool_catalog", "cloud", "mcp", "general",
)

# Bundles belonging to a tool a USER uploaded live in their own namespace and can
# never be one of the above. A bundle is a statement about origin: a tool that
# ships with VAF is reviewed, versioned and trained, and a Python file dropped
# into the custom-tools store must not borrow that standing by declaring
# `category = "github"` and landing among the shipped GitHub tools.
#
# The prefix is stamped at the ONE boundary that knows a class came from a user
# file - load_custom_tool_class() in vaf/core/custom_tools_registry.py - and not
# in any of the four surfaces that render the list, which would each have to
# repeat the rule and would each eventually forget it.
#
# It is reserved, not merely conventional: an in-tree tool declaring it fails
# tests/test_tool_category_registry_sync.py.
CUSTOM_CATEGORY_PREFIX = "custom"


def namespaced_custom_category(raw: str | None) -> str:
    """The bundle a user-uploaded tool belongs to.

    A declared bundle is kept but moved into the custom namespace
    ("github" -> "custom_github"); an undeclared one becomes the plain
    "custom" bundle. Idempotent, so re-stamping an already-stamped class on a
    hot reload cannot produce "custom_custom_github".
    """
    key = str(raw or "").strip().lower()
    if not key or key == CUSTOM_CATEGORY_PREFIX:
        return CUSTOM_CATEGORY_PREFIX
    if key.startswith(f"{CUSTOM_CATEGORY_PREFIX}_"):
        return key
    if key == "general":
        return CUSTOM_CATEGORY_PREFIX
    return f"{CUSTOM_CATEGORY_PREFIX}_{key}"

# The canonical English name of each bundle, for the surfaces that have no
# translation catalogue of their own (the CLI table, the TUI overlay,
# list_tools). The web UI translates via its own message catalogues; the guard
# only pins that both know the same KEYS, not that they choose the same words.
CATEGORY_LABELS = {
    "web": "Web & research",        "files": "Files",
    "documents": "Documents",       "memory": "Memory",
    "context": "Working memory",    "code": "Code & execution",
    "git": "Git (local)",           "github": "GitHub",
    "workflows": "Workflows",       "skills": "Skills",
    "automations": "Automations",   "timers": "Timers & reminders",
    "calendar": "Calendar",         "contacts": "Contacts",
    "mail": "Email",                "whatsapp": "WhatsApp",
    "telegram": "Telegram",         "discord": "Discord",
    "veyllo_app": "Veyllo App",
    "slack": "Slack",               "messaging": "Messaging",
    "rooms": "Agent rooms",         "tool_catalog": "Tool catalogue",
    "cloud": "Cloud storage",       "mcp": "MCP",
    "general": "Other",
}


def category_label(key: str) -> str:
    """Human name for a bundle.

    A bundle in the custom namespace is named after the bundle it mirrors, so
    "custom_github" reads "Custom GitHub" and sits recognisably beside the
    shipped "GitHub" without being mistaken for it. An unknown key (a
    third-party tool or an MCP server naming its own) is title-cased rather
    than dropped.
    """
    if key == CUSTOM_CATEGORY_PREFIX:
        return "Custom tools"
    if key.startswith(f"{CUSTOM_CATEGORY_PREFIX}_"):
        return f"Custom {category_label(key[len(CUSTOM_CATEGORY_PREFIX) + 1:])}"
    return CATEGORY_LABELS.get(key) or key.replace("_", " ").strip().title()

logger = logging.getLogger("vaf.policy")


class _QuietLog:
    """The policy log of a question that is not a call (``evaluate_tool_policy(quiet=True)``):
    POLICY_BLOCK / POLICY_CONFIRM lines say a call was blocked or put to a person, and an
    offer check that only asks "could this caller run it" must not write them."""

    def info(self, *args, **kwargs) -> None:
        pass

    debug = info


# ─────────────────────────────────────────────────────────────────────────────
# Data classes
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ToolContract:
    name: str
    permission_level: PermissionLevel = "read"
    channel_restrictions: tuple[str, ...] = ()
    side_effect_class: SideEffectClass = "none"
    # Role-based restriction: True → only admin sessions may call this tool.
    # Declared on BaseTool; kept here as a normalised, immutable snapshot so the
    # evaluator never reads a live attribute mid-decision.
    admin_only: bool = False
    # Presentation only: which bundle the tool appears under in tool lists.
    # No policy reads this field.
    category: str = "general"
    # How the tool answers a turn another agent asked for (BaseTool.agent_request);
    # read by vaf.core.agent_origin.
    agent_request: str = "allow"
    # The card the user confirms such a refused call on (BaseTool.agent_request_confirm_kind);
    # "" for none.
    agent_request_confirm_kind: str = ""


@dataclass(frozen=True)
class ToolPolicyDecision:
    blocked: bool
    requires_confirmation: bool
    reason: str = ""
    # The confirmation is the condition of the call itself (section 1h): every call is put to
    # the person, and no standing answer (an "always", a trusted folder, a chat grant, the
    # admin bypass) silences it or is offered.
    ask_each_call: bool = False


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _decision_label(*, blocked: bool, requires_confirmation: bool) -> str:
    if blocked:
        return "block"
    if requires_confirmation:
        return "confirm"
    return "allow"


# ─────────────────────────────────────────────────────────────────────────────
# Contract resolution
# ─────────────────────────────────────────────────────────────────────────────

def normalize_agent_request(value: Any, *, per_call: bool = False) -> str:
    """A ``BaseTool.agent_request`` value as the contract reads it (with ``per_call``, an
    answer of ``BaseTool.agent_request_for``, which may also be "refuse_write"). A value
    outside the vocabulary refuses (as "refuse_person"): unlike the category, a typo here would
    otherwise open a tool to another agent's request."""
    raw = str(value or "allow").strip().lower()
    return raw if raw in (AGENT_REQUEST_CALL_KINDS if per_call else AGENT_REQUEST_KINDS) \
        else "refuse_person"


def resolve_tool_contract(tool_name: str, tool: Any | None) -> ToolContract:
    """
    Read and normalise contract metadata from a tool instance.

    Falls back to safe defaults for any missing or invalid value so that
    a misconfigured tool is never silently treated as more permissive than
    intended.
    """
    raw_permission = str(getattr(tool, "permission_level", "read") or "read").strip().lower()
    if raw_permission not in ALLOWED_PERMISSION_LEVELS:
        raw_permission = "read"

    raw_side_effect = str(getattr(tool, "side_effect_class", "none") or "none").strip().lower()
    if raw_side_effect not in ALLOWED_SIDE_EFFECT_CLASSES:
        raw_side_effect = "none"

    raw_restrictions = getattr(tool, "channel_restrictions", []) or []
    restrictions = tuple(
        str(v).strip().lower()
        for v in raw_restrictions
        if str(v).strip()
    )

    # admin_only defaults to False — absence of the attribute is treated as
    # "anyone can call this" (the safe default for existing tools).
    admin_only = bool(getattr(tool, "admin_only", False))

    # An UNKNOWN category is kept verbatim, deliberately: that is how an MCP
    # server or a third-party tool names a bundle of its own. Only an empty or
    # malformed value collapses to "general", so a typo cannot produce a bundle
    # whose name is punctuation.
    raw_category = str(getattr(tool, "category", "general") or "general").strip().lower()
    if not raw_category.replace("_", "").replace("-", "").isalnum():
        raw_category = "general"

    raw_agent_request = normalize_agent_request(getattr(tool, "agent_request", "allow"))
    # A kind outside the card's list is no card: the call stays refused (fails closed).
    raw_confirm_kind = str(getattr(tool, "agent_request_confirm_kind", "") or "").strip().lower()
    if raw_confirm_kind not in AGENT_REQUEST_CONFIRM_KINDS:
        raw_confirm_kind = ""

    return ToolContract(
        name=str(getattr(tool, "name", tool_name) or tool_name),
        permission_level=raw_permission,     # type: ignore[arg-type]
        channel_restrictions=restrictions,
        side_effect_class=raw_side_effect,   # type: ignore[arg-type]
        admin_only=admin_only,
        category=raw_category,
        agent_request=raw_agent_request,
        agent_request_confirm_kind=raw_confirm_kind,
    )


def scan_tool_classes():
    """``(module name, tool class)`` for every tool class the modules of `vaf.tools` hold, without
    building an agent. A module that could not be imported yields ``(name, None)``."""
    import importlib
    import inspect
    import pkgutil

    import vaf.tools
    from vaf.tools.base import BaseTool
    for _, name, _ in pkgutil.iter_modules(list(vaf.tools.__path__)):
        if name == "base" or name.startswith("_"):
            continue
        try:
            members = inspect.getmembers(importlib.import_module(f"vaf.tools.{name}"), inspect.isclass)
        except Exception:
            yield name, None
            continue
        for _, obj in members:
            if issubclass(obj, BaseTool) and obj is not BaseTool:
                yield name, obj


def tool_list_entry(name: str, tool: Any, *,
                    default_description: str = "No description") -> dict:
    """How a tool appears in a tool LIST (the web's `tools_list`, the account pickers): name,
    description, bundle, and `account_opt_in` - whether a regular account must be granted it
    by name, so a preset of "everything" leaves it out. One projection: the web server built
    this dict by hand in five places, so a new field reached some lists and not others."""
    return {
        "name": name,
        "description": getattr(tool, "description", default_description),
        "category": tool_category(name, tool),
        "account_opt_in": bool(getattr(tool, "account_opt_in", False)),
    }


def tool_category(tool_name: str, tool: Any | None) -> str:
    """
    Which bundle does this tool belong to in a human-facing list?

    The one place that answers it. Every list surface calls this instead of
    reading the attribute itself; before it, six sites hand-rolled the same
    getattr with the same default and none of them normalised.
    """
    return resolve_tool_contract(tool_name, tool).category


# ─────────────────────────────────────────────────────────────────────────────
# Policy evaluation
# ─────────────────────────────────────────────────────────────────────────────

def evaluate_tool_policy(
    tool_name: str,
    tool: Any | None,
    current_source: str,
    is_channel_session: bool,
    is_admin: bool = False,
    gated_lane: bool = True,
    quiet: bool = False,
    channel_lift: bool = True,
    holder_present: bool = False,
    holder_device: bool = False,
) -> ToolPolicyDecision:
    """
    Evaluate whether a tool may run in the current session context.

    Parameters
    ----------
    tool_name         : Name of the tool being called.
    tool              : Live tool instance (may be None for unknown tools).
    current_source    : Chat source string, e.g. "web", "telegram", "cli".
    is_channel_session: True when the session originates from a messaging
                        channel (Telegram, WhatsApp, Discord).
    is_admin          : True when the current user is an admin.
                        Derived in execute_tool() from _current_user_role and
                        _current_user_scope_id vs get_local_admin_scope_id().
    gated_lane        : True when this call would be put to a person (the chat
                        lane: ToolCaller with its confirmation gate on). The
                        unattended lanes (the coder, workflow steps) pass False:
                        nobody is asked there, by decision, and the account
                        allowlist is what decides.
    quiet             : True for a question that is not a call (what the dispatch
                        funnel may OFFER a model, ``ToolCaller._offerable``): the
                        same decision, without the POLICY_* log lines a call writes.
    channel_lift      : False keeps the admin's ``channel_tools_unrestricted`` lift (1b)
                        off this call: a turn whose text another agent wrote
                        (``agent_origin``) gets the channel restrictions and the
                        confirmations a channel has without the lift. The lift trusts a
                        person typing on the channel; such a text may carry what that agent
                        read elsewhere.
    holder_present    : True when the account holder started this turn themselves, or their
                        own app agent asked for it (a person's turn or a request of the
                        Veyllo App's agent); False for a wake turn (a timer, a background
                        command) and every unattended lane.
    holder_device     : True when the chat is a channel whose far end is the holder's own
                        paired device, which can show a confirmation for one call
                        (``channels.Channel.holder_device``). The caller computes it from the
                        registry, never from a flag it was handed.

    Returns
    -------
    ToolPolicyDecision with .blocked / .requires_confirmation / .reason.

    Evaluation order
    ----------------
    1. admin_only check      — role-based hard block (new)
    1h. on the holder's own device, in the gated lane: a tool that names that channel is
        refused, whatever the lift; a tool kept off chats by the "channel" sentinel, with the
        holder present, needs a confirmation on every call (ask_each_call)
    1a. a tool that needs a person, on a channel, in the gated lane: hard block
    1b. channel_tools_unrestricted: admin opt-in that lifts 2-4 on channels
        (not for a caller with channel_lift=False)
    2. channel_restrictions  — source-based hard block (existing)
    3. permission_level      — confirmation gate (extended: "system" now skips legacy gate)
    4. Legacy risky-tool gate — fallback for tools that predate this contract
    """
    log = _QuietLog() if quiet else logger
    contract = resolve_tool_contract(tool_name, tool)
    source   = str(current_source or "").strip().lower()

    # ── 1. Admin-only check ───────────────────────────────────────────────
    # This is a hard block: if the tool requires an admin session and the
    # current user is not an admin, we refuse immediately with no confirmation
    # prompt.  The agent sees the error string returned by execute_tool() and
    # must handle it gracefully (e.g. tell the user it cannot do this).
    if contract.admin_only and not is_admin:
        log.info("POLICY_BLOCK tool=%s reason=admin_only", tool_name)
        return ToolPolicyDecision(
            blocked=True,
            requires_confirmation=False,
            reason=(
                f"Tool '{tool_name}' requires an admin session. This account is not an "
                "administrator's, so nothing was done. Tell the person in plain words that only "
                "an administrator of this VAF can do this."
            ),
        )

    # ── 1h. A tool kept off chats, on the account holder's own device ─────
    # The far end of a holder-device channel (the Veyllo App) is the account holder's own
    # paired device, not a messenger with a stranger in it, and it can show a confirmation
    # card for one call. So a tool kept off chats by the generic "channel" sentinel is not
    # refused there but put to the holder, on every call, whatever the admin's lift says:
    # the card is the condition of the opening. Only while the holder is present (their own
    # turn, or their app agent's request; never a wake turn) and only in the lane that asks a
    # person.
    #
    # A tool that names the source, or any holder-device channel, in its restrictions is
    # refused there in the gated lane, before the admin's lift and whoever started the turn:
    # its author excluded that channel on purpose, and an explicit exclusion must never be
    # weaker than the generic sentinel, which opens only behind a card. The names are matched
    # from the registry too, so a call whose source is only in its session id is no way round.
    from vaf.core.channels import HOLDER_DEVICE_CHANNELS
    named = set(contract.channel_restrictions) & ({source} | set(HOLDER_DEVICE_CHANNELS))
    if (is_channel_session and gated_lane and named
            and (holder_device or source in HOLDER_DEVICE_CHANNELS)):
        log.info("POLICY_BLOCK tool=%s reason=holder_device_excluded source=%s",
                 tool_name, source or "channel")
        return ToolPolicyDecision(
            blocked=True,
            requires_confirmation=False,
            reason=(
                f"Tool '{tool_name}' is not available in the Veyllo App: its author "
                "excluded it there."
            ),
        )
    if (is_channel_session and holder_device and holder_present and gated_lane
            and "channel" in contract.channel_restrictions and not named):
        log.info("POLICY_CONFIRM tool=%s reason=holder_device source=%s",
                 tool_name, source or "channel")
        return ToolPolicyDecision(
            blocked=False,
            requires_confirmation=True,
            ask_each_call=True,
            reason=(
                f"Tool '{tool_name}' is kept off messaging channels; from the Veyllo App it "
                "runs only after your user confirms this call on their device."
            ),
        )

    # ── 1a. A tool that needs a person, on a channel ─────────────────────
    # A DANGEROUS tool that also names "channel" in its channel_restrictions acts on a
    # computer (a host shell, host Python, a shell on another machine) and has to be
    # confirmed by the person, which no messaging channel can show. It is refused there
    # BEFORE the admin's lift below, because that lift also lifts the confirmation: with it
    # on (the shipped default), python_exec ran from Telegram unconfirmed for anyone with a
    # stored "always" (measured), while host_bash only held because of a guard of its own.
    # Derived from the two declarations every such tool already makes, so a new one is
    # covered without a line of its own. Only in the gated lane: the coder and workflow
    # steps run unattended by decision, and a coder started from a chat may still build.
    if (is_channel_session and gated_lane and contract.permission_level == "dangerous"
            and "channel" in contract.channel_restrictions):
        log.info("POLICY_BLOCK tool=%s reason=channel_needs_a_person source=%s",
                    tool_name, source or "channel")
        return ToolPolicyDecision(
            blocked=True,
            requires_confirmation=False,
            reason=(
                f"Tool '{tool_name}' is not available over messaging channels: it acts on a "
                "computer, and its confirmation can only be shown in the local app."
            ),
        )

    # ── 1b. Channel full-access (admin opt-in) ────────────────────────────
    # Messaging channels (Telegram/WhatsApp/Discord) normally cannot use
    # channel-restricted tools and have no interactive confirmation path. When
    # the admin enables `channel_tools_unrestricted`, channel sessions get the
    # same tools as the main agent: channel restrictions (section 2) and per-call
    # confirmations (sections 3–4) are lifted. This runs AFTER the admin_only
    # check and 1a above, so a non-admin channel user still cannot reach admin-only
    # tools, nobody reaches a tool that needs a person, and the channel whitelist
    # remains the primary gate upstream.
    if is_channel_session and channel_lift:
        try:
            from vaf.core.config import Config
            if Config.get("channel_tools_unrestricted", True):
                log.info(
                    "POLICY_ALLOW tool=%s reason=channel_full_access source=%s",
                    tool_name, source or "channel",
                )
                return ToolPolicyDecision(blocked=False, requires_confirmation=False, reason="")
        except Exception:
            pass

    # ── 2. Channel restrictions ───────────────────────────────────────────
    # Hard block based on chat source (Telegram, WhatsApp, Discord, …).
    # Unrelated to user role — a tool can be blocked on messaging channels
    # even for admins (e.g. browser_agent while channel_tools_unrestricted is off).
    if is_channel_session and contract.channel_restrictions:
        blocked_sources  = set(contract.channel_restrictions)
        effective_sources = {"channel"}  # generic "any channel" sentinel
        if source:
            effective_sources.add(source)
        if blocked_sources & effective_sources:
            label = source if source else "channel-origin"
            # Log divergence vs. the legacy gate (which didn't know about channel restrictions).
            old_requires_confirmation = should_gate_tool(tool_name)
            old_label = _decision_label(blocked=False, requires_confirmation=old_requires_confirmation)
            if old_label != "block":
                log.info("POLICY_DIVERGENCE tool=%s old=%s new=block", tool_name, old_label)
            log.info("POLICY_BLOCK tool=%s reason=channel source=%s", tool_name, label)
            return ToolPolicyDecision(
                blocked=True,
                requires_confirmation=False,
                reason=f"Tool '{tool_name}' is blocked for {label} sessions by policy.",
            )

    # ── 3. Permission level → confirmation gate ───────────────────────────
    if contract.permission_level == "dangerous":
        # Always prompt the user — regardless of legacy gate state.
        base_reason = explain_gate(tool_name)
        if contract.side_effect_class == "irreversible":
            base_reason = f"{base_reason} This action may be irreversible."
        elif tool_name not in {"move_file", "bash", "run_command", "python_exec"}:
            base_reason = "This action is marked as dangerous by the tool contract."
        log.info("POLICY_CONFIRM tool=%s reason=dangerous", tool_name)
        return ToolPolicyDecision(
            blocked=False,
            requires_confirmation=True,
            reason=base_reason,
        )

    if contract.permission_level == "system":
        # "system" tools bypass the legacy confirmation gate entirely.
        # These are internal plumbing tools (memory updates, context tools,
        # create_agent_tool) where a user-facing confirmation prompt would be
        # disruptive and the action is already gated by admin_only or context.
        # Previously this value was defined but never evaluated — now it is.
        log.debug("POLICY_ALLOW tool=%s reason=system_bypass", tool_name)
        return ToolPolicyDecision(blocked=False, requires_confirmation=False, reason="")

    # ── 4. Legacy risky-tool gate (fallback) ─────────────────────────────
    # Keeps existing behaviour for built-in tools that predate the contract
    # system and haven't yet been assigned explicit permission_levels.
    old_requires_confirmation = should_gate_tool(tool_name)

    # Log divergence between old and new systems so we can migrate gradually.
    old_label = _decision_label(blocked=False, requires_confirmation=old_requires_confirmation)
    new_label = _decision_label(blocked=False, requires_confirmation=False)
    if old_label != new_label:
        log.info("POLICY_DIVERGENCE tool=%s old=%s new=%s", tool_name, old_label, new_label)

    if old_requires_confirmation:
        base_reason = explain_gate(tool_name)
        if contract.side_effect_class == "irreversible":
            base_reason = f"{base_reason} This action may be irreversible."
        return ToolPolicyDecision(
            blocked=False,
            requires_confirmation=True,
            reason=base_reason,
        )

    return ToolPolicyDecision(blocked=False, requires_confirmation=False, reason="")
