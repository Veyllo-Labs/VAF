# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What an agent does, as a stream of stamped events any number of listeners can hear.

The engine used to know one consumer per agent, the event sink (``set_event_sink``), and to
call VAF's web interface directly for everything a browser shows. Both are replaced by the
same thing here: every event of an agent goes to that agent's listeners and to the listeners
of the whole process, each as an ``AgentEvent`` that says which chat, account, turn, step and
room it belongs to. VAF's own web interface is one such listener; an application's own UI is
another, with nothing more than ``vaf.add_event_listener``.

Two vocabularies, one delivery:

* ``emit(agent, evt)`` carries the sink's vocabulary (``round_start``, ``tool_start``,
  ``tool_end``, ``gate_required``, ``gate_decision``, ``gate_bypassed``, ``llm_start``,
  ``llm_end``; schema in docs/OBSERVABILITY.md). The agent's sink gets the original dict
  first (a copy only to hide a credential, below), exactly as before, so ``set_event_sink``
  and ``vaf prompt --output-format stream-json`` are unchanged; the listeners follow.
* ``publish(agent, event_type, data)`` carries what only a UI wants: ``tool_update`` (a tool
  card), ``context_status`` (the context gauge), ``context_checkpoint`` (the history was
  reset), ``real_context_payload`` (the exact prompt of a local-server call),
  ``cross_chat_hints``, ``file_created`` and ``document_ready`` (below), and the live views
  of VAF's sub-agents and browser (``progress.VAF_LIVE_VIEW_TYPES``: ``coder_state``,
  ``subagent_update``, ``research_state``, ``document_state``, ``librarian_state``,
  ``learn_state``, ``browser_state``, ``browser_frame_update``, ``browser_step_update``,
  ``browser_interactive_state``; published by ``progress.StatePublisher`` and the two
  browsers, and ``subagent_update`` also by VAF's runner for the Sub-Agent window of a chat),
  and ``subagent_output`` (``taskId``, ``agentType``, ``status``, ``output``: a finished
  sub-agent's output block for its chat, published by VAF's runner when it delivers the
  result). The sink never receives these: its vocabulary is a documented interface, and a
  full prompt per model call does not belong on a script's stdout.
* The same ``publish`` carries the session view commands, what a chat's panels are told to
  show. The Workflow Runtime panel: ``workflow_start`` (``workflowId``, ``name``, ``steps``),
  ``workflow_update`` (``stepId``, ``status``, ``progress``), ``workflow_output_stream``
  (``workflowId``, ``line``), ``workflow_done`` (``workflowId``, ``success``, ``error``), and
  after a saved workflow ``workflow_created`` (``workflow_id``) and ``workflows_list``
  (``workflows``); published by VAF's ``execute_workflow`` and ``create_agent_workflow``
  tools and by ``vaf workflow run``. The document panel: ``sidebar_documents_set``
  (``contents``: the chat's attachment list, as stored), ``editor_apply_edit``
  (``selectionIndex``, ``newText``, ``start``, ``end``) and ``cursor_animation`` (``phase``,
  ``total``); published by ``document_viewer``, ``cloud_storage``,
  ``replace_editor_selection``, ``replace_editor_text`` and ``learn_attached_knowledge``.
  ``subagent_output_stream`` (``taskId``, ``agentType``, ``line``, each only when known): a
  piped sub-agent's output line, published by VAF's spawn in the parent, which also publishes
  that child's ``subagent_update`` status lines; the research agent's progress and
  ``vaf subagent run``'s completion and error lines are ``subagent_update`` too. Each is
  published for an explicit chat, and without one nothing is published; only the spawn's
  lines of a room turn that holds no chat go out with ``session_id`` None and the producer's
  room.
* The same ``publish`` carries a chat turn as a UI shows it: ``clear_last_assistant``
  (``round``: the engine takes back the reply of that generation round, None for the newest
  bubble; published by ``CoreAgent._clear_last_assistant_ui`` for the empty-response retry,
  never in a thinking run or an automation, and by VAF's runner for its stop and its loading
  note), and, from VAF's own turn hosts only, ``agent_message_update`` (``role``,
  ``content``: the round's text so far, plus ``round`` and ``answer`` when known),
  ``agent_message_append`` (``role``, ``content``, and ``kind`` when given: a bubble of its
  own), ``message_complete`` (``content``: the turn is over), ``stats`` (``stats``: the
  context figures, built by ``context_stats``), ``model_state`` (``loaded``, ``persistent``,
  ``provider``) and ``status_update`` (``status``: ``thinking`` when a turn starts, ``idle``
  when it ends or fails). VAF's chat runner (``vaf/core/headless_runner.py``) publishes all
  but ``status_update``; its sub-agent drain publishes the same ``agent_message_update``
  (without ``round``) and ``message_complete`` for the summary it writes into a chat, its
  deterministic fallback, and the notice when the summary failed. VAF's terminal
  (``_process_agent_message`` in ``vaf/cli/cmd/run.py``: the prompt interfaces and the
  terminal app with an agent of its own) publishes ``status_update``,
  ``agent_message_update`` (the reply so far as one piece, without ``round``),
  ``message_complete`` and ``stats``. An automation's result and a thinking pass's question
  and its reminder are ``agent_message_append`` with ``kind`` ``automation``, ``thinking``
  or ``nudge``, published for the chat the message was stored in, after it was stored. An
  application's agent streams its text through
  ``on_token``; there is no publish primitive for a host on the facade, because the four
  hosts that show a turn this way (the runner, the terminal, the automation and the thinking
  lanes) are all VAF's own. Nor is there a call to deliver a finished sub-agent's result:
  that is VAF's runner's (two hosts deliver results, the runner and the terminal, and they
  consume them differently).
* The same ``publish``, with no agent and neither chat nor account, carries a local model
  download (``model_download_state.downloading``, VAF's GGUF and vLLM downloads): the
  machine's, like ``model_state``. ``model_download_progress`` (``repo_id``,
  ``progress_pct``, ``bytes_done``, ``bytes_total``, ``speed_str``) twice a second from the
  download's progress thread, and one ``model_download_done`` (``success``, plus ``models``
  for a GGUF) at its end.
