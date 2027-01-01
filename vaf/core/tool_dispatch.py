# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The tool execution path, on its way to being the only one.

VAF has five places that run a tool: the agent's ``execute_tool``, the workflow engine, the
coder's own loop, the librarian's own loop, and (until recently) a batch helper. Only the
first evaluates ``admin_only``, ``channel_restrictions``, ``permission_level`` or the
confirmation gate, and only the first reads a tool's ``identity_kwargs`` declaration. The
others each rebuilt part of the pipeline and left the rest out, so the same tool behaves
differently depending on which door its caller came through - and a tool author cannot see
the door.

This module is where that pipeline moves, piece by piece, so the other callers can use it
instead of reimplementing it. The parts that are genuinely per-caller (is there a human who
can answer a gate, which timeout budget applies, whose identity is this) become arguments;
the parts that are chat-turn machinery (the plan gate, the sub-agent prewrite, the
python_exec fallback, the router bookkeeping) stay in ``vaf/core/agent.py`` and do not
belong here.

The move is guarded by three measurements taken while the dispatcher was still whole:

- ``tests/test_dispatch_kwargs_baseline.py`` - what every tool receives
- ``tests/test_dispatch_event_baseline.py`` - what is emitted and returned, per outcome
- ``tests/test_dispatch_side_effect_baseline.py`` - what a dispatch writes around itself

Anything moved here must leave all three unchanged. They exist because a refactor of this
size cannot be reviewed by reading it.
"""
from __future__ import annotations

import difflib
import json
import uuid as _uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vaf.core.channels import (CHAT_CHANNELS, CHAT_SESSION_PREFIXES, HOLDER_DEVICE_CHANNELS,
                               HOLDER_DEVICE_SESSION_PREFIXES)
from vaf.core.nesting import nesting_depth


def make_json_serializable(obj: Any) -> Any:
    """Recursively turn Paths and UUIDs into strings so an object can be JSON-encoded.

    Used for the argument previews that go into events, the gate payload and the debug log.
    OS-independent: WindowsPath, PosixPath and PurePath all normalise the same way.
    """
    if isinstance(obj, (Path, _uuid.UUID)):
        return str(obj)
    if isinstance(obj, dict):
        return {k: make_json_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [make_json_serializable(item) for item in obj]
    return obj


# Every chat channel with a bridge, from the registry: a channel added there is a chat
# source here at once, so the `"channel"` sentinel in `channel_restrictions` (and the
# policy's refusal of a tool that needs a person, which reads the same answer) blocks it
# from day one.
CHANNEL_SOURCES = frozenset(CHAT_CHANNELS)
CHANNEL_SESSION_PREFIXES = CHAT_SESSION_PREFIXES


def is_channel_session(source: str | None, session_id: str | None) -> bool:
    """Is this call coming from a messaging channel rather than the web UI or the CLI?

    Two independent signals, because either can be the only one present: the chat source is
    set on a live web/bridge session, while a resumed or drained session may only carry the
    prefix in its id. Feeds ``channel_restrictions`` - note the source must match a channel
    name EXACTLY (``"telegram"``, not ``"telegram_42"``); the per-session form lives in the
    id, which is why the prefix check exists separately.
    """
    normalized = str(source or "").strip().lower()
    return normalized in CHANNEL_SOURCES or (
        isinstance(session_id, str) and session_id.startswith(CHANNEL_SESSION_PREFIXES)
    )


def tool_ask_reason(tool: Any, args: dict | None, *, user_scope_id: str | None = None,
                    username: str | None = None) -> str:
    """A tool's own question about one call (``BaseTool.ask_reason``), as a string ("" for
    none): what the funnel hands the gate and the tool (``_call_question``), and what a
    deferred confirmation of the call shows and compares against later. Fail-closed: a hook
    that raises is a reason to ask, never a silent pass."""
    fn = getattr(tool, "ask_reason", None)
    if not callable(fn):
        return ""
    try:
        return str(fn(dict(args or {}), user_scope_id=user_scope_id, username=username) or "")
    except Exception as exc:                                      # noqa: BLE001
        return (f"This call could not be checked ({type(exc).__name__}), so it is put "
                "to you.")


def is_holder_device_session(source: str | None, session_id: str | None) -> bool:
    """Is this call coming from a chat whose far end is the account holder's own paired device
    (``channels.Channel.holder_device``, the Veyllo App)? Read from the registry, never from a
    caller's flag: only then does a tool kept off chats go to a confirmation on that device
    instead of being refused (``tool_contract.evaluate_tool_policy``, section 1h).

    The same two signals as ``is_channel_session``, and they must not disagree: a source that
    names another channel, or a holder-device source on any session id without the channel's
    own prefix, is no holder-device call. Without a source, the session id's prefix decides."""
    normalized = str(source or "").strip().lower()
    sid = session_id if isinstance(session_id, str) else ""
    on_holder_id = bool(sid) and sid.startswith(HOLDER_DEVICE_SESSION_PREFIXES)
    if normalized:
        # A session id that is given must be the channel's own: every lane that queues a
        # holder-device turn runs it in a session with the channel's prefix, so any other id
        # (a web chat, a room, another channel) is a call that only claims the source.
        return normalized in HOLDER_DEVICE_CHANNELS and (on_holder_id or not sid)
    return on_holder_id


def policy_admin_flag(role: str | None, scope_id: str | None) -> bool:
    """Whether tool POLICY treats this identity as admin (drives ``admin_only``).

    Delegates to ``vaf.core.config.is_admin_identity``, the one definition the file jail and
    roughly thirty other gates already use, so "is this caller an admin" has a single answer
    across VAF. Fail-closed: anything unexpected resolves to False.

    It did not always. This spot compared the role EXACTLY while the shared definition strips
    and lowercases first, so for a role spelled "Admin" the file jail lifted while
    ``admin_only`` tools stayed blocked - the same person, two answers, in the one place that
    decides whether a tool may run at all. It survived the round that gave the file gates the
    shared rule because it sat inline in a 600-line method rather than behind a name.
    """
    try:
        from vaf.core.config import is_admin_identity
        return is_admin_identity(role, scope_id)
    except Exception:
        return False


IDENTITY_KEYS = ("user_scope_id", "username", "user_role", "session_id", "request_origin")
# The keys a LANE hands a tool by name (the chat lane's before_dispatch hook,
# `Agent._chat_session_plumbing`): the live agent, the chat workspace, the outward hold and
# the chat a held send belongs to. Never the model's: removed from its arguments before the
# hook runs, so a lane without the hook passes none of them.
LANE_KEYS = ("_agent", "_session_id", "_session_workspace", "hold", "hold_session")
# What the funnel ASSIGNS to a tool that declared accepts_call_confirmation (ToolCaller's
# dispatch): whether a person or the application confirmed THIS call, and what was asked. A
# lane that calls a tool without the funnel removes a step's or a model's own values for them.
CALL_CONFIRMATION_KEYS = ("_call_confirmed", "_call_question", "_call_subject")


def own_parameter_names(schema: Any, *, _depth: int = 0) -> set:
    """The argument names a tool's schema lists as its own: the keys of ``properties``, also
    inside ``allOf``/``anyOf``/``oneOf`` (an embedder's or an MCP server's composed schema),
    to a bounded depth. A ``$ref`` is not followed. Anything that is not a dict lists none."""
    if not isinstance(schema, dict) or _depth > 8:
        return set()
    props = schema.get("properties")
    names = set(props) if isinstance(props, dict) else set()
    for word in ("allOf", "anyOf", "oneOf"):
        parts = schema.get(word)
        if isinstance(parts, list):
            for part in parts:
                names |= own_parameter_names(part, _depth=_depth + 1)
    return names


def assign_declared_identity(tool: Any, args: dict, *, user_scope_id: str | None,
                             username: str | None, user_role: str | None,
                             session_id: str | None = None,
                             request_origin: str | None = None) -> dict:
    """Give a tool exactly the identity keys it declares, and nothing else.

    ``session_id`` is WHICH CHAT the call belongs to, for a tool whose answer depends on the
    conversation rather than only on the person (the drafts a chat wrote, the images attached
    to it). It was handed out by name, like the identity once was, so a tool an embedder
    registers could never learn its chat. A lane with no chat passes None, and a tool that
    declared the key is told exactly that.

    ``request_origin`` is WHO WROTE the turn's request when that was another agent (the
    agent of the user's Veyllo App: ``"veyllo_app"``, vaf/core/agent_origin.py), None for a
    person's turn. A tool that stores what the turn says declares it and marks what it stores,
    so a later reader can fence it.

    A tool states its needs through ``BaseTool.identity_kwargs``. That declaration replaced
    roughly forty hardcoded name lists, which had two costs: they drifted apart (a tool added
    to one list and not its sibling), and a tool registered by an embedder through
    ``Agent.add_tool()`` could never receive an identity at all, because the dispatcher only
    knew VAF's own names.

    ASSIGNED, never defaulted. ``args`` starts out as whatever the MODEL produced, so a
    prompt-injected ``user_role="admin"`` is overwritten with the caller's real role rather
    than honoured.

    REMOVED when not declared. An identity key the tool neither declares nor names as a
    parameter of its own (``own_parameter_names``: ``parameters.properties``, also inside
    ``allOf``/``anyOf``/``oneOf``) is taken out of ``args`` before the
    assignment, so a tool that declares nothing receives nothing, whatever the model wrote.
    Assigning alone left that half open: measured over every tool the chat lane reaches,
    151 of 151 received a model-written identity key they did not declare, and four read
    one. One of them was ``ask_user``, whose ``session_id`` from the model named the chat an
    automation's question was written into, another account's included. A key the tool
    lists as its own parameter stays the model's: an MCP tool or an embedder's tool whose
    argument happens to be called ``username`` or ``session_id`` keeps working.

    The lane keys (``LANE_KEYS``: ``_agent``, ``_session_id``, ``_session_workspace``,
    ``hold``, ``hold_session``) are removed the same way, unless the tool lists one as its own
    parameter; declaring one in ``identity_kwargs`` does not keep it. They are not the caller's identity but values the chat lane's
    ``before_dispatch`` hook sets by name after this function; in a lane without that hook
    (the workflow engine, the librarian, the coder) a model-written ``_session_id`` reached
    ``write_file`` and ``document_writer`` and named the chat they recorded a file in, wrote a
    document into, and announced it to, another account's included. Both tools now declare
    ``session_id`` instead, so the chat they use is the funnel's.

    The nameless caller is resolved by ``resolve_caller_username``, which asks the SCOPE rather
    than substituting a name, and this line has now been wrong twice in opposite directions.
    First it was the literal "admin" - a person who exists on no installation whose owner
    registered under another name, which is why the store still probes a legacy
    ``email:<provider>:admin:<id>`` shape that this very fallback wrote. Then it was the
    owner's name unconditionally, which is worse: a nameless caller is overwhelmingly a TENANT
    whose name is missing from the session metadata (measured: 3208 of 3238 stored sessions
    carry a non-owner scope and no username), and three stores decide ownership on the name
    alone, so those tenants reached the owner's GitHub token and cloud accounts.

    Reaching this line is the normal path, not the exception: switching into a session that
    stores no username resets ``_current_username`` to None on purpose.

    THE LOOKUP STAYS OFF HERE. ``allow_lookup=True`` would resolve a tenant's real account name
    but costs an uncached database round trip per dispatch. The synthetic bucket is the cheap
    and safe answer; resolving the real name belongs where a session's identity is established,
    once, not on every tool call.

    Mutates and returns ``args``.
    """
    from vaf.core.config import resolve_caller_username

    declared = tuple(getattr(tool, "identity_kwargs", ()) or ())
    # What may stay: the tool's own parameters (the model's) and the identity keys it declared
    # (assigned below). A lane key is never declarable: naming one in identity_kwargs kept the
    # model's value, because only identity keys are ever assigned.
    keep = own_parameter_names(getattr(tool, "parameters", None)) | (set(declared) & set(IDENTITY_KEYS))
    for key in IDENTITY_KEYS + LANE_KEYS:
        if key not in keep:
            args.pop(key, None)
    available = {
        "user_scope_id": user_scope_id,
        # Asked for only by a tool that wants it: while it cannot be said, that tool alone is
        # refused (`account_names.AccountFolderUndecided`).
        "username": resolve_caller_username(username, user_scope_id) if "username" in declared else None,
        "user_role": user_role,
        "session_id": session_id,
        "request_origin": request_origin,
    }
    for key in declared:
        if key in available:
            args[key] = available[key]
    return args


def _overrides(tool: Any, method: str) -> bool:
    """True when the tool overrides BaseTool's `method` (ask_reason: it may put a question of
    its own; call_subject: it names what a yes covers). Only such a tool is handed
    `_call_question` / `_call_subject`: one that never asks has nothing to compare, and a
    `run` that lists its parameters must not receive a key it never declared."""
    from vaf.tools.base import BaseTool
    own = getattr(type(tool), method, None)
    return callable(own) and own is not getattr(BaseTool, method, None)


