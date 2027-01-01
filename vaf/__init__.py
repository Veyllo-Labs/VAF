# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
from .version import __version__

# Not `from typing import ...`: VAF's entry points import this package before sys.path is put
# right (vaf/core/python_start.py), so nothing from outside the package is imported here. Type
# checkers read a variable of this name as true.
TYPE_CHECKING = False

if TYPE_CHECKING:
    # Static type-checkers only (mypy / Pyright / VS Code): resolve the lazy public
    # API to the real classes so `from vaf import Agent` autocompletes and type-checks.
    # No runtime import here — `import vaf` stays cheap (the real loading is in
    # __getattr__ below). Paired with the vaf/py.typed marker (PEP 561).
    from .core.log_helper import install_thread_excepthook
    from .core.account_end import (AccountEndError, add_account_end_step, begin_account_end,
                                   delete_kept_data, ended_accounts, resume_account_ends)
    from .core.account_names import AccountNameRefused, check_account_name
    from .core.agent_events import (UI_EVENT_TYPES, AgentEvent, add_event_listener,
                                    announce_change, announce_document, announce_file,
                                    remove_event_listener)
    from .core.automation_triggers import RoomTriggerWatch
    from .core.code_audit import AuditFinding, AuditReport, code_audit
    from .core.completion import is_error_reply, strip_think_blocks
    from .core.confirmation_store import (ConfirmationNotice, add_confirmation_listener,
                                          answer_confirmation, pending_confirmation,
                                          remove_confirmation_listener,
                                          wait_for_confirmation)
    from .core.data_stores import is_vaf_state
    from .core.environments import EnvironmentManager, get_environment_manager
    from .core.fair_queue import QueueBusy, ResourceQueue, WaitInfo, queue_metrics, resource_queue
    from .core.git_runner import run_project_git
    from .core.rate_window import RateWindow
    from .core.scripted_backend import ScriptedBackend
    from .core.office_convert import DocumentText, document_text
    from .core.office_package import OfficeFileUnreadable, open_workbook
    from .core.pdf_extract import extract_pdf_markdown
    from .core.session import (TurnRound, TurnStatus, list_sessions, model_text,
                               returned_turn_copy, stored_turn_copy)
    from .core.subagent_ipc import (get_current_turn_id, session_context,
                                    set_current_session_id, set_current_turn_id)
    from .core.revocation import (add_revocation_listener, remove_revocation_listener,
                                  restore_account, revoke_account, stop_account_work,
                                  stop_session)
    from .core.system_prompt import SOUL_CONTINUITY_ADDENDUM, build_capability_addendum
    from .core.terminal_text import own_links_as_labels, terminal_text
    from .core.threat_db import UploadVerdict, inspect_upload, record_threat
    from .core.trust import (list_standing_grants, mark_trusted_dir, revoke_standing_grants,
                             set_tool_policy)
    from .core.a2a.client import RemoteRefused, RemoteRoom
    from .core.a2a.invite import invitation as room_invitation
    from .core.a2a.room import (BOOKKEEPING_KINDS, NON_CONVERSATION_KINDS, Room, RoomError,
                                derive_peer_id, describe as describe_room_entry,
                                fold_owners as fold_room_owners, fold_tasks as fold_room_tasks,
                                fold_votes as fold_room_votes, invited_rooms, joined_rooms,
                                participant_key, unread_counts)
    from .core.a2a.store import StoreError, UnsafeName
    from .core.path_jail import (PathEscape, WriteRefused, contained_path, describe_error,
                                 is_overlong_path, is_remote_path, open_for_write,
                                 safe_entry_name)
    from .core.tool_dispatch import account_allows_tool
    from .core.voice_turn import TurnOutcome, VoiceTurnEngine
    from .core.work_folder import current_work_folder, work_folder
    from .core.workspace_guard import is_host_config, project_dir_refusal
    from .core.workbook_edit import WorkbookEdit, WorkbookOperationError, edit_workbook
    from .core.workbook_model import WorkbookModel, read_workbook, workbook_text
    from .core.workbook_pool import ReaderUnavailable, WorkbookStream
    from .core.workbook_recalc import RECALC_REASON_CODES, WorkbookRecalc, recalculate_workbook
    from .core.tool_dispatch import (ToolCallHooks, ToolCallOutcome, ToolCaller, ToolRequest,
                                     advise_tools,
                                     set_account_allowlist_resolver,
                                     set_account_directory_resolver,
                                     set_confirmation_bypass_resolver)
    from .framework import Agent, CoreAgent
    from .network.egress import EgressPolicy, EgressRefused, egress_session
    from .tools.base import BaseTool
    from .tools.filesystem import jail_allows, user_jail, walk_allowed