* The same ``publish``, with no agent, carries the task queue's ``turn_left_queue``
  (``turnId`` and ``dropped``), exactly once for every chat turn that was queued, on every way
  it leaves the queue (``vaf.core.task_queue``, the one publisher): ``dropped`` is True for a
  turn taken out before a worker took it, which will never run, else False. For a turn that ran
  it comes before its chat is released, so before the chat's next turn starts. VAF's web
  interface clears the turn from the chat's live record and tells the chat's viewers. Its stamp
  is the task's chat and turn and no account or room, whatever the publishing thread declared
  last: a turn can end before the thread declares it.
* The same ``publish`` carries VAF's narration (``vaf.core.narration``): ``new_log``
  (``entry``: ``timestamp``, ``message``, ``level``, ``source``), one line of what VAF says
  it is doing (the router, the context, the runner's steps, a tool's progress). It is
  published through ``publish_declared``: inside a tool call as the producing agent's,
  outside one stamped from the thread's turn declarations, so only the process's listeners
  hear it there. VAF's terminal printer, its terminal app and its web interface are its
  listeners.
* The same ``publish_declared`` carries what VAF's coding agent shows while it runs, with or
  without a chat: ``coder_output`` (``runId``, one per run, and ``kind`` with its fields:
  ``start`` (``task``), ``line`` (``line``), ``action`` (``action``), ``loop`` (``loop``),
  ``task`` (``task``), ``file`` (``name``, ``status``, ``size``), ``file_status`` (``name``,
  and ``status`` and ``size`` when given), ``preview`` (``file``, ``language``, ``code``,
  ``firstLine``: at most the last 25 lines and 6000 characters), ``tasks`` (``tasks``: rows of
  ``title`` and ``status``), ``response``, ``stream_end``, ``partial`` (``text``) and ``end``;
  ``vaf.tools.coder.CoderOutput``). VAF's terminal paints the coder's panel from it (and prints
  its lines where no panel fits); VAF's web interface sends nothing for it.