def repair_arguments(tool: Any, args: dict, *, tool_name: str,
                     model_name: str | None = None, tools: Any = None) -> tuple[dict, list]:
    """Validate the model's arguments against the tool's schema and repair weak shapes.

    Handles the mistakes small models make with tool schemas - a bare string where an array
    belongs, a stringified array, null on an optional field, a single-key placeholder - and
    reports what could not be repaired so the caller can refuse rather than dispatch with
    invalid input.

    Runs on the RAW model arguments only, before any runtime kwarg is injected: the injected
    keys are not in the tool's declared schema, and validating them would reject every call.
    Fully defensive - any failure here is a no-op and dispatch proceeds, because a broken
    repair pass must not become a broken dispatcher.

    Returns ``(args, errors)``; a non-empty ``errors`` means the arguments still violate the
    schema. No error repeats a credential, one of a tool in ``tools`` (the registry) that a
    value names included.
    """
    errors: list = []
    try:
        from vaf.core.arg_preview import secret_names
        from vaf.core.tool_input_repair import repair_tool_input
        args, applied, errors = repair_tool_input(
            getattr(tool, "parameters", None), args,
            getattr(tool, "input_aliases", None),
            secret=secret_names(tool), tools=tools,
        )
        if applied:
            try:
                from vaf.core.log_helper import log_timeline_event
                log_timeline_event("tool_input_repaired", tool=tool_name,
                                   model=model_name, repairs=applied)
            except Exception:
                pass
    except Exception:
        errors = []
    return args, errors


# How deeply a tool call's arguments may nest, counting containers (the arguments object is
# level 1). The deepest schema among the built-in tools allows 5, so this is 20 times that,
# and about 10 times below the first recursive walk that breaks on the way to a tool
# (`make_json_serializable` at about 998 levels, `copy.deepcopy` at about 499). The same on
# every supported Python version, unlike the decoder's own limit.
MAX_ARGUMENT_DEPTH = 100


def too_deep_refusal(name: str) -> str:
    """The refusal for a call whose arguments nest deeper than `MAX_ARGUMENT_DEPTH` levels.

    Public because a caller of `decode_arguments` may need to tell this refusal from the
    others: the workflow engine fails a step on it, while text that is not valid JSON is the
    step's single argument. Compare the refusal against this function's result.
    """
    return (f"Tool Error: the arguments of this '{name}' call are nested deeper than "
            f"{MAX_ARGUMENT_DEPTH} levels, so nothing was run. Call it again with flatter "
            "arguments.")


def decode_arguments(name: str, raw: Any) -> tuple[dict, str | None]:
    """A model's tool-call arguments as a dict, or the refusal that answers the call instead.

    The arguments arrive as the JSON text the model wrote. When that text is not a JSON object,
    the call carries no arguments anybody asked for, and running it anyway is the one wrong
    answer. Every lane used to fall back to ``{}`` and dispatch, so a tool whose parameters are
    all optional ran as a no-op and reported success. Measured live: 2 of 560 stored calls were
    ``update_working_memory`` with a string value the model had not quoted; both answered
    "Working Memory updated." while the plan they carried was dropped, and the next turn acted
    on the stale plan. The refusal names the parse error so the model can send the call again,
    and it opens with the error prefix every surface reads as a failure.

    Missing or empty arguments are an empty object, not an error: that is how a tool without
    parameters is called. A dict passes through as the same object, for a lane that decoded
    already.

    Arguments nested deeper than `MAX_ARGUMENT_DEPTH` levels are refused too, as text and as
    a dict passed through alike, because the walks over them on the way to a tool are
    Python-recursive: `make_json_serializable` when `ToolRequest` is built,
    `mask_secret_args` at the gate, the previews. A value about 1000 levels deep used to
    raise out of the first of those: the chat loop answered "maximum recursion depth
    exceeded", and a `ToolCaller.execute` call, the librarian's run or the coder's run
    ended. Text nested deeper than the interpreter can decode at all (about 10,000 levels
    on 3.13, less inside a deep call stack) makes `json.loads` raise `RecursionError`, which
    is not a `ValueError`; such text is over the limit by definition and gets the same
    depth refusal. The schema repair can parse a string field into a list, so the funnel
    measures the repaired arguments again before the tool gets them (`ToolCaller._dispatch`).
    """
    if raw is None:
        return {}, None
    if isinstance(raw, dict):
        if nesting_depth(raw, MAX_ARGUMENT_DEPTH) > MAX_ARGUMENT_DEPTH:
            return {}, too_deep_refusal(name)
        return raw, None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}, None
        try:
            value = json.loads(text)
        except RecursionError:
            return {}, too_deep_refusal(name)
        except ValueError as exc:
            return {}, (f"Tool Error: the arguments of this '{name}' call are not valid JSON "
                        f"({exc}), so nothing was run. Call it again with a JSON object whose "
                        "string values are all in double quotes.")
        if value is None:
            return {}, None
        if isinstance(value, dict):
            if nesting_depth(value, MAX_ARGUMENT_DEPTH) > MAX_ARGUMENT_DEPTH:
                return {}, too_deep_refusal(name)
            return value, None
        raw = value
    return {}, (f"Tool Error: the arguments of this '{name}' call are a JSON "
                f"{type(raw).__name__}, not an object, so nothing was run. Call it again with "
                "an object of named parameters.")


def emit_event(sink, evt: dict) -> None:
    """Hand one event to a caller's sink, and never let the sink break the dispatch.

    Observation is fail-OPEN on purpose, and that is the opposite of how a gate behaves: a
    broken observer must not take a tool call down with it, while a broken guard must not
    degrade to "allowed". The sink's return value is ignored - this is a notification, not a
    veto. A caller wanting a say gets it before dispatch, not here.
    """
    if callable(sink):
        try:
            sink(evt)
        except Exception:
            pass


# The cap for the copy of a tool result that rides on `tool_end`. Borrowed from
# the Web UI's tool bubble rather than invented, so the two surfaces show the
# same amount and no third number enters the codebase.
EVENT_RESULT_CHARS = 800


def event_result(result) -> str:
    """The capped, transport-safe copy of a tool result for a `tool_end` event.

    Three clauses, each load-bearing:

    * **Always a string.** A tool may return anything; `_truncate` passes short
      non-strings through unchanged, so a sink cannot assume `str` upstream.
    * **Surrogates replaced.** Not cosmetic, and the mechanism matters: the
      three places that serialize sink events all pass `ensure_ascii=False`
      (`vaf/main.py` and `vaf/cli/cmd/run.py` for `--output-format stream-json`,
      `vaf/core/subagent_debug.py` for the `events.jsonl` mirror, which every
      event reaches). With that flag a lone surrogate survives into the byte
      encoding and raises `UnicodeEncodeError`; since `emit_event` swallows
      sink failures, the whole `tool_end` line would vanish silently. (With the
      default `ensure_ascii=True` it would merely be escaped - which is why the
      test asserts against the serialization the lanes actually use.)
    * **Capped independently of `max_result_chars`.** That knob is the MODEL's
      context budget and may legitimately be `None` (no cut); observation must
      never inherit an unbounded blob.
    """
    text = "" if result is None else str(result)
    if len(text) > EVENT_RESULT_CHARS:
        text = (text[:EVENT_RESULT_CHARS]
                + f"\n[…+{len(text) - EVENT_RESULT_CHARS} chars]")
    return text.encode("utf-8", errors="replace").decode("utf-8")


def with_subagent_debug_mirror(sink):
    """Wrap a sink so its events are ALSO written to the sub-agent debug log.

    Deliberately separate from ``emit_event`` rather than folded into it. The mirror is a
    property of the chat lane, not of dispatching: it writes to ``events.jsonl`` whenever the
    process is running as a sub-agent terminal. Folding it into the shared path would hand
    every future caller - the workflow engine first - a debug artifact it does not produce
    today, which is a behaviour change smuggled in through a refactor.

    Note the wrapper mirrors even when there is NO sink, which is what the chat lane does
    today: in the web app ``_event_sink`` is often None while the debug log is still wanted.
    """
    def _mirrored(evt: dict) -> None:
        emit_event(sink, evt)
        try:
            from vaf.core.subagent_debug import get_subagent_logger_from_env
            lg = get_subagent_logger_from_env()
            if lg:
                lg.event("agent_event", payload=evt)
        except Exception:
            pass
    return _mirrored


_confirmation_bypass_resolver = None


def set_confirmation_bypass_resolver(resolver) -> None:
    """Register how a per-user confirmation bypass is looked up.

    ``resolver(user_scope_id) -> bool`` - True when the ADMIN has granted this
    user the hands-off switch. The framework never reads the harness's user
    store itself (same direction rule as ``set_account_allowlist_resolver``);
    the harness registers its lookup at startup, an embedder brings their own
    or leaves it unregistered, which means: nobody has the grant.
    """
    global _confirmation_bypass_resolver
    _confirmation_bypass_resolver = resolver


def _admin_bypass_active(user_role: str | None, user_scope_id: str | None) -> bool:
    """Whether this identity may skip confirmations entirely.

    Off by default, two ways in: the machine-wide admin switch
    (``tool_confirmation_bypass_admins``, admin identities only), or a per-user
    grant the admin made in the user's own record, looked up through the
    registered resolver. It is a CONVENIENCE layer and sits UNDER the funnel's
    authorization stages: admin_only and the account allowlist have already
    run, so this can only skip the human question, never widen who may call
    what. Fail-closed on any error.
    """
    return _bypass_reason(user_role, user_scope_id) is not None


def _bypass_reason(user_role: str | None, user_scope_id: str | None) -> str | None:
    """The ``why`` for the ``gate_bypassed`` event, or None when there is no bypass."""
    try:
        if policy_admin_flag(user_role, user_scope_id):
            from vaf.core.config import Config
            if bool(Config.get("tool_confirmation_bypass_admins", False)):
                return "admin_bypass"
        if _confirmation_bypass_resolver is not None and user_scope_id:
            if bool(_confirmation_bypass_resolver(user_scope_id)):
                return "user_grant"
        return None
    except Exception:
        return None


# What a refusal tells the model in place of a tool's own ask_reason, where nobody can be asked.
OWN_QUESTION_FOR_MODEL = ("the tool itself puts this call to the person, for example a server "
                          "nobody confirmed yet")