__all__ = ["__version__", "AccountEndError", "AccountNameRefused", "Agent", "AgentEvent",
           "AuditFinding", "AuditReport", "BOOKKEEPING_KINDS", "BaseTool",
           "ConfirmationNotice", "CoreAgent", "DocumentText", "RECALC_REASON_CODES",
           "EgressPolicy", "EgressRefused", "EnvironmentManager",
           "NON_CONVERSATION_KINDS", "OfficeFileUnreadable",
           "PathEscape", "QueueBusy", "RateWindow", "ReaderUnavailable", "RemoteRefused",
           "RemoteRoom", "ResourceQueue", "Room", "RoomError", "RoomTriggerWatch",
           "SOUL_CONTINUITY_ADDENDUM", "ScriptedBackend",
           "StoreError", "ToolCallHooks", "ToolCallOutcome", "ToolCaller", "ToolRequest",
           "TurnOutcome",
           "TurnRound",
           "TurnStatus",
           "UI_EVENT_TYPES",
           "UnsafeName",
           "UploadVerdict", "VoiceTurnEngine", "WaitInfo", "WorkbookEdit", "WorkbookModel",
           "WorkbookOperationError", "WorkbookRecalc", "WorkbookStream",
           "WriteRefused",
           "account_allows_tool", "add_account_end_step", "add_confirmation_listener",
           "add_event_listener",
           "add_revocation_listener", "advise_tools", "announce_change", "announce_document",
           "announce_file", "answer_confirmation",
           "begin_account_end", "build_capability_addendum", "check_account_name",
           "code_audit", "contained_path", "current_work_folder", "delete_kept_data",
           "derive_peer_id", "describe_error",
           "describe_room_entry", "document_text", "edit_workbook", "egress_session", "ended_accounts",
           "extract_pdf_markdown",
           "fold_room_owners", "fold_room_tasks", "fold_room_votes", "get_current_turn_id",
           "get_environment_manager", "inspect_upload",
           "install_thread_excepthook", "invited_rooms", "is_error_reply", "is_host_config",
           "is_overlong_path", "is_remote_path", "is_vaf_state",
           "jail_allows", "joined_rooms",
           "list_sessions", "list_standing_grants", "mark_trusted_dir", "markers", "model_text",
           "open_for_write", "open_workbook", "own_links_as_labels",
           "participant_key", "pending_confirmation", "project_dir_refusal", "queue_metrics",
           "read_workbook", "recalculate_workbook", "record_threat",
           "remove_confirmation_listener", "remove_event_listener",
           "remove_revocation_listener",
           "resource_queue", "restore_account", "resume_account_ends",
           "returned_turn_copy", "revoke_account",
           "revoke_standing_grants",
           "room_invitation",
           "run_project_git", "safe_entry_name", "session_context",
           "set_account_allowlist_resolver", "set_account_directory_resolver",
           "set_confirmation_bypass_resolver", "set_current_session_id", "set_current_turn_id",
           "set_tool_policy", "stop_account_work",
           "stop_session", "stored_turn_copy", "strip_think_blocks", "terminal_text",
           "unread_counts", "user_jail", "wait_for_confirmation", "walk_allowed", "work_folder",
           "workbook_text"]