The vocabulary rule: an event's type and its ``data`` keys ARE the web socket's message type
and payload fields, minus what the web interface adds for routing (``sessionId``, ``roomId``,
on ``tool_update`` its ``timestamp`` and ``turnId``, and on ``agent_message_update``,
``agent_message_append`` and ``message_complete`` the ``turnId`` of the publishing thread,
which is the stamp's). One vocabulary, so a registry of the wire can be derived from this one
without a rename table, and VAF's is (``vaf/harness/ws_protocol.py``). One exception:
``coder_output`` is no wire frame, the web interface sends nothing for it.
``UI_EVENT_TYPES`` (on the facade as ``vaf.UI_EVENT_TYPES``) is that vocabulary as one set.
The keys of the events a UI rebuilds field by field are declared too
(``progress.VAF_LIVE_VIEW_FIELDS`` for the live views, ``VAF_EVENT_FIELDS`` for the others),
each with its value type (``progress.VAF_LIVE_VIEW_FIELD_TYPES``, ``VAF_EVENT_FIELD_TYPES``),
and VAF's /ws registry derives its payload fields and their value types from them.

Delivery, in this order and synchronously on the publishing thread (the turn's thread, or a
backend worker for ``llm_*``): the sink, then the agent's listeners, then the process's, each
in the order they were added. Every listener gets its own deep copy of ``data``, taken before
the sink ran, so a listener that edits its event changes nothing another one sees. A raising
listener is logged at DEBUG on ``vaf.core.agent_events`` and skipped; the next listener and
the turn go on. A ``BaseException`` (a KeyboardInterrupt) is not caught. A listener must not
block and must not publish from inside a delivery (that recurses); an asyncio UI hands the
event to its loop with ``loop.call_soon_threadsafe``. Adding or removing a listener from
inside a delivery applies from the next event. A publisher's ``delivering`` callback runs once,
right before the first listener gets the event; one that raises is logged like a listener and
costs nobody the event.

Credentials: every delivery, the sink's included, hides the chat's credentials
(``forget_secrets.hide``): a value the person typed in a credential phrase as ``[redacted]``
(held at the turn's start, before its first event) and a value the agent stored as its
``[VAF_SECRET_<NAME>]``. The chat is the stamp's, else the agent's; an agent without a chat holds
its own. When the chat holds none, the sink gets ``evt`` itself and nothing is copied.

Isolation: a process listener hears every account's agents. It routes by ``session_id`` and
``user_scope_id`` and never shows an event to everyone; an event with neither belongs to no
person. A per-agent listener of an agent that serves several chats routes by ``session_id``
too.

Files and documents: ``announce_file`` and ``announce_document`` (on the facade as
``vaf.announce_file`` / ``vaf.announce_document``) publish ``file_created`` and
``document_ready`` for a chat. A tool has no agent at hand, so the event's agent is the
PRODUCING one: the agent whose tool call the thread is running (``producing``, declared by
the ``_producing_self`` decorator on ``CoreAgent._execute_tool_outcome``, the path of every
tool call: a chat turn's, ``execute_tool`` and a confirmed card). Its listeners hear the
event, and the stamp carries the chat, account, room, run kind and background the agent had
when the call started, read once: a worker abandoned after its deadline that announces later
still names the call that made it. Outside a tool call, and on a thread started bare
(``threading.Thread`` begins with an empty context), there is no producer and only the
process's listeners hear it; a worker that copies the context (``bounded_run``) keeps it. An
explicit agent always wins over the producer.

Account and chat signals: what a person's screens refresh or mark, published by VAF's stores
and loops rather than by a turn. ``announce_change(user_scope_id, signal)`` (on the facade as
``vaf.announce_change``) tells every screen of one account that something it shows changed;
``signal`` is one of the closed set ``CHANGE_SIGNALS`` and the event carries no data, because
the screen refetches what it shows. ``announce_to_account`` (internal) is the same lane with a
payload: ``notification`` (a bell entry), ``speaker_confirm_pending`` and ``rag_results``.
Both stamp the account the caller names and no chat, and nothing happens without an account.
The producer rule: such an event reaches the producing agent's listeners only when that agent
serves the SAME account. An invitation a tool of account A writes for account B is B's
business, so it goes to the process's listeners alone, with no room, run kind or background
of A in its stamp. Either way its data is masked with the chat the producing call served when
it started, so a credential of that chat cannot travel to B, nor reach the listeners of an
agent that has moved on to another chat. The chat signals ``session_unread``,
``memory_learning`` and ``outbound_held`` are published with ``publish`` and an explicit chat
and account, by the agent whose chat it is where the publisher has it at hand (a held draft,
a compaction), so that agent's listeners hear them too.

The record of a created file: ``announce_file`` records it on its chat
(``session.record_created_file``) from the path as written, before the event is published
and masked, so the stored chip opens even when the path holds a credential the person typed.
The announcing process records it, except a VAF sub-agent child: that relays the record to
the server (``parent_relay.FILE_RECORD``), which writes it, so a child never becomes a
second, unlocked writer of its parent's session file. An application gets the record on the
VAF session of that id when the session store has one, and nothing for an id it does not
know.

The chat in view: ``set_chat_in_view_resolver`` (internal) lets the attached UI name the chat
an account has open, and ``chat_in_view`` asks it; an automation's result is stored and
published for that chat, else for the newest web chat the account owns.

Rooms: VAF's web interface routes every frame it makes from an event by this stamp's room
and account, never by which agent the server registered, so with several chat workers one
worker's room turn does not take another worker's frames. Named boundaries, so
nobody looks for them here: what VAF's own code still sends to the web interface directly,
without an event (the terminal's session list), still routes by the agent the server
registered; and the sink and the stream-json lane keep the sink vocabulary only.
Stdlib-only at import: ``vaf.core.progress`` (the live view set) is stdlib-only at import
itself, and ``vaf.core.subagent_ipc`` is imported when an event is stamped, never at import.
"""
import contextlib
import copy
import inspect
import logging
import threading
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional

from vaf.core.progress import VAF_LIVE_VIEW_TYPES

_log = logging.getLogger("vaf.core.agent_events")

# One lock for the process list and every agent's list. Writers replace a tuple under it;
# delivery reads the tuple without it, so a listener that adds or removes cannot deadlock
# a publisher and a publisher never sees a half-written list.
_lock = threading.RLock()
_listeners: tuple = ()

_UNSET = object()

# The run kinds that are nobody's live chat, as the agent's own background checks read them.
_BACKGROUND_RUN_KINDS = ("thinking", "automation")

# Why a created file exists, when it is not a result for the person. One value:
# "check", a picture a tool took to check its own work (render_check, sandbox_preview);
# a chat shows it inside its step instead of as an attachment. A closed set, so an
# unknown value is dropped and its file stays an ordinary attachment, never hidden.
FILE_PURPOSES = frozenset({"check"})

# How a document opens: to edit it, or to read it (VAF's research reports). A closed set; an
# unknown value opens it to edit, so a typo still opens the document.
OPEN_MODES = frozenset({"editor", "viewer"})

# What a person's screens refetch when they hear it, one per kind of list: a SIGNAL that
# something changed, not the payload, so the publisher never builds a view's projection and
# the screen asks for the current state the way it always does. A closed set, so a typo
# publishes nothing instead of a type no screen handles.
CHANGE_SIGNALS = frozenset({"inbox_changed", "rooms_changed", "calendar_changed",
                            "app_room_changed"})

# Every type ``publish`` carries for a UI, as the sections above name them: what a listener's
# switch has to know, so a stranger's UI does not copy the list out of the prose. The sink's
# vocabulary (``emit``) is not in it. ``coder_output`` is the one member that is no wire frame
# (the web interface sends nothing for it). Not a closed gate: ``publish`` stays open, and an
# application's own ``StatePublisher`` type outside this set is legal.
# Named boundary: the two routing classes inside it, ``progress.VAF_LIVE_VIEW_TYPES`` and
# ``CHANGE_SIGNALS``, stay internal. They are how VAF's own listener routes (one product
# importer, the web interface, for the first; none for the second); the whole set is what a
# stranger's switch needs. ``VAF_EVENT_FIELDS`` below is not on the facade either, nor the
# value types it is derived from (``VAF_EVENT_FIELD_TYPES``): their one importer is VAF's /ws
# registry (vaf/harness/ws_protocol.py), and none exists outside VAF.
UI_EVENT_TYPES = frozenset({
    # A tool card, the context panels, the files and documents a tool announces.
    "tool_update", "context_status", "context_checkpoint", "real_context_payload",
    "cross_chat_hints", "file_created", "document_ready",
    # Account and chat signals with a payload, and the three chat signals.
    "notification", "speaker_confirm_pending", "rag_results",
    "memory_learning", "session_unread", "outbound_held",
    # A delivered sub-agent result's output block, and VAF's narration line.
    "subagent_output", "new_log",
    # A chat turn as a UI shows it.
    "agent_message_update", "agent_message_append", "clear_last_assistant",
    "message_complete", "stats", "model_state", "status_update",
    # The session view commands: the Workflow Runtime panel, the document panel, a piped
    # sub-agent's output lines.
    "workflow_start", "workflow_update", "workflow_output_stream", "workflow_done",
    "workflow_created", "workflows_list", "sidebar_documents_set", "editor_apply_edit",
    "cursor_animation", "subagent_output_stream",
    # The machine's local model downloads.
    "model_download_progress", "model_download_done",
    # A chat turn left the task queue: it is over, or was dropped before it ran.
    "turn_left_queue",
    # The coder's display, for a terminal: no frame.
    "coder_output",
}) | VAF_LIVE_VIEW_TYPES | CHANGE_SIGNALS

# The `data` keys of VAF's own events, beyond the live views (``progress.VAF_LIVE_VIEW_FIELDS``),
# that a UI rebuilds field by field, each with its value type. A field set is every key some
# producer of the type builds; a producer may send fewer: the confirmation store's fallback
# question has `gate_id`, `tool` and `reason` only, the web server's own download frames carry
# no `repo_id`, a download's end on the port carries only `success` and, for a GGUF, `models`
# (`error` and `code` come from the web server's own answer to `download_model`, null when the
# download succeeded), and `command_categories` is set for a shell command only. The routing
# keys the web interface adds (`sessionId`) are not part of a set. `gate_required` is the sink's
# vocabulary (`emit`), not ``UI_EVENT_TYPES``: it reaches a browser through the confirmation
# listener, and its schema is docs/OBSERVABILITY.md's. A field added here is forwarded by
# web/app/page.tsx in the same change (tests/test_frame_payload_fields.py fails until it is); a
# removed or renamed one is a break of the /ws protocol (vaf/harness/ws_protocol.py, the
# version rule), and so is a changed value type. The value is the field's value type in the
# /ws grammar (vaf/harness/ws_protocol.py, `VALUE_TYPE_NAMES`); `workflow_update.status` is a
# closed set of literals, the four step states every producer of the frame sends.
VAF_EVENT_FIELD_TYPES: Mapping[str, Mapping[str, str]] = MappingProxyType({
    kind: MappingProxyType(types) for kind, types in {
        "gate_required": {
            "always_trusts_folder": "bool", "args_preview": "str",
            "args_preview_neutralized": "int", "args_preview_redacted": "int",
            "args_preview_truncated": "bool", "command_categories": "list", "cwd": "str",
            "gate_id": "str", "offer_standing": "bool", "reason": "str", "tool": "str",
        },
        "model_download_progress": {
            "bytes_done": "int", "bytes_total": "int", "progress_pct": "float",
            "repo_id": "str", "speed_str": "str",
        },
        "model_download_done": {
            "code": "str|null", "error": "str|null", "models": "list", "success": "bool",
        },
        "speaker_confirm_pending": {
            "audioPath": "str", "confirmId": "str", "question": "str", "score": "float|null",
        },
        # The Workflow Runtime panel's frames: `execute_workflow`, `create_agent_workflow` and
        # `vaf workflow run` publish them, most through a wrapper that only adds the chat
        # (tests/test_frame_payload_fields.py pins that it passes `data` on unchanged).
        "workflow_start": {"name": "str", "steps": "list", "workflowId": "str"},
        "workflow_update": {
            "progress": "int", "status": "'failed'|'running'|'skipped'|'success'",
            "stepId": "str",
        },
        "workflow_output_stream": {"line": "str", "workflowId": "str"},
        "workflow_done": {"error": "str", "success": "bool", "workflowId": "str"},
        # The task queue's word that a chat turn left it (vaf/core/task_queue.py).
        "turn_left_queue": {"dropped": "bool", "turnId": "str"},
    }.items()
})

# The field names alone, derived from the typed table so no name is written twice.
VAF_EVENT_FIELDS: Mapping[str, frozenset] = MappingProxyType({
    kind: frozenset(types) for kind, types in VAF_EVENT_FIELD_TYPES.items()
})

# The agent whose tool call this context is running, with what it was serving when the call
# started (``_agent_fields``): the agent and stamp of an event published without an agent. A
# context variable, so two threads (two chats, two accounts) never see each other's.
_producer: ContextVar = ContextVar("vaf_event_producer", default=None)


@contextlib.contextmanager
def producing(agent):
    """Run the body as ``agent``'s work: an event published there without an agent
    (``announce_file``) is that agent's, its listeners hear it, and it carries the chat,
    account, room, run kind and background the agent had when the body was ENTERED. Read
    once, like ``llm_start``'s stamp: a tool worker that ``run_bounded`` abandons after its
    deadline keeps this context and may announce minutes later, while the agent (one per
    worker in VAF's runner) already serves another account's chat. Restores the previous
    producer exactly, by token, on every exit."""
    try:
        fields = _agent_fields(agent)
    except Exception:
        fields = (None, None, None, None, False)
    token = _producer.set((agent, fields))
    try:
        yield
    finally:
        _producer.reset(token)


@dataclass(frozen=True)
class AgentEvent:
    """One event of an agent, stamped with where it belongs.

    ``type`` and ``data`` are the event itself (``data`` without ``type``, a copy of the
    listener's own). The stamp is read from the producing agent and the publishing thread:
    ``session_id`` the chat, ``user_scope_id`` the account, ``turn_id`` the exchange and
    ``tool_call_id`` the step (each None where nothing declared one), ``room_id`` the room
    while the agent runs a room turn, ``run_kind`` what the agent was built for (``"chat"``,
    ``"thinking"``, ``"automation"`` or None) and ``background`` True for a run nobody is
    watching (a scheduled automation or a thinking pass)."""

    type: str
    data: dict
    session_id: Optional[str]
    user_scope_id: Optional[str]
    turn_id: Optional[str]
    tool_call_id: Optional[str]
    room_id: Optional[str]
    run_kind: Optional[str]
    background: bool


def check_listener(listener):
    """A listener as one that can be called and answers synchronously, or TypeError."""
    if not callable(listener):
        raise TypeError("an event listener must be callable")
    # A coroutine function would return a coroutine nobody awaits: the event would be lost
    # and Python would warn about it at some unrelated moment later.
    if inspect.iscoroutinefunction(listener) or inspect.iscoroutinefunction(
            getattr(listener, "__call__", None)):
        raise TypeError("an event listener must be a plain callable, not a coroutine "
                        "function; hand the event to your loop with call_soon_threadsafe")
    return listener


def add_event_listener(listener: Callable[[AgentEvent], Any]) -> None:
    """``listener(event)`` hears every event of every agent in this process.

    Adding the same listener twice changes nothing. TypeError for something that cannot be
    called or is a coroutine function. Route by ``event.session_id`` / ``user_scope_id``:
    this hears every account."""
    global _listeners
    check_listener(listener)
    with _lock:
        if listener not in _listeners:
            _listeners = _listeners + (listener,)


def remove_event_listener(listener: Callable[[AgentEvent], Any]) -> None:
    """Stop delivering to ``listener``; one that was never added is ignored."""
    global _listeners
    with _lock:
        if listener in _listeners:
            _listeners = tuple(x for x in _listeners if x != listener)


def add_agent_listener(agent, listener: Callable[[AgentEvent], Any]) -> None:
    """``listener(event)`` hears every event of this one agent
    (``CoreAgent.add_event_listener``)."""
    check_listener(listener)
    with _lock:
        current = tuple(getattr(agent, "_event_listeners", None) or ())
        if listener not in current:
            agent._event_listeners = current + (listener,)


def remove_agent_listener(agent, listener: Callable[[AgentEvent], Any]) -> None:
    """Stop delivering this agent's events to ``listener``; an absent one is ignored."""
    with _lock:
        current = tuple(getattr(agent, "_event_listeners", None) or ())
        if listener in current:
            agent._event_listeners = tuple(x for x in current if x != listener)


def _copy(data):
    """A deep copy, or a shallow one for data that refuses to be copied deeply (an event
    is plain JSON-shaped data; this only keeps a stray object from costing the event)."""
    try:
        return copy.deepcopy(data)
    except Exception:
        return dict(data)


def runs_in_background(agent) -> bool:
    """Whether ``agent`` is a run nobody is watching, by the agent itself: marked as one
    (``_background_run``, a scheduled automation) or built for one (``run_kind`` thinking or
    automation). The stamp's ``background``; an agent that would take back shown text asks
    it too, because the stamp warns a listener only after the event reached it."""
    return (bool(getattr(agent, "_background_run", False))
            or getattr(agent, "_run_kind", None) in _BACKGROUND_RUN_KINDS)


def _agent_fields(agent) -> tuple:
    """What the stamp reads from the agent: its chat, account, room, run kind and background."""
    room = getattr(agent, "_room_turn", None)
    room_id = (str(room.get("room_id")) if isinstance(room, dict) and room.get("room_id")
               else None)
    return (getattr(agent, "current_session_id", None),
            getattr(agent, "_current_user_scope_id", None), room_id,
            getattr(agent, "_run_kind", None), runs_in_background(agent))


def _stamp(agent, session_id, user_scope_id, tool_call_id, turn_id=_UNSET,
           fields=None) -> tuple:
    """The stamp of one event. ``fields`` is ``_agent_fields`` read earlier (a producer's);
    without it the agent is read now."""
    agent_session, agent_scope, room_id, run_kind, background = (
        fields if fields is not None else _agent_fields(agent))
    if session_id is _UNSET:
        session_id = agent_session
    if user_scope_id is _UNSET:
        user_scope_id = agent_scope
    try:
        from vaf.core.subagent_ipc import get_current_tool_call_id, get_current_turn_id
        if turn_id is _UNSET:
            turn_id = get_current_turn_id()
        if tool_call_id is _UNSET:
            tool_call_id = get_current_tool_call_id()
    except Exception:
        pass
    if turn_id is _UNSET:
        turn_id = None
    if tool_call_id is _UNSET:
        tool_call_id = None
    return (session_id or None, user_scope_id or None, turn_id or None, tool_call_id or None,
            room_id, run_kind, background)


def _listeners_of(agent) -> tuple:
    """The agent's listeners, then the process's: the snapshot one delivery runs on."""
    try:
        return tuple(getattr(agent, "_event_listeners", None) or ()) + _listeners
    except Exception:
        return _listeners


def _hidden(agent, data, session_id):
    """``data`` as an observer may get it: the credentials of its chat hidden
    (``forget_secrets.hide``: a stored value as its name, a typed one as ``[redacted]``).
    The chat is the stamp's, else the agent's; without one, the values the agent holds itself.
    ``data`` itself when the chat holds none; nothing (an empty dict) when the masking itself
    cannot run, never the event unmasked."""
    try:
        from vaf.core.forget_secrets import hide
        if isinstance(session_id, str):
            # Stripped as VAF's web listener strips it before it delivers: a padded id reaches
            # the chat it names, so that chat's held values are the ones to hide.
            session_id = session_id.strip()
        if session_id is _UNSET or not session_id:
            session_id = getattr(agent, "current_session_id", None)
        return hide(data, session_id, agent=agent)
    except Exception:
        _log.debug("event withheld: its credentials could not be hidden", exc_info=True)
        return {}


def _deliver(listeners: tuple, event_type: str, data: dict, stamp: tuple,
             delivering: Optional[Callable] = None) -> None:
    for listener in listeners:
        try:
            event = AgentEvent(event_type, _copy(data), *stamp)
            if delivering is not None:
                begins, delivering = delivering, None
                try:
                    begins()
                except Exception:
                    _log.debug("delivering callback failed on %s", event_type, exc_info=True)
            listener(event)
        except Exception:
            _log.debug("event listener %r failed on %s", listener, event_type, exc_info=True)


def emit(agent, evt: dict, *, stamp: Optional[tuple] = None) -> None:
    """One event of the sink vocabulary: the agent's sink first, then the listeners.

    The sink gets ``evt`` itself, byte for byte what it always got, unless the chat holds a
    credential (``_hidden``): then a copy with it hidden. ``stamp`` is one taken earlier
    (``backend_emitter``), else it is read now. Never raises."""
    from vaf.core.tool_dispatch import emit_event
    listeners = _listeners_of(agent)
    session_id = stamp[0] if stamp else _UNSET
    if not listeners:
        emit_event(getattr(agent, "_event_sink", None), _hidden(agent, evt, session_id))
        return
    shown = evt
    try:
        event_type = str(evt.get("type") or "")
        if stamp is None:
            stamp = _stamp(agent, _UNSET, _UNSET, _UNSET)
            session_id = stamp[0]
        shown = _hidden(agent, evt, session_id)
        # Taken BEFORE the sink runs: a sink may edit the dict it was handed.
        data = _copy({k: v for k, v in shown.items() if k != "type"})
    except Exception:
        _log.debug("event not stamped", exc_info=True)
        listeners = ()
        shown = _hidden(agent, evt, session_id)
    emit_event(getattr(agent, "_event_sink", None), shown)
    if listeners:
        _deliver(listeners, event_type, data, stamp)


class _BackendEmitter:
    """The sink an agent hands its API backend for ``llm_start`` / ``llm_end``.

    Calling it emits with the stamp read at that moment. ``for_call()`` returns an emitter
    whose stamp is read ONCE, when a model call starts, for both events of that call: a call
    abandoned by its deadline (``bounded_run.call_with_deadline``) runs to its end on a worker
    while the agent, one per worker in VAF's runner, already serves another chat or another
    account, and its ``llm_end`` must still name the turn that made it. The turn and the step
    are context variables the worker carries anyway; the chat and the account are attributes
    of the agent and would otherwise be read after they changed."""

    __slots__ = ("agent",)

    def __init__(self, agent):
        self.agent = agent

    def __call__(self, evt: dict) -> None:
        emit(self.agent, evt)

    def for_call(self) -> Callable[[dict], None]:
        agent = self.agent
        # Always, not only when someone listens now: a listener added while the call runs
        # must hear its llm_end under the turn that made it, too.
        try:
            stamp = _stamp(agent, _UNSET, _UNSET, _UNSET)
        except Exception:
            stamp = None
        return lambda evt: emit(agent, evt, stamp=stamp)


def backend_emitter(agent) -> _BackendEmitter:
    """The ``event_sink`` for an agent's API backend (``CoreAgent._build_api_backend``)."""
    return _BackendEmitter(agent)


def publish(agent, event_type: str, data: dict, *, session_id=_UNSET, user_scope_id=_UNSET,
            tool_call_id=_UNSET, turn_id=_UNSET, delivering: Optional[Callable] = None) -> None:
    """One event only a UI wants (``tool_update``, ``context_status``, ...) to the listeners.

    The sink never hears it. ``session_id``, ``user_scope_id``, ``tool_call_id`` and
    ``turn_id`` default to the agent's chat, its account and the step and the turn the
    publishing thread declares; an explicit value, None included, is what the event carries.
    ``agent`` None is the producing agent (``producing``), if any, stamped with what it served
    when its tool call started. ``delivering`` is called once, right before the first listener
    gets the event: a publisher that must tell each event once and can be interrupted (a
    KeyboardInterrupt) knows by it whether anybody can have heard it. Never raises; costs
    nothing when nobody listens."""
    fields = None
    if agent is None:
        agent, fields = _producer.get() or (None, None)
    listeners = _listeners_of(agent)
    if not listeners:
        return
    try:
        stamp = _stamp(agent, session_id, user_scope_id, tool_call_id, turn_id, fields)
        snapshot = _copy(_hidden(agent, dict(data or {}), stamp[0]))
    except Exception:
        _log.debug("event %s not stamped", event_type, exc_info=True)
        return
    _deliver(listeners, str(event_type), snapshot, stamp, delivering)


def _declared_fields() -> tuple:
    """``_agent_fields`` as the publishing thread declared its turn, for an event no agent
    produced: the chat (``subagent_ipc.get_current_session_id``), the account
    (``log_helper.current_log_scope``), the room (``get_current_room_id``), and the kind of the
    declared background run with whether one is declared."""
    from vaf.core.log_helper import current_log_scope
    from vaf.core.subagent_ipc import (get_current_background_run, get_current_room_id,
                                       get_current_session_id)
    run = get_current_background_run()
    return (get_current_session_id(), current_log_scope() or None,
            get_current_room_id() or None, getattr(run, "kind", None) if run else None,
            run is not None)


def publish_declared(event_type: str, data: dict, *, session_id=_UNSET) -> None:
    """``publish`` for an event a thread states without an agent at hand (VAF's narration,
    ``vaf.core.narration``). Inside a tool call it is ``publish(None, ...)``: the producing
    agent's, heard by its listeners, with the stamp frozen when the call started. Outside one
    the stamp is what the thread declared for its turn (``_declared_fields``) and only the
    process's listeners hear it. An explicit ``session_id`` wins either way. Masked like every
    event. Never raises; costs nothing when nobody listens."""
    if _producer.get() is not None:
        publish(None, event_type, data, session_id=session_id)
        return
    listeners = _listeners
    if not listeners:
        return
    try:
        stamp = _stamp(None, session_id, _UNSET, _UNSET, _UNSET, _declared_fields())
        snapshot = _copy(_hidden(None, dict(data or {}), stamp[0]))
    except Exception:
        _log.debug("event %s not stamped", event_type, exc_info=True)
        return
    _deliver(listeners, str(event_type), snapshot, stamp)


def _resolved(file_path) -> str:
    return Path(file_path).resolve().as_posix()


def _keep_record(session_id: str, data: dict) -> None:
    """Record a created file on chat ``session_id`` (``session.record_created_file``) from
    the event's ``data`` before it is masked. A sub-agent child relays it to the server as a
    ``parent_relay.FILE_RECORD`` instead, asynchronously on purpose: the child flag is
    process-wide and the workflow engine also raises it inside the server for an in-process
    step, where a route handler on the event loop would otherwise block on a POST to its own
    server. The pool's queued posts finish at a normal interpreter exit, and a child ends with
    ``sys.exit``. Named boundary: a relay that fails or times out (the server down, busy for
    a second) loses that record with a DEBUG line, and nothing retries it; the result wake
    has the runner's poll behind it, a record has no equivalent. Never raises."""
    try:
        record = {"sessionId": session_id, **data}
        from vaf.core.processes import in_subagent_process
        if in_subagent_process():
            from vaf.core import parent_relay
            parent_relay.relay({"type": parent_relay.FILE_RECORD, **record},
                               path="/api/workflow/update", timeout=1.0)
            return
        from vaf.core.session import record_created_file
        record_created_file(session_id, data["filePath"], entry=record)
    except Exception:
        _log.debug("created file not recorded", exc_info=True)


def announce_file(session_id, file_path, title=None, turn_id=None, purpose=None) -> None:
    """Announce a file a tool (or an upload) created for chat ``session_id``: one
    ``file_created`` event to the listeners (``publish``).

    ``data`` is the wire's, in this order: ``filePath`` (resolved, with forward slashes),
    ``title`` (given, else the file name), ``turnId`` and ``toolId``, plus ``purpose`` only
    for a value in ``FILE_PURPOSES``; an unknown one is dropped, so the file stays an ordinary
    attachment and a typo can never hide it. The event is stamped with the chat, the turn and
    the step; the producing agent's listeners hear it too, with its account.

    ``turnId`` addresses the answer the file belongs to: by default the turn the thread
    serves, passed explicitly only where the file is announced BEFORE that turn starts (an
    image attached to the message being sent), which would otherwise land under the previous
    answer. ``toolId`` names the step (tool call) that produced it, from ``tool_call_context``
    or ``VAF_TOOL_CALL_ID`` in a sub-agent process, so a check picture can be drawn inside
    its step.

    The file is recorded on the chat first (``session.record_created_file``: the chip in the
    transcript, the workspace anchor), from the path as written: by this process, or by the
    server for a VAF sub-agent child, which relays it. That is the VAF session of that id;
    an id the session store does not know records nothing. Recording opens VAF's session
    store on disk (``~/.vaf/sessions``, created when missing). Then, like every event, the
    listeners get it with the chat's credentials hidden; VAF's web interface shows it as a
    chip. Nothing happens without a session or a path. A relative path is resolved against
    this process's working directory; a path that is neither a string nor a ``PathLike``
    publishes nothing, logged at DEBUG on ``vaf.core.agent_events``. Never raises."""
    if not session_id or not file_path:
        return
    try:
        if not turn_id:
            from vaf.core.subagent_ipc import get_current_turn_id
            turn_id = get_current_turn_id()
        from vaf.core.subagent_ipc import get_current_tool_call_id
        data = {
            "filePath": _resolved(file_path),
            "title": title or Path(file_path).name,
            "turnId": turn_id or None,
            "toolId": get_current_tool_call_id(),
        }
        if purpose in FILE_PURPOSES:
            data["purpose"] = purpose
        # The record is the raw event: masking applies to what observers get, and a chip
        # stored with "[redacted]" in its path would never open.
        _keep_record(str(session_id), data)
        publish(None, "file_created", data, session_id=str(session_id),
                turn_id=data["turnId"])
    except Exception:
        _log.debug("file not announced", exc_info=True)


def announce_document(session_id, file_path, title=None, open_mode="editor") -> None:
    """Announce a document to open for chat ``session_id``: one ``document_ready`` event to
    the listeners (``publish``), with ``data`` ``filePath`` (resolved, forward slashes),
    ``title`` (given, else the file name) and ``openMode``: ``"editor"`` to edit it,
    ``"viewer"`` to show it read-only (VAF's research reports, which its web interface also
    indexes for the chat's questions); any other value is ``"editor"`` (``OPEN_MODES``).
    Stamped and heard like ``announce_file``, with the same path rules; VAF's web interface
    opens it. Nothing happens without a session or a path. Never raises."""
    if not session_id or not file_path:
        return
    try:
        data = {
            "filePath": _resolved(file_path),
            "title": title or Path(file_path).name,
            "openMode": (open_mode if isinstance(open_mode, str) and open_mode in OPEN_MODES
                         else "editor"),
        }
        publish(None, "document_ready", data, session_id=str(session_id))
    except Exception:
        _log.debug("document not announced", exc_info=True)


def announce_to_account(user_scope_id, event_type: str, data: Optional[dict] = None) -> None:
    """One event for every screen of account ``user_scope_id``: ``data`` (copied) stamped with
    that account, stripped, and no chat. The account is always the caller's, never the
    producer's. Inside a tool call of an agent that serves another account, only the process's
    listeners hear it (the producer rule in the module docstring). Inside any tool call the
    data is masked by the chat that call served when it started. Nothing happens without an
    account. Never raises."""
    try:
        scope = str(user_scope_id or "").strip()
        if not scope:
            return
        payload = dict(data or {})
        current = _producer.get()
        if current is None:
            publish(None, event_type, payload, session_id=None, user_scope_id=scope)
            return
        agent, fields = current
        # Masked by the chat of the call that produced it, read when that call started: the
        # stamp names no chat, and the agent may serve another chat by the time a late
        # worker announces. A call that started with no chat masks with the values the agent
        # holds itself, not with the chat it serves by now (``_hidden`` would read that).
        if fields[0]:
            payload = _hidden(agent, payload, fields[0])
        else:
            from vaf.core.forget_secrets import hide
            payload = hide(payload, None, agent=agent)
        if str(fields[1] or "").strip() == scope:
            publish(None, event_type, payload, session_id=None, user_scope_id=scope)
            return
        # Another account's event: delivered as nobody's work, so the producing agent's own
        # UI never hears it.
        with producing(None):
            publish(None, event_type, payload, session_id=None, user_scope_id=scope)
    except Exception:
        _log.debug("%s not announced", event_type, exc_info=True)


def announce_change(user_scope_id, signal) -> None:
    """Tell every screen of account ``user_scope_id`` that something it shows changed, so it
    refetches: one event of type ``signal`` with empty ``data``, stamped with the account
    (stripped) and no chat. ``signal`` is one of ``CHANGE_SIGNALS``:

    * ``inbox_changed``: a conversation list (a stored message, a mark, a mail sync that saw
      new mail, a held draft sent or discarded);
    * ``rooms_changed``: the room list (a room opened, an invitation, a cursor moved);
    * ``calendar_changed``: the calendar (a local write, or a sync that changed rows);
    * ``app_room_changed``: the Veyllo App room of the account.

    Every listener hears it; inside a tool call the producing agent's listeners hear it only
    when that agent serves the same account. VAF's web interface sends ``{"type": signal}`` to
    that account's open browsers, and only from the process that serves them. Nothing happens
    without an account or for any other signal, a mistyped one included: that is logged at
    DEBUG on ``vaf.core.agent_events`` and nowhere else. Never raises."""
    try:
        if signal not in CHANGE_SIGNALS:
            _log.debug("not a change signal: %r", signal)
            return
        announce_to_account(user_scope_id, signal, {})
    except Exception:
        _log.debug("change not announced", exc_info=True)


def context_stats(agent, *, request_tokens: bool = True) -> dict:
    """The ``data["stats"]`` of a ``stats`` event: the context in use and its size
    (``get_token_usage()``, the agent's current snapshot), the percentage (0 to 100, one
    decimal), whether an API backend answers (a bool, so the event serializes), and with
    ``request_tokens`` the input and output tokens of the backend's LAST request only, never
    a session sum, so no other account's turn is counted in. The one builder of VAF's turn
    hosts, the runner and the terminal. Raises what the agent raises; every caller sends
    nothing then."""
    used, total = agent.get_token_usage()
    api_backend = getattr(agent, 'api_backend', None)
    stats = {
        "used": used,
        "total": total,
        "percent": round((used / total) * 100, 1) if total else 0.0,
        "api": bool(api_backend),
    }
    if request_tokens:
        input_tokens = 0
        output_tokens = 0
        if api_backend:
            usage = api_backend.last_request_usage
            input_tokens = int(usage.get("input_tokens", 0))
            output_tokens = int(usage.get("output_tokens", 0))
        stats["input_tokens"] = input_tokens
        stats["output_tokens"] = output_tokens
    return stats


# The UI's answer to "which chat does this account have open?", or None. One slot per process.
_chat_in_view_resolver: Optional[Callable[[str], Optional[str]]] = None


def set_chat_in_view_resolver(resolver: Optional[Callable[[str], Optional[str]]]) -> None:
    """Register the attached UI's answer to "which chat does this account have open right
    now?": ``resolver(user_scope_id) -> session id or None``, the account as a string (""
    for none). VAF's web interface registers one when it is imported; it answers with the
    chat the account opened last among the chats it owns, never another account's chat that
    an admin has open. A resolver answers only with a chat of that account.

    Asked by a lane that writes into a chat nobody chose for it: an automation's result goes
    to the chat the person is looking at, else to the newest web chat the account owns
    (``SessionManager.newest_web_chat``). Internal, not on the
    facade: one engine lane asks it, and a stranger's own automation picks its chat itself.
    Process-wide; the last registration wins and None removes it."""
    global _chat_in_view_resolver
    _chat_in_view_resolver = resolver


def chat_in_view(user_scope_id) -> Optional[str]:
    """The chat the attached UI says account ``user_scope_id`` has open, stripped; None
    without a resolver, for an empty answer, or when the resolver raises (logged at DEBUG).
    Never raises."""
    resolver = _chat_in_view_resolver
    if resolver is None:
        return None
    try:
        answer = resolver(str(user_scope_id or ""))
        return str(answer).strip() or None if answer else None
    except Exception:
        _log.debug("the chat in view could not be asked", exc_info=True)
        return None