def resolve_confirmation_gate(tool_name: str, *, reason: str, args: dict | None,
                              trust_dir, interactive: bool,
                              decide=None, emit=None, on_gate_required=None,
                              ignore_standing_grants: bool = False,
                              user_scope_id: str | None = None,
                              user_role: str | None = None,
                              session_id: str | None = None,
                              offer_standing: bool = True,
                              trust_folder: bool = True,
                              model_reason: str | None = None,
                              question: str | None = None) -> str | None:
    """Decide whether a confirmation-gated tool may run.

    Returns ``None`` when it may proceed, or the string to hand back to the model. Never
    raises and never returns a partial state: the caller either dispatches or returns this.
    A decider that raises counts as "cancel".

    Standing grants are checked first and silently - a tool whose policy is "allow", or any
    tool under a trusted directory, produces no event at all. Only an actual gate is worth
    telling anyone about. A chat grant ("allow for this chat") is the exception and is
    announced as ``gate_bypassed`` with ``why="chat_grant"``: it is the answer that used to
    leak across chats and tenants unobserved, so its every use is on record.

    The four answers, and what each one leaves behind:
    ``allow_once`` runs THIS call and remembers nothing; ``allow_chat`` runs it and keeps the
    tool allowed for this person in this chat (``session_id``), in memory only;
    ``allow_always`` persists the tool policy and trusts ``trust_dir`` for this person, and
    counts as ``allow_once`` when that cannot be stored;
    anything else cancels. Without a ``session_id`` there is no chat to remember, so
    ``allow_chat`` degrades to ``allow_once`` - it never widens.

    The one thing callers genuinely differ on is HOW a decision is obtained, so that is a
    callback rather than a branch here. Keeping it out means this module does not depend on
    the web server or the CLI interface, which is what lets a non-chat caller use it.

    ``interactive=False`` returns the refusal string and emits NO ``gate_decision``. That
    asymmetry is published (docs/OBSERVABILITY.md) and load-bearing for embedders, whose
    documented guarantee is that a gated tool returns a string rather than blocking on a human
    (docs/EMBEDDING.md, "Gated tools never hang or raise"). The prefix is matched by callers
    via ``vaf.markers.TOOL_CONFIRMATION_REQUIRED``, so its wording is contract, not prose.

    ``trust_dir`` is passed in rather than read here because it is the folder the turn works
    in at call time (`vaf.core.work_folder`) - "always" trusts that folder and its whole
    subtree, so which folder it was has to be the caller's answer, and the same value must be
    used for the check, the event and the grant.

    ``user_scope_id``/``user_role`` scope the standing grants. They used to be
    machine-global: one tenant's "always" armed the tool for everyone on the
    instance, and unobservably, because a standing grant returns before any
    event is emitted. They also decide the admin bypass
    (``tool_confirmation_bypass_admins``, admin-writable, default off): with it
    on, an admin identity skips the dialog - but the bypass is ANNOUNCED as a
    ``gate_bypassed`` event rather than passing silently, and it can neither
    widen ``admin_only`` nor the account allowlist, which are decided earlier
    in the funnel, nor override an authorizer's explicit ``ask()``.

    ``ignore_standing_grants=True`` is what an authorizer's ``ask()`` means: a previous
    "always" was an answer to a question nobody is asking any more, so this call is put to a
    person again. Without it, ``ask()`` would be a suggestion rather than a decision - the
    first standing grant would silence it forever, which is precisely the situation an
    application overrides the default for.

    ``offer_standing=False`` is the other half of that: a question that ignores standing
    answers must not create one. The dialog then offers only "this time" and "cancel"
    (``gate_required`` says so in ``offer_standing``), and an ``allow_chat`` or
    ``allow_always`` that arrives anyway counts as ``allow_once`` - it never widens.

    ``trust_folder=False`` is for a tool whose effect is not in a folder
    (``BaseTool.trusted_dir_grants``): a trusted directory does not silence it, and
    ``allow_always`` stores only the tool policy. ``gate_required`` says so in
    ``always_trusts_folder``, so no dialog promises a folder it does not trust.

    Every question carries its own ``gate_id``, in ``gate_required`` and ``gate_decision``
    and - for a decider that accepts the keyword - in the call to ``decide``. An answer is an
    answer to ONE question: a surface that can show a dialog late or twice (a second browser
    tab, a reconnect) must send the id back, so a stale "always" from an old dialog cannot
    approve a later, different command.

    ``model_reason`` is what the refusal says where nobody can be asked
    (``interactive=False``), in place of ``reason``; None repeats ``reason``. The two differ
    when the question is written for the person and names something the model must not read:
    a tool's own ``ask_reason`` may show the address a stored credential resolves to.

    Three more optional keywords route the question: ``session_id`` (the chat the call serves,
    None outside one), ``user_scope_id`` (the account) and ``event`` (a copy of the
    ``gate_required`` event). ``vaf.wait_for_confirmation`` takes all three: it is the store
    responder that opens the question for that chat and waits for an answer from any thread.

    ``question`` is the tool's own question for this call exactly as the funnel computed it and
    hands it to the tool as ``_call_question`` (``""`` for none; ``BaseTool.ask_reason``). A
    decider that accepts the optional keyword ``question`` gets it, and one that accepts
    ``args`` gets the call's arguments as this gate received them (declared secrets masked by
    the caller). ``reason`` mixes the policy's text, an authorizer's reason and that question,
    and the preview is cut, so a surface that promises the WHOLE call, or a Yes to the tool's
    own question (a first contact, ``BaseTool.first_contact_confirmed``), needs these two.
    """
    from vaf.core.trust import (get_tool_policy, grant_tool_for_chat, has_chat_grant,
                                is_trusted_dir, mark_trusted_dir, set_tool_policy)

    if not ignore_standing_grants:
        # Hands-off for the machine owner, when the owner asked for it. Not a
        # silent one: an unannounced bypass is exactly what made the old
        # machine-global grants impossible to audit.
        _bypass_why = _bypass_reason(user_role, user_scope_id)
        if _bypass_why is not None:
            emit_event(emit, {"type": "gate_bypassed", "tool": tool_name,
                              "cwd": _shown_folder(trust_dir), "reason": reason,
                              "why": _bypass_why})
            return None
        if (get_tool_policy(tool_name, user_scope_id) == "allow"
                or (trust_folder and is_trusted_dir(trust_dir, user_scope_id))):
            return None
        if has_chat_grant(tool_name, user_scope_id, session_id):
            emit_event(emit, {"type": "gate_bypassed", "tool": tool_name,
                              "cwd": _shown_folder(trust_dir), "reason": reason,
                              "why": "chat_grant"})
            return None

    # The dialog is a security control only while what it renders equals what
    # will run: hidden/direction-changing characters become visible markers,
    # credential material is replaced, and a cut says so (measured before this:
    # a U+202E and a full Bearer token reached the browser unchanged).
    try:
        from vaf.core.arg_preview import build_preview
        _pv = build_preview(tool_name, args)
    except Exception:
        _pv = {"text": "", "truncated": False, "neutralized": 0, "redacted": 0}
    preview = _pv.get("text", "")
    import uuid as _uuid
    gate_id = _uuid.uuid4().hex
    event = {"type": "gate_required", "gate_id": gate_id, "tool": tool_name, "cwd": _shown_folder(trust_dir),
             "reason": reason, "args_preview": preview,
             "args_preview_truncated": bool(_pv.get("truncated")),
             "args_preview_neutralized": int(_pv.get("neutralized") or 0),
             "args_preview_redacted": int(_pv.get("redacted") or 0),
             # What the dialog may offer, so no surface promises an answer the gate
             # will not keep (see offer_standing / trust_folder above).
             "offer_standing": bool(offer_standing),
             "always_trusts_folder": bool(trust_folder)}
    # For shell lanes the offline classifier already knows WHY a command is
    # noteworthy; the dialog should say it rather than only that it is gated.
    try:
        _cmd = (args or {}).get("command")
        if isinstance(_cmd, str) and _cmd.strip():
            from vaf.core.command_policy import classify_command
            _v = classify_command(_cmd, profile="jailed" if tool_name == "bash" else "host")
            if _v.categories:
                event["command_categories"] = list(_v.categories)
    except Exception:
        pass
    emit_event(emit, event)
    if callable(on_gate_required):
        try:
            on_gate_required(event)
        except Exception:
            pass

    if not interactive:
        _how = ("Re-run interactively or mark folder trusted." if trust_folder else
                "Re-run interactively, or allow the tool always in the app.")
        if not offer_standing:
            _how = "Re-run interactively: this call must be confirmed by the person."
        _why = reason if model_reason is None else model_reason
        return (f"[ERROR] Tool '{tool_name}' requires confirmation ({_why}). "
                f"{_how}")

    # decide(tool_name, reason): the reason is what a terminal prompt shows the person, and
    # only this function knows it - the caller cannot close over a value computed here.
    # The hardened preview is offered as an OPTIONAL third keyword: a decider that
    # accepts `preview` gets it (our CLI and TUI do, so the person sees the arguments
    # they are approving), and every two-argument decider keeps working unchanged -
    # `decide(tool_name, reason)` is the published contract (docs/EMBEDDING.md).
    # The answers on offer travel the same optional way (`choices`), so a terminal prompt
    # lists only what counts.
    choices = (("allow_once", "allow_chat", "allow_always", "cancel") if offer_standing
               else ("allow_once", "cancel"))
    choice = "cancel"
    if callable(decide):
        try:
            import inspect as _inspect
            _params = _inspect.signature(decide).parameters
        except (TypeError, ValueError):
            _params = {}
        _extra = {}
        if "preview" in _params:
            _extra["preview"] = dict(_pv)
        if "choices" in _params:
            _extra["choices"] = choices
        if "gate_id" in _params:
            _extra["gate_id"] = gate_id
        if "args" in _params:
            _extra["args"] = dict(args or {})
        if "question" in _params:
            _extra["question"] = str(question or "")
        # Where the question belongs, for a responder that routes it (a UI per chat, per
        # account): the chat, the account, and a copy of the gate_required event, so the
        # responder can show the very dialog the sink announced without being able to change
        # what the sink's consumers hold.
        if "session_id" in _params:
            _extra["session_id"] = session_id
        if "user_scope_id" in _params:
            _extra["user_scope_id"] = user_scope_id
        if "event" in _params:
            import copy as _copy
            _extra["event"] = _copy.deepcopy(event)
        try:
            choice = decide(tool_name, reason, **_extra)
        except Exception as exc:
            # A broken responder is no answer, and no answer is a refusal: the call is
            # cancelled and the run continues, as the contract promises. The model reads the
            # usual cancel; the log says it was the responder, so its author can find it.
            import logging as _logging
            _logging.getLogger(__name__).warning(
                "The confirmation responder raised %s for '%s'; the call counts as cancelled.",
                type(exc).__name__, tool_name, exc_info=True)
            choice = "cancel"
    if not offer_standing and choice in ("allow_chat", "allow_always"):
        choice = "allow_once"       # never widen: this question offered no standing answer
    if choice == "allow_once":
        # This call and nothing else: remembering it anywhere would silently widen a single
        # approval into a standing one.
        emit_event(emit, {"type": "gate_decision", "gate_id": gate_id, "tool": tool_name,
                          "decision": "allow_once"})
        return None
    if choice == "allow_chat":
        _granted = grant_tool_for_chat(tool_name, user_scope_id, session_id)
        emit_event(emit, {"type": "gate_decision", "gate_id": gate_id, "tool": tool_name,
                          "decision": "allow_chat" if _granted else "allow_once"})
        return None
    if choice == "allow_always":
        # Both at once, as documented: the directory subtree AND the tool - the folder only
        # for a tool whose effect is in one. Outlives the process, per user - the only
        # persistent write on any dispatch path.
        remembered = True
        try:
            if trust_folder:
                mark_trusted_dir(trust_dir, user_scope_id)
            set_tool_policy(tool_name, "allow", user_scope_id)
        except OSError as exc:
            # The grants cannot be read or written now. The person said yes to this call, so it
            # runs; the event says what the answer came to, and the next call asks again.
            import logging as _logging
            _logging.getLogger(__name__).warning(
                "'Allow always' for '%s' could not be stored and counts for this call only: %s",
                tool_name, exc)
            remembered = False
        emit_event(emit, {"type": "gate_decision", "gate_id": gate_id, "tool": tool_name,
                          "decision": "allow_always" if remembered else "allow_once"})
        return None
    emit_event(emit, {"type": "gate_decision", "gate_id": gate_id, "tool": tool_name,
                          "decision": "cancel"})
    return f"[CANCELLED] Tool '{tool_name}' cancelled by user."


def session_stop_check(session_id: str | None):
    """A stop predicate for one session, or a never-stop one when there is no session.

    The Stop button is a per-session flag in the task queue; polling it DURING a call is what
    makes the button work at all, since a tool that has already started would otherwise run
    to completion. Fully defensive: if the queue cannot be reached the answer is "do not
    stop", because a false stop kills work the user did not cancel.
    """
    def _check() -> bool:
        try:
            if not session_id:
                return False
            from vaf.core.task_queue import TaskQueue
            return bool(TaskQueue().should_stop(session_id))
        except Exception:
            return False
    return _check


def current_session_stop_check():
    """session_stop_check for the session this call runs in (the IPC context: a chat turn,
    or a sub-agent child's VAF_SESSION_ID). The sandbox lanes ask for it at the start of a
    long run, so Stop ends the run inside the container instead of letting it reach its
    timeout."""
    try:
        from vaf.core.subagent_ipc import get_current_session_id
        return session_stop_check(get_current_session_id())
    except Exception:
        return lambda: False


def _shown_folder(folder) -> str:
    """A folder as the gate's events name it: one line, in which every character a reader
    cannot see (a control character, a line break, a hidden or direction-changing one, a byte
    that is no text) is a visible mark like in the argument preview, ``[U+000A]``. Nothing is
    dropped, and a name that spells such a mark itself has its bracket marked, so two folders
    never have the same text. Letters that look alike are shown as they are. The grant itself
    uses the folder."""
    import unicodedata
    from vaf.core.terminal_text import unseen
    text = str(folder)
    return "".join(
        f"[U+{ord(ch):04X}]" if unseen(ch) or unicodedata.category(ch) in ("Cc", "Cs")
        or text.startswith("[U+", at) else ch for at, ch in enumerate(text))


def clip_middle(text: str, limit: int, *, marker: str) -> str:
    """``text`` cut to ``limit`` characters by leaving out its MIDDLE.

    The end of a tool's output is where a build error, an exit code or the last line of a
    log lives, and a head-only cut threw exactly that away: host_bash appends its
    ``Exit <code>`` AFTER the output, so a long failing build read as a clean truncated one.
    Six tenths of the budget go to the start, the rest to the end. ``marker`` is placed
    between them and may use ``{total}`` and ``{left_out}`` (both in characters).
    """
    text = str(text)
    if limit <= 0 or len(text) <= limit:
        return text
    head = int(limit * 0.6)
    tail = limit - head
    note = marker.format(total=len(text), left_out=len(text) - head - tail)
    return f"{text[:head]}\n{note}\n{text[len(text) - tail:]}"


def abort_kind(result) -> str | None:
    """"stopped" or "timeout" when ``result`` is a bounded run's abort sentinel, else None:
    the call was abandoned before it finished, so its outcome is unknown."""
    from vaf.core.bounded_run import STOPPED_PREFIX, TIMEOUT_PREFIX
    text = str(result or "")
    if text.startswith(STOPPED_PREFIX):
        return "stopped"
    if text.startswith(TIMEOUT_PREFIX):
        return "timeout"
    return None


# What the funnel itself answers when it did not run a call or the call raised: the
# argument check and a tool that raised ("Tool Error:"), the policy and authorizer stages
# ("Security Error:"), and the confirmation gate, unconfirmed ("[ERROR] Tool '<name>'
# requires confirmation") or declined ("[CANCELLED] Tool '<name>' cancelled by user.").
# The last two are anchored with the quoted tool name, so a document that opens with a
# bare "[ERROR]" is not taken for one. A tool that declares its own failure openers is
# still judged failed on these.
FUNNEL_FAILURE_OPENERS = ("Tool Error:", "Security Error:", "[ERROR] Tool '", "[CANCELLED] Tool '")


