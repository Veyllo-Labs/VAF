# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF as a library — the public, stable entry door.

This is the thin façade developers build on. It wraps the proven headless
agent path (the same one `vaf prompt` and the background runner use) behind a
small, stable surface that will not churn even as the internal core evolves:

    from vaf import Agent

    agent = Agent(config={"provider": "deepseek"})
    answer = agent.run("Summarise the README in one sentence.")
    print(answer)

Design notes
------------
- `Agent` here is the *façade*. The full internal engine remains importable as
  `vaf.core.agent.Agent` (re-exported below as `CoreAgent`) for advanced use.
- `import vaf` never pays the cost of loading the ~9k-line core module and its
  dependency chain: `vaf/__init__.py` serves the public names lazily (PEP 562),
  and THIS module is only imported on first `vaf.Agent` access. Touching that
  name does load the core - it is imported at module level below - so the saving
  is in `import vaf`, not in constructing a façade `Agent`.
- Embedding-safe by default: we set `VAF_NONINTERACTIVE=1` (via `setdefault`, so
  an explicit caller still wins). That makes the tool-confirmation gates return
  an error instead of blocking - an embedded library must never hang waiting for
  a human - unless you register a confirmation responder
  (`Agent.set_confirmation_responder`), which asks your own UI. Grant specific
  tools via the trust mechanisms (`vaf.mark_trusted_dir`, `vaf.set_tool_policy`;
  persisted per account in trust/<scope>.json under the platform config dir,
  e.g. ~/.config/vaf/ on Linux, and read back and revoked with `vaf.list_standing_grants` /
  `vaf.revoke_standing_grants`) when you want dangerous tools to run unattended.
- Stateful across calls: one façade `Agent` keeps one conversation. Repeated
  `run()` calls continue the same history (multi-turn). Create a new `Agent`
  for an independent conversation.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Optional

# Re-export the full internal engine for advanced users who need direct access.
# Imported lazily on attribute access would be cleaner, but this module is itself
# only imported on first `vaf.Agent` access (see vaf/__init__.py), so importing
# the core here is already deferred far enough.
from vaf.core.agent import Agent as CoreAgent
from vaf.core.identity_binding import (
    bind_identity,
    reassert_identity,
    resolve_scope_identity,
)

__all__ = ["Agent", "CoreAgent"]