def __getattr__(name):
    # Lazy public API (PEP 562). Keeps `import vaf` cheap: the ~9k-line core
    # engine and its dependency chain (incl. the latent Agent<->thinking_mode
    # cycle, which resolves fine at call time) are only loaded on first access
    # to `vaf.Agent` / `vaf.CoreAgent`.
    if name in ("Agent", "CoreAgent"):
        from .framework import Agent, CoreAgent
        return {"Agent": Agent, "CoreAgent": CoreAgent}[name]
    if name == "BaseTool":
        # What you subclass to add a tool, and where you declare identity_kwargs so the
        # dispatcher hands your tool the caller's identity. Pure stdlib underneath, so it
        # costs nothing on the slim base.
        from .tools.base import BaseTool
        return BaseTool
    if name == "install_thread_excepthook":
        # Uncaught exceptions in background threads otherwise die on stderr with no
        # on-disk trace: CPython's default threading.excepthook prints and returns.
        # This routes them into crash_<date>.log in the VAF log store, chaining any
        # hook installed before it. Exported because the framework starts threads on
        # an embedder's behalf (bounded runs, sub-agent IPC) - the embedder has the
        # same blind spot - and log_helper itself is internal (see docs/EMBEDDING.md).
        from .core.log_helper import install_thread_excepthook
        return install_thread_excepthook
    if name in ("PathEscape", "WriteRefused", "contained_path", "describe_error",
                "is_overlong_path", "is_remote_path", "open_for_write", "safe_entry_name"):
        # Keep a caller-supplied path inside the directory it may touch. The
        # jail above answers WHICH roots a caller owns; this answers whether a
        # fragment or a name stays inside the one root you opened it against,
        # decided on RESOLVED paths so a symlink planted in that root cannot
        # carry a write out of it. Any tool that takes a path from a model, a
        # request body or a peer needs this before it opens anything.
        # open_for_write is the open itself: checking a path and then calling open() on it
        # decides one thing and writes another (a link at the name, a folder swapped on the
        # way). Seven of VAF's own writers did exactly that.
        # is_remote_path is asked before anything above, for an absolute path from outside:
        # on Windows merely resolving a share path (\\host\share) opens an SMB connection to
        # that host with the account's NTLM login attempt, and every check here resolves.
        # is_overlong_path is asked before that: resolving a path and comparing it with its
        # root cost time that grows with the square of its length, and a text longer than any
        # file system opens is refused while it is still text.
        # describe_error is the answer when the file operation itself fails: the operating
        # system's error quotes the absolute path it failed on, so str(e) in a reply hands
        # the caller the outside of the root it was just contained in.
        from .core.path_jail import (PathEscape, WriteRefused, contained_path, describe_error,
                                     is_overlong_path, is_remote_path, open_for_write,
                                     safe_entry_name)
        return {"PathEscape": PathEscape, "WriteRefused": WriteRefused,
                "contained_path": contained_path, "describe_error": describe_error,
                "is_overlong_path": is_overlong_path,
                "is_remote_path": is_remote_path, "open_for_write": open_for_write,
                "safe_entry_name": safe_entry_name}[name]
    if name in ("work_folder", "current_work_folder"):
        # The folder a turn works in, for a process that serves more than one project: an
        # application declares it around the turn (`with vaf.work_folder(path):`), a tool asks
        # for it. The engine, its file and command tools and the coder each took the process's
        # current folder, which in VAF's own service belongs to nobody. Stdlib-only. See
        # docs/EMBEDDING.md, "One process, several project folders".
        from .core import work_folder as _work_folder
        return getattr(_work_folder, name)
    if name in ("EnvironmentManager", "get_environment_manager"):
        # A container, a volume and a network of one's own to run, install and test code
        # in, per person. VAF's own python_sandbox, test runner and coder use this object;
        # an application that lets a model run code needs the same separation and gets it
        # from here instead of composing docker calls. Stdlib at module level. See
        # docs/EMBEDDING.md, "Sandbox environments".
        from .core.environments import EnvironmentManager, get_environment_manager
        return {"EnvironmentManager": EnvironmentManager,
                "get_environment_manager": get_environment_manager}[name]
    if name == "user_jail":
        # Confine one tool run to the caller's own files. Declaring identity_kwargs tells
        # the dispatcher WHO is calling; this turns that answer into an actual boundary.
        # Enter it INSIDE your run(): a tool is also called directly, without any
        # dispatcher to have set it. See docs/EMBEDDING.md.
        from .tools.filesystem import user_jail
        return user_jail
    if name == "run_project_git":
        # git in a folder a model writes. Its .git is as writable as the rest, and git starts
        # the programs that directory's config and hooks name, outside any jail the model ran
        # in. VAF's coder, project history, snapshots and code audit each needed this, and two
        # of them hand-rolled half of it. Stdlib at module level. See docs/EMBEDDING.md.
        from .core.git_runner import run_project_git
        return run_project_git
    if name == "jail_allows":
        # The same boundary asked from OUTSIDE a tool run: may this account reach this path?
        # A route that serves or stores a file for an account needs the answer its tools
        # get, and VAF's own file routes were the proof - they carried a hand copy that knew
        # the account folder and not the rest, and the save routes carried none.
        from .tools.filesystem import jail_allows
        return jail_allows
    if name == "walk_allowed":
        # A folder walked for a caller: asking about the folder answers nothing about a link
        # or a refused folder below it. VAF's own lanes (the searches and
        # listings, the linter, the copies into a sandbox or a browser, the uploads) each
        # walked on their own. See docs/EMBEDDING.md, "A tool that walks a folder".
        from .tools.filesystem import walk_allowed
        return walk_allowed
    if name == "is_vaf_state":
        # Is this path VAF's own state (the custom tools it executes, the MCP commands it
        # starts, the grants and skills it obeys)? The other static half of a write screen,
        # beside jail_allows' per-account half. VAF's file tools, its project and mount checks
        # and the sandbox copy-out ask it; a third-party write tool run for an admin got no
        # screen at all without it. Stdlib at module level. See docs/EMBEDDING.md.
        from .core.data_stores import is_vaf_state
        return is_vaf_state
    if name in ("is_host_config", "project_dir_refusal"):
        # is_host_config: is this path part of the home directory's configuration (its dot
        # entries, autostart, the Python user site, launch agents), which runs or steers
        # programs outside any containment at the next login or start? The third static
        # half of a write screen, beside is_vaf_state and jail_allows; VAF's file tools,
        # project and mount checks and the sandbox copy-out ask it.
        # project_dir_refusal: may THIS caller use a folder as a project (not unsafe, and
        # inside the caller's own tree)? VAF's web workspace resolver, its headless runner,
        # the coder and the jailed shell ask both halves together for a folder a stored
        # record names. Stdlib at module level. See docs/EMBEDDING.md.
        from .core import workspace_guard
        return getattr(workspace_guard, name)
    if name in ("VoiceTurnEngine", "TurnOutcome"):
        # The live-call turn pipeline as an object: audio bytes in, ONE decided
        # TurnOutcome back - noise gate, STT, speaker verification with the
        # anti-spoofing rules, the reflex policy, the first-layer reply, the
        # delegate DECISION. The embedder owns the transport and the TTS (the
        # outcome carries text + language), and injects its own STT via the
        # `transcribe` seam. Exported after the web handler became a thin
        # consumer of this exact object - that consumer is the proof the
        # surface suffices. Pure stdlib at module level (slim-base safe).
        from .core.voice_turn import VoiceTurnEngine, TurnOutcome
        return {"VoiceTurnEngine": VoiceTurnEngine, "TurnOutcome": TurnOutcome}[name]
    if name in ("ResourceQueue", "QueueBusy", "WaitInfo", "resource_queue", "queue_metrics"):
        # A fair waiting queue in front of a scarce resource: one person with many
        # requests no longer holds up the others, a waiter learns its place and the
        # expected wait, and a full queue says "busy" instead of going silent. VAF's own
        # speech lanes wait in it; QueueBusy is also the engine contract an injected
        # `transcribe` seam raises to say its recognizer is busy. Stdlib only. See
        # docs/EMBEDDING.md, "Sharing a scarce resource fairly".
        from .core import fair_queue
        return getattr(fair_queue, name)
    if name == "RateWindow":
        # At most N units per key in any window of seconds: the bound a lane serving
        # several people puts on each of them, so one person's flood cannot slow the
        # lane for the others. VAF's web room lane bounds each account's writes with it,
        # and the Veyllo App link its messages, sessions and room bytes; those were four
        # hand-written copies of the same window. Stdlib only. See docs/EMBEDDING.md,
        # "Bounding what one person may send".
        from .core.rate_window import RateWindow
        return RateWindow
    if name == "ScriptedBackend":
        # A model you can run without a model: Agent(backend=ScriptedBackend([...])) answers
        # a turn from a script (text, tool calls the engine really runs, failures) with no
        # key and no network. Exported because VAF's own suite hand-wrote the same fake
        # seventy times by replacing a private attribute, its vendorable contract suite and
        # its examples among them, and an application had no way at all to test its
        # integration offline. Loads the backend manager, no provider SDK. See
        # docs/EMBEDDING.md, "Running without a model".
        from .core.scripted_backend import ScriptedBackend
        return ScriptedBackend
    if name == "is_error_reply":
        # Tell a turn that failed from a turn that answered. run() and chat_step do not
        # raise for a failing provider: the failure comes back as the turn's text, with
        # internal detail in it. VAF's own queue runner is the proof it is needed: it sent
        # that text to contacts on WhatsApp and Telegram until it asked this. Stdlib at
        # module level. See docs/EMBEDDING.md.
        from .core.completion import is_error_reply
        return is_error_reply
    if name == "strip_think_blocks":
        # A model's marked reasoning out of its text: <think> and <thinking> blocks in any
        # case and <redacted_reasoning> blocks, an unclosed opener cutting to the end. Every
        # reader that stores or forwards a stream needs this rule; VAF's own lanes carried
        # twenty-one hand copies of it that disagreed, and the messenger lane sent a block
        # in capitals or one the model never closed. Stdlib at module level. See
        # docs/EMBEDDING.md.
        from .core.completion import strip_think_blocks
        return strip_think_blocks
    if name == "terminal_text":
        # Text from somebody else as a terminal may show it: escape sequences and control
        # characters removed, so a model reply, a room entry or a peer's message cannot set the
        # window title, clear the screen, plant a link or write the clipboard of whoever reads
        # it. Exported because the facade's own examples print model output and remote room
        # text to a terminal, and VAF's own terminal lanes (the CLI, the full-screen app, the
        # engine's fallback print) apply this same definition. Rich is a base dependency, so
        # the slim base is unaffected. See docs/EMBEDDING.md, "Showing text on a terminal".
        from .core.terminal_text import terminal_text
        return terminal_text
    if name == "own_links_as_labels":
        # VAF's own file link (`[link=file:///path]/path[/link]`, the coder's and the workflow
        # engine's) shown as the path it opens, every other character kept: for text shown
        # anywhere but a Rich console. Exported because the facade's own outputs carry that
        # markup (a workflow's run() answer, an inline coder result the model repeats) and
        # VAF's own lanes need it at twelve sites: the browser bridge, the stored chat copies,
        # the messenger and Veyllo App chain, the main-messenger lane and the reloaded
        # transcript. The same object as
        # vaf.core.terminal_text.own_links_as_labels, no wrapper. See docs/EMBEDDING.md,
        # "Showing text on a terminal".
        from .core.terminal_text import own_links_as_labels
        return own_links_as_labels
    if name in ("TurnRound", "TurnStatus", "model_text", "returned_turn_copy",
                "stored_turn_copy"):
        # How a turn ended, beside its text, and the rule for keeping its failure out of
        # what a model reads later. `Agent.last_turn` / `CoreAgent.last_turn` hand out the
        # TurnStatus; a transcript kept from the stream is stored with `stored_turn_copy`
        # and read back with `model_text`. Exported because VAF's own hosts that keep the
        # stream - the queue runner's chat lane and its sub-agent drain, the interactive
        # CLI and the TUI, `vaf run -p` - read the engine's private turn fields for it, and
        # five in-tree readers of a stored chat already ask `model_text`. Module-level
        # imports are stdlib, typer (a base dependency) and the channel registry, so the
        # slim base is unaffected. `TurnRound` is one generation round in
        # `TurnStatus.rounds`: the web chat lane and the TUI each need to tell a turn's
        # rounds apart to show them in order. `returned_turn_copy` is the stored copy of a
        # turn's RETURN value: it takes off the engine's leading `[ASYNC_ACK]` /
        # `[SYSTEM_LOG_ONLY]` head and marks the latter failed. Three in-tree copies stored the
        # return value by hand, head included: the queue runner's chat lane when
        # nothing streamed and both formats of `vaf run -p --save-session`. See
        # docs/EMBEDDING.md.
        from .core.session import (TurnRound, TurnStatus, model_text, returned_turn_copy,
                                   stored_turn_copy)
        return {"TurnRound": TurnRound, "TurnStatus": TurnStatus, "model_text": model_text,
                "returned_turn_copy": returned_turn_copy,
                "stored_turn_copy": stored_turn_copy}[name]
    if name == "list_sessions":
        # One account's conversations, newest first: the list an application draws to pick
        # a chat from, under the same owner rule `Agent(session=...)` and
        # `Agent.load_session_context` check (a chat without an owner is the machine
        # owner's). Exported because every surface of VAF's own that draws such a list - the
        # web sidebar, the terminal app's panel, `vaf run`'s and `vaf chat`'s session lists -
        # needs it, and a stranger had only the internal SessionManager, whose plain
        # `list()` shows ownerless chats to every account. See docs/EMBEDDING.md.
        from .core.session import list_sessions
        return list_sessions
    if name in ("set_current_session_id", "session_context", "set_current_turn_id",
                "get_current_turn_id"):
        # The per-thread declarations of which chat and which exchange this thread serves.
        # A value declared on one thread is invisible to threads started elsewhere, and a
        # host that drives agents from threads of its own (a worker pool, a borrowed thread
        # for one session-scoped read) must declare them, or session-scoped writes go to the
        # account's store without a chat and events carry no turn. Exported because
        # docs/EMBEDDING.md obliges a stranger to call them and VAF's own CLI, terminal app and
        # web interface import them at nine sites. The same objects as in
        # vaf.core.subagent_ipc, no wrapper.
        from .core.subagent_ipc import (get_current_turn_id, session_context,
                                        set_current_session_id, set_current_turn_id)
        return {"set_current_session_id": set_current_session_id,
                "session_context": session_context,
                "set_current_turn_id": set_current_turn_id,
                "get_current_turn_id": get_current_turn_id}[name]
    if name == "ToolRequest":
        # What an authorizer is handed: the caller's identity, which is trustworthy, and the
        # model's arguments, which are not. Exported so an application can type-annotate its
        # authorizer and, in tests, build one without an agent.
        from .core.tool_dispatch import ToolRequest
        return ToolRequest
    if name == "ToolCaller":
        # Run a tool the way the agent runs one - policy, confirmation gate, declared
        # identity, bounded execution, events - without an Agent, a session or a chat turn.
        # This is the same object the agent's own dispatch uses; there is not a second
        # implementation for embedders. Stdlib-only underneath, so the slim base is
        # unaffected. See docs/EMBEDDING.md.
        from .core.tool_dispatch import ToolCaller, ToolRequest
        return ToolCaller
    if name == "ToolCallHooks":
        # The four measured positions inside one tool call - after policy, before
        # dispatch, after dispatch, after emit - as one object `ToolCaller(hooks=...)`
        # takes. The chat lane's own gates ride them; a scheduler or a planner of your
        # own puts its gates and guardrails in the same places without patching the
        # loop. The parameter was public and its type was not, which is the shape of a
        # facade gap. See docs/EMBEDDING.md.
        from .core.tool_dispatch import ToolCallHooks
        return ToolCallHooks
    if name == "ToolCallOutcome":
        # What `ToolCaller.call(name, args)` returns: the answer, and whether the tool
        # started at all. A refusal before dispatch and a tool's own failure can read the
        # same, so a loop that learns from failures or counts tool use reads the flag. A
        # public method whose return type is not public is a facade gap. See
        # docs/EMBEDDING.md.
        from .core.tool_dispatch import ToolCallOutcome
        return ToolCallOutcome
    if name == "account_allows_tool":
        # The allowlist resolver's read side: would this account be allowed to run
        # this tool? The funnel asks it before every call; a UI that LISTS tools asks
        # it to hide what the account may not run, instead of offering it and letting
        # the refusal arrive after the click. Carries the exemptions with it (no scope
        # and admins are unrestricted), which is why listing surfaces must not rebuild
        # the check from the resolver alone. Stdlib-only underneath. See docs/EMBEDDING.md.
        from .core.tool_dispatch import account_allows_tool
        return account_allows_tool
    if name == "advise_tools":
        # A tool's way to hand the model the tool its answer tells it to use next, instead
        # of only naming it: called inside a ToolCaller call, filtered by the funnel's own
        # stages, returned in ToolCallOutcome.advised_tools. Stdlib-only underneath.
        # See docs/EMBEDDING.md.
        from .core.tool_dispatch import advise_tools
        return advise_tools
    if name == "set_account_allowlist_resolver":
        # Which tools each ACCOUNT may use, answered by YOUR backend. One resolver per
        # process, consulted in the funnel after the hard policy block and BEFORE the
        # authorizer, so an account-level ban cannot be lifted by an allow(). The answer
        # also crosses into the coder child as data (VAF_ALLOWED_TOOLS). Stdlib-only
        # underneath, so the slim base is unaffected. See docs/EMBEDDING.md.
        from .core.tool_dispatch import set_account_allowlist_resolver
        return set_account_allowlist_resolver
    if name == "set_account_directory_resolver":
        # Which accounts exist here, by name: what "invite bob" resolves against and
        # what a room's invite picker lists. Exported on the day it was measured -
        # the two framework files that were about to read the harness's auth store
        # for it (config.py, the room commands) are the same import the allowlist
        # resolver deleted, and a multi-tenant embedder holds this directory in
        # their own backend exactly as they hold the plans table.
        from .core.tool_dispatch import set_account_directory_resolver
        return set_account_directory_resolver
    if name == "set_confirmation_bypass_resolver":
        # The allowlist resolver's sibling: whether an ACCOUNT holds the admin-granted
        # hands-off switch that skips the tool-confirmation dialog. Consulted UNDER the
        # authorization stages, so it can only remove the human question, never widen
        # who may call what; every use is announced as a gate_bypassed event. Unregistered
        # means: nobody has it. Stdlib-only underneath. See docs/EMBEDDING.md.
        from .core.tool_dispatch import set_confirmation_bypass_resolver
        return set_confirmation_bypass_resolver
    if name in ("EgressPolicy", "EgressRefused", "egress_session"):
        # Fetch a URL that someone else chose - a model, a web page, a mail - without
        # letting it reach this machine. On the machine VAF runs on, a tokenless request
        # from 127.0.0.1 is the owner, so a fetch tool that dials loopback hands the owner's
        # data to whoever chose the URL; the same request reaches the cloud metadata service
        # and the LAN. VAF's own fetch tools were the proof: nine of them dialled whatever
        # they were given. A tool an embedder registers that takes a URL from the model has
        # the same exposure next to the harness. requests is a base dependency, so the slim
        # base is unaffected. See docs/EMBEDDING.md.
        from .network.egress import EgressPolicy, EgressRefused, egress_session
        return {"EgressPolicy": EgressPolicy, "EgressRefused": EgressRefused,
                "egress_session": egress_session}[name]
    if name in ("code_audit", "AuditReport", "AuditFinding"):
        # Review a code change the way a hosted reviewer does - scope from git, linters and a
        # secret pass as evidence, one review call that must quote the code, a verification
        # call before anything is reported, a fix prompt per finding and a completion
        # contract - with YOUR model: `ask(messages, max_tokens) -> str`. VAF's coding
        # agent runs it after every commit inside its loop, the main agent's code_audit tool
        # and `vaf audit` are the other two callers. Stdlib and git only underneath. See
        # docs/EMBEDDING.md and docs/agents/CODE_AUDIT.md.
        from .core import code_audit as _code_audit
        return getattr(_code_audit, name)
    if name in ("AgentEvent", "add_event_listener", "remove_event_listener", "announce_file",
                "announce_document", "announce_change", "UI_EVENT_TYPES"):
        # What an agent does, as stamped events for a UI of your own: every event of every
        # agent in this process (one listener per agent: `add_event_listener` on `Agent` or
        # `CoreAgent`), tool cards, the context gauge and the files a tool creates included,
        # each saying which chat, account, turn and step it belongs to. `announce_file` and
        # `announce_document` are how a tool of your own announces a file on that stream,
        # and `announce_change` how it tells one account's screens to refetch a list.
        # `UI_EVENT_TYPES` names every type VAF publishes for a screen, so a listener's
        # switch is written against a set instead of a list copied out of the docs.
        # VAF's own web interface hears the engine and its tools this way and no longer is
        # called by them. Stdlib-only underneath, so `import vaf` and the slim base stay
        # cheap. See docs/EMBEDDING.md, "Showing what the agent does in your own UI".
        from .core import agent_events
        return getattr(agent_events, name)
    if name in ("AccountEndError", "add_account_end_step", "begin_account_end",
                "delete_kept_data", "ended_accounts", "resume_account_ends"):
        # What becomes of an account's data when your application deletes the account: its
        # logins, keys and grants go, and what lies under its NAME is set aside, so the next
        # account of that name does not find it, or all of it is deleted for good. Begun before your row goes and finished after
        # it, so a crash in between is finished at the next start. VAF's own deletion runs on
        # it. See docs/EMBEDDING.md, "When an account is deleted".
        from .core import account_end
        return getattr(account_end, name)
    if name in ("AccountNameRefused", "check_account_name"):
        # What a new account may be called: its name is a folder name for VAF, so it has to open
        # one folder, and only its own, on every system. VAF's own account store asks it.
        # See docs/EMBEDDING.md, "What a new account may be called".
        from .core import account_names
        return getattr(account_names, name)
    if name in ("revoke_account", "restore_account", "stop_account_work", "stop_session",
                "add_revocation_listener", "remove_revocation_listener"):
        # Taking an account's access away so that it reaches work ALREADY running: its turns
        # stop, its queued follow-ups and sub-agents and background commands end, the tool
        # funnel refuses it before any admin exemption, and the listeners hear of it (VAF's
        # web server closes the account's sockets that way). Your auth decides WHEN; these
        # make it take effect. VAF's own admin routes and its Stop button are the callers that
        # replaced their hand code with them. Stdlib-only underneath. See docs/EMBEDDING.md.
        from .core import revocation
        return getattr(revocation, name)
    if name in ("ConfirmationNotice", "add_confirmation_listener", "remove_confirmation_listener",
                "answer_confirmation", "pending_confirmation", "wait_for_confirmation"):
        # Answering "allow this tool?" in your own UI: the store where a question waits for
        # its answer (one per chat, by its id), the listeners that show and close a dialog,
        # and the answer and replay doors. VAF's web UI and terminal app answer through
        # exactly these. Stdlib-only, so they work without the [server] extra. See
        # docs/EMBEDDING.md, "Asking your users".
        from .core import confirmation_store
        return getattr(confirmation_store, name)
    if name in ("mark_trusted_dir", "set_tool_policy", "list_standing_grants",
                "revoke_standing_grants"):
        # Standing grants: what lets a gated tool run without asking, per account, and the
        # read and the undo for it. A grant skips the question before any event is emitted,
        # so one nobody can list or take back only ever grows; VAF's settings and its
        # `vaf trust` command are built on these four. Stdlib-only. See docs/EMBEDDING.md.
        from .core import trust
        return getattr(trust, name)
    if name in ("UploadVerdict", "inspect_upload", "record_threat"):
        # Content arriving from someone else, judged once and remembered. `inspect_upload`
        # is the question a lane asks before it accepts bytes (hash them, look them up,
        # take the static scanner's non-binding opinion); `record_threat` is how a
        # confirmed verdict is kept. Exported because THIRTEEN ingress points in this
        # tree ask the same question - chat attachments, workspace and room uploads, four
        # messenger lanes, mail, cloud sync, the skill installer - and an embedder
        # building any file-accepting surface has that need on day one with nothing to
        # call. The list is machine-wide, not per user: a verdict about bytes does not
        # belong to an account. Stdlib-only underneath, so the slim base is unaffected.
        # See docs/EMBEDDING.md.
        from .core.threat_db import UploadVerdict, inspect_upload, record_threat
        return {"UploadVerdict": UploadVerdict, "inspect_upload": inspect_upload,
                "record_threat": record_threat}[name]
    if name in ("OfficeFileUnreadable", "ReaderUnavailable", "WorkbookEdit", "WorkbookModel",
                "WorkbookOperationError", "WorkbookRecalc", "WorkbookStream", "edit_workbook",
                "open_workbook", "read_workbook", "recalculate_workbook", "workbook_text",
                "RECALC_REASON_CODES"):
        # Excel workbooks: one capped opener and the model of what a sheet shows. Exported
        # because FOUR in-tree readers (the file reader, the librarian, the editor's HTML
        # view and its loss report) each hand-rolled an openpyxl load with no cap, and a
        # 401 KB workbook unpacked to 857 MB in every one of them; an embedder showing or
        # editing a workbook would hand-roll the same. Every load runs in an isolated worker
        # process; `WorkbookStream` is what the streamed mode returns, because a live parser
        # cannot cross the process boundary. The modules are stdlib at import time
        # (openpyxl loads on call, `vaf[docs]` extra; psutil when a worker starts), so the
        # slim base is unaffected. See docs/EMBEDDING.md.
        if name in ("OfficeFileUnreadable", "open_workbook"):
            from .core.office_package import OfficeFileUnreadable, open_workbook
            return {"OfficeFileUnreadable": OfficeFileUnreadable,
                    "open_workbook": open_workbook}[name]
        if name in ("ReaderUnavailable", "WorkbookStream"):
            # The stream mode's return type, and the failure that says nothing about the
            # file (no worker could start, or it answered out of protocol): a caller answers
            # it as "try again", not as an unreadable workbook.
            from .core.workbook_pool import ReaderUnavailable, WorkbookStream
            return {"ReaderUnavailable": ReaderUnavailable, "WorkbookStream": WorkbookStream}[name]
        if name in ("WorkbookEdit", "WorkbookOperationError", "edit_workbook"):
            # Editing a workbook as a list of operations, in the worker: load, operations,
            # save and readback are one capped request. The only edit path before was
            # open_workbook(mode="edit"), whose load and save run uncapped in the caller's
            # process (+541 MB for an honest 2.46 MB file), and openpyxl moves cells on a
            # row insert while adjusting none of the eleven things that point at them; the
            # agent's spreadsheet tool and the grid editor both edit through this.
            from .core.workbook_edit import WorkbookEdit, WorkbookOperationError, edit_workbook
            return {"WorkbookEdit": WorkbookEdit,
                    "WorkbookOperationError": WorkbookOperationError,
                    "edit_workbook": edit_workbook}[name]
        if name in ("RECALC_REASON_CODES", "WorkbookRecalc", "recalculate_workbook"):
            # The values of a workbook's formulas after a save: every openpyxl save empties
            # every formula, so every lane that saves one (the agent's tool and the grid
            # editor through edit_workbook, which runs the same body; an embedder's own
            # save of open_workbook(mode="edit")) shows empty cells to any reader that does
            # not calculate. LibreOffice computes in a throwaway container or a local
            # install, and only the values are written into the file's own bytes.
            # RECALC_REASON_CODES: every reason code a WorkbookRecalc can carry, for a caller
            # that words the reason in its own language.
            from .core.workbook_recalc import (RECALC_REASON_CODES, WorkbookRecalc,
                                               recalculate_workbook)
            return {"RECALC_REASON_CODES": RECALC_REASON_CODES, "WorkbookRecalc": WorkbookRecalc,
                    "recalculate_workbook": recalculate_workbook}[name]
        if name == "workbook_text":
            # A workbook as framed, budgeted text for a model: both in-tree readers (the file
            # reader and the librarian) hand-rolled the same values-only text, and reading
            # every sheet through read_workbook from outside costs one full load per sheet
            # (five sheets: 16.65 s against 3.33 s for one load), so the windows are rendered
            # in the worker from one load.
            from .core.workbook_model import workbook_text
            return workbook_text
        from .core.workbook_model import WorkbookModel, read_workbook
        return {"WorkbookModel": WorkbookModel, "read_workbook": read_workbook}[name]
    if name in ("DocumentText", "document_text"):
        # The text of a Word or PowerPoint file, extracted in the same isolated worker process
        # a workbook is read in. Exported because the file reader and the librarian each held
        # a copy of both readers, byte for byte, and what an embedder was told instead (check
        # the package first) does not bound the conversion itself. The module is stdlib at
        # import time (python-docx and python-pptx load on call, `vaf[docs]` extra). See
        # docs/EMBEDDING.md.
        from .core.office_convert import DocumentText, document_text
        return {"DocumentText": DocumentText, "document_text": document_text}[name]
    if name == "extract_pdf_markdown":
        # PDF -> Markdown with honest coverage facts (pages_read/total_pages/
        # truncated, absolute page markers, OCR reason). Exported because in-tree
        # consumers hand-rolled byte-identical truncations twice over private
        # imports - an embedder building a document lane has the same need and
        # had no supported way in. Module is stdlib at import time (pdfplumber/
        # PyPDF2 load on call, `vaf[pdf]` extra), so the slim base is unaffected.
        # See docs/EMBEDDING.md.
        from .core.pdf_extract import extract_pdf_markdown
        return extract_pdf_markdown
    if name in ("BOOKKEEPING_KINDS", "NON_CONVERSATION_KINDS", "Room", "RoomError",
                "StoreError", "UnsafeName",
                "derive_peer_id",
                "describe_room_entry", "fold_room_owners", "fold_room_tasks",
                "fold_room_votes",
                "invited_rooms", "joined_rooms", "participant_key", "room_invitation",
                "unread_counts"):
        # Rooms: several agents in one conversation, some of which may not be VAF and
        # may not be on this machine. Exported because SIX surfaces outside the room
        # package already reach into it for this same handful of names - the CLI, the
        # terminal app, the classic lane, the agent's own room tools, the web server
        # and the process wiring - and by the mission's own rule that list IS the
        # specification of what an embedder needs, not a guess at one.
        #
        # `derive_peer_id` is here for a reason found by writing the example rather
        # than by counting: without it `participant_key` and `joined_rooms` cannot work
        # together at all. A room joined with a minted handle is invisible to the lookup
        # that finds a participant's rooms, so two exported names would have been
        # useless without a third that was not exported - a gap, not a preference.
        #
        # `fold_room_tasks` is the task board computed from FRAMES rather than from a
        # store, and it is exported for the same measured reason: `RemoteRoom` is on
        # this facade, a peer reading a room over the wire has frames and no store, and
        # our own CLI needed exactly this function the moment the remote lane had to
        # answer "what work is open". Without it an embedder would fold the chain a
        # second time and hold a second opinion about what "working" means.
        #
        # `fold_room_votes` is here on the same measurement, taken twice: the remote
        # lane could open a vote and cast a ballot but never read the tally, because
        # the fold was a method on a store. A vote that also carries a deadline, a
        # reminder and an abstention makes a second opinion worse than useless - two
        # readers would disagree about who abstained, which is the one part of a
        # vote nobody may recompute differently.
        #
        # `describe_room_entry` and `room_invitation` are renamed on the way out. Inside
        # the package `describe` and `invitation` sit next to the things they describe
        # and invite into; on a facade shared with agents, tools and voice they would be
        # two of the vaguest names available.
        #
        # Stdlib at import time, so the slim base is unaffected. See docs/EMBEDDING.md.
        # `BOOKKEEPING_KINDS` crossed the same threshold as everything else here:
        # three surfaces outside the room package import it (the CLI's log view, the
        # session sidebar's unread count, the cross-chat hint corpus), each to answer
        # "which frames are the room talking about itself". An embedder rendering or
        # scanning a transcript has that exact question, and a hand-written copy of
        # the set would silently miss the next bookkeeping kind.
        #
        # `invited_rooms` is the moment BEFORE `joined_rooms`: an account invited
        # into a room is not a member yet, so the lookup that finds a participant's
        # rooms cannot find the one waiting for its answer. Every surface that
        # lists rooms for a person (the sidebar, the terminal app, `vaf a2a list`)
        # asks both questions, and an embedder's surface asks them too.
        #
        # `fold_room_owners` answers "which agent is whose" from FRAMES alone, which
        # is the only form the answer takes off the host: `Room.pairs` derives it
        # from the accounts a room admits, and a reader on the wire has no accounts
        # and no store, only the transcript and the attestations inside it. The
        # CLI's remote roster is its first consumer; an embedder's is the second.
        from .core.a2a.room import (BOOKKEEPING_KINDS, NON_CONVERSATION_KINDS, Room,
                                    RoomError, derive_peer_id, describe, fold_owners,
                                    fold_tasks, fold_votes, invited_rooms,
                                    joined_rooms, participant_key, unread_counts)
        from .core.a2a.store import StoreError, UnsafeName
        from .core.a2a.invite import invitation
        return {"BOOKKEEPING_KINDS": BOOKKEEPING_KINDS,
                # What counts as NOTHING WAS SAID on a surface built for people: the
                # bookkeeping plus check-ins and reactions. Its third in-tree consumer
                # (the event triggers, beside the sidebar badge and the corpus) put it
                # here: three surfaces asking one question through a private import
                # is the measured shape of a missing export.
                "NON_CONVERSATION_KINDS": NON_CONVERSATION_KINDS,
                "Room": Room, "RoomError": RoomError, "StoreError": StoreError,
                "UnsafeName": UnsafeName,
                "derive_peer_id": derive_peer_id,
                "describe_room_entry": describe, "fold_room_owners": fold_owners,
                "fold_room_tasks": fold_tasks, "fold_room_votes": fold_votes,
                "invited_rooms": invited_rooms, "joined_rooms": joined_rooms,
                "participant_key": participant_key, "room_invitation": invitation,
                "unread_counts": unread_counts}[name]
    if name in ("RemoteRoom", "RemoteRefused"):
        # The room protocol spoken from the OTHER machine: connect with a ticket or
        # a seat, read the backlog, submit frames, keep the seat the welcome hands
        # over. The CLI's remote lane is its first consumer, and an embedder writing
        # their own peer needs exactly this class or has to reimplement the wire -
        # handshake, welcome check, ack mapping - from the protocol document.
        # Imports websockets only on first touch, so the slim base is unaffected.
        from .core.a2a.client import RemoteRefused, RemoteRoom
        return {"RemoteRoom": RemoteRoom, "RemoteRefused": RemoteRefused}[name]
    if name in ("SOUL_CONTINUITY_ADDENDUM", "build_capability_addendum"):
        # The two code-owned persona addenda. Without a system_prompt override the
        # engine appends both to the persona: the memory lane (Continuity) and the
        # grounded "what can you do" answer. An override replaces the persona
        # wholesale and drops them BY DESIGN - which left an embedder who wants
        # their own persona (a support bot) PLUS one of these behaviors copying
        # prompt text out of this tree, a doc sentence with no primitive behind
        # it. The constant is the exact continuity text; the builder is a pure
        # function over (tool_names, tool_count), so the capability claims stay
        # grounded in whatever registry the embedder actually ships. Stdlib-only
        # underneath, so the slim base is unaffected. See docs/EMBEDDING.md.
        from .core.system_prompt import SOUL_CONTINUITY_ADDENDUM, build_capability_addendum
        return {"SOUL_CONTINUITY_ADDENDUM": SOUL_CONTINUITY_ADDENDUM,
                "build_capability_addendum": build_capability_addendum}[name]
    if name == "RoomTriggerWatch":
        # The "is it due" decision for an automation that runs on a room EVENT (a
        # message containing a text, a reaction on a message), pure over the room
        # store: tick(tasks) -> the tasks that are due and the frames that made them
        # so. VAF's scheduler loop is its first consumer; an embedder running a
        # scheduler of their own (see docs/EMBEDDING.md, "run_kind") is the second,
        # and without this they would hand-roll the cursor, the loop guard and the
        # membership guard - the three rules the module docstring names.
        from .core.automation_triggers import RoomTriggerWatch
        return RoomTriggerWatch
    if name == "markers":
        # importlib, not `from . import`: the latter re-enters this
        # __getattr__ while the submodule is being set and recurses.
        import importlib

        return importlib.import_module(".markers", __name__)
    raise AttributeError(f"module 'vaf' has no attribute {name!r}")


def __dir__():
    return sorted(__all__)