def tool_call_failed(tool: Any, result: Any, *, content_carrying: bool | None = None) -> bool:
    """Whether one tool call did not do its work, judged from its answer.

    - An aborted call (``abort_kind``) failed: its outcome is unknown, so it is never booked
      as done.
    - A tool that declares ``failure_openers`` (``BaseTool``) failed exactly when the answer
      opens with one of them or with the funnel's own ``FUNNEL_FAILURE_OPENERS``. Such a
      tool's answer is content whose first word may be anything (a file that starts with
      "Failed"), so the shared classifier's wide openers are not asked.
    - Otherwise the shared classifier (``vaf.core.context.tool_result_is_error``) decides,
      content-carrying as the caller says, or as the tool declares through
      ``result_is_deliverable`` when the caller passes None.

    Every loop that books a call as done asks this one rule: the coding loop
    (``_loop_call_failed``) and the workflow engine's step outcome.

    NAMED BOUNDARY: internal, not on the facade. No embedder contract asks for it; a loop of
    your own around ``ToolCaller`` reads ``ToolCallOutcome.dispatched`` and its own answers,
    and the declaration it reads (``failure_openers``) is on ``BaseTool``.
    """
    text = str(result or "")
    if abort_kind(text) is not None:
        return True
    openers = getattr(tool, "failure_openers", None) or ()
    # A bare string is one opener, never a tuple of its characters (which would fail
    # nearly every answer).
    openers = (openers,) if isinstance(openers, str) else tuple(openers)
    if openers:
        return text.startswith(openers + FUNNEL_FAILURE_OPENERS)
    from vaf.core.context import tool_result_is_error
    carrying = (bool(getattr(tool, "result_is_deliverable", False))
                if content_carrying is None else bool(content_carrying))
    return tool_result_is_error(text, content_carrying=carrying)


def run_tool_bounded(tool: Any, args: dict, *, tool_name: str,
                     timeout_for=None, self_supervised=None, stop_check=None,
                     poll: float | None = None):
    """Run one tool call, bounded in wall-clock time unless the tool supervises itself.

    The TOOL declares both answers (``BaseTool.budget_seconds`` / ``timeout_seconds`` and
    ``BaseTool.self_supervised``); a caller can override each, and each override is an
    argument rather than a second copy of this function:

    - ``timeout_for(name) -> seconds``: the caller's own budget, replacing the tool's. A
      caller that wants to ADJUST the tool's budget rather than replace it accepts a
      ``default`` keyword and receives the tool's own budget for this call: the workflow
      engine raises a floor for heavy sub-agent steps that way (the generic cap once killed
      a healthy coder mid-loop at minute five), and every other step keeps the tool's own.
    - ``self_supervised``: the caller's own set of names that must NOT be wrapped. The engine
      passes the declared ones minus ``browser_agent`` - a workflow must not stall forever on
      one browsing step, even though a standalone call may.
    - ``stop_check``: how this caller learns the user pressed Stop. The chat lane polls the
      task queue by session; the workflow engine is handed a callback from outside.

    Returns whatever the tool returns, or one of the abort sentinels from
    ``vaf/core/bounded_run.py`` on timeout or stop.
    """
    from vaf.core.bounded_run import is_self_supervised, run_bounded, tool_budget_seconds
    supervised = (tool_name in self_supervised) if self_supervised is not None \
        else is_self_supervised(tool)
    if supervised:
        return tool.run(**args)

    if poll is None:
        from vaf.core.config import Config
        poll = float(Config.get("tool_stop_poll_seconds", 0.5))
    own_budget = tool_budget_seconds(tool, args)
    if timeout_for is None:
        timeout = own_budget
    else:
        try:
            import inspect as _inspect
            _adjusts = "default" in _inspect.signature(timeout_for).parameters
        except (TypeError, ValueError):
            _adjusts = False
        timeout = timeout_for(tool_name, default=own_budget) if _adjusts else timeout_for(tool_name)
    return run_bounded(
        lambda: tool.run(**args),
        timeout=timeout,
        stop_check=stop_check,
        poll=poll,
        label=tool_name,
    )


class ToolCallHooks:
    """Where a caller's own machinery interleaves with the shared pipeline.

    Four points, and each is a MEASURED position rather than an extension point invented on
    spec. They exist because the chat lane genuinely has stages in the middle of the pipeline,
    and moving any of them to the edge changes an event order, a precedence or a side effect
    that something already depends on. A caller with no such stages passes ``ToolCallHooks()``
    and gets the bare pipeline.

    - ``after_policy(name, tool, args) -> str | None`` - the chat gates (plan, note firewall,
      proactive reply, ask-first). Returning a string ends the call with it. Runs AFTER the
      hard policy block, never before: a blocked tool must not reach a soft gate.
    - ``before_dispatch(name, tool_args) -> str | None`` - may mutate ``tool_args`` (the chat
      lane's session plumbing) and may refuse (its duplicate sub-agent guard). Runs after
      identity assignment, so what it adds is not validated against the tool's schema.
    - ``after_dispatch(name, tool_args, result) -> str`` - may replace the result. The chat
      lane runs its python_exec fallback here, which emits its own event pair.
    - ``after_emit(name, result) -> None`` - only on paths that actually dispatched. The chat
      lane records router recency here, and deliberately NOT for a blocked or refused call.
      It receives the UNTRUNCATED result, because its debug log summarises what the tool
      really produced rather than what the model will be shown.
    """

    __slots__ = ("after_policy", "before_dispatch", "after_dispatch", "after_emit")

    def __init__(self, after_policy=None, before_dispatch=None, after_dispatch=None,
                 after_emit=None):
        self.after_policy = after_policy
        self.before_dispatch = before_dispatch
        self.after_dispatch = after_dispatch
        self.after_emit = after_emit


@dataclass(frozen=True)
class ToolCallOutcome:
    """What one call through the pipeline came to: the answer, and whether the tool started.

    - ``result`` - exactly what ``ToolCaller.execute`` returns for the call (truncated, or
      whole for a tool that declared ``result_is_deliverable``).
    - ``dispatched`` - True exactly when this call emitted ``tool_start``. False means it was
      refused before the tool could do anything: arguments that are not a JSON object, a
      revoked account, a name outside the allowed set, a hard policy block, the account
      allowlist, the authorizer's ``deny()``, an ``after_policy`` hook's string, or the
      confirmation gate (refused or cancelled).

    The flag exists because the answer's text cannot carry it. A refusal reads
    ``Security Error: ...``, ``Tool Error: ...``, ``[ERROR] ...``, ``[CANCELLED] ...`` or
    whatever a hook returned, and a tool of anyone's may answer with the same words. A caller
    that has to know whether the tool could have done anything - one that learns from a
    failure, or counts tool use - reads this instead of a prefix.

    - ``advised_tools`` - the tools this call's answer tells the model to use next, as the
      tool (or the funnel itself) declared them with ``advise_tools``, and only those this
      caller may run (``ToolCaller._offerable``). Empty for most calls. A loop that narrows
      the tools it offers adds these to its next request, so a refusal that says "call X
      instead" is not answered by a model that cannot call X.
    """

    result: Any
    dispatched: bool
    advised_tools: tuple = ()


class ToolRequest:
    """One tool call, put to an authorizer before anything happens.

    The split down the middle of this object is the whole point. Everything about WHO is
    calling comes from the caller's own context and can be relied on; ``args`` is whatever a
    model produced and can be anything at all. An authorizer that reads an identity out of
    ``args`` has been handed the attacker's own answer, so the identity is never in there.

    It is a SNAPSHOT: ``args`` is a plain-JSON copy taken before dispatch, so an authorizer
    cannot change what the tool receives. Deciding is not the same as editing, and a hook that
    could quietly rewrite a call would be a far larger surface than one that answers yes or no.
    (Non-JSON values such as paths appear as strings; that is enough to inspect them.)

    THREE METHODS, NOT A RETURN VALUE. A callback that forgot to return would otherwise mean
    "None", and None has to mean something. Here it means "no opinion" - the call proceeds
    exactly as it would have without an authorizer at all. Forgetting is therefore the status
    quo rather than a silent approval.

    - ``deny(reason)`` - refuse. The caller gets ``Security Error: <reason>`` and nothing runs.
    - ``ask(reason)`` - force the confirmation gate, even where a standing grant (a trusted
      directory, a policy of "allow") would normally skip it silently. With nobody to ask, the
      call is refused rather than run.
    - ``allow()`` - skip the confirmation gate for THIS call only. Nothing is written to
      ``trust.json``, so it never widens into a standing grant, and it cannot defeat a hard
      policy block: those are decided before an authorizer is consulted at all.

    Say two of them and the more restrictive one wins (deny over ask over allow), so the order
    of the calls cannot change the outcome.
    """

    __slots__ = ("tool_name", "args", "user_scope_id", "username", "user_role", "source",
                 "session_id", "permission_level", "side_effect_class", "admin_only",
                 "channel_restrictions", "_decision", "_reason")

    _RANK = {"allow": 1, "ask": 2, "deny": 3}

    def __init__(self, *, tool_name, tool, args, user_scope_id, username, user_role,
                 source, session_id):
        self.tool_name = tool_name
        self.args = make_json_serializable(args) if args else {}
        self.user_scope_id = user_scope_id
        self.username = username
        self.user_role = user_role
        self.source = source
        self.session_id = session_id
        self.permission_level = getattr(tool, "permission_level", None)
        self.side_effect_class = getattr(tool, "side_effect_class", None)
        self.admin_only = bool(getattr(tool, "admin_only", False))
        self.channel_restrictions = tuple(getattr(tool, "channel_restrictions", ()) or ())
        self._decision = None
        self._reason = ""

    def _record(self, kind: str, reason: str) -> None:
        if self._decision is not None and self._RANK[self._decision] >= self._RANK[kind]:
            return
        self._decision = kind
        self._reason = str(reason or "")

    def deny(self, reason: str = "refused by the application") -> None:
        self._record("deny", reason)

    def ask(self, reason: str = "the application asked for confirmation") -> None:
        self._record("ask", reason)

    def allow(self) -> None:
        self._record("allow", "")

    @property
    def decision(self) -> str | None:
        """``"deny"`` / ``"ask"`` / ``"allow"``, or None for no opinion."""
        return self._decision

    @property
    def reason(self) -> str:
        return self._reason


# The application's authorizer for the call now being dispatched, for a tool that runs tools
# of its own IN THIS PROCESS (the coder, when it runs inline). The chat lane sets it around
# its dispatch (Agent.execute_tool); a context variable, because the bounded run copies the
# caller's context into the thread that runs the tool. A tool in a process of its own cannot
# receive a callable - there only the answers that are data reach it.
import contextvars as _contextvars
from contextlib import contextmanager as _contextmanager

_authorizer_ctx = _contextvars.ContextVar("vaf_tool_authorizer", default=None)


@_contextmanager
def authorizer_scope(authorize):
    """The authorizer every tool dispatched inside consults for its own inner calls."""
    token = _authorizer_ctx.set(authorize if callable(authorize) else None)
    try:
        yield
    finally:
        _authorizer_ctx.reset(token)


def current_authorizer():
    return _authorizer_ctx.get()


# The tools the answer of the call now running advises, for `advise_tools`. A context
# variable for the same reason as the authorizer above: the bounded run copies the caller's
# context into the worker thread, so a tool's run() sees the scope of the call that started it.
_advice_ctx = _contextvars.ContextVar("vaf_tool_advice", default=None)


class _AdviceScope:
    """What one ``ToolCaller.call`` was advised, while it runs. Closed when the call returns:
    a worker the call abandoned (timeout, Stop) may still be running, and what it advises
    afterwards belongs to no answer."""

    __slots__ = ("caller", "names", "closed", "_lock")

    def __init__(self, caller):
        import threading
        self.caller = caller
        self.names: list = []
        self.closed = False
        self._lock = threading.Lock()

    def add(self, names) -> bool:
        """Record the names; False when the call has returned already (nothing is kept)."""
        with self._lock:
            if self.closed:
                return False
            for name in names:
                if name not in self.names:
                    self.names.append(name)
            return True

    def close(self) -> tuple:
        with self._lock:
            self.closed = True
            return tuple(self.names)


def advise_tools(*names: str):
    """Tell the model of this turn which tool to call next: the tools a refusal or an answer
    points at, handed over instead of only named.

    Called from code that runs inside a ``ToolCaller.call``: a tool's ``run()``, a hook, or
    the funnel itself (the unknown-tool correction). The names are recorded for the running
    call and arrive in ``ToolCallOutcome.advised_tools``; the chat lane adds them to the
    turn's tool set for the rest of the turn, so the next request carries their schemas.

    Returns the names THIS caller may use, deduplicated, in the order given, so a producer
    can word its answer for what will really be there. Returns None when no call is open in
    this context (a direct ``tool.run()``, a command a person runs): nothing is recorded, and
    the producer keeps the wording it would use without advice. Returns () when the call it
    belongs to has returned already (a worker the call abandoned): nothing reaches a model.

    What filters a name is the funnel's own stages, asked without arguments
    (``ToolCaller._offerable``): registered, the account not revoked, inside the caller's
    allowed set, not blocked by the policy (``admin_only``, the channel rule), allowed by the
    account allowlist (including ``account_opt_in``). Advice never widens what a caller may
    start, and it decides nothing about the call itself: a tool behind the confirmation gate
    is still asked for, per call, and an authorizer still sees it.

    NAMED BOUNDARIES:
    - Only a call through ``ToolCaller.call`` carries advice. Text the chat loop writes
      outside the funnel (loop protection, malformed tool arguments) names no tool the turn
      does not already pin.
    - Text in a result never advises: only code calls this, so a fetched page or a mail that
      says "call host_bash" puts nothing into the turn.
    - A nested call (a workflow step inside a tool) opens its own scope and keeps its advice
      to itself: that answer goes to the engine, not to the model of the turn.
    - The confirmation gate and an authorizer's verdict are not predicted; both depend on the
      call's arguments and on standing grants.
    """
    scope = _advice_ctx.get()
    if scope is None:
        return None
    accepted: list = []
    for raw in names:
        name = str(raw or "").strip() if isinstance(raw, str) else ""
        if not name or name in accepted:
            continue
        if scope.caller._offerable(name):
            accepted.append(name)
    return tuple(accepted) if scope.add(accepted) else ()