class Agent:
    """Stable, embeddable façade over the VAF agent runtime.

    Parameters
    ----------
    config:
        Optional dict of config overrides merged on top of ~/.vaf/config.json
        for this instance only (nothing is written to disk). Common keys:
        ``provider`` ("local" | "openai" | "anthropic" | "google" | "deepseek" |
        "openrouter" | "veyllo"), ``model``, ``api_key_<provider>``, ``n_ctx``,
        ``temperature``. See vaf/core/config.py for the full schema.
    system_prompt:
        Optional persona/instructions for THIS agent. Replaces the on-disk
        admin "Soul" in the system prompt (the engine's technical
        instructions are kept); nothing is written to disk. None falls back
        to the machine's Soul, or a neutral built-in identity if none exists.
        See docs/EMBEDDING.md "Setting the persona".
    verbose:
        Forwarded to the core agent (extra diagnostic output).
    """

    def __init__(
        self,
        config: Optional[dict] = None,
        *,
        system_prompt: Optional[str] = None,
        verbose: bool = False,
        user_scope: Optional[str] = None,
        session: Optional[str] = None,
    ):
        self._config = dict(config) if config else None
        # Persona for THIS agent: replaces the on-disk admin "Soul" in the
        # system prompt (the engine's technical instructions are kept). None
        # falls back to the machine's Soul, or a neutral built-in if none.
        # See docs/EMBEDDING.md "Setting the persona".
        self._system_prompt = str(system_prompt) if system_prompt else None
        self._verbose = verbose
        self._agent: Optional[CoreAgent] = None
        self._pending_tools: list = []
        # Structured-event callback registered before the engine exists.
        self._event_cb: Optional[Callable[[dict], None]] = None
        # Same, for the event listeners (add_event_listener), in the order they were added.
        self._event_listeners_cb: list = []
        # Same, for the tool authorizer.
        self._authorize_cb: Optional[Callable[[Any], None]] = None
        # Same, for the confirmation responder.
        self._responder_cb: Optional[Callable[..., str]] = None
        # Same, for the allowed tool set (None: no set).
        self._allowed_tools: Optional[frozenset] = None
        self._compaction_cb: Optional[Callable[[dict], Optional[str]]] = None
        # Multi-tenant identity (docs/EMBEDDING.md "Multi-tenant embedding"):
        # user_scope is an ASSERTION by the embedder - the library performs no
        # authentication (the process boundary is the trust boundary, same as
        # the gateway trusting itself). Validate at the boundary: a bad value
        # must fail HERE, loudly, never fall back to the machine owner's data.
        # Parsed BEFORE the session check below, which needs it for ownership.
        self._user_scope = None
        # Resolved once (see _bind_identity); run() re-applies it every turn.
        self._identity = None
        if user_scope is not None:
            import uuid as _uuid

            try:
                self._user_scope = _uuid.UUID(str(user_scope))
            except (ValueError, AttributeError, TypeError):
                raise ValueError(
                    "user_scope must be a valid UUID string"
                ) from None
        # Persisted-conversation lane: pass a session id from a previous
        # save_session() to resume that conversation on first use. Validated
        # EAGERLY (existence + tenant ownership) so a stale id fails at
        # construction, where callers expect ValueError - not mid-run.
        self._session_id: Optional[str] = str(session) if session else None
        if self._session_id:
            from vaf.core.session import SessionManager

            try:
                loaded = SessionManager().load(self._session_id, restore_state=False)
            except FileNotFoundError:
                raise ValueError(f"session '{self._session_id}' not found") from None
            if self._user_scope is not None:
                owner = (loaded.metadata or {}).get("user_scope_id")
                if owner and str(owner) != str(self._user_scope):
                    raise ValueError("session belongs to a different user_scope")
        # Embedding-safe default: never block on a human. `setdefault` lets an
        # explicit `VAF_NONINTERACTIVE=0` from the caller take precedence.
        os.environ.setdefault("VAF_NONINTERACTIVE", "1")

    def _bind_identity(self, agent: "CoreAgent") -> None:
        """Bind the embedder's asserted identity onto the engine, resolved once.

        The scope is bound as TEXT, not as the parsed UUID object. The strict
        parse above stays where it is - it is the boundary validation an
        embedder is promised - but its result is a canonical string here,
        because the same value is later a directory name, a JSON value and one
        half of a plain-string admin comparison.

        Resolution costs a database round trip (and, inside a running event
        loop, a thread with a ten-second join), and run() re-applies the
        identity on EVERY turn, so the answer is cached for the life of this
        Agent. Resolving per turn would spend a fresh asyncio.run against a
        pooled engine bound to an already-closed loop, and silently degrade a
        real account name into the synthetic bucket around turn two.
        """
        if self._identity is None:
            self._identity = resolve_scope_identity(str(self._user_scope))
        bind_identity(agent, self._identity)

    def add_tool(self, tool) -> None:
        """Register a BaseTool instance for THIS Agent instance only.

        Call before the first ``run()`` / ``.core`` access: the system prompt
        is built once at engine build, and the per-instance wiring runs there
        too, so the facade rejects later additions rather than leaving the
        tool half-visible. A tool with the same name as an existing one wins
        (same last-write semantics as the entry-point loader).

        Raises RuntimeError after the engine was built, TypeError for
        non-BaseTool values, ValueError for coder-only tools (per-instance
        tools target the main agent).
        """
        from vaf.tools.base import BaseTool

        if self._agent is not None:
            raise RuntimeError(
                "add_tool() must be called before the first run()/.core access"
            )
        if not isinstance(tool, BaseTool):
            raise TypeError("add_tool() expects a BaseTool instance")
        if getattr(tool, "coder_only", False):
            raise ValueError(
                "coder_only tools cannot be registered on the main agent"
            )
        self._pending_tools.append(tool)

    @property
    def core(self) -> CoreAgent:
        """The underlying core agent, constructed and chat-initialised on first use."""
        if self._agent is None:
            # register_signals=False is mandatory when embedding: signal handlers
            # may only be installed on the main thread, so a host worker thread
            # would otherwise crash.
            agent = CoreAgent(
                verbose=self._verbose,
                register_signals=False,
                config_overrides=self._config,
                system_prompt=self._system_prompt,
            )
            # Per-instance tools go in BEFORE init_chat so the system prompt
            # and the tool schemas the model sees include them. Mirror the
            # engine's own post-load wiring passes so these tools behave
            # exactly like entry-point tools (registry handle, state provider).
            for tool in self._pending_tools:
                agent.tools[tool.name] = tool
                if hasattr(tool, "available_tools"):
                    try:
                        tool.available_tools = agent.tools
                    except Exception:
                        pass
                try:
                    if hasattr(tool, "create_state_provider"):
                        provider = tool.create_state_provider()
                        if provider:
                            agent.state_registry.register(f"tool_{tool.name}", provider)
                except Exception:
                    pass
            # The allowed set BEFORE init_chat too: the system prompt documents
            # the tools the model may see, and the set decides which those are.
            if self._allowed_tools is not None:
                agent.set_allowed_tools(self._allowed_tools)
            # Identity BEFORE init_chat: the system prompt is built from it
            # (user context, memory seed, last interaction).
            if self._user_scope is not None:
                self._bind_identity(agent)
            if self._session_id:
                # Resume the persisted conversation (existence and tenant
                # ownership were validated eagerly in __init__).
                # load_session_context runs init_chat itself, replays the
                # messages (tool-call linkage preserved) and rebinds identity
                # from session metadata - so re-assert ours afterwards.
                try:
                    agent.load_session_context(self._session_id)
                except FileNotFoundError:
                    # Deleted between construction and first use.
                    raise ValueError(
                        f"session '{self._session_id}' not found"
                    ) from None
                if self._user_scope is not None:
                    # Forward-only: the session may legitimately carry a name we
                    # do not, and blanking it would hand the turn to the
                    # local-admin fallback.
                    reassert_identity(agent, self._identity)
            else:
                agent.init_chat()
            if self._event_cb is not None:
                agent.set_event_sink(self._event_cb)
            for listener in self._event_listeners_cb:
                agent.add_event_listener(listener)
            if self._authorize_cb is not None:
                agent.set_tool_authorizer(self._authorize_cb)
            if self._responder_cb is not None:
                agent.set_confirmation_responder(self._responder_cb)
            if self._compaction_cb is not None:
                agent.set_compaction_hook(self._compaction_cb)
            # Local mode has no lazy load inside chat_step: without a backend
            # the turn aborts ("Agent not initialized") and run() would return
            # an empty string. Mirror chat_step's own guard and load here, so
            # the first run() downloads/starts (or reuses) the one local
            # llama server exactly like the CLI lanes do.
            if agent.api_backend is None and not agent.llm and not agent.use_server:
                agent.load_model()
            self._agent = agent
        return self._agent

    def set_tool_authorizer(self, authorize) -> None:
        """Decide about each tool call before it runs (or None to detach).

        ``authorize(request)`` receives a ``vaf.ToolRequest`` and answers with
        ``request.deny(reason)``, ``request.ask(reason)`` or ``request.allow()``. Answering
        nothing means having no opinion: the call proceeds exactly as it would without an
        authorizer, so a forgotten answer is the status quo and never a silent approval.
        Full semantics and the position in the pipeline: ``CoreAgent.set_tool_authorizer``
        and docs/EMBEDDING.md. Safe to call before or after the first run.

        Deliberately the SAME NAME as on the engine. The facade's ``on_event`` wrapping
        ``set_event_sink`` is a wart from before that rule; it is kept for compatibility and
        not repeated.
        """
        self._authorize_cb = authorize
        if self._agent is not None:
            self._agent.set_tool_authorizer(authorize)

    def set_confirmation_responder(self, responder) -> None:
        """Answer "allow this tool?" in your own UI (or None to detach).

        ``responder(tool_name, reason, **keywords)`` returns ``"allow_once"``,
        ``"allow_chat"``, ``"allow_always"`` or ``"cancel"``; it gets the optional keywords
        it declares (``preview``, ``choices``, ``gate_id``, ``args``, ``question``,
        ``session_id``, ``user_scope_id``, ``event``). An explicit responder makes THIS agent
        ask even under the embedded default ``VAF_NONINTERACTIVE=1``; a background run
        (``run_kind`` "thinking" or "automation") never asks. For a UI that answers later
        from another thread, register ``vaf.wait_for_confirmation`` and answer with
        ``vaf.answer_confirmation``. Full contract: ``CoreAgent.set_confirmation_responder``
        and docs/EMBEDDING.md, "Asking your users". Safe to call before or after the first
        run; the same name as on the engine. A non-callable raises TypeError.
        """
        if responder is not None and not callable(responder):
            raise TypeError("set_confirmation_responder() expects a callable or None")
        self._responder_cb = responder
        if self._agent is not None:
            self._agent.set_confirmation_responder(responder)

    def set_allowed_tools(self, names) -> None:
        """Fix which tools this agent offers AND runs (or None to lift it).

        ``names`` is an iterable of tool names; an empty one allows nothing, and a bare
        string raises TypeError. The model is offered only these tools and the tool
        router is not asked; any other name it calls is refused with ``Security
        Error: ...``, for every identity, admins included. Full contract:
        ``CoreAgent.set_allowed_tools`` and docs/EMBEDDING.md. Safe to call before or
        after the first run; the same name as on the engine.
        """
        from vaf.core.tool_dispatch import normalize_allowed_tools

        # Normalised here, so a bare string fails at this call and not at engine build.
        self._allowed_tools = normalize_allowed_tools(names)
        if self._agent is not None:
            self._agent.set_allowed_tools(self._allowed_tools)

    def on_event(self, callback: Optional[Callable[[dict], None]]) -> None:
        """Attach a structured-event callback (or None to detach).

        Receives one dict per event: round_start (one per generation of a turn,
        before its first token), tool_start/tool_end (with duration_ms and
        a dispatch-level ok flag), gate_required/gate_decision, and
        llm_start/llm_end (with duration_ms, ok, and a best-effort usage
        snapshot on API providers). Full schema: docs/OBSERVABILITY.md.
        Shortcut for ``.core.set_event_sink(...)``; safe to call before or
        after the first run. A raising callback is swallowed by the engine.
        For the stamped stream with the tool cards and the context gauge, and
        for more than one consumer, use ``add_event_listener``.
        """
        self._event_cb = callback
        if self._agent is not None:
            self._agent.set_event_sink(callback)

    def add_event_listener(self, listener: Callable[[Any], Any]) -> None:
        """``listener(event)`` hears every event of this agent as a stamped ``vaf.AgentEvent``.

        Everything ``on_event`` delivers plus what only a UI wants (the tool cards, the
        context gauge), each saying which chat, account, turn and step it belongs to.
        Safe to call before or after the first run; adding twice changes nothing; TypeError
        for something that cannot be called or is a coroutine function. The same name as on
        the engine. Contract: docs/EMBEDDING.md, "Showing what the agent does in your own UI".
        """
        from vaf.core.agent_events import check_listener

        check_listener(listener)
        if listener not in self._event_listeners_cb:
            self._event_listeners_cb.append(listener)
        if self._agent is not None:
            self._agent.add_event_listener(listener)

    def remove_event_listener(self, listener: Callable[[Any], Any]) -> None:
        """Stop delivering this agent's events to ``listener``; an absent one is ignored."""
        if listener in self._event_listeners_cb:
            self._event_listeners_cb.remove(listener)
        if self._agent is not None:
            self._agent.remove_event_listener(listener)

    def on_compaction(self, callback: Optional[Callable[[dict], Optional[str]]]) -> None:
        """Put something back after the history was compacted (or None to detach).

        ``callback(info)`` runs right after a structural compaction with
        ``{"before", "after", "tokens", "session_id"}``; a returned string is appended
        as one system note, the seam for state a summary loses (a task board, a
        running job). Bounded and forgiving: a timeout is "nothing to add", an
        exception is swallowed. Shortcut for ``.core.set_compaction_hook(...)``; safe
        before or after the first run. Full contract: ``CoreAgent.set_compaction_hook``.
        """
        self._compaction_cb = callback
        if self._agent is not None:
            self._agent.set_compaction_hook(callback)

    def save_session(self) -> str:
        """Persist the current conversation; returns the session id.

        The first call creates the session (or updates the one passed via
        ``session=``); later calls update it in place, so calling after every
        turn is safe. Resume later with ``Agent(config=..., session=<id>)``.
        Sessions live in the standard store (``~/.vaf/sessions/``); a bound
        ``user_scope`` is stamped as the session owner (on create, and when
        saving a legacy owner-less session).
        """
        from vaf.core.session import SessionManager

        core = self.core
        mgr = SessionManager()
        session = None
        if self._session_id:
            try:
                session = mgr.load(self._session_id, restore_state=False)
            except FileNotFoundError:
                session = None
        if session is None:
            session = mgr.new(
                model=str(core.config.get("model", "")),
                user_scope_id=str(self._user_scope) if self._user_scope else None,
            )
        # Claim ownership of a legacy owner-less session so it stops being
        # listed to every tenant (create path stamps it via mgr.new above).
        if self._user_scope is not None and not (session.metadata or {}).get(
            "user_scope_id"
        ):
            session.metadata["user_scope_id"] = str(self._user_scope)
        # Replace the stored transcript with the live history (idempotent
        # update semantics). The system prompt is rebuilt on load, never
        # persisted; tool-call linkage fields AND per-message metadata
        # (e.g. vision image grounding on product sessions) are preserved.
        session.messages = []
        for m in core.history:
            role = m.get("role", "user")
            if role == "system":
                continue
            extra = {
                k: m[k]
                for k in ("tool_calls", "tool_call_id", "name", "kind", "metadata")
                if m.get(k) is not None
            }
            if m.get("images") is not None and "metadata" not in extra:
                extra["metadata"] = {"images": m["images"]}
            session.add_message(role, m.get("content", ""), **extra)
        mgr.save(session, sync_state=False)
        self._session_id = session.id
        return session.id

    def complete(self, prompt: str, *, max_tokens: int = 512,
                 temperature: float = 0.2, timeout: Optional[float] = None) -> Optional[str]:
        """One completion outside the conversation. Same name as on the engine.

        Does NOT enter the conversation: the history is untouched, a ``run()`` after a
        ``complete()`` sees nothing of it, and no tools, memory or session state are
        involved. Returns the text, or None when no backend answered - never an
        exception and never an error message dressed as content, so the return value
        is safe to store or display without inspection.

        Cost note: the first use builds the engine (``.core``), which loads the system
        prompt and, in local mode, the model - the same one-time cost the first
        ``run()`` pays. After that a completion is a single backend call.
        """
        return self.core.complete(prompt, max_tokens=max_tokens,
                                  temperature=temperature, timeout=timeout)

    def run(self, prompt: str, on_token: Optional[Callable[[str], None]] = None) -> str:
        """Send one message and return the final assistant answer (reasoning stripped).

        Parameters
        ----------
        prompt:
            The user message.
        on_token:
            Optional streaming callback; receives text deltas as they arrive.
            Note: for reasoning models these deltas may include the model's
            ``<think>...</think>`` block. The returned value is always the
            cleaned final answer regardless.

        Why we also capture the stream
        ------------------------------
        ``chat_step`` returns the turn's answers, reasoning stripped. A loop that
        ended with no answer returns a placeholder ("...") although text may have
        streamed, so we accumulate the stream and, when the direct return is
        empty/degenerate, fall back to the reasoning-stripped streamed text.
        A failure that a later round streamed after the answer (``last_turn.failure``)
        is taken off that fallback, so the return value is the answer either way.
        """
        buf: list[str] = []

        def _sink(s):
            if isinstance(s, str) and s:
                buf.append(s)
            if on_token is not None:
                on_token(s)

        core = self.core
        # Re-assert identity every turn: session loads rebind identity from
        # session metadata unconditionally, so a bound scope must be
        # re-applied (same pattern as the headless runner). Cheap after the
        # first call (username is cached).
        if self._user_scope is not None:
            self._bind_identity(core)
        result = core.chat_step(prompt, stream_callback=_sink)
        result = result.strip() if isinstance(result, str) else ""
        # A bare ellipsis (or empty) is the core's status for a loop that ended
        # with no answer: whatever streamed is then the best text there is.
        if result and not set(result) <= {".", "…"}:
            return result

        streamed = "".join(buf)
        turn = core.last_turn if streamed else None
        if turn is not None and turn.failure and not turn.failed:
            # The turn answered, then a later round's failure was streamed after the
            # answer: the fallback is that answer, never the failure. The one tail rule
            # the stored copies follow; the stream is dropped when it does not apply.
            from vaf.core.session import take_off_turn_failure
            streamed = take_off_turn_failure(streamed, turn.failure) or ""
        cleaned_stream = ""
        if streamed:
            try:
                cleaned_stream = self.core._clean_reasoning(streamed).strip()
            except Exception:
                cleaned_stream = streamed.strip()
        return cleaned_stream or result

    async def run_async(
        self, prompt: str, on_token: Optional[Callable[[str], None]] = None
    ) -> str:
        """Async wrapper around ``run()`` for event-loop applications.

        Honest contract: this is a THREAD-EXECUTOR wrapper (the engine has no
        native async path) - the turn runs in a worker thread while your event
        loop stays responsive. ``on_token`` is invoked on that worker thread;
        hop back to the loop yourself (e.g. ``loop.call_soon_threadsafe``)
        before touching loop-bound state. One instance still means one
        conversation: do not run two turns on the same Agent concurrently.
        """
        import asyncio

        return await asyncio.to_thread(self.run, prompt, on_token)

    @property
    def last_turn(self):
        """How the most recent ``run()`` ended, beside its text: a frozen
        ``vaf.TurnStatus(failed, failure, rounds)``. Same name on the engine.

        ``failed`` is True when the turn produced no answer (a provider failed, or loop
        protection stopped it; a reply a guard had sent back for correction is no answer
        yet): ``run()`` then returned the engine's text, which is not part of the
        conversation. ``failure`` is the failure text as ``on_token`` received it, also when
        the turn had answered before a later round failed; ``run()`` returned the answer
        then, and only the stream carries the failure. Read it after ``run()`` and before the
        next one. A transcript of your own built from ``on_token`` stores
        ``vaf.stored_turn_copy("".join(streamed), agent.last_turn)``, ``streamed`` being the
        chunks ``on_token`` received, and reads it back with ``vaf.model_text``. ``rounds``
        lists the turn's generations as ``vaf.TurnRound(round, tool_call_ids, answer)``, the
        numbers the ``round_start`` events carried. Before the first run (no engine yet)
        nothing failed, and reading this builds no engine.
        """
        if self._agent is None:
            from vaf.core.session import TurnStatus
            return TurnStatus()
        return self._agent.last_turn
