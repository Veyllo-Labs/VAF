# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import functools
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, Literal

class BaseTool(ABC):
    """
    Blueprint for all VAF tools.
    Every new tool MUST inherit from this class.
    
    Example for a new tool (my_tool.py):
    -----------------------------------------
    from vaf.tools.base import BaseTool

    class MyTool(BaseTool):
        name        = "my_super_tool"
        description = "Does cool things"

        # Declarative contract — set these on every tool
        permission_level  = "read"   # "read" | "write" | "dangerous" | "system"
        side_effect_class = "none"   # "none" | "reversible" | "irreversible"
        channel_restrictions = ()    # ("channel",) blocks the tool on every chat channel
        admin_only = False           # True → blocked for non-admin users entirely

        # 1–3 concrete examples shown to the LLM (provider-agnostic, embedded in description)
        input_examples = [
            {"input": "hello world"},
        ]

        # Restrict to Coder Sub-Agent only (omit or set False for Main Agent)
        # coder_only = True

        parameters = {
            "type": "object",
            "properties": {
                "input": {"type": "string", "description": "Input text"}
            },
            "required": ["input"]
        }

        def run(self, **kwargs):
            input_text = kwargs.get("input", "")
            return f"Processed: {input_text}"
    -----------------------------------------

    The tool will be automatically discovered and loaded!

    A result that tells the model to call another tool ("use python_sandbox instead")
    should hand that tool over, not only name it: call ``vaf.advise_tools(name)`` in
    ``run()``. The model's turn may not carry the tool; advice adds it for the rest of
    the turn when this caller may run it, and the return value (the accepted names, or
    None outside a tool call) lets the answer be worded for what is really there.
    """
    
    # ═══════════════════════════════════════════════════════════════════════════
    # REQUIRED ATTRIBUTES
    # ═══════════════════════════════════════════════════════════════════════════
    
    name: str = "base_tool"       # The name used by the model (e.g., "web_search")
    description: str = "Description" # Explanation for the model regarding what the tool does
    
    # ═══════════════════════════════════════════════════════════════════════════
    # OPTIONAL ATTRIBUTES
    # ═══════════════════════════════════════════════════════════════════════════
    
    # Set to True to make this tool available ONLY to the Coder Sub-Agent
    # Useful for: file operations, shell commands, code-specific tools
    coder_only: bool = False

    # Set to True when the tool's result IS the deliverable - a briefing to hand
    # over, a loaded skill body to follow. The dispatch funnel then returns it to
    # the model WHOLE instead of applying its result cap: a cut artifact is not a
    # shorter artifact but a broken one (a truncated invitation briefing, under an
    # instruction to pass it on "unchanged and complete", once sent an agent on a
    # turn-long hunt for the missing half). The flag is a promise in return: the
    # tool keeps its own output bounded. Observation stays capped regardless -
    # the event stream applies its own limit independently of this.
    result_is_deliverable: bool = False

    # For a tool whose answer IS content (usually with result_is_deliverable): the exact
    # openers its own failure answers start with, case as written. When set, VAF's loops
    # that book a call as done (the workflow engine's step outcome, the coding loop) count
    # a call of this tool as failed only when its answer opens with one of these or with
    # the funnel's own (tool_dispatch.FUNNEL_FAILURE_OPENERS); the shared classifier's wide
    # openers ("failed", "cannot ", "error" in any case) are not asked, because a file may
    # begin with "Failed attempts". Empty means the shared classifier decides. A tuple; a
    # bare string is read as one opener.
    failure_openers: tuple[str, ...] = ()

    # The arguments that carry a credential - a password, a token, a login. Declared, the
    # value never reaches a log, the event stream or a confirmation dialog, also when the call
    # uses one of the argument's `input_aliases`, and after a call
    # that did not fail it is forgotten everywhere VAF keeps the conversation: the agent's
    # history, the saved chat, the stored intent, the context archives, the channel store,
    # and whatever else registered for it (vaf/core/forget_secrets.py). Nothing is deleted
    # to do that - the value is replaced by `secret_placeholder()` inside the messages, so
    # the message count and every tool call's pairing with its result stay as they were.
    # What already left the machine stays where it went: the model provider has the turn,
    # and a messaging platform keeps what it delivered unless its channel can delete it.
    secret_args: tuple[str, ...] = ()

    def secret_placeholder(self, args: Dict[str, Any], arg: str) -> str:
        """The NAME that stands in for a forgotten secret argument, shown as `[NAME]`."""
        return "secret"

    # How long ONE call may run before the dispatcher stops waiting for it, in seconds.
    # None means the caller's default (`tool_timeout_seconds`, 120 in a chat turn). A tool
    # whose calls legitimately take longer - or should give up sooner - says so here, or
    # overrides budget_seconds() when the budget follows its own arguments (host_bash: the
    # command's own timeout plus a margin). The dispatcher used to know these budgets by
    # tool NAME, so a tool registered by an embedder could never have one, and host_bash
    # was abandoned at 120 s while it accepted a 300-second command.
    timeout_seconds: Optional[float] = None

    # Set to True when the tool governs its own lifetime - its own deadline and its own
    # reaction to Stop - so the dispatcher must NOT wrap it in a hard wall-clock bound:
    # being abandoned mid-work would leave a half-written file or race its own cleanup
    # (python_sandbox kills its container exec on Stop, the coder commits on every exit).
    self_supervised: bool = False

    def budget_seconds(self, args: Dict[str, Any]) -> Optional[float]:
        """The wall-clock budget for one call with these arguments, or None for the default."""
        return self.timeout_seconds

    # Set to True when the tool checks on its own whether it may run (python_exec: a workflow
    # step reaches it with no confirmation gate) and must hear that the PERSON confirmed THIS
    # call. The funnel then ASSIGNS `_call_confirmed` - True only when its gate asked and was
    # answered yes (once, for this chat, or always) or an application's authorizer allow()ed
    # the call, False on every other path - overwriting whatever the model wrote into it. Without
    # it "only this time" was offered by the dialog and then refused by the tool, which could
    # not tell that it had been given. A tool that also has its own ask_reason is handed
    # `_call_question` as well, the question it was asked about (see changed_since_asked).
    accepts_call_confirmation: bool = False

    # Set to False when a trusted FOLDER says nothing about whether this tool may run, because
    # its effect is not in a folder (a shell on another machine). A trusted directory then
    # does not silence its confirmation, and "always" for it allows the tool without trusting
    # the current folder. Measured: an owner whose home folder was trusted would never have
    # been asked about such a tool at all, because a trusted directory silences EVERY gated
    # tool under it.
    trusted_dir_grants: bool = True

    def ask_reason(self, args: Dict[str, Any], *, user_scope_id: Optional[str] = None,
                   username: Optional[str] = None) -> Optional[str]:
        """A reason to put THIS call to the person even under a standing grant, or None.

        For a call whose risk a standing answer did not cover (the first connection to a
        server nobody has confirmed yet). The funnel asks BEFORE argument repair and identity
        assignment, so this receives the model's raw arguments and the caller's identity as
        keywords. Answer fail-closed: an argument that cannot be read is a reason to ask. The
        question then offers only "this time" and "cancel", because a standing answer would
        outlive the question it was given to. Where nobody is asked (the coder, a workflow
        step) the call is not confirmed; a tool that must refuse then declares
        `accepts_call_confirmation` and reads `_call_confirmed`.

        Such a tool is also handed `_call_question`: this method's answer as the funnel got it
        ("" for none), or None when it was not consulted (an authorizer allow()ed the call).
        What the question named can change before `run` (a stored value, a server forgotten
        in another tab), so `run` computes the question again from the values it is about to
        use and refuses through `changed_since_asked` when it differs."""
        return None

    def call_subject(self, args: Dict[str, Any], *, user_scope_id: Optional[str] = None,
                     username: Optional[str] = None) -> Optional[str]:
        """What a yes to THIS call is a yes to, as a text, or None. Override it only next to
        ask_reason, for a call whose target is filled in from stored values: a question that
        is not put (a server already confirmed) has no text to compare, so a stored value
        changed between the gate and `run` would send the call elsewhere unnoticed. The funnel
        takes it at the moment it consults ask_reason (same arguments and identity) and hands
        it as `_call_subject` ("" when the hook raised, None when not consulted); `run`
        passes its own, from the values it is about to use, to `changed_since_asked`."""
        return None

    def changed_since_asked(self, kwargs: Dict[str, Any], now: Optional[str],
                            subject: Optional[str] = None) -> Optional[str]:
        """A refusal when the question this call would raise NOW differs from the one the
        funnel put (`_call_question`), or what it covers NOW (`subject`, call_subject's answer
        from the same values) differs from `_call_subject`, else None. `now` is ask_reason's
        answer computed from the values `run` is about to use. None also when nothing was
        asked to compare with (`_call_question` absent or None: a direct call, or an
        authorizer's allow()), and no subject is compared when `_call_subject` is absent or
        None.

        Deliberate: strict equality of the text, so a server that became confirmed meanwhile
        is refused once too; the retry then passes without a question. Without this, an
        answer to "first connection to h1" let the call go to h2, and a standing grant for a
        known server let it reach one that was forgotten after the gate, as a confirmed first
        contact. The refusal names no value: the question may hold what a stored name
        resolved to, and this text goes to the model."""
        asked = kwargs.get("_call_question")
        if asked is None:
            return None
        before = kwargs.get("_call_subject")
        if (now or "") == str(asked) and (before is None or (subject or "") == str(before)):
            return None
        return ("Error: what this call would reach changed after the user was asked about it "
                "(a stored value, or a confirmed server, changed in between). Nothing was "
                "done. Call again, and the user is asked about what it uses now.")

    def first_contact_confirmed(self, kwargs: Dict[str, Any]) -> bool:
        """Whether this call may make a FIRST contact (take a server it has never seen): hand
        the answer to the engine that would otherwise accept a new server, so one forgotten
        between `run`'s own checks and the connection is refused there instead of trusted.

        True when the call was confirmed (`_call_confirmed`) AND
        - the question put was this tool's own (`_call_question` non-empty), or
        - no question of the tool's was consulted (`_call_question` absent or None: a direct
          call, or an authorizer's allow()).
        False when nothing of the tool's own was asked (`_call_question` is "": the server was
        known when the funnel looked, so a yes covered the call, not a first contact), and
        whenever the call is not confirmed (a workflow step, the coder)."""
        asked = kwargs.get("_call_question")
        return bool(kwargs.get("_call_confirmed")) and (asked is None or bool(asked))

    # Set to True when a call of this tool hands the next move to the person, so the chat
    # turn ENDS after it: the agent loop answers every other call of the round, makes no
    # further model call, and the turn's answer is turn_closing(). A question with options is
    # the case: a model that went on would answer its own question. The person's reply is
    # simply the chat's next turn - nothing is held open for it, because one chat worker
    # serves every chat and a person may answer in an hour. Honoured by the full agent loop
    # (chat_step); a loop of your own around ToolCaller reads it itself.
    ends_turn: bool = False

    def turn_closing(self, args: Dict[str, Any], result: Any) -> Optional[str]:
        """What the person reads as the turn's answer when this call ended it, or None when
        this call does not end the turn. Default: with ends_turn set, the result itself - but
        never an error, after which the model has to go on and say what went wrong. Override
        when the person should read something other than what the model is told."""
        if not self.ends_turn or not isinstance(result, str) or not result.strip():
            return None
        from vaf.core.context import tool_result_is_error
        return None if tool_result_is_error(
            result, content_carrying=bool(self.result_is_deliverable)) else result

    # JSON Schema for parameters (optional but recommended).
    # Validated at dispatch: common weak-model shape mistakes are repaired before
    # run() is called; `content` / `code` fields are passed through verbatim.
    # See docs/agents/TOOL_INPUT_REPAIR.md.
    parameters: Dict[str, Any] = {
        "type": "object",
        "properties": {},
        "required": []
    }

    # Optional: 1–3 example calls that illustrate correct usage.
    # Each entry is a dict of parameter name → value (matching the parameters schema).
    # These are injected into the description so every provider/backend benefits.
    # Leave empty (default) to skip.
    #
    # Example:
    #   input_examples: List[Dict[str, Any]] = [
    #       {"query": "current weather in Berlin"},
    #       {"query": "population of Tokyo", "language": "de"},
    #   ]
    input_examples: List[Dict[str, Any]] = []

    # ── Declarative tool contract ────────────────────────────────────────────
    #
    # permission_level controls the confirmation gate in execute_tool():
    #   "read"      — no confirmation needed (default, safe operations)
    #   "write"     — no confirmation by default, but the action changes state
    #   "dangerous" — always prompts the user before execution
    #   "system"    — internal / agent-only tool; skips the confirmation gate
    #                 entirely even when the legacy risky-tool list would gate it.
    #                 Use for tools the agent calls as part of its own plumbing
    #                 (e.g. memory updates, context tools) where a user prompt
    #                 would be disruptive and the action is already controlled.
    permission_level: Literal["read", "write", "dangerous", "system"] = "read"

    # channel_restrictions: sources where this tool is completely blocked.
    # Write ("channel",) to block it on every chat channel, including one added later
    # (vaf/core/channels.py decides which sources are chat channels). A single channel's
    # name blocks that channel alone; listing all of them by name fails open for the next.
    # The check runs before the tool executes — no confirmation, hard block.
    channel_restrictions: tuple[str, ...] = ()

    # agent_request: how this tool answers a turn ANOTHER AGENT asked for (today a request of
    # the agent in the user's Veyllo App; vaf/core/agent_origin.py). Such a text may carry
    # what that agent read elsewhere, so what a person's word is needed for stays off:
    #   "allow"           - runs as in any other turn of that chat (the default)
    #   "refuse_work"     - starts work that keeps running after the request, without its
    #                       limits (a coder run, an automation, a workflow, a timer's wake, a
    #                       message that makes another agent act)
    #   "refuse_standing" - changes how VAF works for the user from now on (a skill, the
    #                       user's identity, a contact's access, a note later runs act on)
    #   "refuse_person"   - needs the user's own confirmation for another reason
    #   "hold"            - a send that can reach a third party: parked for the user's
    #                       approval where VAF has a park lane for it (vaf/core/outbound_hold),
    #                       refused like "refuse_person" for any other tool
    # Refused tools are hidden from such a turn too. A tool kept off chats
    # (channel_restrictions) is refused there whatever this says, and so is a tool with
    # file_access = "write" (it writes files) unless it is a "hold" a park lane holds. A
    # tool that writes files without that mode declares a refusal here. A value outside the
    # five counts as "refuse_person": a typo must not open a tool.
    agent_request: Literal["allow", "refuse_work", "refuse_standing", "refuse_person",
                           "hold"] = "allow"

    # agent_request_confirm_kind: for a "refuse_work" or "refuse_standing" tool, the kind of
    # the confirmation card the user can answer on the phone instead ("coder", "automation",
    # "workflow", "skill", "identity"; vaf/core/agent_origin.py). Such a call in a request of
    # the Veyllo App's agent does not run and is not refused: it is parked, the asking phone
    # shows exactly the call, and only the user's Yes runs it, once. "" (the default) and any
    # other value keep the refusal.
    agent_request_confirm_kind: str = ""

    # agent_request_confirm_whole_args: the arguments that card shows WHOLE in its top block,
    # because their tail is their meaning (a target path, a host, an address, an id): a
    # ``deploy_to`` cut at 80 characters can end in ``../../home/user/.ssh`` out of sight.
    # Every other argument's first line is cut at 80 there and continued below it.
    agent_request_confirm_whole_args: tuple[str, ...] = ()

    def agent_request_for(self, args: Dict[str, Any]) -> str:
        """``agent_request`` for ONE call, for a tool whose answer depends on its arguments
        (``mcp_call``: the level of the server tool it reaches; ``cloud_storage``: its
        action). The default is the class's value. Read only in a turn another agent asked
        for; the same five values, plus "refuse_write" for a call that writes files (refused
        as a writer is), and an unknown one refuses."""
        return self.agent_request

    # identity_kwargs: which parts of the CALLER's identity the dispatcher passes
    # into run(). Declare what the tool actually consumes; execute_tool assigns
    # exactly these keys before dispatch:
    #   "user_scope_id" - the caller's scope UUID (None = local admin / no scope)
    #   "username"      - the caller's account name
    #   "user_role"     - the caller's DB role, e.g. "admin"
    #   "session_id"    - the chat the call belongs to (None in a lane with no chat), for a
    #                     tool whose answer depends on the conversation, not only the person
    #   "request_origin"- who wrote the turn's request when that was another agent (e.g.
    #                     "veyllo_app"), None for a person's turn; a tool that STORES what
    #                     the turn says marks it with this, so it can be read back fenced
    #
    # This is the only SUPPORTED way for a tool to learn who is calling it, and it
    # works the same for a tool you register yourself via Agent.add_tool() as for a
    # built-in one - the dispatcher reads this declaration, not a list of names it
    # knows. A tool that does NOT declare a key gets nothing for it: the dispatcher
    # removes an identity key the model wrote unless the tool declares it (assigned) or
    # lists it in its own `parameters`, also inside allOf/anyOf/oneOf (its own argument,
    # left to the model).
    #
    # It is not the only way that EXISTS, and pretending otherwise would be a lie in
    # the one place an embedder looks. A handful of built-ins are handed the live
    # agent object as an `_agent` kwarg - chat-lane plumbing for things that need the
    # running agent itself, e.g. the timer tools reading the current source - and anything
    # holding that object can read `_current_user_scope_id` and friends straight off
    # it, declaration or not. That back door is deliberately NOT part of this
    # contract: the dispatcher hands `_agent` to a fixed set of built-in names, there
    # is no declaration for it, and a tool registered through Agent.add_tool() never
    # receives it. Treat it as an internal detail that may disappear; build on
    # identity_kwargs, which is the surface that is kept.
    #
    # The values are ASSIGNED, never defaulted: the arguments reaching a tool start
    # out as whatever the MODEL produced, so a prompt-injected user_role="admin"
    # must be overwritten with the session's real one rather than honored.
    # For file access, declare `file_access` below - it resolves this identity into a
    # boundary for you, on every lane, without a line inside run().
    identity_kwargs: tuple[str, ...] = ()

    # file_access: "read" | "write" | None. Declare the MODE a tool needs, and the per-user
    # file boundary is installed around run() for you - including when something calls
    # `.run()` directly, which the coder, the workflow engine and automations all do.
    #
    # The mode, not the parameter, and that is the whole point. Naming "which argument is a
    # path" would only cover tools that take one; the reason this exists is that most jailed
    # tools protect a DERIVED path. `librarian_agent` installs the boundary so its thirteen
    # sub-tools inherit it and has no path argument at all; `send_mail` protects attachment
    # resolution; the document tools protect what their readers open afterwards. A
    # parameter-shaped declaration would miss exactly the class the jail was invented for,
    # while looking like coverage.
    #
    # "read" reaches further than "write" by the folders of the skills this user may see
    # (see compute_user_jail). Nesting NARROWS only: an inner declaration can shrink what it
    # inherits, never add to it.
    #
    # DECLARING THIS WITHOUT THE MATCHING identity_kwargs IS A HARD ERROR, raised when the
    # class is defined rather than when it runs. `user_jail` installs nothing for a falsy
    # scope - correct for a direct consumer that has no user - so a tool declaring a mode but
    # never receiving a scope would run completely unconfined while LOOKING confined. That is
    # the exact failure this declaration exists to remove, reproduced one layer up, and it
    # would be inherited by every third-party tool: custom tools are loaded as "the first
    # BaseTool subclass found", so they get this contract whether they read about it or not.
    # Class-definition time is the only moment it is noticed before production.
    file_access: str | None = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        mode = getattr(cls, "file_access", None)
        if mode is None:
            return                       # default: nothing wrapped, behaviour byte-identical
        if mode not in ("read", "write"):
            raise TypeError(
                f"{cls.__name__}.file_access must be 'read', 'write' or None, not {mode!r}"
            )
        missing = {"user_scope_id", "user_role"} - set(getattr(cls, "identity_kwargs", ()) or ())
        if missing:
            raise TypeError(
                f"{cls.__name__} declares file_access={mode!r} but its identity_kwargs is "
                f"missing {sorted(missing)}. Without those the dispatcher passes no identity, "
                f"user_jail installs nothing for a falsy scope, and the tool would run "
                f"UNCONFINED while appearing confined. Add "
                f'identity_kwargs = ("user_scope_id", "user_role").'
            )
        run = cls.__dict__.get("run") or getattr(cls, "run", None)
        if run is None or getattr(run, "_vaf_jailed", False):
            return                       # abstract, or already wrapped by a parent class

        @functools.wraps(run)
        def _jailed_run(self, *args, **kw):
            from vaf.tools.filesystem import user_jail
            with user_jail(kw.get("user_scope_id"), kw.get("user_role"), mode=mode):
                return run(self, *args, **kw)

        _jailed_run._vaf_jailed = True
        _jailed_run._vaf_file_access = mode
        cls.run = _jailed_run

    # input_aliases: {canonical_param: [synonyms]}. Weak models often use a
    # synonym for a parameter name (write_file: file_path -> path,
    # message -> content). The input-repair layer (R0, see
    # docs/agents/TOOL_INPUT_REPAIR.md) remaps a present synonym to the
    # canonical name before dispatch. Deliberately NOT a JSON-schema keyword:
    # kept off the model-facing `parameters` so a strict provider (Google
    # Gemini) can never reject the whole tool over an unknown schema field.
    input_aliases: Dict[str, List[str]] = {}

    # side_effect_class: impact classification shown in the confirmation prompt.
    #   "none"        — read-only, no external state changed
    #   "reversible"  — state changed but can be undone
    #   "irreversible"— cannot be undone (e.g. sending an email, deleting a file)
    side_effect_class: Literal["none", "reversible", "irreversible"] = "none"

    # whare_wananga_prereqs: tool names that must run FIRST to set up the state this tool needs
    # (e.g. a plan). During Whare Wananga training these prerequisites are added to the (otherwise
    # class-scoped) sandbox and the agent runs them once before probing this tool, so a tool that
    # "wants a plan first" can actually be exercised. Empty = no prerequisites.
    whare_wananga_prereqs: tuple[str, ...] = ()

    # admin_only: when True the tool is blocked for non-admin users at the
    # execute_tool() level — the agent simply cannot call it during a session
    # with a regular user.  This is checked via the session's user_scope_id /
    # user_role, NOT via channel_restrictions (which is channel-based, not
    # role-based).
    #
    # Use this for tools that must never run on behalf of a regular user —
    # e.g. create_agent_tool, which lets the agent write arbitrary Python code
    # to disk.  An admin has explicitly elevated trust; a regular user has not.
    admin_only: bool = False

    # account_opt_in: True when a regular account gets this tool only if its allowlist NAMES
    # it. A missing or empty allowlist means "everything" for every other tool (the admin
    # UI's creation default; vaf/auth/permissions.py), so without this a new tool of this
    # weight would reach every account the moment it ships. Unlike admin_only the admin
    # can grant it per account; admins and scopeless callers (the machine owner) always
    # have it. Answered in ONE place, `account_allows_tool` in vaf/core/tool_dispatch.py,
    # which the dispatcher and every tool list already ask.
    account_opt_in: bool = False

    # category: which bundle this tool belongs to in the human-facing tool
    # lists - the web tools window, the CLI tool table, the TUI overlay and
    # list_tools. Values come from TOOL_CATEGORIES in vaf/core/tool_contract.py.
    # A value outside that vocabulary is KEPT as declared and rendered as its
    # own bundle, which is what lets a third-party tool or an MCP server name a
    # bundle the framework has never heard of; only an empty or malformed value
    # collapses to the default.
    # Deliberately NOT a JSON-schema keyword: like input_aliases it stays off
    # the model-facing `parameters`, so a strict provider can never reject the
    # whole tool over an unknown schema field. The default is the safe one - an
    # undeclared tool is listed under "general", never hidden.
    category: str = "general"

    # ═══════════════════════════════════════════════════════════════════════════
    # ABSTRACT METHOD
    # ═══════════════════════════════════════════════════════════════════════════
    
    @abstractmethod
    def run(self, **kwargs) -> str:
        """
        The main execution logic.
        The model calls this function.
        
        Arguments:
            kwargs: Parameters from the model (e.g., query="Berlin")
            
        Returns:
            str: The result string that the model reads.
        """
        pass
    
    # ═══════════════════════════════════════════════════════════════════════════
    # UTILITY METHODS
    # ═══════════════════════════════════════════════════════════════════════════

    #: Cap for one ``log()`` message. Domain logs have no rotation and the garbage
    #: collector only reaches them at the end of the day, so an unbounded message is an
    #: unbounded file. In-tree callers cap by hand; a method that strangers use cannot
    #: rely on that.
    LOG_MESSAGE_CHARS = 2000

    def log(self, message) -> None:
        """Write one diagnostic line to ``tools_<date>.log``.

        This is the supported way for a tool to log. It goes to the same place as the rest
        of VAF's diagnostics, follows the same ``debug_logs_enabled`` switch and the same
        ``VAF_LOG_DIR``, and the garbage collector cleans up after it - none of which is
        true for a ``logging.getLogger`` of your own, and none of which requires importing
        anything out of ``vaf.core``.

        The tool name and the current session id are filled in for you::

            self.log("[FETCH] upstream returned 503, retrying")
            # 2026-01-01T12:00:00 [get_weather] session=green123456 [FETCH] upstream ...

        Group your own lines with a ``[PREFIX]``, the way the rest of the log families do.

        The caller's identity is deliberately NOT added. It is not ambient - it arrives as
        arguments to ``run()``, and a tool instance is shared by every user of an agent, so
        anything cached on ``self`` would leak across them. If you want the scope in your
        line, declare ``identity_kwargs`` and put it there yourself.

        Never raises and never returns anything: a broken log line must not be able to fail
        a tool call. Silently does nothing when debug logging is off.
        """
        try:
            from vaf.core.log_helper import append_domain_log
            from vaf.core.subagent_ipc import get_current_session_id
            try:
                session = get_current_session_id() or "-"
            except Exception:
                session = "-"
            text = str(message).replace("\n", " ").replace("\r", " ")
            if len(text) > self.LOG_MESSAGE_CHARS:
                text = text[:self.LOG_MESSAGE_CHARS] + f"... [+{len(text) - self.LOG_MESSAGE_CHARS} chars]"
            append_domain_log("tools", f"[{getattr(self, 'name', '?')}] session={session} {text}")
        except Exception:
            pass

    def query_llm(self, messages, max_tokens=300, temperature=0.7, timeout: int = None,
                  provider: str = None, model: str = None,
                  allow_reasoning_fallback: bool = True) -> Optional[str]:
        """
        Unified LLM query method for tools. 
        Supports both API providers and Local mode automatically.
        
        Args:
            messages: List of message dicts {"role": "...", "content": "..."}
            max_tokens: Maximum tokens to generate
            temperature: Sampling temperature
            
        Returns:
            Optional[str]: Generated text or None if failed
        """
        from vaf.core.config import Config

        config = Config.load()
        # Explicit provider/model override (e.g. the Whare Wananga teacher): force this exact
        # provider+model, bypassing the configured main model. No global Config mutation.
        _provider_override, _model_override = provider, model
        if _provider_override:
            provider = _provider_override
            if provider != "local":
                model = _model_override or config.get(f"api_model_{provider}", "") or config.get("model", "")
            else:
                model = _model_override or config.get("model", "")
        else:
            provider = config.get("provider", "local")
            # FIX: Use correct model ID for the selected provider
            # (Previously it used 'model' which is the LOCAL model ID, causing 400 errors with APIs)
            if provider != "local":
                model = config.get(f"api_model_{provider}", "")
                # Fallback to generic model setting if provider-specific is empty
                if not model:
                   model = config.get("model", "")
                # Hybrid mode: VAF_TOOL_MODEL overrides the model for tools/sub-agents during
                # workflow runs, when it is one of this provider's models.
                from vaf.core.config import tool_model_for
                _tool_model = tool_model_for(provider)
                if _tool_model:
                    model = _tool_model
            else:
                # Local provider uses the main model setting
                model = config.get("model", "")
        
        # 0. Validate Model
        if not model:
            # Fallback: the provider's default from the model catalog (empty for local).
            model = Config.get_default_model(provider)
            if not model:
                print(f"[WARN] Tool {self.name}: No model configured. Skipping LLM query.")
                return None
        
        # The shared one-shot primitive carries everything this method used to hand-roll
        # (the collector with the metadata filter, the executor timeout, the self-heal
        # retry, the local enable_thinking:false POST) plus the two fixes the hand-roll
        # lacked: an error sentinel is None instead of content, and <think> blocks are
        # stripped. The wrapper above keeps what is TOOL policy, not completion
        # mechanics: provider/model resolution and the VAF_TOOL_MODEL override.
        from vaf.core.completion import complete as _complete
        fallback = None
        if provider != "local":
            fallback = Config.PROVIDER_MODELS.get(provider, {}).get("default")
        return _complete(
            messages, provider=provider, model=model,
            max_tokens=max_tokens, temperature=temperature, timeout=timeout,
            allow_reasoning_fallback=allow_reasoning_fallback,
            fallback_model=fallback, caller=f"tool:{self.name}",
        )

    def _stream_local_completion(self, messages, max_tokens: int, temperature: float = 0.2,
                                 idle_timeout: int = 75, on_progress=None) -> str:
        """Stream a completion from the LOCAL llama server with an IDLE timeout.

        Same proven mechanism the research agent uses for sections: a reasoning model
        may think as long as tokens keep flowing (reasoning deltas keep the connection
        alive = progress) but its chain-of-thought is NEVER collected — only `content`
        is returned. A fixed total timeout would kill legitimate long reasoning and leave
        the orphaned request occupying the single server slot. Returns '' on any failure.
        """
        import requests
        import json
        from vaf.core.config import Config
        body = {
            "model": Config.get("model", "") or "user-model",
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        parts = []
        try:
            with requests.post(
                "http://127.0.0.1:8080/v1/chat/completions",
                json=body, stream=True, timeout=(10, idle_timeout),
            ) as resp:
                resp.raise_for_status()
                for raw in resp.iter_lines():
                    line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
                    if not line or not line.startswith("data:"):
                        continue
                    d = line[5:].strip()
                    if d == "[DONE]":
                        break
                    try:
                        delta = (json.loads(d).get("choices") or [{}])[0].get("delta") or {}
                    except Exception:
                        continue
                    piece = delta.get("content") or ""
                    if piece:
                        parts.append(piece)
                        if on_progress:
                            try:
                                on_progress("".join(parts))
                            except Exception:
                                pass
                    # reasoning_content deltas keep the connection alive but are not collected.
        except Exception as e:
            try:
                # Deliberately not self.log(): a broken local stream is a BACKEND diagnosis,
                # and backend_*.log is the file DEBUGGING.md points at for provider trouble.
                # Moving it to tools_*.log would hide it from the person looking for it.
                from vaf.core.log_helper import append_domain_log
                append_domain_log("backend", f"{self.name} stream ended: {type(e).__name__}: {str(e)[:120]}")
            except Exception:
                pass
        return "".join(parts).strip()

    def generate_text(self, messages, max_tokens: int, temperature: float = 0.2,
                      idle_timeout: int = 75, api_timeout: int = 240, on_progress=None) -> str:
        """Provider-aware generation that NEVER returns chain-of-thought.

        Local provider streams (reasoning models may think as long as tokens flow); API
        providers use `query_llm(allow_reasoning_fallback=False)` under a wall-clock guard.
        Returns '' on failure/timeout so the caller runs its own fallback. Use a GENEROUS
        `max_tokens` (e.g. 8192): a reasoning model needs room to finish thinking AND emit
        the answer — a tight budget cuts it off mid-reasoning, leaving empty content.
        """
        from vaf.core.config import Config
        if (Config.get("provider", "local") or "local").strip().lower() == "local":
            return self._stream_local_completion(messages, max_tokens, temperature,
                                                 max(15, idle_timeout), on_progress)
        from vaf.core.bounded_run import run_on_worker

        def _ask():
            return self.query_llm(
                messages=messages, max_tokens=max_tokens, temperature=temperature,
                allow_reasoning_fallback=False,
            ) or ""

        # On a worker in this call's context: the call keeps its lane, account and
        # background run (a bare thread starts with none of them).
        try:
            content = run_on_worker(_ask, timeout=max(10, api_timeout), label="generate-text")
        except Exception:  # the timeout included: the caller runs its own fallback
            return ""
        return str(content or "").strip()

    @staticmethod
    def sanitize_model_text(raw: str) -> str:
        """Strip <think>…</think> blocks and markdown fences, and reject output that is
        pure chain-of-thought (returns '' so the caller's fallback fires). Mirrors the
        research agent's reasoning-leak guard so a reasoning model's thoughts never end up
        in generated content. JSON/structured output (starts with '{' or '[') is kept."""
        if not raw:
            return ""
        import re as _re
        from vaf.core.completion import strip_think_blocks
        text = strip_think_blocks(raw)
        text = _re.sub(r'^```[a-zA-Z]*\s*', '', text)
        text = _re.sub(r'\s*```\s*$', '', text).strip()
        if not text:
            return ""
        if text[0] in '{[':
            return text  # structured output — not chain-of-thought
        low = text.lower()
        reasoning_markers = (
            'thinking process', 'okay,', 'okay ', 'let me', "let's", 'alright',
            'the user', 'we need', 'i need ', 'hmm', '1. **analyze',
        )
        if any(low.startswith(mk) for mk in reasoning_markers):
            return ""
        return text

    def get_description_with_examples(self) -> str:
        """Return description with optional input_examples appended as text.

        Provider-agnostic: examples are embedded in the description string so
        every backend (OpenAI, Anthropic, Google, local) sees them without
        requiring special API fields.
        """
        desc = self.description or ""
        examples = getattr(self, "input_examples", None) or []
        if not examples:
            return desc
        import json
        lines = [desc, "", "Examples:"]
        for ex in examples[:3]:  # cap at 3 to avoid bloat
            try:
                lines.append(f"  {self.name}({json.dumps(ex, ensure_ascii=False)})")
            except Exception:
                pass
        return "\n".join(lines)

    def get_schema(self) -> Dict[str, Any]:
        """Get the tool schema for the model (description includes examples)."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.get_description_with_examples(),
                "parameters": self.parameters
            }
        }

    def get_contract_metadata(self) -> Dict[str, Any]:
        """
        Return declarative tool metadata for central policy checks.

        Delegates to resolve_tool_contract() rather than reading the attributes
        again: a second hand-rolled projection is how a contract field comes to
        exist in one place and be missing in the other. Imported inside the
        method so vaf.tools.base keeps its empty import surface.
        """
        from dataclasses import asdict
        from vaf.core.tool_contract import resolve_tool_contract
        data = asdict(resolve_tool_contract(self.name, self))
        data["channel_restrictions"] = list(data["channel_restrictions"])
        return data

    def __repr__(self) -> str:
        return f"<Tool: {self.name}>"


def format_tool_signature(tool, max_chars: int = 180) -> str:
    """Compact call signature from a tool's JSON-schema parameters.

    Shape: ``name(req: type, req2: type, [opt: type])`` - required parameters
    first, optional ones bracketed. Used by search_tools so a discovered tool
    is callable without guessing parameters. Returns "" when the tool declares
    no name or no properties. Fail-safe: never raises (callers sit on the tool
    dispatch path).
    """
    try:
        name = getattr(tool, "name", "") or ""
        params = getattr(tool, "parameters", None) or {}
        props = params.get("properties") or {}
        if not name or not isinstance(props, dict) or not props:
            return ""
        required = [p for p in (params.get("required") or []) if p in props]
        optional = [p for p in props if p not in required]
        parts = [f"{p}: {(props[p] or {}).get('type', 'any')}" for p in required]
        parts += [f"[{p}: {(props[p] or {}).get('type', 'any')}]" for p in optional]
        sig = f"{name}({', '.join(parts)})"
        if len(sig) > max_chars:
            sig = sig[:max_chars - 4] + "...)"
        return sig
    except Exception:
        return ""