def consult_authorizer(authorize, request: "ToolRequest") -> "ToolRequest":
    """Run an embedder's authorizer over one request. FAIL-CLOSED on any exception.

    Deliberately the opposite polarity from the event sink, which swallows failures: a broken
    OBSERVER must not fail a run it only watches, while a broken GUARD must not degrade into
    "allowed". A crash here is indistinguishable from a guard that never ran, and a guard that
    never ran is exactly the state an attacker wants.
    """
    if not callable(authorize):
        return request
    try:
        authorize(request)
    except Exception as exc:                                      # noqa: BLE001
        request._decision = "deny"
        request._reason = f"the authorizer raised and was treated as a refusal: {exc}"
    return request


# ── the account allowlist resolver ───────────────────────────────────────────
#
# Process-wide, like the auth backend it fronts: one per process, registered by the
# application at startup (VAF's own harness registers in vaf/main.py, which every product
# process imports; an embedder that registers nothing gets "unrestricted", the library
# default). A module global with local capture is enough - the same shape as the reply
# callbacks in telegram_reply.py - because the value changes at startup and is only read
# afterwards.
_account_allowlist_resolver = None

# What a refused person can do about a resolver that raised. Both gates say it: the tool
# funnel here and the workflow engine's start gate.
PERMISSIONS_UNREADABLE_HINT = (
    "What this account may use could not be read just now. Try again in a moment; if it keeps "
    "happening, an administrator has to look at it.")


def set_account_allowlist_resolver(resolver) -> None:
    """Register the application's answer to "which tools may this ACCOUNT use?".

    ``resolver(user_scope_id: str) -> None | iterable of tool names``

    This is the fourth question the funnel asks before a tool runs, and the only one
    answered from the ACCOUNT rather than from the tool's own declarations. It is
    consulted after the hard policy block and BEFORE the authorizer, so an account-level
    ban cannot be lifted by an authorizer's ``allow()``.

    Contract, each choice against its failure mode:

    - ``None`` from the resolver means unrestricted. Any other answer is normalized to a
      frozenset of names; an EMPTY answer allows nothing.
    - No resolver registered means unrestricted - a bare library embedder has not opted
      into account policy and must not be locked out by a default.
    - Callers with no scope and admin identities are exempt in the funnel and never reach
      the resolver: it only answers "which list for this scope", never "who is exempt".
    - A RAISING resolver is a refusal (the authorizer's polarity, not the event sink's):
      a broken guard must not quietly become no guard. VAF's product resolver raises when
      its auth DB cannot be asked, so a limit an admin set holds during an outage. A
      resolver that must fail open catches its own errors and returns ``None``.
    - Consulted per call, not cached here: revocation latency is the resolver's own
      business, so cache inside it if lookups are expensive.

    Process-wide; the last registration wins and ``None`` deregisters. The answer also
    crosses into the coder child process as data (``VAF_ALLOWED_TOOLS``, tool names only),
    because a callable cannot cross a process boundary. See docs/EMBEDDING.md.
    """
    global _account_allowlist_resolver
    _account_allowlist_resolver = resolver


def get_account_allowlist_resolver():
    """The currently registered resolver, or None. For wiring checks and the coder."""
    return _account_allowlist_resolver


# ── the account directory resolver ───────────────────────────────────────────
#
# The allowlist resolver answers "what may THIS account do"; this one answers "which
# accounts are there at all", by NAME. It exists for one measured reason: inviting a
# person into a room by their user name ("invite bob") needs the tenant behind the
# name, and the picker that offers the names needs the list - and both were about to
# be answered by the framework reaching into the harness's auth database, in
# vaf/core/config.py and in the room commands, which is exactly the import the
# allowlist resolver was built to delete. Same topology: one per process, registered
# by the application at startup, and an embedder that registers nothing has no
# directory - names then resolve to nobody, which is the safe answer for a door.
_account_directory_resolver = None


def set_account_directory_resolver(resolver) -> None:
    """Register the application's answer to "which accounts exist here, by name?".

    ``resolver() -> iterable of {"username": str, "user_scope_id": str, "active": bool,
    "role": str}`` - ``role`` optional; it is how a lane that has only a scope (a bridge
    routing a paired sender) learns whether the account behind it is an admin
    (``config.is_admin_account``). Without it every account but the owner's is read as an
    ordinary user, which is the restrictive answer.

    A LOOKUP, not a guard, so its polarity differs from the allowlist resolver's: a
    raising resolver is read as an EMPTY directory rather than a refusal, because what
    is built on it either finds somebody (to invite, or the account a messenger number is
    registered for), where "nobody found" is already the safe outcome, or asks whether an
    account still stands, where "nobody known" keeps the open default. The resolver
    returns names as stored; the callers match the exact name first and a casefolded one
    only when exactly one account has it (``config.account_for_username``). Never cached
    here - a directory that changes when an account is created should show the account
    on the next look, and a resolver that finds lookups expensive caches inside itself.
    The one exception is a call that reads it for many tasks at once (an automation
    listing names the account behind every task): inside ``account_directory_once()``
    the first read is shared, and that block never outlives the one call that opened it.

    Process-wide; the last registration wins and ``None`` deregisters. See
    docs/EMBEDDING.md.
    """
    global _account_directory_resolver
    _account_directory_resolver = resolver


def get_account_directory_resolver():
    """The currently registered resolver, or None. For wiring checks."""
    return _account_directory_resolver


# One directory read shared by everything one call asks it. An automation listing names the
# account behind every task to read that account's time zone, several times per task (the
# sort, the next run on the wire, today's status line): measured, a listing of six tenant
# tasks read the directory 18 times, and against an unreachable store each read was a
# refused connect (about two seconds each on Windows). A context variable, so two threads
# or two WebSocket connections never share a read.
class _DirectoryOnce:
    __slots__ = ("rows", "index")

    def __init__(self) -> None:
        self.rows = None
        self.index = None


class AccountDirectoryIndex:
    """Internal: one directory read, looked up by scope and by name without a scan.

    ``rows`` in the resolver's order; ``by_scope`` keyed on the scope lower-cased (the UUID
    column compares without case) and ``by_name`` on the name casefolded, each to the rows
    that carry it, in the same order; ``first_by_name`` gives the first row under each exact
    name; ``scopes_by_key`` maps a name's ``path_jail.portable_name_key`` (NFC, casefolded,
    NFC again: one folder on Windows and macOS) to the distinct scopes, lower-cased, that
    carry it, so a twin check is one lookup however many rows share the name. Everything
    is read-only, so a caller cannot change what the next lookup in the same block sees.
    Built once per block: a listing asks it once per task, and a scan of the whole
    directory per lookup made a listing quadratic (measured: 10,000 accounts and 3,000
    lookups, 4.6 s).
    """

    __slots__ = ("rows", "by_scope", "by_name", "first_by_name", "scopes_by_key")

    def __init__(self, rows) -> None:
        from types import MappingProxyType

        from vaf.core.path_jail import portable_name_key
        frozen = tuple(MappingProxyType(dict(row)) for row in rows)
        by_scope: dict = {}
        by_name: dict = {}
        scopes_by_key: dict = {}
        for row in frozen:
            by_scope.setdefault(row["user_scope_id"].lower(), []).append(row)
            by_name.setdefault(row["username"].casefold(), []).append(row)
            scopes_by_key.setdefault(portable_name_key(row["username"]), set()).add(
                row["user_scope_id"].lower())
        self.rows = frozen
        self.by_scope = MappingProxyType({k: tuple(v) for k, v in by_scope.items()})
        self.by_name = MappingProxyType({k: tuple(v) for k, v in by_name.items()})
        first: dict = {}
        for row in frozen:
            first.setdefault(row["username"], row)
        self.first_by_name = MappingProxyType(first)
        self.scopes_by_key = MappingProxyType({k: frozenset(v) for k, v in scopes_by_key.items()})


_directory_once_ctx = _contextvars.ContextVar("vaf_account_directory_once", default=None)


@_contextmanager
def account_directory_once():
    """Internal: inside this block ``resolve_account_directory()`` reads the resolver once.

    The first read is kept, an empty one included (nothing registered, a resolver that
    raised, a store that is down), and every later read in the block gets a copy of it,
    or the one index built from it (``account_directory_index``). A
    nested block shares the outer read. Outside any block every read asks the resolver,
    as before. For a call that walks many tasks, not for a cache across calls: an account
    created while the block runs is seen by the next call.
    """
    if _directory_once_ctx.get() is not None:
        yield
        return
    token = _directory_once_ctx.set(_DirectoryOnce())
    try:
        yield
    finally:
        _directory_once_ctx.reset(token)


def resolve_account_directory() -> list:
    """Internal: every account the registered resolver names, normalized.

    ``[{"username", "user_scope_id", "active", "role"}]``, empty when nothing is registered or
    the resolver raised. Rows without a name or a scope are dropped: a row that cannot
    be addressed cannot be invited, and one that cannot be scoped cannot be admitted.
    """
    held = _directory_once_ctx.get()
    if held is not None and held.rows is not None:
        return [dict(row) for row in held.rows]
    out = _read_account_directory()
    if held is not None:
        held.rows = tuple(dict(row) for row in out)
    return out


def has_account_directory() -> bool:
    """Internal: whether an account directory is registered at all. An empty
    ``resolve_account_directory()`` means "no accounts here" only when none is."""
    return _account_directory_resolver is not None


def account_directory_index() -> AccountDirectoryIndex:
    """Internal: the directory indexed by scope and by name (`AccountDirectoryIndex`).
    Inside an ``account_directory_once()`` block the index is built once from the block's
    one read; outside it every call reads the resolver and builds a fresh one."""
    held = _directory_once_ctx.get()
    if held is not None and held.index is not None:
        return held.index
    index = AccountDirectoryIndex(resolve_account_directory())
    if held is not None:
        held.index = index
    return index


class AccountDirectoryUnread(RuntimeError):
    """Internal: the account directory could not be read, which is not the same as empty."""


class UnreadAccounts(list):
    """Internal: what a resolver answers that could not read its store and does not raise. An
    empty list for everybody, and no answer for who asks `_read_account_directory` strictly."""


def _read_account_directory(strict: bool = False) -> list:
    """``strict``: raise `AccountDirectoryUnread` where the accounts could not be read."""
    fn = _account_directory_resolver          # local capture: a mid-call detach is safe
    if fn is None:
        return []
    try:
        rows = fn()
        if strict and isinstance(rows, UnreadAccounts):
            raise AccountDirectoryUnread("the account store cannot be read")
    except Exception as e:                                        # noqa: BLE001
        if strict:
            raise AccountDirectoryUnread("the account directory cannot be read") from e
        return []
    out = []
    for row in rows or []:
        try:
            name = str(row.get("username") or "").strip()
            scope = str(row.get("user_scope_id") or "").strip()
        except AttributeError:
            continue
        if not name or not scope:
            continue
        out.append({"username": name, "user_scope_id": scope,
                    "active": bool(row.get("active", True)),
                    "role": str(row.get("role") or "").strip()})
    return out


def resolve_account_allowlist(user_scope_id: str):
    """Internal: the registered resolver's answer for one scope, normalized.

    None when no resolver is registered or the resolver answers None (both mean
    unrestricted); otherwise a frozenset of names, possibly empty (nothing allowed).
    A raising resolver raises through - the callers own the fail-closed handling.
    """
    fn = _account_allowlist_resolver          # local capture: a mid-call detach is safe
    if fn is None:
        return None
    answer = fn(user_scope_id)
    if answer is None:
        return None
    return frozenset(str(t) for t in answer if str(t).strip())


def account_allows_tool(tool_name: str, user_scope_id: str | None,
                        user_role: str | None = None, *, tool=None) -> bool:
    """Would the account allowlist let this caller run this tool?

    The same question the dispatcher asks before every call, asked WITHOUT making
    a call - so a surface that LISTS tools can hide what the account may not run,
    instead of offering it and letting the refusal arrive after the click.

    It exists because the answer is not just the resolver: the exemptions are part
    of it. A caller with no scope is the machine owner or an in-process lane, and
    an admin is never restricted; a lister that reproduced the resolver but forgot
    those two would quietly strip an admin's tools. That is a security decision, so
    it gets one home rather than a copy per surface - ``account_refusal`` below, the
    funnel's question, is a caller of this, not a second implementation.

    Raises whatever the registered resolver raises: a guard that crashed must not
    silently become no guard, and each caller decides what its own fail-closed
    looks like (the dispatcher refuses the call; a lister may drop the entry).

    ``tool`` is the tool object when the caller has it: a tool that declares
    ``account_opt_in`` is allowed for a regular account only when its list NAMES it,
    because a missing or empty list means "everything" for every other tool. Without
    ``tool`` the answer is the plain list rule.
    """
    if not user_scope_id:
        return True
    if policy_admin_flag(user_role, user_scope_id):
        return True
    return allowlist_permits(tool_name, resolve_account_allowlist(user_scope_id), tool=tool)


def account_refusal(tool_name: str, user_scope_id: str | None,
                    user_role: str | None = None, *, tool=None) -> str:
    """The account-level tool allowlist, as a refusal reason or "".

    The funnel asks it before every call. A lane that starts a tool beside the funnel (a
    workflow step whose sub-agent runs in a process of its own, a draft a person sends) asks
    it here, with the same answer in the same words.

    Admins are exempt by the same rule as every other gate; a caller with no scope is
    the machine owner or a direct in-process lane, and both are unrestricted - the list
    exists to constrain AUTHENTICATED tenants, and only they carry a scope. The list
    itself comes from the registered resolver (set_account_allowlist_resolver above);
    a RAISING resolver refuses, because a registered guard that crashed must not
    quietly become no guard. VAF's own resolver raises when its backend cannot be asked;
    the owner and the admins are exempt before it, so an outage never stops them.
    """
    try:
        if account_allows_tool(tool_name, user_scope_id, user_role, tool=tool):
            return ""
    except Exception:
        return (f"The account allowlist resolver failed, so '{tool_name}' is refused. "
                f"{PERMISSIONS_UNREADABLE_HINT}")
    return (f"The tool '{tool_name}' is not enabled for your account. "
            f"An administrator can enable it in user management.")


def allowlist_permits(tool_name: str, allowed, *, tool=None) -> bool:
    """The list rule alone, for an answer already resolved (``allowed`` None = no list).

    ``account_allows_tool`` asks it after the exemptions; a lane that carries the answer as
    data across a process boundary (the coder's ``VAF_ALLOWED_TOOLS``) asks it with the same
    exemptions of its own, so the opt-in rule has one home. Not on the facade: an embedder's
    in-process lane asks ``account_allows_tool``.
    """
    if getattr(tool, "account_opt_in", False):
        # Only a list that NAMES it: "no list" means everything for the other tools.
        return allowed is not None and tool_name in allowed
    return allowed is None or tool_name in allowed


def caller_allowlist(user_scope_id: str | None, user_role: str | None = None):
    """The account allowlist of this caller, on whichever side of the coder's process
    boundary this runs. None = unrestricted.

    In the coder's child process the parent has already resolved it and put it into
    ``VAF_ALLOWED_TOOLS`` (tool names only; absent = unrestricted), because no resolver is
    registered there; in any other process it comes from the registered resolver, after
    the same exemptions as ``account_allows_tool``. A raising resolver raises through: the
    caller owns its fail-closed answer."""
    import os
    env = os.environ.get("VAF_ALLOWED_TOOLS")
    if env is not None:
        return frozenset(x for x in env.split(",") if x)
    if not user_scope_id or policy_admin_flag(user_role, user_scope_id):
        return None
    return resolve_account_allowlist(user_scope_id)


def caller_allows_tool(tool_name: str, user_scope_id: str | None,
                       user_role: str | None = None, *, tool=None) -> bool:
    """``account_allows_tool`` for a check a TOOL makes about another tool it is about to
    reach on the caller's behalf, wherever it runs: in the coder's child the answer is the
    one that crossed as data (``caller_allowlist``). A caller without a scope and an admin
    are exempt, as everywhere. Raises what the resolver raises."""
    if not user_scope_id or policy_admin_flag(user_role, user_scope_id):
        return True
    return allowlist_permits(tool_name, caller_allowlist(user_scope_id, user_role), tool=tool)


# The WORKFLOW twin of the tool allowlist: which saved workflow TEMPLATES may this
# account start. Same registration shape, same contract, separate slot - a workflow id
# is not a tool name, and mixing the two answer spaces in one resolver would make every
# collision silent. Consulted by the workflow engine's start gate, ONCE per run at its
# convergence point, instead of at each of the seven places a workflow can be started.
# Deliberately NOT on the facade: workflows are not a documented embedding surface; the
# export is one lazy __getattr__ branch the day they become one.
_workflow_allowlist_resolver = None


def set_workflow_allowlist_resolver(resolver) -> None:
    """Register the application's answer to "which saved workflows may this ACCOUNT start?".

    ``resolver(user_scope_id: str) -> None | iterable of workflow template ids``

    Contract identical to ``set_account_allowlist_resolver``: None or unregistered =
    unrestricted; any other answer is normalized to a frozenset and an EMPTY answer
    allows nothing; exemptions (no scope, admin identity) live at the consuming gate,
    never in the resolver; a RAISING resolver is a refusal at the gate; process-wide,
    last registration wins, ``None`` deregisters.
    """
    global _workflow_allowlist_resolver
    _workflow_allowlist_resolver = resolver


def get_workflow_allowlist_resolver():
    """The currently registered workflow resolver, or None. For wiring checks."""
    return _workflow_allowlist_resolver


def resolve_workflow_allowlist(user_scope_id: str):
    """Internal: the registered workflow resolver's answer, normalized like the tool one."""
    fn = _workflow_allowlist_resolver         # local capture: a mid-call detach is safe
    if fn is None:
        return None
    answer = fn(user_scope_id)
    if answer is None:
        return None
    return frozenset(str(t) for t in answer if str(t).strip())


# The PRESENTATION sibling of the two policy slots above: what is this user's agent
# CALLED. Not policy - nothing is allowed or refused by it - but the same direction
# problem: the persona lives in the application's user store, and framework code
# (the room tools introducing the agent to other agents) must not import the auth
# layer to ask (the shrink-only baseline in tests/test_framework_auth_layering.py is
# the ledger of exactly that debt). Deliberately NOT on the facade yet, like the
# workflow twin: one internal consumer; the export is one lazy __getattr__ branch
# the day an embedder needs to register its own.
_agent_persona_resolver = None


def set_agent_persona_resolver(resolver) -> None:
    """Register the application's answer to "what is this user's agent called?".

    ``resolver(username: str) -> str | None`` - the agent's persona/display name,
    or None/"" when the user has none. Process-wide; the last registration wins and
    ``None`` deregisters. Unregistered means "no name known" - consumers keep their
    own last resort, so a bare library embedder loses nothing by not registering.
    """
    global _agent_persona_resolver
    _agent_persona_resolver = resolver


def get_agent_persona_resolver():
    """The currently registered persona resolver, or None. For wiring checks."""
    return _agent_persona_resolver


def resolve_agent_display_name(username) -> str:
    """Internal: the registered resolver's answer for one username, or "".

    "" when no resolver is registered, the username is empty, or the resolver
    answers nothing. A raising resolver raises through - the caller owns the
    fallback, because only it knows what a missing name should look like there.
    """
    fn = _agent_persona_resolver              # local capture: a mid-call detach is safe
    if fn is None or not username:
        return ""
    return str(fn(str(username)) or "").strip()


def _sole_value(args, parameter: str, owner, tools) -> str | None:
    """The one argument value as JSON text when the call carried exactly one, else None. Also
    None when the value is a credential or holds one, by the name it came under, by the
    ``parameter`` of the ``owner`` tool it would go to, or by a tool in ``tools`` it names: the
    answer it is meant for is stored and shown."""
    if not isinstance(args, dict) or len(args) != 1:
        return None
    try:
        from vaf.core.arg_preview import mask_secret_args, redact, secret_names
        ((key, value),) = make_json_serializable(args).items()
        for call in ({key: value}, {parameter: value}):
            if mask_secret_args(call, secret_names(owner), tools=tools) != call:
                return None
        text = json.dumps(value, ensure_ascii=False)
        return None if redact(text)[1] else text
    except Exception:
        return None


def unknown_tool_hint(name, tools, args=None, *, limit: int = 3) -> str:
    """The correction that follows ``Error: Unknown tool '<name>'``, or "" when there is none.

    A bare refusal leaves the model to guess again, and the next guess is the expensive
    one. In the live incident behind this, a model called ``mark_task_done`` as a tool (it
    is a PARAMETER of ``update_working_memory``), was told only that no such tool exists,
    and took the other way out its previous tool result had offered: it confirmed a full
    wipe of its task list instead of marking two finished steps done. Three shapes of
    mistake get three answers, tried in this order:

    1. the name is a parameter of a registered tool - name the owner and spell out the
       exact call, with the value the model already passed when it passed exactly one that is
       no credential (``call update_working_memory(mark_task_done=0) instead``); several owners are
       listed, capped at ``limit``;
    2. the name is a near miss of a tool name (case-insensitive) - the closest names, each
       rendered with the same call signature ``search_tools`` gives a discovered tool;
    3. nothing is near - point at ``search_tools`` when the registry has it.

    Pure and fail-safe: it reads only ``tool.parameters`` and the registry's keys, and any
    exception inside answers "" so the refusal itself is never lost to its hint. The
    ``Error: Unknown tool`` prefix stays the contract (the event ``ok`` flag and the dispatch
    baseline pin it); the wording here is not.
    """
    return _unknown_tool_correction(name, tools, args, limit=limit)[0]


def _unknown_tool_correction(name, tools, args=None, *, limit: int = 3, keep=None):
    """``unknown_tool_hint``'s text and the tool names it tells the model to call: the
    parameter owners (up to ``limit``), the near-miss names, or ``search_tools``. The funnel
    advises those names (``advise_tools``); a planner that only words a refusal reads the
    text alone. ``("", ())`` when there is no correction.

    ``keep(name) -> bool`` drops a candidate BEFORE the text is worded: the funnel passes
    ``ToolCaller._offerable``, so the correction never names a tool this caller may not
    run (a near miss of ``host_bash`` for an account without the grant), which advice would
    refuse and the next request would not carry. Asked only for the names that would be
    named, never for the whole registry."""
    try:
        wanted = str(name or "").strip()
        if not wanted or not tools:
            return "", ()
        owners = []
        for tname, tool in tools.items():
            params = getattr(tool, "parameters", None)
            props = params.get("properties") if isinstance(params, dict) else None
            if isinstance(props, dict) and wanted in props:
                owners.append(str(tname))
        if keep is not None:
            owners = [o for o in owners if keep(o)]
        if owners:
            owners.sort()
            if len(owners) == 1:
                value = _sole_value(args, wanted, tools[owners[0]], tools)
                return (f"'{wanted}' is a parameter of {owners[0]}, not a tool: call "
                        f"{owners[0]}({wanted}={value if value is not None else '...'}) instead.",
                        (owners[0],))
            more = f" and {len(owners) - limit} more" if len(owners) > limit else ""
            return (f"'{wanted}' is a parameter of {', '.join(owners[:limit])}{more}, not a tool: "
                    f"call one of those with {wanted}=... instead.", tuple(owners[:limit]))
        by_lower: dict = {}
        for tname in tools:
            by_lower.setdefault(str(tname).lower(), str(tname))
        # Every name above the cutoff, best first, then the first `limit` the caller keeps:
        # the same answer as n=limit when nothing is dropped.
        close = difflib.get_close_matches(wanted.lower(), list(by_lower), n=len(by_lower),
                                          cutoff=0.6)
        if keep is not None:
            close = [key for key in close if keep(by_lower[key])]
        close = close[:limit]
        if close:
            from vaf.tools.base import format_tool_signature
            rendered = [format_tool_signature(tools[by_lower[key]]) or by_lower[key] for key in close]
            return ("Did you mean " + " or ".join(rendered) + "?",
                    tuple(by_lower[key] for key in close))
        if "search_tools" in tools and (keep is None or keep("search_tools")):
            return ('No registered tool has a similar name: call search_tools(query="...") '
                    "to find the right one.", ("search_tools",))
        return "", ()
    except Exception:
        return "", ()


def normalize_allowed_tools(names):
    """The allowed tool set as the funnel holds it: None, or a frozenset of names.

    ``None`` means no set (every registered tool, subject to the other stages). Any other
    iterable becomes a frozenset of its stripped, non-empty names; an EMPTY iterable allows
    nothing, the account allowlist's rule. A bare string is refused with TypeError: it is
    iterable, and ``"web_search"`` read as a set would be eleven one-letter names, a ceiling
    that silently allows nothing the caller meant.

    One home for the normalisation, because the same value reaches the funnel from two
    doors (``ToolCaller(allowed_tools=)`` and ``CoreAgent.set_allowed_tools``).
    """
    if names is None:
        return None
    if isinstance(names, (str, bytes)):
        raise TypeError("the allowed tools are an iterable of tool names, not one string: "
                        f"pass {{{names!r}}} for a set of one")
    return frozenset(s for s in (str(n).strip() for n in names) if s)


class ToolCaller:
    """Run a tool through the full pipeline, configured for one caller.

    VAF had five places that ran a tool and only one of them evaluated policy, honoured the
    confirmation gate or read a tool's identity declaration. This is the one path they share,
    so that "which door did the caller come through" stops being a security answer.

    What differs per caller are ARGUMENTS, not forks - that distinction is the whole design.
    Whether a human can answer a gate, which timeout budget applies, which tools supervise
    themselves, how Stop arrives, whose identity this is: all parameters. If a second caller
    ever needs a fork instead, the parameter list is wrong.

    A caller with no agent, no web server and no terminal gets the same pipeline as the
    product's chat loop. That is the point, and it is checked: this module imports neither.
    """

    def __init__(
        self,
        tools,
        *,
        # WHO is calling
        user_scope_id: str | None = None,
        username: str | None = None,
        user_role: str | None = None,
        source: str = "",
        session_id: str | None = None,
        # UNDER WHICH RULES
        interactive: bool = False,
        gate_enabled: bool = True,
        trust_dir=None,
        decide=None,
        on_gate_required=None,
        allowed_tools=None,
        channel_lift: bool = True,
        request_origin: str | None = None,
        holder_present: bool = False,
        # RUNTIME CONTROL
        timeout_for=None,
        self_supervised=None,
        stop_check=None,
        poll: float | None = None,
        max_result_chars: int | None = 2000,
        authorize=None,
        # PLUMBING
        on_event=None,
        hooks: "ToolCallHooks | None" = None,
        model_name: str | None = None,
        offer_check=None,
    ):
        self.tools = tools
        self.user_scope_id = user_scope_id
        self.username = username
        self.user_role = user_role
        self.source = source
        self.session_id = session_id
        self.interactive = interactive
        # Off means the gate stage is skipped SILENTLY - no event, no decision, no refusal.
        # Two callers need that and neither is served by "interactive": the Whare Wananga
        # trainer probes tools directly to learn their contracts, and a [CANCELLED] would
        # corrupt the probe rather than teach anything; the workflow lane has run gated tools
        # without asking since it existed, and taking that away is a separate decision.
        # Hard policy blocks are NOT affected - those are not a gate.
        self.gate_enabled = gate_enabled
        self.trust_dir = trust_dir
        self.decide = decide
        self.on_gate_required = on_gate_required
        # Which tools THIS caller may run at all, whoever it is: None for no set, else a
        # frozenset of names. A ceiling over identity rather than an answer from it - the
        # account allowlist below exempts admins and scope-less callers, so it cannot bound
        # an agent that answers a third party under its owner's identity; this does.
        self.allowed_tools = normalize_allowed_tools(allowed_tools)
        # False: the admin's `channel_tools_unrestricted` does not lift the channel
        # restrictions and confirmations for this caller (`evaluate_tool_policy`). For a lane
        # that runs text another agent wrote on a chat: the lift trusts a person typing there.
        self.channel_lift = bool(channel_lift)
        # Who wrote the turn's request when that was another agent: handed to a tool that
        # declares "request_origin" in identity_kwargs (`assign_declared_identity`).
        self.request_origin = str(request_origin) if request_origin else None
        # True: the account holder is present for this turn (they started it, or their own app
        # agent asked for it). On a chat whose far end is their own paired device
        # (`is_holder_device_session`, read from the registry here, never from this flag) a
        # tool kept off chats is then confirmed on every call instead of refused
        # (`evaluate_tool_policy`, section 1h). On any other chat it changes nothing.
        self.holder_present = bool(holder_present)
        self.timeout_for = timeout_for
        self.self_supervised = self_supervised
        self.stop_check = stop_check
        self.poll = poll
        self.max_result_chars = max_result_chars
        # The application's veto. In-process only: a callable cannot cross into a subprocess,
        # which is why the account allowlist's ANSWER travels as data (VAF_ALLOWED_TOOLS)
        # while its SOURCE is the process-wide resolver registered above.
        self.authorize = authorize
        self.on_event = on_event
        self.hooks = hooks or ToolCallHooks()
        self.model_name = model_name
        # Internal: one more say over what `advise_tools` may hand the model, beyond the
        # funnel's own stages - the chat lane passes what its model may see at all
        # (`Agent.visible_tools`, the editor's exclusions included). It narrows advice only;
        # a call itself never asks it.
        self.offer_check = offer_check

    # ── the pipeline ─────────────────────────────────────────────────────────

    def execute(self, name: str, args: dict | str | None = None) -> str:
        """Dispatch one tool call and return its answer: ``call(name, args).result``.

        Always returns a string; never raises for tool failures. The ordering contract is
        on ``call``, which is the same call with the "did the tool start" flag beside it.
        """
        return self.call(name, args).result

    def call(self, name: str, args: dict | str | None = None) -> "ToolCallOutcome":
        """Dispatch one tool call. Returns a ``ToolCallOutcome``; never raises for tool failures.

        ``dispatched`` is False for every exit before ``tool_start`` below and True for every
        exit after it, which is the line the event stream and ``after_emit`` already draw.

        ``args`` may be the JSON text the model sent, as it arrived: text that is not a JSON
        object is refused (`decode_arguments`) and nothing runs, where a loop's own
        ``json.loads`` with a ``{}`` fallback would run the tool without its arguments.
        A list of (name, value) pairs is read as the dict it makes before anything else sees
        it, so the log, the authorizer, the gate and the events get the names the tool gets;
        a value that makes no dict is refused like text that is no object.
        Arguments nested deeper than ``MAX_ARGUMENT_DEPTH``, in any of these forms, are
        refused the same way, so this call does not raise for them
        either; so are arguments the schema repair turned that deep, after ``tool_start``,
        like a schema error.

        The ORDER below is contract, not convenience, and three parts of it were only
        discovered by measuring (tests/test_dispatch_event_baseline.py):

        - a hard policy block, a name outside the allowed set and a refused gate emit
          NOTHING onto the EVENT STREAM and dispatch nothing, so a consumer never sees a
          blocked tool reported as run. The audit line written by ``_audit_log`` is the
          deliberate exception and runs first, for the reason given there;
        - a schema error is about THIS call while the duplicate-guard message is about
          another one already running, so the schema error wins;
        - the result is truncated LAST, after any hook has had its say, because
          ``search_tools`` caps itself just under this limit - and a tool that
          declared ``result_is_deliverable`` is not truncated at all, because its
          result is a hand-over artifact that is broken rather than shortened by
          a cut (the tool promises to keep itself bounded in return).

        The whole call runs inside its advice scope, so every refusal stage and every hook
        can advise a tool (``advise_tools``); what was advised and may be offered comes back
        in ``ToolCallOutcome.advised_tools``. A nested call opens a scope of its own, and the
        outer one is current again when it returns.
        """
        scope = _AdviceScope(self)
        token = _advice_ctx.set(scope)
        try:
            outcome = self._call(name, args)
        finally:
            _advice_ctx.reset(token)
            advised = scope.close()
        if advised:
            from dataclasses import replace
            return replace(outcome, advised_tools=advised)
        return outcome

    def _call(self, name: str, args) -> "ToolCallOutcome":
        """The pipeline of ``call``, in the order its docstring gives."""
        import time

        tool = self.tools.get(name)

        # A list of (name, value) pairs runs as the dict it makes, and it can come from
        # model-written code (the sandbox tool bridge forwards its `args` as they are). Read
        # here, before anything looks at it: the masking, the authorizer and the gate know an
        # argument by its name, and a list has none.
        if not isinstance(args, str):
            read = arguments_as_dict(args)
            args = args if read is None else read
        # A dict is asked too: it may be nested too deep for the recursive walks below, and an
        # embedder or the coder hands over a dict it decoded itself.
        args, malformed = decode_arguments(name, args)
        self._audit_log(name, args)
        if malformed:
            # Like a schema error, about THIS call and nothing else; unlike one, there are no
            # arguments to put to the gate or the authorizer, so it answers before them.
            return ToolCallOutcome(malformed, False)

        # An account whose access was taken away runs nothing more, BEFORE the policy and its
        # admin exemption: a turn queued earlier still carries the role it was queued with,
        # so a demoted or deleted admin would otherwise keep every tool (vaf.core.revocation).
        from vaf.core.revocation import is_revoked
        if is_revoked(self.user_scope_id):
            return ToolCallOutcome(
                "Security Error: this account's access was changed by an administrator; "
                "nothing more runs in this turn.", False)

        # The caller's allowed set, BEFORE the policy and with no exemption: an admin or a
        # scope-less caller passes `admin_only` and the account allowlist, and an agent that
        # answers a stranger under its owner's identity is exactly such a caller. A name
        # outside the set is refused whether or not it is registered (no unknown-tool hint
        # pointing at a tool outside), and nothing after this line sees it: no account
        # resolver, no authorizer, no hook, no event.
        if self.allowed_tools is not None and name not in self.allowed_tools:
            return ToolCallOutcome(
                f"Security Error: '{name}' is not available here; only the tools this "
                "agent was given can run.", False)

        decision = self._policy(name, tool)
        if decision.blocked:
            return ToolCallOutcome(f"Security Error: {decision.reason}", False)

        # The account-level allowlist, in the SAME rank as the hard policy block. The list
        # comes from whatever the application registered via set_account_allowlist_resolver
        # (VAF's harness registers its auth-DB resolver in vaf/main.py; nothing registered
        # means unrestricted). Enforced here in the funnel rather than per lane, because five
        # lanes with their own check is the shape where four forget. After `_policy` (admin
        # exemption rides the same `policy_admin_flag` the other gates use) and BEFORE the
        # authorizer - an account-level ban must not be overridable by an embedder's allow().
        blocked_reason = self._account_allowlist_blocks(name, tool)
        if blocked_reason:
            return ToolCallOutcome(f"Security Error: {blocked_reason}", False)

        # The application's own say, AFTER the hard block (an allow() must not be able to
        # defeat admin_only) and BEFORE everything else. Before the chat gates in particular:
        # whether an embedder's authorizer is consulted must not depend on turn bookkeeping it
        # cannot see, so it sees every call that got past policy. And before the confirmation
        # gate, so a deny answers immediately instead of parking a refused call on a dialog.
        verdict = self._authorized(name, tool, args)
        if verdict.decision == "deny":
            return ToolCallOutcome(f"Security Error: {verdict.reason}", False)

        if callable(self.hooks.after_policy):
            gate_msg = self.hooks.after_policy(name, tool, args)
            if gate_msg is not None:
                return ToolCallOutcome(gate_msg, False)

        forced_ask = verdict.decision == "ask"
        # Asked afresh on every call: an authorizer's ask(), or a call the policy opens only on
        # the condition of a confirmation (`ToolPolicyDecision.ask_each_call`). Nothing standing
        # silences it, and it offers nothing standing.
        fresh = forced_ask or decision.ask_each_call
        ask_reason = verdict.reason if forced_ask else ""
        model_reason = ask_reason
        # The tool's own question as it was put (or would have been, "" for none), handed to
        # the tool as `_call_question`; None when it was not consulted (an authorizer allow).
        asked: str | None = None
        # What a yes to this call covers (BaseTool.call_subject), taken at the same moment and
        # handed as `_call_subject`: a server resolved from stored names that needs no
        # question of its own may still change before run.
        subject: str | None = None
        # A call opened only on the condition of a confirmation (`ask_each_call`) is put to the
        # person even after an authorizer's allow(): the application may narrow what runs, it
        # cannot take the condition of the opening away.
        if (verdict.decision != "allow" or decision.ask_each_call) and tool is not None:
            # The tool's own say about THIS call (BaseTool.ask_reason), e.g. a first contact.
            own_reason = self._tool_ask_reason(tool, args)
            asked = own_reason
            if _overrides(tool, "call_subject"):
                subject = self._tool_call_subject(tool, args)
            if own_reason:
                # Joined, never replacing: an authorizer's ask() is the application's reason
                # and the person must still read it.
                ask_reason = f"{ask_reason} {own_reason}" if ask_reason else own_reason
                # The tool's question is the PERSON's: where nobody can be asked, the model
                # reads only that the tool asks. Measured: the ftp tool's first-connection
                # question names the address stored credentials resolve to, and a lane that
                # cannot ask returned it to the model whole.
                model_reason = (f"{model_reason} {OWN_QUESTION_FOR_MODEL}" if model_reason
                                else OWN_QUESTION_FOR_MODEL)
                forced_ask = True
        fresh = fresh or forced_ask
        needs_gate = ((decision.requires_confirmation or forced_ask)
                      and (verdict.decision != "allow" or decision.ask_each_call))
        # Whether THIS call was confirmed - by a person at the gate, or by the application's
        # allow(). Handed to a tool that declared it wants to know (accepts_call_confirmation).
        confirmed = verdict.decision == "allow"
        if needs_gate and self.gate_enabled:
            # The dialog shows what will run, never a credential the tool declared.
            from vaf.core.arg_preview import mask_secret_args, secret_names
            from vaf.core.work_folder import current_work_folder
            refusal = resolve_confirmation_gate(
                name, reason=(ask_reason if forced_ask else decision.reason),
                args=mask_secret_args(args, secret_names(tool), tools=self.tools, to_decide=True),
                ignore_standing_grants=fresh,
                offer_standing=not fresh,
                trust_folder=bool(getattr(tool, "trusted_dir_grants", True)),
                trust_dir=(self.trust_dir if self.trust_dir is not None
                           else Path(current_work_folder())),
                user_scope_id=self.user_scope_id, user_role=self.user_role,
                session_id=self.session_id, interactive=self.interactive,
                decide=self.decide, emit=self.on_event,
                on_gate_required=self.on_gate_required,
                model_reason=(model_reason if forced_ask else None),
                question=(asked or ""),
            )
            if refusal is not None:
                return ToolCallOutcome(refusal, False)
            confirmed = True

        emit_event(self.on_event, {"type": "tool_start", "tool": name,
                                   "args": self._preview(name, args)})
        started = time.monotonic()
        try:
            result = self._dispatch(name, tool, args, confirmed=confirmed, asked=asked,
                                    subject=subject)
        except Exception as exc:                                  # noqa: BLE001
            result = f"Tool Error: {exc}"

        if callable(self.hooks.after_dispatch):
            result = self.hooks.after_dispatch(name, args, result)

        end_event = {
            "type": "tool_end", "tool": name,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "ok": not (isinstance(result, str) and (
                result.startswith("Tool Error:") or result.startswith("Error: Unknown tool"))),
            "result": event_result(result),
        }
        aborted = abort_kind(result)
        if aborted:
            # Stopped or out of time: the call was abandoned, not finished, so what it did is
            # unknown - a send may have left, a write may be half done. Said, not implied.
            end_event["aborted"] = aborted
        emit_event(self.on_event, end_event)
        if callable(self.hooks.after_emit):
            self.hooks.after_emit(name, result)
        if getattr(tool, "result_is_deliverable", False):
            # A declared hand-over artifact reaches the model whole; the tool has
            # promised to keep itself bounded (the flag's contract on BaseTool).
            # The event stream above stays capped either way - `event_result`
            # applies its own limit, so observation never inherits the exemption.
            return ToolCallOutcome(result, True)
        return ToolCallOutcome(self._truncate(result), True)

    # ── stages ───────────────────────────────────────────────────────────────

    def _authorized(self, name, tool, args) -> ToolRequest:
        """Put this call to the application's authorizer, if it set one."""
        return consult_authorizer(self.authorize, ToolRequest(
            tool_name=name, tool=tool, args=args,
            user_scope_id=self.user_scope_id, username=self.username,
            user_role=self.user_role, source=self.source, session_id=self.session_id,
        ))

    def _tool_call_subject(self, tool, args) -> str:
        """BaseTool.call_subject for this call, as a string. Fail-closed: a hook that raises
        gives "", which no subject computed in run equals, so the call is refused there."""
        try:
            return str(tool.call_subject(dict(args or {}), user_scope_id=self.user_scope_id,
                                         username=self.username) or "")
        except Exception:                                         # noqa: BLE001
            return ""

    def _tool_ask_reason(self, tool, args) -> str:
        """BaseTool.ask_reason for this call (`tool_ask_reason`)."""
        return tool_ask_reason(tool, args, user_scope_id=self.user_scope_id,
                               username=self.username)

    def _policy(self, name, tool, *, quiet: bool = False):
        from vaf.core.tool_contract import evaluate_tool_policy
        return evaluate_tool_policy(
            tool_name=name, tool=tool, current_source=self.source,
            is_channel_session=is_channel_session(self.source, self.session_id),
            is_admin=policy_admin_flag(self.user_role, self.user_scope_id),
            # Only the lane that would ask a person refuses a tool that needs one on a
            # channel; the unattended lanes (gate off) decide by the account allowlist.
            gated_lane=self.gate_enabled,
            # An offer check is not a call: same decision, no POLICY_* log line.
            quiet=quiet,
            channel_lift=self.channel_lift,
            holder_present=self.holder_present,
            holder_device=is_holder_device_session(self.source, self.session_id),
        )

    def _offerable(self, name: str) -> bool:
        """May ``advise_tools`` hand this tool to the model of this caller?

        The funnel's own stages, asked without a call and in the funnel's order: registered,
        the account not revoked, inside the allowed set, not blocked by the policy
        (``admin_only``, the channel rule of the gated lane), allowed by the account
        allowlist (``account_opt_in`` included; a raising resolver answers no), and the
        caller's ``offer_check``. Every stage is one the call itself would run, so advice
        is never broader than what this caller may start. Any exception answers no. The
        policy is asked quietly: an offer is not a call, so it writes no POLICY_* line.
        """
        try:
            tool = (self.tools or {}).get(name)
            if tool is None:
                return False
            from vaf.core.revocation import is_revoked
            if is_revoked(self.user_scope_id):
                return False
            if self.allowed_tools is not None and name not in self.allowed_tools:
                return False
            if self._policy(name, tool, quiet=True).blocked:
                return False
            if self._account_allowlist_blocks(name, tool):
                return False
            if self.offer_check is not None and not self.offer_check(name):
                return False
            return True
        except Exception:
            return False

    def _account_allowlist_blocks(self, name: str, tool=None) -> str:
        """`account_refusal` for this caller."""
        return account_refusal(name, self.user_scope_id, self.user_role, tool=tool)

    def _audit_log(self, name, args) -> None:
        """One line into ``tool_use_<date>.log``: which tool, which session, which scope.

        FIRST in the pipeline, before the policy block, and that placement IS the point.
        The file answers user-isolation questions, so a call turned away by the policy, the
        account allowlist, the authorizer or a cancelled gate is the most valuable line it
        can hold: a rejected cross-tenant attempt is what somebody opens this file to find.
        Writing it next to the ``tool_start`` event would read tidier and would silently
        drop all four. This also keeps the file's meaning as it has always been - the chat
        loop wrote its line before dispatching too.

        Here rather than in one lane, so every lane gets it: the workflow engine, the
        librarian, the training runner, the coder's inner tools (``_coder_funnel`` in
        vaf/tools/coder.py) and any tool an embedder registered through ``add_tool``. The two
        calls the coder answers inline (web_fetch, web_deep_search) run no tool object and so
        leave no line here.

        The preview is the SANITIZED one, the same the event stream gets: a heavy field
        arrives as length, digest and a bounded excerpt instead of the whole body. This
        file lives until the garbage collector reaches it and is served over HTTP to
        admins, so it should not be the LESS careful of the two artefacts. It also removes
        a real failure: the raw ``json.dumps`` this replaces raised on a Path in the
        arguments, and the line simply never appeared.

        Never raises and never blocks the call - observation, not a gate.
        """
        try:
            from vaf.core.log_helper import log_tool_use
            log_tool_use(
                name, session_id=self.session_id, user_scope_id=self.user_scope_id,
                arguments_preview=json.dumps(self._preview(name, args), ensure_ascii=False),
            )
        except Exception:
            pass

    def _preview(self, name, args):
        """Argument preview for the event stream - heavy fields stripped, Paths stringified,
        credentials masked (the tool's declared secret_args and any key named like one, and
        in a nested tool call those of the tool it names)."""
        from vaf.core.arg_preview import mask_secret_args, secret_names
        serializable = mask_secret_args(make_json_serializable(args) if args else {},
                                        secret_names((self.tools or {}).get(name)),
                                        tools=self.tools)
        try:
            from vaf.core.subagent_debug import sanitize_args
            return sanitize_args(name, serializable)
        except Exception:
            return serializable

    def _dispatch(self, name, tool, args, confirmed: bool = False,
                  asked: str | None = None, subject: str | None = None):
        if tool is None:
            # The prefix is contract; the correction after it is what turns the refusal
            # into a retry the model can get right (see unknown_tool_hint).
            refusal = f"Error: Unknown tool '{name}'"
            # Under an allowed set the correction draws only from the tools inside it: a
            # misspelt name in the set must not be answered with a tool the set leaves out.
            candidates = self.tools if self.allowed_tools is None else {
                n: t for n, t in (self.tools or {}).items() if n in self.allowed_tools}
            hint, named = _unknown_tool_correction(name, candidates, args,
                                                   keep=self._offerable)
            if named:
                # Handed over, not only named: a narrowed turn may not carry the tool the
                # correction points at, and a correction the model cannot follow is a refusal.
                advise_tools(*named)
            return f"{refusal}. {hint}" if hint else refusal
        tool_args = dict(args) if args else {}
        tool_args, errors = repair_arguments(tool, tool_args, tool_name=name,
                                             model_name=self.model_name, tools=self.tools)
        # The repair parses a string field holding a JSON array (and wraps strings and
        # items), so a call one level deep can come out of it thousands of levels deep:
        # measured through `edit_file.edits` and `update_working_memory.tasks`. What the
        # tool gets is held to the same limit as what the model sent.
        if nesting_depth(tool_args, MAX_ARGUMENT_DEPTH) > MAX_ARGUMENT_DEPTH:
            return too_deep_refusal(name)
        from vaf.core.account_names import AccountFolderUndecided
        try:
            assign_declared_identity(
                tool, tool_args, user_scope_id=self.user_scope_id,
                username=self.username, user_role=self.user_role, session_id=self.session_id,
                request_origin=self.request_origin,
            )
        except AccountFolderUndecided as e:
            return f"Tool Error: '{name}' was not run: {e}"
        if getattr(tool, "accepts_call_confirmation", False):
            # ASSIGNED like an identity key, never defaulted: the model's own
            # `_call_confirmed: true` must not be what a tool trusts.
            tool_args["_call_confirmed"] = bool(confirmed)
            if _overrides(tool, "ask_reason"):
                # What the person was asked, so the tool can check that what it is about to
                # use is still what that question named (BaseTool.changed_since_asked).
                # Assigned for the same reason, and only to a tool with its own question.
                tool_args["_call_question"] = asked
                if _overrides(tool, "call_subject"):
                    tool_args["_call_subject"] = subject
        if callable(self.hooks.before_dispatch):
            refusal = self.hooks.before_dispatch(name, tool_args)
            if refusal is not None and errors:
                # A schema error is about THIS call; the hook's refusal is about another one
                # already in flight. The call that cannot even be formed loses first.
                return "Tool Error: invalid arguments for '%s': %s" % (name, "; ".join(errors))
            if refusal is not None:
                return refusal
        if errors:
            return "Tool Error: invalid arguments for '%s': %s" % (name, "; ".join(errors))
        return run_tool_bounded(
            tool, tool_args, tool_name=name, timeout_for=self.timeout_for,
            self_supervised=self.self_supervised, stop_check=self._stop_or_revoked, poll=self.poll,
        )

    def _stop_or_revoked(self) -> bool:
        """The caller's Stop, or the account's access taken away while the call runs
        (vaf.core.revocation): a host command it started ends with it, in every lane."""
        from vaf.core.revocation import is_revoked
        if is_revoked(self.user_scope_id):
            return True
        return bool(self.stop_check()) if self.stop_check is not None else False

    def _truncate(self, result):
        limit = self.max_result_chars
        if limit is None:
            return result
        text = str(result)
        if len(text) <= limit:
            return result
        clipped = clip_middle(text, limit, marker=(
            "... [Output Truncated. Total length: {total} chars; {left_out} chars in the "
            "middle are left out, the end follows. Use specific filters or read sub-parts.]"))
        from vaf.core.helper_answer import HelperAnswer
        # The limit is the model's; a helper's version for a person goes on beside it.
        if isinstance(result, HelperAnswer):
            return HelperAnswer(clipped, result.person)
        return clipped


def arguments_as_dict(args: Any) -> dict | None:
    """A call's arguments as the dict the tool gets, or None when they make none.

    A dict comes back as the same object, nothing (``None``, ``[]``) as an empty one, and a
    list of (name, value) pairs as ``dict()`` reads it: a later pair replaces an earlier one
    of the same name. The funnel runs a call by this reading and the masking
    (``arg_preview.mask_secret_args``) hides by it, so what is hidden is what runs. Text is
    not its business: decode it first (``decode_arguments``). Never raises.
    """
    if isinstance(args, dict):
        return args
    try:
        return dict(args) if args else {}
    except Exception:                                             # noqa: BLE001
        return None


# Where a wrapped call carries its arguments, in the order read_wrapped_call takes them.
WRAPPED_CALL_ARGS_KEYS = ("parameters", "args")


def read_wrapped_call(item: dict) -> tuple:
    """One item of ``multi_tool_use.parallel``'s ``tool_uses`` as ``(raw_name, tool_name,
    arguments)``.

    ``raw_name`` is the first non-empty of ``recipient_name``, ``tool`` and ``name``;
    ``tool_name`` is that name without its ``functions.`` prefix, None when there is no usable
    string; ``arguments`` the first non-empty of ``parameters`` and ``args`` as written (an
    object or its JSON text), ``{}`` when neither is set. The wrapper runs the tool this names
    and the argument masking (``arg_preview.mask_secret_args``) masks by the same tool's
    declaration: two readings of one item named two tools, and the masked one was not the one
    that ran.
    """
    raw = item.get("recipient_name") or item.get("tool") or item.get("name")
    name = normalize_tool_name(raw) if isinstance(raw, str) else None
    arguments = next((item[k] for k in WRAPPED_CALL_ARGS_KEYS if item.get(k)), None) or {}
    return raw, name, arguments


def normalize_tool_name(raw_name: str | None) -> str | None:
    """Strip the ``functions.`` prefix some providers put in front of a tool name.

    Returns None for anything empty, so a caller can treat "no usable name" as one case.
    """
    if not raw_name:
        return None
    cleaned = raw_name.strip()
    if cleaned.startswith("functions."):
        cleaned = cleaned[len("functions."):]
    return cleaned or None
