# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Session Management - Save and restore conversations
Provides persistent storage for chat sessions
"""
import contextlib
import errno
import functools
import json
import re
import uuid
import gzip
import random
import threading
import time
from pathlib import Path
from datetime import datetime
from functools import partial
from typing import Callable, Dict, Any, Iterator, List, Optional, Tuple
from dataclasses import dataclass, field, asdict, fields

from vaf.core.account_names import (ACCOUNT_FOLDER, ACCOUNT_MARK, AccountFolderUndecided,
                                    account_key, chat_is_of, folder_shared_before,
                                    mark_for_a_new_chat, own_part)
from vaf.core.channels import CHANNEL_LABELS, CHAT_CHANNELS, CHAT_SESSION_PREFIXES
from vaf.core.path_jail import (PathEscape, contained_path, folder_below, is_rooted,
                                real_folder, remove_below, replace_below, safe_entry_name)

#: One lock per session, so two background lanes appending to the SAME chat cannot
#: lose a message. The sequence is read-modify-write against a whole file: both callers
#: load the same transcript, each adds its own line, and the second save overwrites the
#: first. Measured rather than feared - forcing both loads to happen before either write
#: drops one message every time.
#:
#: THE LIMIT, so nobody reads more into it: this serialises threads in ONE process. Two
#: processes appending to one chat can still lose a line, the way every other
#: file-backed store here can, and closing that needs a file lock rather than this.
#: In-process is where the background lanes actually collide - thinking mode, room
#: wake-ups and automations all run here.
#:
#: Keyed by id and never evicted: a lock is a few dozen bytes and the number of chats
#: is bounded by the disk, so a reaper would be more moving parts than it saves.
_APPEND_LOCKS: Dict[str, threading.Lock] = {}
_APPEND_LOCKS_GUARD = threading.Lock()


def _append_lock(session_id: str) -> threading.Lock:
    with _APPEND_LOCKS_GUARD:
        return _APPEND_LOCKS.setdefault(session_id, threading.Lock())



class ChatNotRemoved(RuntimeError):
    """A chat was not deleted or archived: it is being saved, the deleted chats are in use, or the
    disk refuses. It is where it was, and the same request can work in a moment; the text says why."""


@contextlib.contextmanager
def _not_while_saving(session_id: str, wait: float = 2) -> Iterator[None]:
    """Hold off a turn that is between its load and its save of this chat, so it does not write the
    chat back where it was just removed. A save that takes longer than `wait` seconds is not waited
    for: then the removal is refused, and nothing was changed."""
    lock = _append_lock(session_id)
    if not lock.acquire(timeout=wait):
        raise ChatNotRemoved("The chat is being saved. Try again in a moment.")
    try:
        yield
    finally:
        lock.release()


def turns_under_way(session_id: str) -> List[Any]:
    """What was asked in this chat and is not stored yet, oldest first: its running turn and those
    that wait, in this process. Their text is stored with the answer, so until then the chat's file
    does not know of them."""
    from vaf.core.task_queue import TaskQueue
    return TaskQueue().pending_for_session(session_id)


#: Held by the start-up passes that rewrite chat files wholesale: the claim of unscoped
#: chats (`SessionManager.claim_unscoped`), the at-rest migration of the chats and the
#: context state repair (vaf/core/at_rest_migration.py). Each one reads a chat and writes
#: it back later, so two of them interleaved write one's older copy over the other's
#: change (measured: a claim undone, a dropped copy written back). They run at every
#: start on different threads (the web startup, the second server of the TLS mode, the
#: headless runner), and the order between them does not matter, only that they never
#: overlap. Re-entrant, so a pass may call another under it. In-process only, like
#: `_append_lock`.
CHAT_REWRITE_LOCK = threading.RLock()


# ═══════════════════════════════════════════════════════════════════════════════
# DATA CLASSES
# ═══════════════════════════════════════════════════════════════════════════════

def default_sessions_dir() -> Path:
    """THE session directory. One function, because there were three copies.

    Also the seam the test suite redirects: the store hangs off `~/.vaf`, which
    no HOME- or XDG-redirection covered, so suite runs wrote synthetic chats
    straight into the developer's real installation for as long as the default
    was spelled out at each site.
    """
    from vaf.core.platform import Platform
    return Path(Platform.vaf_dir()) / "sessions"


@dataclass
class Message:
    """A single message in a conversation."""
    role: str  # user, assistant, system, tool
    content: str
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    tool_calls: Optional[List[Dict]] = None
    tool_results: Optional[Dict] = None
    metadata: Optional[Dict] = None
    # Tool-call linkage: assistant messages carry `tool_calls`; the matching
    # role:"tool" result carries `tool_call_id` (+ `name`). Persisting these keeps
    # the agent aware of its own tool calls and their results across reloads.
    tool_call_id: Optional[str] = None
    name: Optional[str] = None
    # Proactive-bubble tag ("thinking" / "nudge" / "timer" / "automation") that drives the
    # per-bubble agent-avatar animation in the Web UI. Persisted so the animation survives a
    # reload / chat-switch (to_dict omits it when None; from_dict tolerates old sessions
    # without it). It is also the marker that keeps such a message OUT of the preceding
    # turn's actions timeline: a message nobody asked for belongs to no turn, and one the
    # transcript cannot recognise takes over that turn's answer bubble.
    kind: Optional[str] = None

    def to_dict(self) -> Dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_dict(cls, data: Dict) -> "Message":
        # Filter to known dataclass fields so legacy/unknown keys in stored
        # sessions don't raise TypeError (backward compatibility).
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass(frozen=True)
class TurnRound:
    """One generation of a turn (one provider call), in `TurnStatus.rounds` (on the facade as
    `vaf.TurnRound`).

    `round`: its number in the turn, from 1, the same number the `round_start` event carried
    before the generation streamed its first chunk. `tool_call_ids`: the ids of the tool
    calls it committed, empty when it called none. `answer`: it passed the final-answer path.
    A reply a guard kept on screen and sent back (the model-health re-run, a result-grounding
    correction) is not one; a turn that answered and then auto-continued has more than one.
    A host that shows a turn per round tells, with these, which round's text is an answer
    and under which round a tool card belongs. Coerced here, like `TurnStatus`."""
    round: int = 0
    tool_call_ids: tuple = ()
    answer: bool = False

    def __post_init__(self):
        try:
            number = int(self.round)
        except (TypeError, ValueError):
            number = 0
        object.__setattr__(self, "round", number)
        ids = self.tool_call_ids
        if isinstance(ids, (str, bytes)) or ids is None:
            ids = (ids,) if ids else ()
        object.__setattr__(self, "tool_call_ids", tuple(str(i) for i in ids if i))
        object.__setattr__(self, "answer", bool(self.answer))


def _as_turn_round(value) -> TurnRound:
    """A `TurnRound` from one, from its fields as a dict, or from them in order."""
    if isinstance(value, TurnRound):
        return value
    if isinstance(value, dict):
        return TurnRound(value.get("round", 0), value.get("tool_call_ids", ()),
                         value.get("answer", False))
    return TurnRound(*list(value)[:3])


@dataclass(frozen=True)
class TurnStatus:
    """How an agent's most recent turn ended, beside its text: `Agent.last_turn` and
    `CoreAgent.last_turn` (on the facade as `vaf.TurnStatus`).

    `failed`: the turn produced no answer. The backend failed (a provider's `[API Error from
    ...]`, the engine's `[Error] ...`), there was none to run it on (its text is then empty),
    or loop protection stopped it; the turn's text is the engine's, not the model's, and the
    history does not hold it. `failure`: the failure text as it was STREAMED, the tail of
    what the stream callback received. It is set for a failed turn whose failure was
    streamed, and also for a turn that had answered before a later round failed (the
    pending-task auto-continue): that turn is not failed, it returns its answer, and only
    its stream carries the failure. A loop-protection note is never streamed, so it leaves
    `failure` empty. Both empty: the turn answered and nothing failed.

    Frozen, so a host reads the turn once, right after it, and keeps that reading while the
    same agent runs its next turn. Values are coerced here, at the boundary, because a host
    and an embedder build one too (`stored_turn_copy` takes it).

    `rounds`: the turn's generations, one `TurnRound` each, in order. Deliberately outside
    equality (`compare=False`): two readings are equal when the turn ENDED the same way, so
    `last_turn == TurnStatus()` keeps meaning "answered, nothing failed, not stopped" however
    many rounds it took.

    `stopped`: the turn was ended before its own end, by a Stop (`vaf.stop_session`, the Stop
    button) or by an exception the host's stream callback raised. Its text is what the model
    had written by then, or the stop marker (`vaf.markers`); the history holds it. Never
    together with `failed`, and False for a stop that found the answer already finished. Read
    this, not the text: an answer may quote the marker.

    `closed_by_tool`: a call ended the turn, a tool that declares `BaseTool.ends_turn`, or a
    draft or a confirmation that waits for the person. The turn's text is then that closing (a question, for
    example) and not something the model wrote. Outside equality like `rounds`: such a turn
    answered, so `last_turn == TurnStatus()` holds for it."""
    failed: bool = False
    failure: str = ""
    rounds: tuple = field(default=(), compare=False)
    stopped: bool = False
    closed_by_tool: bool = field(default=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "failed", bool(self.failed))
        object.__setattr__(self, "failure", str(self.failure or ""))
        object.__setattr__(self, "stopped", bool(self.stopped))
        object.__setattr__(self, "closed_by_tool", bool(self.closed_by_tool))
        object.__setattr__(self, "rounds", tuple(_as_turn_round(r) for r in (self.rounds or ())
                                                 if isinstance(r, (TurnRound, dict, list, tuple))))


# The metadata key of a stored assistant message that holds a turn of two or more generation
# rounds: a list of {"round", "text", "tool_call_ids", "answer"}, one per round that streamed
# text or called a tool. Display only: the message's `content` stays the whole turn as it was
# stored before, which is what every model context reads, and a transcript view uses the
# rounds to show each round's text at its place between the tool calls. A message without it
# renders as one answer, as before.
TURN_ROUNDS_KEY = "rounds"

# The metadata key of a stored assistant message that holds the id of the turn that produced it
# (`AgentTask.turn_id`). Live events carry the same id as `turnId`, and a created file is recorded
# with it (`CREATED_FILES_KEY`), so a transcript view can put each file on the answer it came
# with, also after a reload.
TURN_ID_KEY = "turn_id"

# The metadata key of a stored user message that holds when the person asked (Unix seconds,
# `AgentTask.created_at`): the runner stores the message at the turn's end, so its own
# timestamp is the answer's time.
ASKED_AT_KEY = "asked_at"

# The `runtime_state` key of the files announced in a chat (`announce_file`): a list of
# {"path", "name", "turnId", "purpose", "toolId", "ts"}, oldest first, at most
# CREATED_FILES_MAX. Display only: the transcript projects them onto their answers.
CREATED_FILES_KEY = "created_files"
CREATED_FILES_MAX = 300


# The metadata key a stored assistant message carries when it stands in for an answer the
# turn never produced: the backend failed (a provider's `[API Error from ...]`, the engine's
# `[Error] ...`) or loop protection stopped the turn. `chat_step` keeps such a text out of
# the history and says so in `last_turn.failed`; a host that stores the STREAMED text apart
# from the history (the queue runner and the CLI, for their transcripts) marks its copy with
# this, so the transcript still shows it and no model context reads it back.
FAILED_TURN_KEY = "turn_failed"
# The key for a turn that HAD answered when a later round failed or was stopped
# (`last_turn.failure` with `last_turn.failed` unset): its value is the failure text as
# streamed. The stored message keeps the whole text, so the transcript shows it as one bubble,
# the way the person saw it; a model reads the message without that part (`model_text`).
TURN_FAILURE_KEY = "turn_failure"

# The key of an answer that was written and then held back: a contact's turn that was stopped,
# or whose account lost its access, before the reply left. The transcript keeps it for the
# person whose chat it is; no model reads it (`model_text`), because the reader it was meant for
# never did, and an agent that takes it for said answers "as I wrote you" to somebody it wrote
# nothing. Named boundary: VAF's queue runner is the one host that holds a reply back, so the
# key has no helper on the facade; `model_text`, which is there, reads it.
NOT_SENT_KEY = "not_sent"


def failed_turn_meta(failed, failure="") -> Optional[Dict[str, Any]]:
    """The metadata for a stored answer: the failed-turn mark when `failed`, the failure that
    followed an answer when only `failure` is given, else None (an ordinary answer keeps the
    shape it always had). A host whose copy is the cleaned stream gets it from
    `stored_turn_copy`; one whose copy is the turn's return value, which never holds a
    failure that followed an answer, from `returned_turn_copy` (`model_text`)."""
    if failed:
        return {FAILED_TURN_KEY: True}
    if failure:
        return {TURN_FAILURE_KEY: str(failure)}
    return None


def take_off_turn_failure(text, failure) -> Optional[str]:
    """`text` without `failure` as its tail, or None when that cannot be done safely.

    The one rule for taking a failure that followed an answer off a text: the stored copy a
    model reads (`model_text`) and the text a contact is sent (the queue runner's delivery).
    Both ends are trimmed, and only the tail is cut: a cleaned failure can be as short as a
    `<think>` tag the answer holds too, and cutting every occurrence would cut the answer.
    None when the text does not end with the failure (something altered it), when it holds
    the failure once more (the rest cannot be told from failure text), or when nothing else
    is left."""
    text = str(text or "").rstrip()
    failure = str(failure or "").strip()
    if not failure or not text.endswith(failure):
        return None
    rest = text[:-len(failure)].strip()
    if failure in rest:
        return None
    return rest or None


def stored_turn_copy(stream, turn: TurnStatus,
                     clean: Optional[Callable[[str], str]] = None
                     ) -> Tuple[str, Optional[Dict[str, Any]]]:
    """A stored copy of a turn's streamed text, and the metadata to store it with.

    `stream` is what the stream callback received, joined; `turn` is the agent's `last_turn`,
    read right after that turn: whether it produced no answer, and the failure text that
    ended it, as it was streamed. The engine streams such a failure last and returns, so it
    is the tail of `stream`. `clean` is the host's own cleanup of the copy (None keeps the
    stream as it was). The head and the failure go through it apart and are joined by a
    blank line, so the recorded failure stands verbatim as the copy's tail by construction,
    whatever the cleanup does across the boundary (a pattern that matches across brackets,
    a newline collapse, a strip); a failure the cleanup removes entirely is not recorded,
    and the copy then holds none of it. A stream that does not end with its
    failure has been changed after the engine's last chunk, and whether the cleanup kept
    failure text across the boundary cannot be told, so the copy is marked as a failed turn:
    no reader takes any of it. Returns (copy, `failed_turn_meta(...)`); `model_text` reads
    the pair back. A copy that is the turn's RETURN value is built by `returned_turn_copy`:
    it never holds a failure that followed an answer, but it can begin with a control
    head."""
    if clean is None:
        def clean(text):
            return text
    stream = str(stream or "")
    failure = turn.failure
    if failure and stream.endswith(failure):
        head = clean(stream[:-len(failure)]) or ""
        tail = (clean(failure) or "").strip()
        copy = (f"{head.rstrip()}\n\n{tail}" if head.strip() else tail) if tail else head
        return copy, failed_turn_meta(turn.failed, tail)
    return clean(stream) or "", failed_turn_meta(turn.failed or bool(failure))


def returned_turn_copy(answer, turn: TurnStatus,
                       clean: Optional[Callable[[str], str]] = None
                       ) -> Tuple[str, Optional[Dict[str, Any]]]:
    """A stored copy of a turn whose copy is its RETURN value, and the metadata to store it
    with: the counterpart of `stored_turn_copy` for a host that keeps what the turn returned
    rather than what it streamed.

    A return value never holds a failure that followed an answer, so there is no tail to
    record. It can begin with one of the engine's control heads (`completion.split_control_head`),
    which is status for the host and never streamed: the head is taken off, so the stored
    copy reads the way the live history does. A `[SYSTEM_LOG_ONLY]` head is the engine's
    status after its retries ran out, not an answer: the copy keeps the notice, so the
    transcript shows what happened, and is marked as a failed turn, so no model reads it
    (`model_text`). `turn.failed` marks it too. `clean` is the host's own cleanup of the rest
    (None keeps it as it was). Returns (copy, `failed_turn_meta(...)`)."""
    from vaf.core.completion import split_control_head
    from vaf.markers import SYSTEM_LOG_ONLY
    head, rest = split_control_head(answer)
    copy = (clean(rest) if clean is not None else rest) or ""
    return copy, failed_turn_meta(turn.failed or head == SYSTEM_LOG_ONLY)


def is_failed_turn(msg) -> bool:
    """True for a stored assistant message that is a failed turn's text, not an answer.

    A message with the mark is one. So is an unmarked message whose text, reasoning removed,
    BEGINS with the engine's status, a provider's failure, a loop-protection stop note
    (`completion.is_stop_note`) or the `[SYSTEM_LOG_ONLY]` head (the engine's notice after
    its retries ran out, which a copy of the return value kept before `returned_turn_copy`
    took it off): transcripts stored before the mark existed hold those as plain answers.
    A real answer that merely quotes a status or the stop marker further in
    is kept. Named boundary: an unmarked message from before the mark whose failure followed
    streamed text ("One moment.\\n[API Error from ...]") is not recognised, and neither is an
    interactive CLI copy from before the mark, whose markup cleanup of that time deleted the
    markers. A message with tool calls never counts, because its calls anchor the tool
    results that follow it.
    Accepts a `Message` or its dict form. Readers ask `model_text`, which builds on this."""
    get = msg.get if isinstance(msg, dict) else (lambda k, d=None: getattr(msg, k, d))
    if get("role") != "assistant" or get("tool_calls"):
        return False
    meta = get("metadata")
    if isinstance(meta, dict) and meta.get(FAILED_TURN_KEY):
        return True
    from vaf.core.completion import (_ENGINE_ERROR, _ERROR_SENTINEL, is_stop_note,
                                     strip_think_blocks)
    from vaf.markers import SYSTEM_LOG_ONLY
    text = strip_think_blocks(str(get("content") or ""))
    # The cleaned text is stripped, so the engine's marker with no detail after it ("[Error] ")
    # comes back without its trailing blank.
    return (text.startswith((_ENGINE_ERROR, _ERROR_SENTINEL, SYSTEM_LOG_ONLY))
            or text == _ENGINE_ERROR.rstrip()
            or is_stop_note(text))


def model_text(msg) -> Optional[str]:
    """What a model may read of a stored message, or None when it may read none of it.

    None for a failed turn's text (`is_failed_turn`) and for an answer that was held back
    (`metadata.not_sent`): its reader never got it. For an answer that a later round's
    failure followed (`metadata.turn_failure`), the content without that failure, which is
    its tail (the engine streams it last, and `stored_turn_copy` keeps it last), and None
    when nothing else is left (`take_off_turn_failure`). Only the tail is taken off: a
    cleaned failure can be as short as a `<think>` tag the answer holds too. A recorded
    failure the content does not end with, or holds once more, makes the message None, the
    safe side: the stored copy altered it, or the rest cannot be told from failure text, and
    an altered failure need not carry any signature (a cleanup that deletes every `[...]` group
    takes `[Error]` and the head of `[API Error from ...` with it and keeps the rest). So a
    host builds its copy and its metadata with `stored_turn_copy`, or with `returned_turn_copy`
    when its copy is the turn's return value. An assistant message that begins with the
    `[ASYNC_ACK]` head (a copy of the return value stored before `returned_turn_copy` took it
    off) is read without it, as the live history holds it. Every other message: its content,
    as stored.

    Asked by everything that builds a model's context, or a tool result a model reads, from
    a stored chat: the replay in `CoreAgent.load_session_context`, `Session.get_history`, the
    chat compaction's transcript (`vaf.memory.rag.session_dialogue_excerpt`), the Cross Chat
    Hint scan and the Telegram and Discord message index (`vaf.core.channel_history`, which
    `contact_history`, the inbox and the find and read tools read). The web UI's projection
    does not ask: the person keeps seeing what their chat showed. Named boundary: the voice
    call's chat digest (`voice_agent.build_chat_digest`) does not ask either; it serves the
    owner's own open chat and reads nothing on the live path today, because it receives
    `Message` objects where it expects dicts. Accepts a `Message` or its dict form, so an
    application that keeps a transcript of its own (`vaf.stored_turn_copy`, then
    `vaf.model_text({"role": "assistant", "content": copy, "metadata": metadata})`) reads it
    by the same rule.

    A user message another agent wrote (``kind`` `agent_origin.APP_AGENT_KIND`: a request of
    the agent of the user's Veyllo App) is returned inside its fence
    (`agent_origin.app_agent_request_text`), so no reader of a stored chat takes it for the
    user's own words: one place instead of one fence per reader. The Veyllo App room's lines
    (``kind`` in `agent_origin.APP_ROOM_KINDS`) read the same way: a line the person wrote to
    the agent in their Veyllo App after the label that it was not addressed to this agent
    (`agent_origin.app_room_out_text`), a line that agent wrote into the room inside its fence
    (`agent_origin.app_room_text`), and a task line (``app_task``, ``app_task_result``) not at
    all, since the chat that ran the task holds its call and result already."""
    if is_failed_turn(msg):
        return None
    get = msg.get if isinstance(msg, dict) else (lambda k, d=None: getattr(msg, k, d))
    content = get("content")
    content = content if isinstance(content, str) else str(content or "")
    meta = get("metadata")
    if get("role") == "assistant" and isinstance(meta, dict) and meta.get(NOT_SENT_KEY):
        return None
    from vaf.core import agent_origin as _origin
    kind = get("kind")
    if get("role") == "user" and kind == _origin.APP_AGENT_KIND:
        return _origin.app_agent_request_text(content)
    if kind in _origin.APP_ROOM_KINDS:
        # The Veyllo App room's lines in the app chat: the person's line to the app's agent
        # carries the label that it was not addressed to this agent, the app agent's line
        # its fence, and the task lines are display only. Never the agent's own words.
        if get("role") != "user":
            return None
        if kind == _origin.APP_ROOM_OUT_KIND:
            return _origin.app_room_out_text(content)
        if kind == _origin.APP_ROOM_IN_KIND:
            return _origin.app_room_text(content)
        return None
    if get("role") == "assistant":
        # A copy of the return value stored before `returned_turn_copy` existed can begin
        # with the delegation's `[ASYNC_ACK]` head; the live history never held it.
        from vaf.core.completion import split_control_head
        from vaf.markers import ASYNC_ACK
        head, rest = split_control_head(content)
        if head == ASYNC_ACK:
            content = rest
    failure = meta.get(TURN_FAILURE_KEY) if isinstance(meta, dict) else None
    if isinstance(failure, str) and failure:
        return take_off_turn_failure(content, failure)
    return content


@dataclass
class Session:
    """A conversation session with runtime state persistence."""
    id: str = field(default_factory=lambda: _generate_session_id())
    name: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat())
    model: str = ""
    project_path: str = ""
    messages: List[Message] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    # Runtime state persistence (NEW)
    runtime_state: Dict[str, Any] = field(default_factory=dict)
    state_version: str = "1.0"
    
    def add_message(self, role: str, content: str, **kwargs) -> Message:
        """Add a message to the session."""
        msg = Message(role=role, content=content, **kwargs)
        self.messages.append(msg)
        self.updated_at = datetime.now().isoformat()
        return msg
    
    def update_runtime_state(self, provider_name: str, state: Dict[str, Any]) -> None:
        """
        Update runtime state for a specific provider.
        
        Args:
            provider_name: Name of the state provider (e.g., 'sandbox', 'context')
            state: State dictionary from the provider
        """
        if "providers" not in self.runtime_state:
            self.runtime_state["providers"] = {}
        
        self.runtime_state["providers"][provider_name] = {
            "state": state,
            "updated_at": datetime.now().isoformat()
        }
        self.updated_at = datetime.now().isoformat()
    
    def get_provider_state(self, provider_name: str) -> Optional[Dict[str, Any]]:
        """
        Get runtime state for a specific provider.
        
        Args:
            provider_name: Name of the state provider
            
        Returns:
            Provider state dictionary or None if not found
        """
        providers = self.runtime_state.get("providers", {})
        provider_data = providers.get(provider_name, {})
        return provider_data.get("state")
    
    def get_history(self, limit: int = None) -> List[Dict]:
        """Get message history for API calls.

        Preserves tool-call linkage (`tool_calls` on assistant messages,
        `tool_call_id`/`name` on role:"tool" results) so restored history keeps
        valid tool_use/tool_result pairs. Each message carries what a model may read of
        it (`model_text`): a failed turn's stored text is left out, it was never the model's
        answer, and an answer loses the failure that followed it.
        """
        messages = self.messages[-limit:] if limit else self.messages
        out: List[Dict] = []
        for m in messages:
            readable = model_text(m)
            if readable is None:
                continue
            entry: Dict[str, Any] = {"role": m.role, "content": readable}
            if getattr(m, "tool_calls", None):
                entry["tool_calls"] = m.tool_calls
            if getattr(m, "tool_call_id", None):
                entry["tool_call_id"] = m.tool_call_id
            if getattr(m, "name", None):
                entry["name"] = m.name
            # Carry attached images (+ their persisted base_description) for user turns so
            # restored history keeps multi-turn vision grounding; stored in metadata["images"].
            if m.role == "user":
                _imgs = (getattr(m, "metadata", None) or {}).get("images")
                if _imgs:
                    entry["images"] = _imgs
            out.append(entry)
        return out
    
    def to_dict(self) -> Dict:
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "model": self.model,
            "project_path": self.project_path,
            "messages": [m.to_dict() for m in self.messages],
            "metadata": self.metadata,
            "runtime_state": self.runtime_state,
            "state_version": self.state_version,
        }
    
    @classmethod
    def from_dict(cls, data: Dict) -> "Session":
        messages = [Message.from_dict(m) for m in data.get("messages", [])]
        
        # Automatic migration for old sessions without runtime_state
        runtime_state = data.get("runtime_state", {})
        state_version = data.get("state_version", "1.0")
        
        return cls(
            id=data.get("id", _generate_session_id()),
            name=data.get("name", ""),
            created_at=data.get("created_at", datetime.now().isoformat()),
            updated_at=data.get("updated_at", datetime.now().isoformat()),
            model=data.get("model", ""),
            project_path=data.get("project_path", ""),
            messages=messages,
            metadata=data.get("metadata", {}),
            runtime_state=runtime_state,
            state_version=state_version,
        )
    
    def summary(self) -> str:
        """Generate a short summary of the session."""
        if not self.messages:
            return "Empty session"
        
        # Find first user message
        for msg in self.messages:
            if msg.role == "user":
                content = msg.content[:50]
                return content + "..." if len(msg.content) > 50 else content
        
        return f"{len(self.messages)} messages"

    def is_untouched(self) -> bool:
        """Thin delegate; `is_untouched(session)` below is the definition."""
        return is_untouched(self)


def is_untouched(session) -> bool:
    """True when nobody has put anything into this chat yet.

    ONE definition, because there were four and they did not agree: the
    terminal app carried its own copy, `SessionManager.cleanup_empty` had a
    looser one, and the browser decided from a cached message COUNT plus an
    attachment list it only had for chats it had opened. The disagreement was
    not academic. A chat holding an automation's proactive reply and nothing
    else has no message with role "user" at all, so the older rule read it as an
    abandoned husk and removed it without asking anyone.

    Content is a user OR an assistant message, or a stored sidebar document, or
    a file in the chat's workspace. A document can be attached and never sent
    and a file can be uploaded into the workspace of a chat that was never
    written in, which is why neither needs a message to count. System and tool
    rows are scaffolding, not content: a session carrying only the system
    prompt, or the wreckage of a turn that produced no text, is exactly what the
    husk cleanup exists to remove.

    Deliberately tolerant about shape - `Message` objects, plain dicts and the
    `(role, text, when)` replay tuples of the terminal app all arrive here - and
    `None` answers False: a caller that cannot read a session at all must never
    conclude that it is empty.

    Not on the public facade. `docs/EMBEDDING.md` records the session store as
    engine-internal by design and no embedder has asked for it; this stays
    beside the store it describes.
    """
    if session is None:
        return False
    for message in getattr(session, "messages", None) or []:
        if isinstance(message, dict):
            role = message.get("role")
        else:
            role = getattr(message, "role", None)
        # Replay rows arrive as (role, text, when) tuples.
        if role is None and isinstance(message, (tuple, list)) and message:
            role = message[0]
        if role in ("user", "assistant"):
            return False
    if (getattr(session, "runtime_state", None) or {}).get("sidebar_documents"):
        return False
    return not _session_workspace_has_content(session)


def _session_workspace_has_content(session) -> bool:
    """Files a person put into the chat's own folder, with no message written.

    `POST /api/session/workspace/upload` writes straight into
    `VAF_Projects/<uid8>/<id>/`, so a chat can hold real work while its message
    list is still empty. The scope is read from the record rather than left to
    the resolver, because the resolver would otherwise load the session a second
    time and repoint the module-global manager's current session - which
    deleting a background chat must not do. Any doubt answers True: the chat
    then counts as touched and the surface asks before removing it.

    Not to be confused with `_cleanup_empty_session_workspace`, which asks the
    opposite question about the same folder (may the FOLDER go once the chat
    has), and never about the chat.
    """
    try:
        sid = str(getattr(session, "id", "") or "").strip()
        if not sid:
            return False
        scope = (getattr(session, "metadata", None) or {}).get("user_scope_id")
        # `planned`: a folder nobody can name now raises, and is no missing one.
        path = get_session_workspace_dir(sid, planned=True, user_scope_id=scope)
        places = [path] if path else []
        shared = folder_shared_before(scope) if scope else ""
        if shared:                              # the files are there, and only an administrator
            from vaf.core.platform import Platform
            places.append(Platform.documents_dir() / "VAF_Projects" / shared
                          / chat_folder_name(sid, metadata=session.metadata))
        import os
        return any(os.path.lexists(p) and _workspace_has_real_content(p) for p in places)
    except Exception:
        return True


def turn_context_messages_since_last_user(history: List[Dict], user_input: str) -> List[Dict]:
    """Extract the per-turn context artifacts of the latest turn from an agent
    history (OpenAI-style dicts: role/content/tool_calls/tool_call_id/name).

    Returns, in order, the messages that capture what the agent DID this turn and
    that appear AFTER the last user message matching ``user_input`` (falling back
    to the most recent user message):

      * assistant messages carrying ``tool_calls`` and their ``role:"tool"``
        results (when the raw tool scaffolding is still present), and
      * the ``role:"system"`` ``[Context: ...]`` summary that replaces those
        steps once the turn-end squash has run (the common case).

    Plain assistant text is intentionally skipped — it is persisted separately as
    the cleaned final response, avoiding duplication.
    """
    if not history:
        return []
    target = (user_input or "").strip()
    start = None
    fallback = None
    for i in range(len(history) - 1, -1, -1):
        if history[i].get("role") == "user":
            if fallback is None:
                fallback = i
            if target and str(history[i].get("content") or "").strip() == target:
                start = i
                break
    if start is None:
        start = fallback
    if start is None:
        return []
    out: List[Dict] = []
    for m in history[start + 1:]:
        role = m.get("role")
        content = str(m.get("content") or "")
        if (role == "assistant" and m.get("tool_calls")) or role == "tool":
            out.append(m)
        elif role == "system" and content.lstrip().startswith("[Context:"):
            out.append(m)
    return out


def truncate_to_last_user_turn(session: "Session") -> Optional["Message"]:
    """Drop the newest exchange: the last user message and everything after it.

    Returns the removed user MESSAGE, so a caller can ask the same question
    again exactly as it was asked, or None when the session holds no user
    message at all. The whole message rather than its text, because what was
    asked is not only words: an image travels in the message's metadata, and a
    caller that re-sends the text alone re-asks a question about a picture the
    model can no longer see.

    The cut is at a USER boundary and never inside a turn. That is not a
    convenience, it is the only cut that keeps the stored record valid: an
    assistant message carrying ``tool_calls`` and its matching ``role:"tool"``
    results are one unit, and a cut between them leaves an orphan that the
    pre-send repair silently deletes from the wire while the stored record keeps
    it. The model would then answer over a turn that never happened.

    Taking the user message too is what makes the re-run a REPLACEMENT rather
    than an append: the turn's persistence compares the last stored user message
    with the incoming one and treats a match as a continuation, so a surviving
    user message would stack the new answer under the old one.

    Deliberately NOT touched: the timeline chain (a hash chain over events that
    really happened, and deleting entries paints it as tampered), the cost
    ledger (a re-run is a second paid call and both belong in the usage view),
    and anything the discarded turn wrote elsewhere - saved memories, created
    files, sent messages. Those left the session; only the transcript rewinds.
    """
    messages = getattr(session, "messages", None)
    if not messages:
        return None
    cut = None
    for i in range(len(messages) - 1, -1, -1):
        role = messages[i].role if hasattr(messages[i], "role") else messages[i].get("role")
        if role == "user":
            cut = i
            break
    if cut is None:
        return None
    removed = messages[cut]
    session.messages = messages[:cut]
    # The re-run counts its own turn again. Without this the exchange is counted
    # twice, and the count schedules memory compaction.
    try:
        count = int(session.runtime_state.get("user_turn_count", 0))
        session.runtime_state["user_turn_count"] = max(0, count - 1)
    except (AttributeError, TypeError, ValueError):
        pass
    session.updated_at = datetime.now().isoformat()
    return removed


# ═══════════════════════════════════════════════════════════════════════════════
# WHAT MAY NAME A SESSION
# ═══════════════════════════════════════════════════════════════════════════════

#: The colours of the ids the server mints (`_generate_session_id`). The new-id rule in
#: `session_access_allowed` reads the same tuple, and the session-id pattern of
#: tests/test_public_repo_hygiene.py is pinned to it, so the three cannot drift apart.
SESSION_COLOURS = ("yellow", "red", "blue", "green", "purple", "cyan", "orange")

#: Upper bound for a session id, in UTF-8 bytes: the 255-byte name limit of the common
#: filesystems minus ".json", the limit a session file already had. The longest ids the
#: server builds stay below it: a WhatsApp chat is at most "whatsapp_" + a 50-character
#: account name at 4 bytes each + "_" + 20 digits = 230 bytes, a mail correspondent
#: "email_<account>_<address>_<12 hex>" with the address cut, at most 134. The legacy ".json.gz" form
#: is only rewritten for files that already exist, so their ids already fit. That name is
#: 3 bytes longer, so for an id of 248-250 bytes it cannot exist at all, and the readers
#: (`existing_session_files`) count it as absent instead of failing on its stat.
SESSION_ID_MAX_BYTES = 250

_NEW_SESSION_ID = re.compile(r"(?:%s)[0-9]{6}" % "|".join(SESSION_COLOURS))


class InvalidSessionId(PathEscape):
    """An id that cannot name a session file: see `check_session_id`."""


class SessionIdMismatch(ValueError):
    """A chat file whose name is not the id inside it: one copied or renamed by hand. Opened
    under its name, it would be saved into the other chat's file."""


def _check_names_its_chat(path: Path, session_id) -> None:
    """Raise `SessionIdMismatch` unless ``path`` is one of the names a chat of that id has
    (`session_file_paths`). In one Unicode form: a volume may give a name back decomposed."""
    from unicodedata import normalize
    if not isinstance(session_id, str) or (normalize("NFC", path.name.removesuffix(".gz"))
                                           != normalize("NFC", session_id) + ".json"):
        raise SessionIdMismatch(f"the file {path.name!r} holds the chat {session_id!r}")


def check_session_id(session_id) -> str:
    """The one rule for what may name a session at all. Returns the id unchanged, or
    raises `InvalidSessionId`.

    Rejected rather than sanitised. The session file is ``<sessions>/<id>.json``, so the
    id is a path component, and a rewritten id names a DIFFERENT chat than the one the
    caller asked for: a sanitiser that folded "red654321." onto "red654321" let one
    account open another account's working memory. Refused here:

    - anything that is not a non-empty ``str`` equal to its own ``.strip()``;
    - what `safe_entry_name` refuses: a path separator, "." or "..", more than one
      entry, a control character, a leading dot (``<sessions>/../escape.json`` was
      written outside the store before this rule);
    - a rooted id (`is_rooted`), such as "D:escape", which is a drive-relative path on
      Windows;
    - more than `SESSION_ID_MAX_BYTES` UTF-8 bytes.

    Every form the server mints passes unchanged: ``<colour><6 digits>``, the legacy
    8-character uuid prefix, ``web-default-<8>``, ``telegram_<id>`` (negative group ids
    too), ``discord_<id>``, ``whatsapp_<account name>_<digits|self|unknown>`` (account
    names are free text and may hold spaces and any letter), ``email_<account>_<address>_<12 hex>``
    (both folded to ASCII; older ones without the hex), ``thinking_<key>_<run>`` and
    ``system``. Windows device names (CON, NUL) are not refused: the server never mints
    them, and a non-admin cannot start a chat under an id the server did not hand out.

    Named boundary: a new account's name holds none of these signs
    (`account_names.check_account_name`), but one from before that rule may. With ``/``,
    ``\\`` or a tab in it, the account gets WhatsApp chat ids this rule refuses (those chats
    are not stored); with ``:`` it gets ids that pass here but name an alternate data stream
    on NTFS.
    """
    if not isinstance(session_id, str) or not session_id or session_id != session_id.strip():
        raise InvalidSessionId(f"invalid session id: {session_id!r}")
    try:
        safe_entry_name(session_id)
    except PathEscape as exc:
        raise InvalidSessionId(f"invalid session id {session_id!r}: {exc}") from None
    if is_rooted(session_id):
        raise InvalidSessionId(f"invalid session id {session_id!r}: rooted")
    if len(session_id.encode("utf-8", "surrogatepass")) > SESSION_ID_MAX_BYTES:
        raise InvalidSessionId(f"invalid session id: longer than {SESSION_ID_MAX_BYTES} bytes")
    return session_id


def session_file_paths(storage_dir, session_id) -> Tuple[Path, Path]:
    """The two files a session can live in, ``<id>.json`` and the legacy ``<id>.json.gz``,
    inside ``storage_dir``. Raises `InvalidSessionId` for an id `check_session_id` refuses,
    so no reader or writer that builds its path here can reach outside the store. For an id
    of 248-250 bytes the gz name passes the filesystem's name limit; a reader asks
    `existing_session_files`, which counts such a name as absent."""
    sid = check_session_id(session_id)
    base = Path(storage_dir)
    return base / f"{sid}.json", base / f"{sid}.json.gz"


def existing_session_files(storage_dir, session_id, *, first: bool = False) -> List[Path]:
    """The files of `session_file_paths` that exist, in its order (``<id>.json`` first).
    Raises `InvalidSessionId` like `session_file_paths`.

    ``first=True`` stops at the first file that exists, so a reader that opens one file
    never looks at the other: a plain chat loads even when its legacy gz name cannot be
    checked (a symlink into a directory it may not enter). A caller that acts on every
    file (delete, archive) or must prove there is none (the ownership gate) asks for all.

    A name the filesystem refuses for its length (``ENAMETOOLONG``) counts as absent: no
    file can carry it. `Path.exists` re-raises that errno on POSIX (it swallows only
    ENOENT, ENOTDIR, EBADF and ELOOP), and an id of 248-250 bytes, which
    `check_session_id` accepts, makes the legacy gz name 256-258 bytes long, so without
    this a missing chat of that length raised OSError instead of FileNotFoundError and was
    never created. Only when the NAME is what is too long (`_name_exceeds_limit`): the
    same errno for a whole path past the system's path limit says nothing about the file,
    and it propagates like any other stat failure (EACCES, EIO), because a chat that may
    exist but cannot be checked must never look missing to `SessionManager.load_or_new`
    (which would build an empty chat over it) or to the ownership gate (which would let a
    caller start it).

    NAMED BOUNDARY: engine-internal, not on the facade. Session file names are the store's
    own business (embedders reach chats through `vaf.Agent` and the session functions of
    `vaf`, which go through `SessionManager.load`); every caller is inside VAF."""
    found: List[Path] = []
    for path in session_file_paths(storage_dir, session_id):
        try:
            if path.exists():
                found.append(path)
                if first:
                    break
        except OSError as exc:
            if exc.errno != errno.ENAMETOOLONG or not _name_exceeds_limit(path):
                raise
    return found


def _max_name_length(directory) -> int:
    """The longest file name ``directory``'s filesystem holds (-1: no limit). Raises what
    `os.pathconf` raises, ENAMETOOLONG for a directory path past the path limit among
    them, so a store that cannot be checked is never read as empty. Without
    `os.pathconf` (Windows): 255, the limit of NTFS, exFAT and FAT32 long names, which
    count UTF-16 units there rather than bytes (`_name_exceeds_limit`). `Path.exists`
    does not raise for a long name on Windows (False on 3.12+, an ignored error before),
    so that branch answers only an error raised some other way."""
    import os
    if not hasattr(os, "pathconf"):
        return 255
    return os.pathconf(os.fspath(directory), "PC_NAME_MAX")


def _name_exceeds_limit(path) -> bool:
    """Is ``path``'s own name longer than its directory's filesystem can hold?"""
    import os
    path = Path(path)
    limit = _max_name_length(path.parent)
    if limit < 0:
        return False
    if hasattr(os, "pathconf"):
        size = len(os.fsencode(path.name))
    else:
        size = len(path.name.encode("utf-16-le")) // 2
    return size > limit


# What the id of every account's default chat begins with.
DEFAULT_CHAT = "web-default-"


def default_session_id(user_scope_id: Optional[str]) -> str:
    """The chat a web connection falls back to when it names none: one per account,
    ``web-default-`` plus the name made from its id (`account_names.own_part`: a default chat the
    account has already stays the one)."""
    scope = str(user_scope_id or "").strip()
    if not scope:
        return DEFAULT_CHAT + "default"
    base = default_sessions_dir()

    def files(part: str) -> List[Path]:
        return existing_session_files(base, DEFAULT_CHAT + part, first=True)
    return DEFAULT_CHAT + own_part(scope, lambda part: bool(files(part)),
                                   lambda part: any(chat_is_of(f, scope) for f in files(part)))


def _may_name_new(session_id: str, user_scope_id: Optional[str]) -> bool:
    """May a non-admin start a chat under this id, which has no file yet? Only under an id
    the server hands out to everybody: a minted ``<colour><6 digits>`` (an untouched chat
    may have been swept before its first message), or the caller's own default chat. Any
    other free id is a name in someone's namespace: a channel chat (``telegram_<id>``),
    another account's default chat, the task queue's ``system``, or a variant of an
    existing chat's id. The first message into it would create the file with the caller's
    scope and keep it."""
    return bool(_NEW_SESSION_ID.fullmatch(session_id)) or session_id == default_session_id(user_scope_id)


def _generate_session_id() -> str:
    """
    Generate a human-friendly session ID: <color><6 digits>
    Examples: yellow012345, red654321

    Collisions are unlikely, but we still try a few times against the default storage dir.
    """
    colors = SESSION_COLOURS
    sessions_dir = default_sessions_dir()

    for _ in range(20):
        color = random.choice(colors)
        digits = f"{random.randint(0, 999_999):06d}"
        sid = f"{color}{digits}"
        # Avoid collisions with existing session files
        if not existing_session_files(sessions_dir, sid, first=True):
            return sid

    # Fallback (extremely unlikely)
    return f"{random.choice(colors)}{random.randint(0, 999_999):06d}"


# ═══════════════════════════════════════════════════════════════════════════════
# AN ENTRY OF THE STORE THAT CANNOT BE READ
# ═══════════════════════════════════════════════════════════════════════════════
#
# Every listing of the store walks all of its entries, so one entry that cannot be
# stat'ed or read (a dangling `<id>.json` link, a damaged file, a file the key no
# longer opens) must cost that entry and nothing else: the web connect lists the
# store, and a raise there closed the socket for every account. Such an entry is
# skipped and named once per process; a name deleted between the glob and the stat
# (another connection's delete, the thinking GC) is the normal case and stays quiet.
# The set holds one key per distinct bad entry and error class seen in this process;
# a vanished name is never recorded, and a key is never evicted.
_REPORTED_STORE_SKIPS: set = set()
_REPORTED_STORE_SKIPS_LOCK = threading.Lock()


def _report_skipped_entry(path: Path, exc: BaseException) -> None:
    """Log a store entry a listing skipped: once per entry and error class as a WARNING of
    this module's logger, by file name only (the store sits under the person's home), and
    only at DEBUG when the name itself is gone."""
    import logging
    import os
    from vaf.core.security_events import one_line
    log = logging.getLogger(__name__)
    # Gone means lstat says ENOENT, nothing else: os.path.lexists answers False for ANY
    # OSError, so a store whose entries cannot be inspected (EACCES on a directory that
    # can be read but not searched, an I/O error) would pass as "deleted mid-scan".
    try:
        os.lstat(path)
    except FileNotFoundError:
        log.debug("Session store: entry vanished during a listing: %s", one_line(path.name))
        return
    except OSError:
        pass
    key = (str(path), type(exc).__name__)
    with _REPORTED_STORE_SKIPS_LOCK:
        first = key not in _REPORTED_STORE_SKIPS
        _REPORTED_STORE_SKIPS.add(key)
    # One line and ASCII only. A file name is chosen by whoever wrote it: a newline or
    # an escape sequence in it must not forge a second log line or recolour a terminal
    # (`one_line`, also applied to the detail, which may quote the name). A handler with
    # a narrow encoding (cp1252 consoles) must not fail on it, and backslash escapes keep
    # it recognisable. The detail is the error's own short text (strerror for an
    # OSError, which never carries the path), capped.
    detail = str(getattr(exc, "strerror", None) or exc)[:200]
    args = tuple(one_line(a).encode("ascii", "backslashreplace").decode("ascii") for a in
                 (path.name, type(exc).__name__, detail))
    (log.warning if first else log.debug)(
        "Session store: skipped unreadable entry %s (%s: %s); the file is left as it is, "
        "the other chats are listed", *args)


def _newest_first(paths) -> List[Tuple[float, Path]]:
    """`(st_mtime, path)` for every path that can be stat'ed, newest first. One `stat()` per
    entry, inside the try: an entry that fails it is reported (`_report_skipped_entry`) and
    left out, so one bad entry never fails the whole listing."""
    out: List[Tuple[float, Path]] = []
    for path in paths:
        try:
            out.append((path.stat().st_mtime, path))
        except OSError as exc:
            _report_skipped_entry(path, exc)
    out.sort(key=lambda item: item[0], reverse=True)
    return out


# ═══════════════════════════════════════════════════════════════════════════════
# A TRANSCRIPT THAT CHANGED UNDERNEATH A LIVE AGENT
# ═══════════════════════════════════════════════════════════════════════════════
#
# A background lane - a thinking-mode question and its nudge, an automation
# result, a router-delivered messenger message - appends to a session FILE while
# the agent serving that session may still hold the transcript in memory. For a
# live agent the in-memory history is authoritative (load_session_context returns
# early when it is already on the session), so the file append alone stays
# invisible until the next session switch: the user answers a question the agent
# can see in its own chat file and not in its own context. The lane that appends
# says so here, and load_session_context reads the note and rebuilds from the file.
#
# Process-local by design. Every background lane of the product (the thinking
# and automation threads, the router, the runner's worker threads) runs inside
# the one server process. A second PROCESS on the same store - a terminal
# session next to the running app - keeps the behaviour it always had, which is
# to read the file once when it opens the session.
_TRANSCRIPT_CHANGED: set = set()
_TRANSCRIPT_CHANGED_LOCK = threading.Lock()


def note_transcript_changed(session_id: Optional[str]) -> None:
    """A lane that is not the live turn appended to this session's file."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _TRANSCRIPT_CHANGED_LOCK:
        _TRANSCRIPT_CHANGED.add(sid)


def take_transcript_changed(session_id: Optional[str]) -> bool:
    """Was this session's file appended to behind a live agent? Consumes the note:
    the caller is about to rebuild from the file, so the next question starts clean."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _TRANSCRIPT_CHANGED_LOCK:
        if sid in _TRANSCRIPT_CHANGED:
            _TRANSCRIPT_CHANGED.discard(sid)
            return True
    return False


def is_owned_web_chat(session_id: Optional[str], metadata: Optional[Dict[str, Any]],
                      user_scope_id: Optional[str]) -> bool:
    """Is this stored session a web chat of this account? The one rule a background lane asks
    before it writes into a chat (a thinking question, its reminder and re-ask, an automation's
    handoff), and the one `SessionManager.newest_web_chat` picks by.

    A web chat: its id is not a thinking run's (`thinking_`) or a messenger chat's (a
    `CHAT_SESSION_PREFIXES` prefix; a messenger session built by an outbound message carries no
    `source`, so the id is the only mark it has), its `source` is not "thinking" or a chat
    channel, and it is not hidden from the list. Of this account: the owner rule every
    ownership reader of the harness applies (the web interface's `_session_owner_scope`), a
    chat without an owner is the local admin's and an account of None is the local admin, so
    the admin's legacy chats are the admin's and nobody else's (`is_session_owner`)."""
    sid = str(session_id or "").strip()
    if not sid or sid.startswith(("thinking_",) + CHAT_SESSION_PREFIXES):
        return False
    meta = metadata if isinstance(metadata, dict) else {}
    if meta.get("source") in ("thinking",) + CHAT_CHANNELS or meta.get("hidden_from_list"):
        return False
    return is_session_owner(meta, user_scope_id)


def is_session_owner(metadata: Optional[Dict[str, Any]], user_scope_id: Optional[str]) -> bool:
    """Does this stored session belong to this account? The owner half of `is_owned_web_chat`,
    and the rule the facade checks before it resumes or switches to a chat
    (`vaf.Agent(session=...)`, `Agent.load_session_context`).

    An account of None or blank is the local admin; a session whose owner is missing or blank
    is the local admin's: one from before accounts existed, and one saved by a lane of the
    machine owner's that records no owner (`SessionManager.claim_unscoped` names them; a lane
    that creates a chat for an account names it, `SessionManager.load_or_new`). So such a chat is the
    admin's and nobody else's, and a listing that hands out ids cannot hand another account
    a chat it could then claim. Scopes are compared as text, never parsed
    (`SessionManager.iter_owned_sessions`). The caller's account is stripped (the lanes that
    ask hand over scopes from config and task metadata); a stored owner that is not blank is
    compared EXACTLY, unstripped, as the web's ownership gate (`session_access_allowed`)
    compares it, so an owner written with padding (only a hand-edited or restored file has
    one) is nobody's here as it is there, and the facade cannot open or list a chat the gate
    refuses. False when no account can be named at all (no scope given and none
    configured)."""
    from vaf.core.config import get_local_admin_scope_id
    meta = metadata if isinstance(metadata, dict) else {}
    admin = str(get_local_admin_scope_id() or "").strip()
    account = str(user_scope_id or "").strip() or admin
    owner = str(meta.get("user_scope_id") or "")
    owner = owner if owner.strip() else admin
    return bool(account) and owner == account


# ═══════════════════════════════════════════════════════════════════════════════
# SESSION MANAGER
# ═══════════════════════════════════════════════════════════════════════════════

class SessionManager:
    """Manages session storage and retrieval with runtime state support."""
    
    def __init__(self, storage_dir: str = None, state_registry=None):
        if storage_dir:
            self.storage_dir = Path(storage_dir)
        else:
            self.storage_dir = default_sessions_dir()
        
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._current: Optional[Session] = None
        self.state_registry = state_registry  # Optional StateRegistry for state management
    
    @property
    def current(self) -> Optional[Session]:
        """Get current active session."""
        return self._current
    
    def new(self, name: str = None, model: str = "", project_path: str = "", user_scope_id: str = None) -> Session:
        """Create a new session."""
        metadata = {}
        if user_scope_id:
            metadata["user_scope_id"] = user_scope_id
            
        session = Session(
            name=name or f"Session {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            model=model,
            project_path=project_path,
            metadata=metadata
        )
        self._current = session
        return session

    def load_or_new(
        self,
        session_id: str,
        *,
        user_scope_id: Optional[Any],
        name: Optional[str] = None,
        restore_state: bool = True,
        repoint: bool = True,
    ) -> Session:
        """The stored chat `session_id`, or a new one under that id owned by `user_scope_id`.

        The way a lane opens a chat that may have no file yet (the first message into a
        fresh chat, a tool that writes the chat's side panel, an outbound-first messenger
        chat). A chat with no recorded owner is the machine owner's (`is_session_owner`),
        so a lane that creates one for an account and drops the owner it knows hands that
        chat to the machine owner, and the next `claim_unscoped` makes it permanent. That
        is why `user_scope_id` is keyword-only with no default: every caller states the
        owner, None (or blank) for the machine owner. A blank scope records no owner; any
        other value is stored as `str(user_scope_id)`, unstripped, as `new` and
        `append_background_message` store it, because the ownership gate
        (`session_access_allowed`) compares it exactly.

        Only a missing file creates. Any other load failure (a damaged file, a key that no
        longer opens it, a file of another chat: `SessionIdMismatch`) raises, so a chat that exists but cannot be read is never replaced
        by an empty one. An existing chat is returned as stored: its owner is never added
        or changed here. An id that cannot name a session file raises `InvalidSessionId`.
        A new chat is NOT saved: the caller changes it and saves it. It becomes `_current`
        only with `repoint`, as `load` does; `restore_state` is passed on to `load`.

        NAMED BOUNDARY: engine-internal, not on the facade. Embedders create chats through
        `vaf.Agent.save_session` / `new_session`, which stamp the agent's `user_scope`
        already (`Agent._new_stored_session`); the lanes that open a chat by id are VAF's
        own (the web handler, its document tools, the messenger send tools, the terminal's
        prompt lane), and no embedder lane has needed one.
        `tests/test_chat_creation_names_its_owner.py` scans `vaf/` and refuses a
        `Session(...)` or `Session.from_dict(...)` written outside this module's primitives
        (an allowlisted site aside), a `new` or `load_or_new` without `user_scope_id`, and a
        new or loaded chat given another id; a construction reached through `getattr` or
        `importlib` is outside what it sees (its named boundary)."""
        try:
            return self.load(session_id, restore_state=restore_state, repoint=repoint)
        except FileNotFoundError:
            pass
        session = Session(id=check_session_id(session_id),
                          name=name or f"Session {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        if str(user_scope_id or "").strip():
            session.metadata["user_scope_id"] = str(user_scope_id)
        if repoint:
            self._current = session
        return session

    def append_background_message(
        self,
        session_id: str,
        content: str,
        *,
        role: str = "assistant",
        kind: Optional[str] = None,
        create: bool = False,
        name: Optional[str] = None,
        user_scope_id: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
        only_if: Optional[Callable[[Session], bool]] = None,
    ) -> Optional[Session]:
        """Append ONE message to a stored session from a lane that is NOT the live
        turn on it, and leave the note that lets the live agent notice.

        This is THE way a background lane writes into a chat: a thinking-mode
        question or nudge, an automation result, a message the router delivered
        on the user's messenger. Five sites used to hand-roll load, add_message,
        save - and none of them could tell the agent holding that session in
        memory, so the message the user was answering was in the file and not in
        the agent's context.

        `kind` is the proactive-bubble tag (`Message.kind`: "thinking", "nudge",
        "automation", ...): it drives the Web UI's avatar animation and keeps the
        message out of the preceding turn's actions timeline, and it is persisted
        so a reload still knows. `create=True` builds the session when the store
        has none (a messenger session whose first message is outbound), named
        `name` and stamped with `user_scope_id` so the ownership gates let its
        real owner open it. `metadata` is stored on the message as it is (the Veyllo App
        room keeps its line id and addressee there). `only_if(session)` is asked under the
        session's lock with the session as loaded: when it says no, nothing is appended and
        None is returned, so a check of what the chat holds and the append are one step (the
        room's "this line was not sent again yet"). Returns the saved session, or None when the session
        does not exist and `create` is False - the caller then picks another chat.
        Never touches the state registry: this is a transcript append, not a turn.
        """
        sid = str(session_id or "").strip()
        content = str(content or "")
        if not sid or not content.strip():
            return None
        # LOAD, APPEND AND SAVE AS ONE. Read-modify-write against a whole file, so two
        # lanes appending to the same chat at once lose one of the two lines - measured,
        # not feared. The lock is per session: a global one would serialise every
        # background lane in the process behind whichever chat is slowest to write.
        with _append_lock(sid):
            if create:
                session = self.load_or_new(sid, user_scope_id=user_scope_id, name=name or sid,
                                           restore_state=False, repoint=False)
            else:
                try:
                    session = self.load(sid, restore_state=False, repoint=False)
                except FileNotFoundError:
                    return None
            if only_if is not None and not only_if(session):
                return None
            session.add_message(role=role, content=content, kind=kind,
                                metadata=dict(metadata) if metadata else None)
            self.save(session, sync_state=False)
            note_transcript_changed(sid)
        return session
    
    def save(self, session: Session = None, compress: bool = False, sync_state: bool = True) -> Path:
        """
        Save a session to disk.
        
        Args:
            session: Session to save (defaults to current session)
            compress: Whether to compress with gzip
            sync_state: Whether to capture state from registry before saving
            
        Returns:
            Path to saved session file
        """
        session = session or self._current
        if not session:
            raise ValueError("No session to save")
        # Before anything is written: an id that is not one plain entry would put the
        # file (and the gz branch's temp file) outside the store.
        json_path, gz_path = session_file_paths(self.storage_dir, session.id)
        self._record_folder_rule(session)
        self._record_account_folder(session)

        # Capture state from registry if available
        if sync_state and self.state_registry and self.state_registry.is_enabled():
            try:
                from vaf.core.session_state import StateSnapshot
                snapshot = self.state_registry.capture_snapshot()
                # Preserve non-provider runtime keys (e.g. sidebar_documents, editor_selections)
                # while refreshing provider snapshot fields (timestamp/schema_version/providers).
                existing_runtime = dict(session.runtime_state or {})
                snapshot_runtime = snapshot.to_dict()
                merged_runtime = dict(existing_runtime)
                merged_runtime.update(snapshot_runtime)
                session.runtime_state = merged_runtime
            except Exception as e:
                import logging
                logging.error(f"Failed to capture state before save: {e}")
        
        # Update timestamp
        session.updated_at = datetime.now().isoformat()
        
        filepath = gz_path if compress else json_path
        
        # A credential the person handed over in this chat and the agent stored is replaced
        # wherever the chat carries it - the person's own message, which the runner writes
        # at the end of the turn, included (vaf/core/forget_secrets.py).
        from vaf.core import forget_secrets
        _forgotten = forget_secrets.session_env(session.id)
        _scrubbed = False
        if _forgotten:
            for _m in session.messages:
                for _field in ("content", "tool_calls", "tool_results", "metadata"):
                    _old = getattr(_m, _field, None)
                    if _old is not None and forget_secrets.contains(_old, _forgotten):
                        setattr(_m, _field, forget_secrets.scrub_obj(_old, _forgotten))
                        _scrubbed = True
            if session.runtime_state and forget_secrets.contains(session.runtime_state, _forgotten):
                session.runtime_state = forget_secrets.scrub_obj(session.runtime_state, _forgotten)
                _scrubbed = True

        # Serialize
        data = json.dumps(session.to_dict(), indent=2, ensure_ascii=False)
        if _forgotten:
            _plain = data
            data = forget_secrets.scrub_text(data, _forgotten)
            _scrubbed = _scrubbed or data != _plain
        # Strip lone Unicode surrogates (e.g. from PDF emoji extracted by PyPDF2).
        # json.dumps(ensure_ascii=False) produces them as literal surrogate codepoints
        # which UTF-8 cannot encode, causing UnicodeEncodeError on file write.
        data = data.encode("utf-8", errors="replace").decode("utf-8")

        if compress:
            # Legacy shape, kept only because a pre-existing .gz keeps its extension
            # on rewrite (claim_unscoped). Nothing produces new ones.
            tmp_filepath = self.storage_dir / f".{session.id}.tmp"
            try:
                with gzip.open(tmp_filepath, 'wt', encoding='utf-8') as f:
                    f.write(data)
                tmp_filepath.replace(filepath)  # atomic rename on POSIX
            except Exception:
                try:
                    tmp_filepath.unlink()
                except Exception:
                    pass
                raise
            return filepath

        # A chat is the most personal thing VAF stores. Encrypted at rest (unless
        # file_encryption_enabled is off), written atomically, owner-only.
        from vaf.core import data_files
        data_files.write_bytes_atomic(filepath, data.encode("utf-8"))
        if _scrubbed:
            forget_secrets.transcript_scrubbed(session.id)
        return filepath

    def _record_folder_rule(self, session: Session) -> None:
        """Note in the FIRST file of a chat whose folder is not simply called like it that the
        folder has its new name (`chat_folder_name`). A chat stored before that note existed
        never gets it, and one that has it keeps it, whichever copy of the chat is saved."""
        if is_chat_folder_name(session.id) or session.id.startswith(_THINKING):
            return
        if (session.metadata or {}).get(_FOLDER_RULE) == 2:
            return
        try:
            stored = existing_session_files(self.storage_dir, session.id, first=True)
            new = (not stored or (self._read_session_file(stored[0]).get("metadata") or {})
                   .get(_FOLDER_RULE) == 2)
        except FileNotFoundError:
            new = True                          # removed since it was listed
        except Exception:                                                 # noqa: BLE001
            return
        if new:
            session.metadata = {**(session.metadata or {}), _FOLDER_RULE: 2}

    def _record_account_folder(self, session: Session) -> None:
        """Note in the FIRST file that names a chat's account when that account did not have the
        short folder name then (`account_names.mark_for_a_new_chat`), so the chat is no evidence
        later of whose that folder is. Only the stored record and this function say so, never
        what a caller put into the metadata."""
        metadata = session.metadata or {}
        scope = str(metadata.get("user_scope_id") or "").strip()
        mark = mark_for_a_new_chat(scope) if scope else ""
        if not mark and ACCOUNT_MARK not in metadata:
            return
        try:
            stored = existing_session_files(self.storage_dir, session.id, first=True)
            before = (self._read_session_file(stored[0]).get("metadata") or {}) if stored else {}
        except FileNotFoundError:
            before = {}                         # removed since it was listed
        except Exception:                                                 # noqa: BLE001
            return
        if before.get("user_scope_id"):
            mark = before.get(ACCOUNT_MARK)
        session.metadata = {**{k: v for k, v in metadata.items() if k != ACCOUNT_MARK},
                            **({ACCOUNT_MARK: mark} if mark else {})}

    def _read_session_file(self, filepath: Path) -> Dict[str, Any]:
        """Parse one session file, encrypted or not, gz or not.

        THE read seam. Every caller that used to open these files itself goes
        through here, so "is it encrypted" is answered in exactly one place and
        a plaintext file from before the change still loads. So is "is it the chat
        its name says": anything else raises `SessionIdMismatch`.
        """
        if filepath.suffix == '.gz':
            with gzip.open(filepath, 'rt', encoding='utf-8') as f:
                data = json.load(f)
        else:
            from vaf.core import data_files
            data = json.loads(data_files.read_bytes(filepath).decode("utf-8"))
        if isinstance(data, dict):
            _check_names_its_chat(filepath, data.get("id"))
        return data
    
    def load(self, session_id: str, restore_state: bool = True,
             repoint: bool = True) -> Session:
        """
        Load a session by ID.

        Args:
            session_id: ID of session to load
            restore_state: Whether to restore state to registry after loading
            repoint: Whether the loaded session becomes `_current`. Pass False
                     to READ another session (rename, an exit-time name check)
                     without changing what "current" means.

        Returns:
            Loaded Session instance

        Raises `FileNotFoundError` for a missing chat and `SessionIdMismatch` when the file
        holds another chat than the one asked for, a missing id included.
        """
        try:
            found = existing_session_files(self.storage_dir, session_id, first=True)
        except InvalidSessionId:
            # No such session can exist, and nothing outside the store is looked at.
            raise FileNotFoundError(f"Session not found: {session_id!r}") from None
        if not found:
            raise FileNotFoundError(f"Session not found: {session_id}")
        # The plain file first, then the legacy compressed one.
        try:
            data = self._read_session_file(found[0])
            # Exactly, not only by the file's name: a file system that ignores case opens the
            # same file for an id in other capitals.
            if isinstance(data, dict) and data.get("id") != session_id:
                raise SessionIdMismatch(
                    f"the file for {session_id!r} holds the chat {data.get('id')!r}")
        except SessionIdMismatch as exc:
            _report_skipped_entry(found[0], exc)
            raise

        session = Session.from_dict(data)
        if repoint:
            self._current = session

        # Restore state to registry if available
        if restore_state and self.state_registry and self.state_registry.is_enabled():
            try:
                from vaf.core.session_state import StateSnapshot
                if session.runtime_state:
                    snapshot = StateSnapshot.from_dict(session.runtime_state)
                    self.state_registry.restore_snapshot(snapshot)
            except Exception as e:
                import logging
                logging.error(f"Failed to restore state after load: {e}")

        return session
    
    def list(self, limit: int = 50, user_scope_id: str = None,
             where: Optional[Callable[[str, Dict[str, Any]], bool]] = None) -> List[Dict]:
        """
        List all sessions, optionally filtered by user_scope_id.
        
        Args:
            limit: Maximum sessions to return
            user_scope_id: Optional ID to filter by. If provided, returns:
                          1. Sessions matching this user_scope_id
                          2. Sessions without any user_scope_id (legacy/local admin)
            where: Optional predicate `where(session_id, metadata)`. A row it refuses is
                   skipped BEFORE it counts toward `limit`, so newer rows of another kind
                   cannot hide an older match.
        """
        sessions = []
        
        # Normalize user_scope_id for comparison
        target_scope = str(user_scope_id).strip() if user_scope_id else None
        
        for _mtime, filepath in _newest_first(self.storage_dir.glob("*.json*")):
            if len(sessions) >= limit:
                break
                
            try:
                data = self._read_session_file(filepath)

                meta = data.get("metadata") or {}
                if meta.get("hidden_from_list"):
                    continue  # Hide from list (e.g. thinking session "removed" by user); GC can delete later
                
                # Filter by user_scope_id if provided
                if target_scope:
                    session_scope = meta.get("user_scope_id")
                    # Show if: matches OR session has no scope (legacy)
                    if session_scope and str(session_scope).strip() != target_scope:
                        continue
                if where is not None and not where(str(data.get("id") or ""), meta):
                    continue
                
                sessions.append({
                    "id": data.get("id"),
                    "name": data.get("name"),
                    "created_at": data.get("created_at"),
                    "updated_at": data.get("updated_at"),
                    "model": data.get("model"),
                    "message_count": len(data.get("messages", [])),
                    "summary": Session.from_dict(data).summary(),
                    "metadata": meta,
                })
            except Exception as exc:
                _report_skipped_entry(filepath, exc)
                continue
        
        return sessions

    def list_conversations(self, user_scope_id: Optional[str] = None,
                           limit: int = 50) -> List[Dict]:
        """The account's conversations, newest first: `list()`'s rows of the web chats this
        account owns (`is_owned_web_chat`). The one listing behind every surface that shows
        "my chats": the web sidebar and the terminal panel (`list_ui`), `vaf run`'s and
        `vaf chat`'s session lists and the facade (`vaf.list_sessions`).

        No messenger chat (its dashboard owns it), no thinking run, nothing hidden, and no
        other account's chat. A chat without an owner is the machine owner's
        (`is_session_owner`), so another account neither sees it nor could open it. None is
        the machine owner, never every account. The rule is asked inside `list()`, before a
        row counts toward `limit`, so newer rows of another kind cannot push the account's
        own chats off the list. `[]` for `limit <= 0` or when no account can be named.
        """
        from vaf.core.config import get_local_admin_scope_id
        account = (str(user_scope_id or "").strip()
                   or str(get_local_admin_scope_id() or "").strip())
        if not account or limit <= 0:
            return []
        # No `user_scope_id` for `list()`: its own scope filter reads an owner of spaces as
        # another account, where the owner rule reads it as a missing owner. The owner rule
        # is the one filter here.
        return self.list(limit=limit,
                         where=lambda sid, meta: is_owned_web_chat(sid, meta, account))

    def newest_web_chat(self, user_scope_id: Optional[str]) -> Optional[str]:
        """The id of the newest web chat the account owns (`is_owned_web_chat`), or None.

        A background lane writes here when nobody chose a chat for its message: an
        automation's result, a thinking question, a handoff. So the message never lands in
        another account's chat. `list()` alone would not do: it shows the admin's ownerless
        legacy chats to every account, and its listing for None is every account's chats.
        `list_conversations` asks the owner rule before a row counts, so any number of newer
        thinking, messenger or foreign rows cannot hide the account's own chat."""
        rows = self.list_conversations(user_scope_id, limit=1)
        return rows[0].get("id") if rows else None

    def owns_web_chat(self, session_id: Optional[str], user_scope_id: Optional[str]) -> bool:
        """Is `session_id` a stored web chat of this account (`is_owned_web_chat`)? False for a
        chat that does not exist or cannot be read. A background lane asks this before it
        reuses a chat id it was handed or stored earlier."""
        if not str(session_id or "").strip():
            return False
        try:
            session = self.load(str(session_id).strip(), restore_state=False, repoint=False)
            return is_owned_web_chat(session.id, session.metadata, user_scope_id)
        except Exception:
            return False

    def hide(self, session_id: str) -> bool:
        """Mark session as hidden from list (e.g. thinking session). Does not
        delete; the age-based thinking sweep in `garbage_collector.py` removes
        it later - NOT the husk cleanup, which keeps anything the agent wrote."""
        try:
            session = self.load(session_id)
            if not session.metadata:
                session.metadata = {}
            session.metadata["hidden_from_list"] = True
            self.save(session, sync_state=False)
            return True
        except FileNotFoundError:
            return False

    def archive_dir(self, user_scope_id: str = None) -> Path:
        """Where one account's archived chats live: ``<sessions>/archive/<scope>``.

        Keyed by scope AND holding files that carry their own ``user_scope_id``,
        so isolation does not depend on the directory alone - a file moved by
        hand into the wrong folder still names its owner, the way every other
        per-user store here works.
        """
        from vaf.core.cost import _scope_key  # canonical scope -> folder name

        return self.storage_dir / "archive" / _scope_key(user_scope_id)

    def _owner_archive_dir(self, owner) -> Optional[Path]:
        """`archive_dir` for an owner read from a FILE, or None when the text cannot name a
        folder. No owner is the machine owner (`is_session_owner`)."""
        folder = self.archive_dir(str(owner or ""))
        try:
            safe_entry_name(folder.name)
        except PathEscape:
            return None
        return folder if folder.parent == self.storage_dir / "archive" else None

    def archive(self, session_id: str, user_scope_id: str = None, *, wait: float = 2) -> bool:
        """Keep a chat out of the sidebar but available to the agent's memory.

        Deliberately a MOVE of the session file, not a new export format: the
        file is already the whole conversation, already encrypted at rest, and
        already carries the owner in its metadata. Anything that can read a
        session can read an archived one - which is the point, since the memory
        lane is meant to retrieve from these later. A second format would have
        to be taught to every reader and would drift from the first one.

        The caller checks ownership (the web layer does this before delete
        too). The chat lands in the archive of the owner its record names: an
        administrator may archive somebody else's chat, and filed under the
        administrator neither of the two would see it again. `user_scope_id`
        decides only for a record that cannot be read. An older chat of the same id that lies
        there stays, under a new id. Raises `ChatNotRemoved` like `delete`.
        """
        try:
            check_session_id(session_id)
        except InvalidSessionId:
            return False
        from vaf.core import deleted_chats
        moved = False
        try:
            with _not_while_saving(session_id, wait), \
                    self._leaving_the_list(session_id, turns_under_way(session_id), wait):
                paths = existing_session_files(self.storage_dir, session_id)
                owner = _record_owner(self, paths)
                target_dir = (None if owner is None else self._owner_archive_dir(owner)) \
                    or self.archive_dir(user_scope_id)
                if paths:
                    _make_private_dir(target_dir)
                    deleted_chats.give_way(self, target_dir, session_id)
                for src in paths:
                    src.replace(target_dir / src.name)
                    moved = True
                if moved:
                    deleted_chats.note(session_id)      # a turn still writing does not store it again
        except ChatNotRemoved:
            raise
        except Exception:
            import logging
            logging.getLogger(__name__).warning(
                "Could not archive session %s", session_id, exc_info=True)
            return False
        return moved

    def restore_archived(self, session_id: str, user_scope_id: str = None) -> Optional[str]:
        """One of this account's archived chats back into the list: its id there, a new one when
        another chat has it, or None without such a chat (`deleted_chats.restore_archived`)."""
        from vaf.core import deleted_chats
        return deleted_chats.restore_archived(self, session_id, user_scope_id)

    def list_deleted(self, user_scope_id: str = None) -> List[Dict]:
        """This account's deleted chats that can still be brought back, newest first. Never
        another's, whoever asks (`vaf/core/deleted_chats.py`)."""
        from vaf.core import deleted_chats
        return deleted_chats.list_deleted(self, user_scope_id)

    def restore_deleted(self, entry: str, user_scope_id: str = None) -> Optional[str]:
        """Bring back the deleted chat `list_deleted` calls `entry`; its id, or None without one."""
        from vaf.core import deleted_chats
        return deleted_chats.restore_deleted(self, entry, user_scope_id)

    def delete_deleted(self, entry: Optional[str], user_scope_id: str = None) -> int:
        """Remove one of this account's deleted chats for good, or with None all; how many."""
        from vaf.core import deleted_chats
        return deleted_chats.delete_deleted(self, entry, user_scope_id)

    def deleted_after(self, session_id: str, when) -> bool:
        """Whether the chat was deleted or archived after `when`: a turn that began before does
        not store it again (`deleted_chats.deleted_after`)."""
        from vaf.core import deleted_chats
        return deleted_chats.deleted_after(self, session_id, when)

    def list_archived(self, user_scope_id: str = None, limit: int = 200) -> List[Dict]:
        """This account's archived chats, newest first. Never another's.

        Reads only inside that account's archive directory and re-checks the
        owner recorded IN each file, so a stray file cannot leak by sitting in
        the wrong folder.
        """
        from vaf.core.cost import _scope_key

        rows: List[Dict] = []
        base = self.archive_dir(user_scope_id)
        if not base.is_dir():
            return rows
        want = _scope_key(user_scope_id)
        for path in base.glob("*.json*"):
            try:
                data = self._read_session_file(path)
            except Exception:
                continue
            meta = data.get("metadata") or {}
            if _scope_key(meta.get("user_scope_id")) != want:
                continue
            msgs = data.get("messages") or []
            rows.append({
                "id": data.get("id") or path.stem,
                "name": data.get("name") or path.stem,
                "updated_at": data.get("updated_at") or "",
                "message_count": len(msgs),
            })
        rows.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
        return rows[:limit]

    def search_archived(self, query: str, user_scope_id: str = None,
                        limit: int = 100) -> List[Dict]:
        """Find a phrase across ALL of this account's archived chats.

        Server-side because the browser only ever holds the chat it has open: a
        search that needed the reader to open the right chat first is not a
        search, it is a confirmation.

        MATCHING IS THE CROSS CHAT HINT LANE'S, not a second one - the same
        `query_terms` / `_match_text` / `_excerpt` the agent uses when it looks
        into other chats. So this finds `Reisekosten` inside
        `Reisekostenabrechnung`, and `Pruefung` where the text says `Prüfung`,
        exactly as the agent does; two matchers would have meant a phrase the
        agent can find and the user cannot, in the same archive.

        What is deliberately NOT taken from that lane is its selection rules
        (`cross_chat_hint_min_terms`, `min_score`, the corpus filler filter).
        Those decide which chats are worth spending prompt space on; a search
        box has to show what it found, including a single common word.

        Each hit names its chat, the message INDEX inside it and the matching
        line, so the viewer can open that chat at that message.
        """
        from vaf.core.cost import _scope_key
        from vaf.core.cross_chat import _excerpt, _match_text, query_terms

        terms = query_terms(str(query or ""))
        hits: List[Dict] = []
        if not terms:
            return hits
        base = self.archive_dir(user_scope_id)
        if not base.is_dir():
            return hits
        want = _scope_key(user_scope_id)
        for path in sorted(base.glob("*.json*")):
            try:
                data = self._read_session_file(path)
            except Exception:
                continue
            meta = data.get("metadata") or {}
            if _scope_key(meta.get("user_scope_id")) != want:
                continue
            name = str(data.get("name") or path.stem)
            chat_id = str(data.get("id") or path.stem)
            if _match_text(terms, name):
                hits.append({"chat_id": chat_id, "name": name, "index": -1, "line": name})
            for i, msg in enumerate(data.get("messages") or []):
                if msg.get("role") not in ("user", "assistant"):
                    continue
                content = str(msg.get("content") or "")
                matched = _match_text(terms, content)
                if not matched:
                    continue
                hits.append({
                    "chat_id": chat_id,
                    "name": name,
                    "index": i,
                    "line": _excerpt(content, sorted(matched)) or content[:160],
                    # The words AS THEY APPEAR in the text, not the folded query
                    # terms. The viewer highlights these literally, and it has to:
                    # a reader who typed "Pruefung" gets a hit on "Prüfung", and
                    # highlighting what they typed would mark nothing at all -
                    # leaving them to guess what the search actually matched.
                    "words": _matched_words(terms, content),
                    # The exact character range the agent would be handed for
                    # this hit. The viewer marks THIS, so what is highlighted in
                    # the chat is the passage the model sees - not a guess at it.
                    "span": _passage_span(terms, content),
                })
                if len(hits) >= limit:
                    return hits
        return hits

    def delete_archived(self, session_id: str, user_scope_id: str = None, *,
                        for_good: bool = False) -> bool:
        """Delete an archived chat. Returns True when there was one.

        It leaves the archive view, and with it the memory lane, because
        `iter_owned_sessions` reads the archive - so the agent stops being able
        to recall it. Like a chat deleted from the list it can be brought back
        for a while (`delete`), and with `for_good` it cannot.

        The owner is re-read from INSIDE the file before moving it, not trusted
        from the path: `list_archived` refuses to show a stray file that carries
        another account's scope, and a deleter that skipped the same check would
        let a caller remove what it is not allowed to see.
        """
        from vaf.core import deleted_chats
        from vaf.core.cost import _scope_key

        want = _scope_key(user_scope_id)
        mine, owner = [], None
        try:
            with deleted_chats.moving(self):
                for path in existing_session_files(self.archive_dir(user_scope_id), session_id):
                    data = self._read_session_file(path)
                    if _scope_key((data.get("metadata") or {}).get("user_scope_id")) == want:
                        mine.append(path)
                        owner = _owner_in(data)
                if not mine:
                    return False
                finish = self._put_away(session_id, mine, owner, for_good, from_archive=True)
        except InvalidSessionId:
            return False
        except ChatNotRemoved:
            raise
        except Exception:
            import logging
            logging.getLogger(__name__).warning(
                "Could not delete archived session %s", session_id, exc_info=True)
            return False
        _discard_waiting_drafts(session_id, owner, time.time())
        if finish:
            finish()
        return True

    def _put_away(self, session_id: str, paths: List[Path], owner: Optional[str],
                  for_good: bool, from_archive: bool = False) -> Optional[Callable[[], None]]:
        """Move a chat's files to its owner's deleted chats. With `for_good`, or when the
        installation keeps none, the answer is the function that removes what belongs to the chat
        and then the chat; it opens the memory database, and the clean-up calls it when nobody
        does. A setting that cannot be read keeps the chat. The caller holds the lock of the
        deleted chats (`deleted_chats.moving`)."""
        from vaf.core import deleted_chats
        gone = for_good or deleted_chats.keep_days(self) == 0
        entry = deleted_chats.put_away(self, paths, owner, for_good=gone, from_archive=from_archive)
        unread = owner is None and not gone
        deleted_chats.note(session_id, None if gone or unread else entry.at, unread=unread,
                           from_list=not from_archive)
        return partial(deleted_chats.finish, self, [entry]) if gone else None

    def has_waiting_drafts(self, session_id: str) -> bool:
        """Whether a message this chat wrote still waits for the person or is on its way. A
        cleanup nobody asked for keeps such a chat: discarding a draft cannot be undone. A store
        that cannot be read may hold one, so that counts as yes."""
        owner = _record_owner(self, existing_session_files(self.storage_dir, session_id))
        if owner is None:
            return False
        from vaf.core.config import resolve_caller_username
        from vaf.core.outbound_hold import open_chat_drafts
        try:
            return bool(open_chat_drafts(resolve_caller_username(None, owner, allow_lookup=True),
                                         owner, session_id))
        except Exception:
            import logging
            logging.getLogger(__name__).warning(
                "Could not read the drafts of session %s; it is kept", session_id, exc_info=True)
            return True

    def delete(self, session_id: str,
               later: Optional[Callable[[Callable[[], None]], Any]] = None, *,
               for_good: bool = False, wait: float = 2) -> bool:
        """Delete a session: it leaves the list, and its person can bring it back for as long as
        the installation keeps deleted chats (`vaf/core/deleted_chats.py`; how long is
        `deleted_chats.recoverable_until`). Gone at once with `for_good`, when the installation
        keeps none, and for a chat nobody put anything into (`is_untouched`). So a clean-up of
        empty chats passes nothing: one that was filled in the meantime can be brought back. A
        chat with a turn under way is never such a one, also before its first turn is stored: what
        the person wrote is stored now and goes with the chat.

        Raises `ChatNotRemoved`, with nothing changed, when the chat or the deleted chats are in
        use, each for longer than `wait` seconds, or the disk refuses.

        Also removes the session's workspace folder (VAF_Projects/<uid8>/<sid>/)
        if it exists but is EMPTY (no visible files/folders - e.g. the WebUI
        eagerly created it when the chat was opened and nothing was ever
        saved into it, or a workflow's own scratch-file cleanup left an empty
        shell behind). A workspace holding real content is never touched -
        only the session record is removed and the files stay on disk; the
        chat's title is saved into the workspace label first so the surviving
        folder keeps a human name in the Data Explorer instead of falling
        back to the raw session-id folder name.

        What the chat wrote and still waits for the person's word is discarded with it
        (`outbound_hold.discard_chat_drafts`). `archive` keeps those drafts. That step opens the
        message and the mail store, and the end of a chat that goes for good opens the memory
        database; ``later`` receives each as a function to call instead, for a
        caller on an event loop, which then removes the record without giving up the loop.
        """
        try:
            check_session_id(session_id)
        except InvalidSessionId:
            # Before the workspace steps: they derive a folder from the id by dropping
            # characters, so "../escape" would reach the workspace of a chat named "escape".
            return False
        from vaf.core import deleted_chats
        deleted = False

        with _not_while_saving(session_id, wait):
            turns = turns_under_way(session_id)
            paths = existing_session_files(self.storage_dir, session_id)
            owner, untouched = self._owner_and_untouched(paths)
            steps = []
            empty = untouched and not turns
            with (self._leaving_the_list(session_id, turns, wait) if turns or (paths and not empty)
                  else contextlib.nullcontext()):
                _cleanup_empty_session_workspace(session_id)
                _preserve_workspace_title(self, session_id)
                if empty:
                    for filepath in paths:
                        filepath.unlink()
                    deleted_chats.note(session_id)
                    deleted = True
                elif moving := existing_session_files(self.storage_dir, session_id):
                    if not paths:                       # its first turn: stored just now
                        owner = _record_owner(self, moving)
                    steps.append(self._put_away(session_id, moving, owner, for_good))
                    deleted = True
            steps.insert(0, partial(_discard_waiting_drafts, session_id, owner, time.time()))
        for step in steps if deleted else ():
            if step is not None:
                later(step) if later else step()

        if self._current and self._current.id == session_id:
            self._current = None

        return deleted
    
    @contextlib.contextmanager
    def _leaving_the_list(self, session_id: str, turns: List[Any], wait: float) -> Iterator[None]:
        """While a chat is moved away, under the lock of the deleted chats; the caller holds the
        chat's own. What the person wrote in these `turns`, which no turn has stored yet, is stored
        first and goes with the chat (`_keep_what_was_asked`). When the chat cannot go it is as
        before, and the turns store their own exchange. Raises `ChatNotRemoved`."""
        from vaf.core import deleted_chats
        from vaf.core.secure_store import read_past_a_writer
        with deleted_chats.moving(self, wait):
            was = {path: (read_past_a_writer(path), path.stat())
                   for path in existing_session_files(self.storage_dir, session_id)} if turns else {}
            if turns:
                self._keep_what_was_asked(session_id, turns)
            try:
                yield
            except Exception:
                if turns:
                    self._as_it_was(session_id, was)
                raise

    def _as_it_was(self, session_id: str, was: Dict[Path, Tuple[bytes, Any]]) -> None:
        from vaf.core.at_rest_migration import _keep_mtime
        from vaf.core.secure_store import atomic_write_bytes
        try:
            for path in existing_session_files(self.storage_dir, session_id):
                if path in was:
                    atomic_write_bytes(path, was[path][0])
                    _keep_mtime(path, was[path][1])
                else:
                    path.unlink()
        except OSError:
            import logging
            logging.getLogger(__name__).warning(
                "Session %s keeps what was asked just now, and its turn stores it again", session_id, exc_info=True)

    def _keep_what_was_asked(self, session_id: str, turns: List[Any]) -> None:
        """Store the messages of these turns, with what came with them, in the chat, also when it
        has no file so far; only those of the chat's owner, because another account can have a turn
        under an id without a file. Without the words only the exchange that ran is missing, so a
        failure is logged and the chat goes as it is."""
        from vaf.core.headless_runner import new_session_for_task, question_kind, question_metadata
        from vaf.core.task_queue import wake_kind
        words = [t for t in turns if str(t.input_text or "").strip() or (t.metadata or {}).get("images")]
        words = [t for t in words if wake_kind(t.metadata) is None
                 and not (t.metadata or {}).get("app_agent_ask")]
        if not words:
            return
        try:
            stored = existing_session_files(self.storage_dir, session_id, first=True)
            session = (Session.from_dict(self._read_session_file(stored[0])) if stored
                       else new_session_for_task(words[0]))
            owner = _owner_in({"metadata": session.metadata})
            there = {(getattr(m, "metadata", None) or {}).get(TURN_ID_KEY) for m in session.messages}
            new = [t for t in words if str(t.turn_id) not in there
                   and _owner_in({"metadata": t.metadata}) == owner]
            for task in new:
                session.add_message("user", str(task.input_text or "").strip(),
                                    metadata=question_metadata(task), kind=question_kind(task))
            if new:
                self.save(session, sync_state=False)
        except Exception:
            import logging
            logging.getLogger(__name__).warning(
                "What was just asked in session %s could not be stored with it", session_id, exc_info=True)

    def _owner_and_untouched(self, paths: List[Path]) -> Tuple[Optional[str], bool]:
        """Whose the chat is and whether nobody put anything into it; (None, False) for a record
        that cannot be read, which is never an empty one."""
        if not paths:
            return None, False
        try:
            data = self._read_session_file(paths[0])
            return _owner_in(data), is_untouched(Session.from_dict(data))
        except Exception:
            return None, False

    def rename(self, session_id: str, new_name: str) -> bool:
        """Rename a session ON DISK, and nothing else.

        Deliberately free of load()'s side effects: `restore_state=False` /
        `sync_state=False` keep the renamed session's runtime_state out of
        the live registry (and the live snapshot out of a foreign session
        file), and the manager's `_current` pointer is preserved - renaming
        a session from a list must not change what "current" means. A
        manager without a registry was safe here by accident; one WITH a
        registry (the terminal app binds it) was not.

        The caller that renames its OWN live session updates its in-memory
        object itself - this method's contract is the file.
        """
        try:
            session = self.load(session_id, restore_state=False, repoint=False)
            session.name = new_name
            self.save(session, sync_state=False)
            return True
        except FileNotFoundError:
            return False

    def list_ui(self, limit: int = 50, user_scope_id: str = None) -> List[Dict]:
        """The session list a CHAT SURFACE shows - one rule for every surface.

        The account's rooms, then its conversations (`list_conversations`: no channel
        chats, whose dashboards own them, no thinking runs, no other account's chats, and a
        chat without an owner only for the machine owner, the same rule the open gate
        applies). The web sidebar and the terminal app's panel both consume THIS, so what a
        session list shows cannot diverge between surfaces again. None is the machine
        owner, never every account.
        """
        from vaf.core.config import get_local_admin_scope_id
        account = (str(user_scope_id or "").strip()
                   or str(get_local_admin_scope_id() or "").strip())
        out = self.list_conversations(account, limit)
        # Agent rooms come FIRST, and the rule lives here rather than in each surface,
        # because this function's whole reason for existing is that a session list must
        # not diverge between the sidebar and the terminal panel again.
        #
        # A room is NOT a session and must never be loaded as one: Session.save rewrites
        # the entire message list, which with N writers reproduces exactly the lost
        # update the room store is built to avoid. That is why the rows carry
        # kind="room" and no session id a loader would accept - a surface that treats
        # one as a session is a bug, and tests/test_room_rows_are_not_sessions.py says
        # so out loud.
        #
        # The Veyllo App room comes first of all, while the account has a paired device
        # (vaf/core/app_link/room.py). Its record is the app chat and the app agent's
        # request session, both kept off this list by their channel prefix, so the
        # conversation never shows twice; its id names no session either.
        #
        # NAMED BOUNDARY: two hard-wired row sources (rooms, the Veyllo App room) and no
        # registry of pinned rows. Two sources are not N copies of one thing; a registry
        # becomes the fix when a third kind of row asks for the top of this list.
        return _app_room_rows(account or None) + _room_rows(account or None) + out

    def claim_unscoped(self, user_scope_id: str) -> int:
        """Stamp every session WITHOUT an owner scope as `user_scope_id`'s.

        A data repair, not an isolation fix. Under the owner rule
        (`is_session_owner`) a chat without an owner is the machine owner's,
        so the chat lists (`list_ui`, `list_conversations`) give it to the
        machine owner alone and the open gate (`session_access_allowed`)
        admits no non-admin account to it, before the claim as after it. What
        the claim changes: the strict readers (`iter_owned_sessions`,
        `list_owned`, the Cross Chat Hint) see such a chat only once it
        carries an owner, and the raw `list(user_scope_id=...)` stops showing
        it to every account. The sidebar did show these chats to every
        account while `list_ui` was built on that raw rule; it no longer is.

        They are not only from before scope stamping. The lanes that still save
        them on purpose all act for the machine owner: `vaf run`'s prompt lane
        (`tui_mode` "modern": the terminal's own chat), `vaf prompt
        --save-session`, `vaf chat`, a `vaf.Agent` built without `user_scope`,
        the result chat of an automation task without an account
        (`vaf/core/automation.py`) and `append_background_message` with
        `create=True` and no scope. Every lane
        that writes a chat for an account names that account when it creates the
        file (`load_or_new`, `new`): the web's first message into a fresh chat
        that carries side context, the document tools (`document_viewer`,
        `cloud_storage` `show_in_viewer`), the messenger send tools, the router's
        outbound-first channel chats and the runner's task chats, which carry the
        task's owner. The web's report preview
        creates no chat at all (`_open_report_in_viewer`). So a claim takes the
        machine owner's chats and no other account's.
        `tests/test_chat_creation_names_its_owner.py` refuses a new site in `vaf/`
        that builds a chat by name (`Session(...)`, `Session.from_dict(...)`) or
        calls `new` or `load_or_new` without naming the owner. The full-screen app
        stamps its owner when it creates a chat; the web's chats that start
        without side context get theirs from the runner, which writes one only
        into a chat that has none. The terminal app's boot and the web start call
        this, so such a chat stays without an owner until the next one.

        The machine owner's chats under an EARLIER owner scope are claimed in the
        same pass, exactly the scopes `config.claimable_owner_scopes` answers: the
        placeholder from before the first admin account, which an account created
        later did not have, and a scope the owner had before the accounts were
        lost. Such chats were gone from the owner's list, never deleted. The
        archived and the deleted ones come along, and one of them that lies in
        another folder than its owner's moves to its owner's.

        Idempotent, cheap when there is nothing to claim. Reads and writes
        without touching `_current` or the state registry, changes nothing but the
        owner, and keeps the time that orders the list.
        """
        scope = str(user_scope_id or "").strip()
        if not scope:
            return 0
        from vaf.core.config import Config, claimable_owner_scopes
        from vaf.core.secure_store import machine_lock
        if Config.stored_or_none() is None:
            import logging
            logging.getLogger(__name__).warning(
                "The settings cannot be read, so nobody can say who the machine owner is; the "
                "chats keep their owner until the next start")
            return 0
        # The web server and a terminal can start together. The locks on the chats hold inside one
        # process only: one process moved an archived chat while the other wrote it back.
        with machine_lock(Config.APP_DIR / "owner_claim.lock") as held:
            if not held:
                return 0
            with CHAT_REWRITE_LOCK:
                return self._claim_unscoped(scope, claimable_owner_scopes(scope))

    def _claim_unscoped(self, scope: str, former) -> int:
        """`former` are the earlier owner scopes, compared exactly. A chat's folder is not moved,
        because its messages hold absolute paths into it; `former_account_folder` finds it."""
        claimed = set()
        for path in sorted(self.storage_dir.glob("*.json*")):
            if self._claim_file(path, scope, former, ownerless=True):
                claimed.add(path.name.split(".json")[0])
        # An archived chat without an owner is the machine owner's as it stands. Links are left
        # out: one to the live chats took them for archived ones and moved them away.
        from vaf.core.path_jail import walk_without_links
        archive = self.storage_dir / "archive"
        for path in [archive / rel for rel, folder in walk_without_links(archive)
                     if not folder and rel.count("/") == 1 and ".json" in rel.rpartition("/")[2]]:
            if self._claim_file(path, scope, former, ownerless=False):
                claimed.add(path.name.split(".json")[0])
            self._archive_with_its_owner(path)
        from vaf.core import deleted_chats
        return len(claimed) + deleted_chats.claim(self, partial(
            self._claim_file, scope=scope, former=former, ownerless=False))

    def _claim_file(self, path: Path, scope: str, former, *, ownerless: bool) -> bool:
        """Whether `path` got `scope` as its owner: only the owner field changes, in one atomic
        write, so a stop in the middle leaves every chat whole. A file that cannot be read or
        written stays as it is and is named in the log."""
        import logging
        from vaf.core import data_files
        from vaf.core.at_rest_migration import _keep_mtime
        from vaf.core.secure_store import atomic_write_bytes

        def record() -> Optional[Dict[str, Any]]:
            data = self._read_session_file(path)
            meta = data.get("metadata") or {}
            owner = meta.get("user_scope_id")
            if owner in former or (ownerless and not str(owner or "").strip()):
                return {**data, "metadata": {**meta, "user_scope_id": scope}}
            return None

        try:
            if record() is None:
                return False
            # Read again under the lock the background lanes append under, and written only over
            # the file that was read: a lane that takes no lock (or another process) may have
            # saved a turn in between, and its messages matter more than the owner.
            with _append_lock(path.name.split(".json")[0]):
                for _attempt in range(3):
                    before = path.stat()
                    data = record()
                    if data is None:
                        return False
                    # The serialization `save` writes, lone surrogates replaced alike.
                    payload = json.dumps(data, indent=2, ensure_ascii=False).encode(
                        "utf-8", errors="replace")
                    sealed = path.suffix != ".gz" and data_files.is_encrypted(data_files._head(path))
                    now = path.stat()
                    if (now.st_ino, now.st_mtime_ns, now.st_size) != (
                            before.st_ino, before.st_mtime_ns, before.st_size):
                        continue
                    if path.suffix == ".gz":
                        atomic_write_bytes(path, gzip.compress(payload))
                    else:
                        data_files.write_bytes_atomic(path, payload, encrypt=True if sealed else None)
                    _keep_mtime(path, before)
                    return True
            logging.getLogger(__name__).warning(
                "Session store: %r is being written to and keeps its owner until the next start",
                path.name)
        except Exception as exc:
            _report_skipped_entry(path, exc)
        return False

    def _archive_with_its_owner(self, path: Path) -> None:
        """Move an archived chat that lies in another folder than its owner's to its owner's.
        `list_archived` shows such a chat to nobody. A name taken there is never written over."""
        import logging
        log = logging.getLogger(__name__)
        try:
            meta = self._read_session_file(path).get("metadata") or {}
            folder = self._owner_archive_dir(meta.get("user_scope_id"))
            if folder is None or folder.name == path.parent.name:
                return
            target = folder / path.name
            if target.exists():
                log.warning("Session store: archived chat %r stays where it is, its owner's archive "
                            "has one of that name", path.name)
                return
            _make_private_dir(folder)
            path.replace(target)
        except Exception as exc:
            _report_skipped_entry(path, exc)

    def cleanup_empty(self, exclude_session_id: str = None) -> int:
        """
        Delete the husks: chats nobody put anything into.

        "Nothing in it" is `is_untouched`, the same question the browser's
        delete dialog asks - not a second, looser rule. It used to be one: any
        chat without a message of role "user" was removed, which took the
        automation results and proactive replies delivered into a chat the user
        had not answered yet, and the attachments of a chat where a document was
        added but nothing was sent. Two processes deciding differently is worse
        than either rule: this runs from the terminal lanes while the web server
        is refusing to delete exactly those chats without asking.

        Args:
            exclude_session_id: Optional session ID to exclude from cleanup (e.g., current active session)

        Returns: Number of deleted sessions.
        """
        count = 0
        deleted_ids = []
        
        # Iterate over all sessions
        # We use list() to iterate over a static list while modifying file system
        try:
            # Re-implement list logic inline to avoid full object loading overhead if possible,
            # but we need to inspect content, so use load() safely
            
            all_files = list(self.storage_dir.glob("*.json")) + list(self.storage_dir.glob("*.json.gz"))
            
            # De-duplicate IDs (handle .json and .gz for same ID)
            unique_ids = set()
            for p in all_files:
                unique_ids.add(p.name.split('.')[0])
                
            for sid in unique_ids:
                # Skip excluded session (e.g., current active session)
                if exclude_session_id and sid == exclude_session_id:
                    continue
                
                try:
                    # restore_state/repoint off: this walks EVERY session in the
                    # store, and a husk sweep must not repoint the current
                    # session or push another chat's runtime state into the live
                    # registry on the way past.
                    session = self.load(sid, restore_state=False, repoint=False)

                    if is_untouched(session) and not turns_under_way(sid):
                        self.delete(sid)
                        count += 1
                        deleted_ids.append(sid)

                except Exception:
                    continue
                    
        except Exception as e:
            print(f"Cleanup error: {e}")
            
        return count
    
    def export(self, session: Session = None, format: str = "markdown") -> str:
        """Export a session to a formatted string, without the keys only a provider reads
        (`without_private_keys`)."""
        from vaf.core.tool_call_recovery import without_private_keys
        session = session or self._current
        if not session:
            raise ValueError("No session to export")
        
        if format == "markdown":
            return self._export_markdown(session)
        elif format == "json":
            data = session.to_dict()
            data["messages"] = without_private_keys(data["messages"])
            return json.dumps(data, indent=2, ensure_ascii=False)
        else:
            raise ValueError(f"Unknown format: {format}")
    
    def _export_markdown(self, session: Session) -> str:
        """Export session as Markdown."""
        from vaf.core.tool_call_recovery import without_private_keys
        lines = []
        lines.append(f"# {session.name}")
        lines.append("")
        lines.append(f"**Session ID:** {session.id}")
        lines.append(f"**Created:** {session.created_at}")
        lines.append(f"**Model:** {session.model or 'Unknown'}")
        lines.append("")
        lines.append("---")
        lines.append("")
        
        for msg in session.messages:
            role = msg.role.upper()
            timestamp = msg.timestamp[:19] if msg.timestamp else ""
            
            lines.append(f"### {role}")
            if timestamp:
                lines.append(f"*{timestamp}*")
            lines.append("")
            lines.append(msg.content)
            lines.append("")
            
            if msg.tool_calls:
                lines.append("**Tool Calls:**")
                lines.append("```json")
                lines.append(json.dumps(without_private_keys(msg.tool_calls), indent=2))
                lines.append("```")
                lines.append("")
        
        return "\n".join(lines)
    
    def iter_owned_sessions(
        self,
        user_scope_id: Optional[str],
        *,
        exclude_session_id: Optional[str] = None,
        max_age_days: Optional[int] = None,
        max_files: int = 200,
        max_candidates: int = 50,
        max_bytes: int = 2_000_000,
        include_channel: bool = True,
        include_thinking: bool = False,
    ) -> "Iterator[Tuple[Path, Dict[str, Any]]]":
        """Yield `(path, data)` for the sessions this scope OWNS, newest first.

        THE STRICT OWNERSHIP RULE, and why it is not `list()`'s.
        `list()` filters leniently on purpose: a session with NO `user_scope_id`
        passes every scope's filter, and its callers that need ownership add it
        (`list_conversations`, behind the sidebar and `vaf.list_sessions`, gives
        an unowned chat to the machine owner only, `is_session_owner`). Reading a
        session's CONTENT is a different question, so this iterator answers the
        strict one: the caller's scope and the session's scope must both be
        non-empty and equal. An unowned session belongs to nobody here.

        Scopes are compared as STRINGS, never parsed. `get_local_admin_scope_id()`
        returns whatever the config holds, the CLI binds it unparsed on purpose,
        and real stores carry non-UUID spellings; a parse gate would quietly
        return nothing at all for those installations.

        Being an admin does not widen this. The ownership gate in the web server
        answers "may this identity act on that session" (for an admin: on all of
        them), which is not the same question as "is that session this scope's".

        Two independent bounds, because they fail differently: `max_files` caps
        how many files are EXAMINED (so a big multi-tenant store cannot turn a
        per-turn call into a full scan) and `max_candidates` caps how many are
        YIELDED. Capping only the first would return nothing to a user whose
        newest files all belong to someone else.

        Oversized sessions are skipped rather than parsed (`max_bytes`), and every
        per-file failure is skipped rather than raised: a chat deleted between the
        listing and the read is the normal case this is used in, not an error.
        """
        # Local import: the channel registry imports back into the core (Rule 2 says
        # the prefixes have exactly one home, and this is not it).
        from vaf.core.tool_dispatch import CHANNEL_SESSION_PREFIXES

        target_scope = str(user_scope_id).strip() if user_scope_id else ""
        if not target_scope:
            return

        # Archived chats are searched too. That is the whole point of keeping
        # them: the user chose "delete but keep so the agent can still remember
        # this", and a memory that ignored them would have made that promise
        # false. Isolation is unaffected - the strict owner check below reads
        # the scope out of every file, exactly as it does for a live session.
        _sources = list(self.storage_dir.glob("*.json*"))
        try:
            _archive = self.archive_dir(user_scope_id)
            if _archive.is_dir():
                _sources.extend(_archive.glob("*.json*"))
        except Exception:
            pass
        # A file can vanish between glob and sort, which is precisely the "chat
        # deleted mid-scan" case this serves; `_newest_first` skips it quietly.
        candidates = _newest_first(_sources)

        cutoff = None
        if max_age_days:
            cutoff = datetime.now().timestamp() - (int(max_age_days) * 86400)

        examined = 0
        yielded = 0
        for mtime, filepath in candidates:
            if examined >= max_files or yielded >= max_candidates:
                return
            if cutoff is not None and mtime < cutoff:
                return  # sorted newest-first, so everything after this is older too
            sid = filepath.name.split(".json")[0]
            if exclude_session_id and sid == str(exclude_session_id):
                continue
            if not include_channel and sid.startswith(CHANNEL_SESSION_PREFIXES):
                continue
            if not include_thinking and sid.startswith("thinking_"):
                continue
            examined += 1
            try:
                if filepath.stat().st_size > max_bytes:
                    continue
                data = self._read_session_file(filepath)
            except Exception as exc:
                _report_skipped_entry(filepath, exc)
                continue
            if not isinstance(data, dict):
                continue
            meta = data.get("metadata") or {}
            if meta.get("hidden_from_list"):
                continue
            if not include_thinking and meta.get("source") == "thinking":
                continue
            session_scope = str(meta.get("user_scope_id") or "").strip()
            if not session_scope or session_scope != target_scope:
                continue
            yielded += 1
            yield filepath, data

    def list_owned(
        self,
        limit: int = 50,
        user_scope_id: str = None,
        *,
        include_channel: bool = True,
        include_thinking: bool = False,
    ) -> List[Dict]:
        """`list()`'s rows, but under the STRICT ownership rule of iter_owned_sessions.

        Use this wherever a caller must answer "which sessions are THIS scope's",
        rather than "which sessions may this scope see listed".
        """
        rows = []
        for _path, data in self.iter_owned_sessions(
            user_scope_id,
            max_candidates=limit,
            max_files=max(limit * 10, 200),
            include_channel=include_channel,
            include_thinking=include_thinking,
        ):
            rows.append({
                "id": data.get("id"),
                "name": data.get("name"),
                "created_at": data.get("created_at"),
                "updated_at": data.get("updated_at"),
                "model": data.get("model"),
                "message_count": len(data.get("messages", [])),
                "summary": Session.from_dict(data).summary(),
                "metadata": data.get("metadata") or {},
            })
        return rows

    def search(self, query: str, limit: int = 10, *, user_scope_id: str) -> List[Dict]:
        """Search the caller's OWN sessions by content, one hit per session.

        `user_scope_id` is mandatory: this reads message text, and the previous
        version globbed the whole store with no scope at all, so on a multi-user
        installation it answered with other people's chats.
        """
        query_lower = query.lower()
        results = []

        for _path, data in self.iter_owned_sessions(user_scope_id, max_candidates=max(limit, 1)):
            for msg in data.get("messages", []):
                if query_lower in (msg.get("content") or "").lower():
                    results.append({
                        "session_id": data.get("id"),
                        "session_name": data.get("name"),
                        "match": (msg.get("content") or "")[:100],
                        "role": msg.get("role"),
                    })
                    break
            if len(results) >= limit:
                break

        return results


# Max sessions a surface shows in its list; increase if users have many chats.
SESSION_LIST_LIMIT = 500


def session_list_payload(rows: List[Dict]) -> List[Dict]:
    """The sidebar list in the shape the browser reads it.

    Seven call sites wrote this dict out by hand, byte for byte identical, and the
    cost of that was not hypothetical: a room row carries fields no conversation has
    - what it is, how many agents are in it, whether it has been closed - and every
    one of them was dropped on the way out. A projection that names the extra fields
    in ONE place is the fix; an eighth hand-written copy would only have been an
    eighth place to forget.

    Rows that are not rooms keep exactly the five keys they always had, plus the kind,
    so the ordinary conversation renders from the same payload as before.
    """
    out: List[Dict] = []
    for s in rows:
        kind = s.get("kind") or "chat"
        item = {
            "id": s["id"],
            "title": s["name"],
            "date": s["updated_at"],
            "messageCount": s["message_count"],
            "source": (s.get("metadata") or {}).get("source"),
            "kind": kind,
        }
        if kind == "app_room":
            # The Veyllo App room: its state for the row (paired devices, one connected,
            # whether a line to the app's agent can be written, and why not).
            room_state = s.get("app_room") or {}
            item.update({
                "unread": int(s.get("unread") or 0),
                "appRoom": {"devices": int(room_state.get("devices") or 0),
                            "connected": bool(room_state.get("connected")),
                            "canWrite": bool(room_state.get("can_write")),
                            "reason": str(room_state.get("reason") or "")},
            })
        if kind == "room":
            # The room id is deliberately NOT the row id: a surface that handed the
            # row id to the session loader would open, and later SAVE, something that
            # is not a session. It travels under its own name for the surfaces that
            # legitimately need it, such as opening the transcript.
            item.update({
                "roomId": s.get("room_id"),
                "roomKind": s.get("room_kind"),
                "role": s.get("role"),
                "unread": int(s.get("unread") or 0),
                "members": int(s.get("members") or 0),
                "closed": bool(s.get("closed")),
            })
            if s.get("invited"):
                # The door, not the room: the browser draws an invitation badge and,
                # on click, the accept/decline card instead of a transcript.
                item.update({
                    "invited": True,
                    "invitedBy": str(s.get("invited_by") or ""),
                    "invitationId": str(s.get("invitation_id") or ""),
                    "expiresAt": float(s.get("expires_at") or 0.0),
                })
        out.append(item)
    return out


def session_access_allowed(
    manager,
    session_id: str,
    *,
    user_scope_id: Optional[str],
    is_admin: bool,
    allow_missing: bool = False,
    loaded: Optional["Session"] = None,
) -> Tuple[bool, Optional["Session"]]:
    """May this caller act on this session? The one ownership rule, for every transport.

    The storage layer is scope-agnostic - only `list()` filters - so a caller that names
    a session id reaches it unless something says no. This is that something, and it lives
    here rather than inside one transport because the answer must not depend on whether
    the request arrived over a WebSocket or over HTTP. It grew up as the WebSocket gate;
    the Context Window's HTTP endpoint needed the same rule and would otherwise have been
    the second hand-rolled copy of it.

    `manager` is anything with `load()` and `storage_dir` - a plain parameter rather than
    a method on SessionManager so the gate's tests can hand it a store that raises on
    demand, which is how the unreadable-file branch below is exercised at all.

    Returns `(allowed, loaded_session_or_None)` so a caller that is about to read the
    session does not load it twice.

    `loaded` is for a caller that already holds the session under this id, loaded or
    opened with `load_or_new`: the rule then judges that object instead of calling
    `manager.load`, so the answer is about the session as the caller sees it and not about
    a second read that a concurrent writer may already have changed. The id checks still
    run first, and an object whose `id` is not `session_id` is refused, for an admin too.
    Deliberate, and the one place where this path answers differently from the load path:
    saving such an object would write into another chat's file. (`load` refuses a stored file
    whose recorded id is not its name, so on the load path an admin passes without a session,
    as for any file that cannot be read.) An object with no file under the id (what
    `load_or_new` returns for a missing id, already naming the caller as owner) is judged
    as a missing id: a non-admin passes only with
    `allow_missing`, an id `_may_name_new` allows AND the object's owner matching the
    caller, so holding an unsaved object claims nothing the load path would refuse.
    When the store cannot say whether the file is there, the object counts as missing,
    the stricter of the two answers.

    Policy, strict:
    - an id that `check_session_id` refuses is refused for EVERYONE, the admin included:
      no session can live under it, and a path built from it would leave the store;
    - the Veyllo App room's row id (`is_app_row_id`) is refused for everyone: it names no
      session;
    - an admin passes (the machine owner must never be locked out of their own store);
    - otherwise the session's recorded `user_scope_id` must be non-empty and equal to the
      caller's - a session with NO scope belongs to the local admin alone, not to
      everyone (the owner rule, `is_session_owner`);
    - `allow_missing` passes an id that does not exist yet, for the flow where the first
      message creates the session - for a non-admin only an id the server hands out
      (`_may_name_new`: a minted ``<colour><6 digits>`` or the caller's own
      `default_session_id`). The first message into a free id creates the file with the
      caller's scope, so naming one claims it: ``telegram_<id>`` before the channel's
      first message, another account's default chat, or a variant of an existing chat's
      id. The admin keeps every missing id, as the machine owner whose flows (answering a
      channel turn's question before that chat has a file) name such ids. It does NOT
      pass a session that exists but cannot be read: those two used to arrive here as
      one, and answering them alike let a caller claim a stranger's id whose file was
      corrupt or empty. Any doubt about whether the file is there resolves to "it is",
      i.e. to deny.

    The WebSocket gate's check of a chat it already opened, `_resolve_session_workspace`
    and `/api/image/describe` ask this rule with the session they loaded (`loaded`); each
    used to compare the scopes as text by hand without the non-empty clause, which let a
    caller with no scope into a chat recorded under ``""`` (or under the text ``"None"``,
    for a scope of None).

    Named boundary: these checks still decide ownership by hand instead of calling this
    rule. In web_server.py, `get_workflow_run_state` answers only for the session the
    connection is subscribed to, which the gate let it subscribe to;
    `_viewer_agent_workers` is a display filter that fails closed. One channel route is
    sound on its own terms: Discord's history route is admin-only. The WhatsApp and
    Telegram history routes call this rule, and so does the supervisor's unit filter
    (`supervisor_routes._owned_session_ids`), once per unit. WhatsApp's used to
    compare the id's "whatsapp_<username>_" prefix, which another account's chats match when
    its name extends the caller's; Telegram's admitted a chat id on any of the account's
    whitelist or relay entries, and a relay entry was the account's own claim, so one for
    the admin's id opened the admin's conversation.
    """
    try:
        check_session_id(session_id)
    except InvalidSessionId:
        return (False, None)
    if is_app_row_id(session_id):
        # The Veyllo App room's row: no session lives under it, for nobody, the admin
        # included. Deleting, renaming or hiding it would act on nothing that exists.
        return (False, None)
    if loaded is not None:
        if str(getattr(loaded, "id", "")) != session_id:
            return (False, None)
        try:
            # Presence needs one file: a failed look at the legacy gz name after the
            # plain one was found must not make a stored chat look missing.
            on_disk = bool(existing_session_files(manager.storage_dir, session_id, first=True))
        except Exception:
            on_disk = False         # cannot tell -> judge as missing -> the stricter answer
        if not on_disk and not is_admin and not (
                bool(allow_missing) and _may_name_new(session_id, user_scope_id)):
            return (False, loaded)
    else:
        try:
            loaded = manager.load(session_id)
        except Exception:
            exists = True
            try:
                exists = bool(existing_session_files(manager.storage_dir, session_id))
            except Exception:
                exists = True           # cannot tell -> treat as existing -> restrictive
            if exists:
                return (is_admin, None)
            return (is_admin or (bool(allow_missing) and _may_name_new(session_id, user_scope_id)), None)

    if is_admin:
        return (True, loaded)
    session_scope = (getattr(loaded, "metadata", None) or {}).get("user_scope_id")
    allowed = (
        session_scope is not None
        and str(user_scope_id or "") != ""
        and str(session_scope) == str(user_scope_id)
    )
    return (allowed, loaded)


# ═══════════════════════════════════════════════════════════════════════════════
# CLI COMMANDS (for session subcommand)
# ═══════════════════════════════════════════════════════════════════════════════

import typer

session_app = typer.Typer(help="Manage conversation sessions")

_manager: Optional[SessionManager] = None

def get_manager() -> SessionManager:
    global _manager
    if _manager is None:
        _manager = SessionManager()
    return _manager


# ═══════════════════════════════════════════════════════════════════════════════
# PER-CHAT WORKSPACE RESOLUTION
# ═══════════════════════════════════════════════════════════════════════════════

def _created_file_entry(file_path, entry: Optional[dict]) -> Dict[str, Any]:
    """The stored form of one announced file: the chip fields of its `file_created` event."""
    entry = entry if isinstance(entry, dict) else {}
    path = str(entry.get("filePath") or entry.get("path") or Path(file_path).resolve().as_posix())
    out: Dict[str, Any] = {
        "path": path,
        "name": str(entry.get("title") or entry.get("name") or Path(path).name),
        "ts": datetime.now().isoformat(),
    }
    for key in ("turnId", "purpose", "toolId"):
        value = entry.get(key)
        if isinstance(value, str) and value:
            out[key] = value
    return out


def record_created_file(session_id: Optional[str], file_path, entry: Optional[dict] = None) -> None:
    """Anchor a session's workspace from a created file (single shared setter), and remember
    the file for the transcript.

    Every announced file is appended to ``runtime_state["created_files"]`` (deduplicated by
    path and turn, at most CREATED_FILES_MAX), also when its folder is not a safe project
    folder: the chip is shown wherever the file lies, and before this list a chip existed
    only in the browser that received it, so a chat switch or a reload lost it. ``entry`` is
    the `file_created` event (its `title`, `turnId`, `purpose`, `toolId`).

    Sets ``runtime_state["last_project_path"]`` and - once, never overwritten -
    ``session.project_path`` (VAF_Projects paths only, and only for a file that exists on
    disk), which arms the
    [SESSION WORKSPACE] context note. Historically this logic lived ONLY in the
    /api/workflow/update HTTP endpoint, which is the SUBPROCESS notification
    fallback: files written in-process (main-agent write_file, workflow engine)
    updated the UI but never anchored the session, so the workspace note never
    fired for those chats (live incident). The announcer calls this now
    (``agent_events.announce_file``, from the path as written), and that endpoint for a
    ``file_record`` a sub-agent child relays instead of writing its parent's session.

    The load, change and save hold the chat's append lock (``_append_lock``), the one the
    headless runner holds around its own load and save of the chat at a turn's end: a file a
    tool announces during the turn would otherwise be lost to the runner's copy, or the
    runner's answer to this one's, when the two writes meet. The chat is read without
    becoming the manager's current one (``repoint=False``): a record must not move what
    "current" means in the process that announces. Named boundary: a lane that keeps its own
    ``Session`` object across a turn and saves that object later (the interactive terminal)
    writes its older copy over a record made meanwhile, as it did when the server wrote it.
    Fail-safe: never raises.
    """
    try:
        sid = str(session_id or "").strip()
        if not sid or not file_path:
            return
        with _append_lock(sid):
            _record_created_file(sid, file_path, entry)
    except Exception:
        pass


def _record_created_file(session_id: str, file_path, entry: Optional[dict]) -> None:
    """The body of ``record_created_file``, under the chat's append lock."""
    import os as _os
    from vaf.core.workspace_guard import is_unsafe_project_dir
    mgr = get_manager()
    loaded = mgr.load(session_id, repoint=False)
    if not getattr(loaded, "runtime_state", None):
        loaded.runtime_state = {}
    record = _created_file_entry(file_path, entry)
    files = [f for f in (loaded.runtime_state.get(CREATED_FILES_KEY) or [])
             if isinstance(f, dict)
             and not (f.get("path") == record["path"] and f.get("turnId") == record.get("turnId"))]
    files.append(record)
    loaded.runtime_state[CREATED_FILES_KEY] = files[-CREATED_FILES_MAX:]
    # Never record unsafe dirs (e.g. /home/<user>) as the session's
    # project - that would poison every later edit-task in this chat. And anchor only on
    # a file that exists: every announcer writes before it announces, so a path that is
    # not on disk is one an observer's copy masked (a held credential spanning folders
    # leaves ".../VAF_Projects/[redacted]", whose parent is the root of every chat's
    # workspace) and would set the one-time project_path to a folder that is not this
    # chat's.
    # os.path.exists, not Path.exists: the latter raises for a component over the
    # name limit (ENAMETOOLONG), which would cost the chip recorded above. The folder is
    # resolved only for a file that exists, for the same reason: resolving a path that is
    # not on disk can raise too (Windows' realpath on an over-long component).
    if not _os.path.exists(file_path):
        mgr.save(loaded, sync_state=False)
        return
    project_dir = str(Path(file_path).parent.resolve())
    if is_unsafe_project_dir(project_dir):
        mgr.save(loaded, sync_state=False)
        return
    loaded.runtime_state["last_project_path"] = project_dir
    # Anchor session workspace on first "real" project creation
    # (VAF_Projects paths only). session.project_path is stable - set once,
    # never overwritten - giving the chat a persistent workspace root
    # independent of which sub-project was last touched.
    if not getattr(loaded, "project_path", ""):
        try:
            from vaf.core.platform import Platform
            _vaf_root = str(Platform.documents_dir())
            if "VAF_Projects" in project_dir and project_dir.startswith(_vaf_root):
                loaded.project_path = project_dir
        except Exception:
            pass
    mgr.save(loaded, sync_state=False)


_FOLDER_RULE = "folder_rule"        # in a chat's metadata: 2 = the folder name below
_THINKING = "thinking_"
_FOLDER_LEN = 32


def is_chat_folder_name(name) -> bool:
    """Whether ``name`` can be the name of a chat's folder: 1 to 32 letters, digits, ``_``
    and ``-``. So it is one entry, never a path."""
    import re
    return isinstance(name, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,%d}" % _FOLDER_LEN, name))


def chat_folder_name(session_id, *, metadata: Optional[Dict[str, Any]] = None) -> str:
    """The name of a chat's folder inside its account's (``VAF_Projects/<account>/<name>``).

    An id that is a folder name already is the name. Any other id (a messenger or mail chat:
    long, or with other signs) gets its first 21 plain characters, ``-`` and 10 hex digits of
    the id's SHA-256, so two ids never open one folder. Two kinds keep the id without its other
    signs, cut to 32 characters: a chat stored before this rule, because its files lie there,
    and the thinking runs, which have one folder per account. Such old chats can share a folder
    of their account, as they always did.

    ``metadata`` is the chat's, for a caller that holds the record; without it the record is
    looked up, and only for an id where it matters. A chat without a record is a new one. A
    record that cannot be read counts as an old one, so nothing of it is put elsewhere.
    Returns "" for an id without a plain character that was stored before this rule."""
    import hashlib
    import re
    sid = str(session_id or "").strip()
    if not sid or is_chat_folder_name(sid):
        return sid
    plain = re.sub(r"[^a-zA-Z0-9_-]", "", sid)
    if sid.startswith(_THINKING) or not _has_new_folder(sid, metadata):
        return plain[:_FOLDER_LEN]
    digest = hashlib.sha256(sid.encode("utf-8", "surrogatepass")).hexdigest()[:10]
    return f"{plain[:_FOLDER_LEN - 11] or 'chat'}-{digest}"


def _has_new_folder(session_id: str, metadata: Optional[Dict[str, Any]]) -> bool:
    if metadata is None:
        manager = get_manager()
        try:
            stored = existing_session_files(manager.storage_dir, session_id, first=True)
            if not stored:
                return True
            metadata = manager._read_session_file(stored[0]).get("metadata")
        except (FileNotFoundError, InvalidSessionId):
            return True
        except Exception:                                                 # noqa: BLE001
            return False
    return (metadata or {}).get(_FOLDER_RULE) == 2


def get_session_workspace_dir(session_id: Optional[str] = None, create: bool = False,
                              *, user_scope_id: Optional[str] = None,
                              planned: bool = False,
                              unsaved_scope_id: Optional[str] = None) -> Optional[Path]:
    """Per-chat workspace folder: VAF_Projects/<account>/<chat>/.

    Single source for every sub-agent that creates files (coder projects,
    documents, research reports) and for the WebUI workspace browser — the
    same convention the coder uses in _generate_project_directory.

    session_id falls back to VAF_SESSION_ID / the IPC context. Returns None
    without session context. With create=False only an EXISTING folder is
    returned (browser use); with create=True the preferred candidate is
    created (agent output use).

    `planned=True` (with create=False) names the folder before it exists: an
    existing candidate first, exactly as without it, otherwise the folder
    create=True would make, which is NOT created. A chat on a lane that opens
    no workspace chip (the CLI, a messenger, the app, a bare /ws client) has
    no folder until its first saved file, and its system prompt still has to
    name it: a placeholder there sent the model into the newest folder of the
    user's OTHER chats. Named boundary: not on the facade, because the prompt
    line is its one caller; an embedder gets that line through `Agent`.

    `unsaved_scope_id` is the scope for a chat that has NO record yet, and only
    then: a messenger chat's session file is written at the end of its first
    turn, so that turn's lookup finds no owner and would name the flat
    ``VAF_Projects/<folder>`` while every later turn names the account's
    folder. A recorded chat keeps its recorded owner (or none), and an
    unreadable record falls back to nothing, so a caller's scope never moves an
    existing chat into another account's tree.

    `user_scope_id` skips the lookup that reads the scope back off disk, for
    callers that already hold the session - the same reason
    `get_session_attachments_dir` takes it explicitly. It matters beyond speed:
    that lookup goes through the module-global manager's `load()`, which
    repoints its current session at whatever it read.

    The folder's name is `chat_folder_name`'s, the account's is
    `account_names.account_key`'s. While nobody can say whose that one is, the
    answer is None, and with `planned` the reason is raised
    (`AccountFolderUndecided`), so a caller that wants to save hears it.

    The flat legacy root ``VAF_Projects/<folder>`` (folders from before the
    per-account level) is a second candidate for a chat without a recorded
    scope, and for a chat with one only when ``<folder>`` equals the id, so a
    lossy name never reaches another chat's legacy folder. NAMED BOUNDARY: a
    legacy folder records no owner. A deleted chat's legacy folder that still
    holds files stays, and an account that later starts a chat under exactly
    that id (a server-shaped id it would have to know) reaches it. A fresh
    installation has no legacy folders.

    `create` makes a missing folder only where its name says (`chat_folder_for_write`): with a
    link in the place of the account's or the chat's folder nothing is made and the answer is
    None. A folder that exists is answered by its name, which is for reading and naming it:
    what saves into it asks `chat_output_dir` or `chat_folder_for_write`, and
    `path_jail.open_for_write` holds every file it opens there to that folder.
    """
    # One resolver, and it answers per CONTEXT before it looks at the process boundary.
    # Reading the environment first was the pivot of a cross-tenant defect: a scheduled
    # automation, which declares that it belongs to no web session, would still find a live
    # chat turn's id here and build its output directory inside that tenant's workspace -
    # with a raw open(), so the per-user file jail never saw it.
    if not (session_id or "").strip():
        try:
            from vaf.core.subagent_ipc import get_current_session_id
            session_id = get_current_session_id() or ""
        except Exception:
            session_id = ""
    sid = (session_id or "").strip()
    if not sid:
        return None
    try:
        # An id no session can have has no workspace. Trimming it first used to read the
        # owner of ANOTHER chat (" red654321" loaded "red654321") and hand back its folder.
        check_session_id(session_id)
    except InvalidSessionId:
        return None
    uid = str(user_scope_id or "").strip()
    metadata = None
    if not uid:
        try:
            metadata = getattr(get_manager().load(sid), "metadata", None) or {}
            uid = str(metadata.get("user_scope_id") or "")
        except FileNotFoundError:
            uid = str(unsaved_scope_id or "").strip()
        except Exception:
            uid = ""
    folder = chat_folder_name(sid, metadata=metadata)
    if not folder:
        return None

    from vaf.core.platform import Platform
    root = Platform.documents_dir() / "VAF_Projects"
    candidates = []
    if uid:
        try:
            candidates.append(root / (former_account_folder(uid, folder) or account_key(uid))
                              / folder)
        except AccountFolderUndecided:
            if planned:
                raise
            return None
    if not uid or folder == sid:
        # The flat legacy root, from before per-account folders. For a chat with an owner
        # only when the folder name IS the id: a lossy name ("red654321." -> "red654321")
        # would hand the legacy folder of another chat, possibly another account's, to
        # whoever holds the variant id. Server-made ids are plain, so legacy chats keep it.
        candidates.append(root / folder)

    if create:
        target = candidates[0]
        try:
            if not target.is_dir():
                chat_folder_for_write(target)
            _apply_channel_workspace_label(target, sid)
            return target
        except Exception:
            return None
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    if planned:
        return candidates[0]
    return None


def _workspace_has_real_content(path: Path) -> bool:
    """True if `path` holds anything but dotfiles - checked RECURSIVELY, so a
    tree of only empty subfolders (no dotfiles) still counts as empty. Any
    walk error is treated as "has content" (fail toward keeping the folder,
    never toward deleting something we could not fully inspect).

    onerror=raise is what makes that fail-safe REAL: os.walk's default
    (onerror=None) silently SKIPS unreadable subdirectories instead of
    raising, so a permission-denied subtree full of files classified the
    whole workspace as "empty" and the except-clause below was dead code
    (audit finding, fbf9250..HEAD range)."""
    import os as _os

    def _walk_error(err):
        raise err

    try:
        for _root, dirs, files in _os.walk(path, onerror=_walk_error):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            if any(not f.startswith(".") for f in files):
                return True
        return False
    except Exception:
        return True


def _cleanup_empty_session_workspace(session_id: str) -> None:
    """Remove a session's workspace folder IF it exists and is EMPTY.

    "Empty" ignores dotfiles (e.g. the .vaf_workspace.json channel label) and
    is checked recursively, so a folder that was only ever auto-labeled or
    holds nothing but empty subfolders still counts as empty. Called from
    SessionManager.delete() before the session record is removed (the
    uid-scoped lookup inside get_session_workspace_dir needs the session to
    still be loadable). Best-effort: any failure is swallowed, deleting the
    session must never be blocked by a workspace-folder problem. Only a folder that lies where
    its name says is removed (`folder_where_it_lies`), and by its handle (`remove_below`).

    Live sub-agent guard: while a sub-agent/workflow is still RUNNING (or
    pending) for this session it may be writing into the workspace at this
    very moment - "empty right now" says nothing, the first output file can
    land between the emptiness check and the rmtree. Skip workspace removal
    entirely then (the session record is still deleted; the folder stays and
    is at worst an orphan the central explorer can still reach). Same
    ipc.get_active_tasks(session_id=...) probe the WS stop handler uses.
    """
    try:
        try:
            from vaf.core.subagent_ipc import get_ipc as _get_ipc
            _ipc = _get_ipc()
            if _ipc.get_active_tasks(session_id=str(session_id)) or \
                    _ipc.get_pending_tasks(session_id=str(session_id)):
                return  # a live run may be writing here - never rmtree under it
        except Exception:
            pass  # IPC unavailable: fall through, emptiness check still applies
        path = get_session_workspace_dir(session_id, create=False)
        if not path or not path.is_dir():
            return
        real = folder_where_it_lies(path)
        if real is None or _workspace_has_real_content(real):
            return  # not this chat's own folder, or holds real content - never auto-delete
        remove_below(real.parent, real.name, keep_going=True)
    except Exception:
        pass


def _make_private_dir(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    try:
        folder.chmod(0o700)
    except Exception:
        pass  # best effort; Windows has no meaningful mode here


def _record_owner(manager, paths: List[Path]) -> Optional[str]:
    """The account scope a chat's record names, or None when the record cannot be read. A record
    without one is the machine owner's. Read from the file, never with `load`, which would make
    the chat the active one."""
    if not paths:
        return None
    try:
        return _owner_in(manager._read_session_file(paths[0]))
    except Exception:
        return None


def chat_owner(session_id: str) -> Optional[str]:
    """The account of a stored chat as `_record_owner` reads it, or None without a record."""
    manager = get_manager()
    return _record_owner(manager, existing_session_files(manager.storage_dir, session_id,
                                                         first=True))


def chat_goes_on_in(present: str, earlier: List[str]) -> str:
    """The id a chat of the machine owner goes on under when ids carry the owner's name or scope:
    `present`, unless only a chat under one of the `earlier` ids is there and it is the machine
    owner's: it names no owner, the present scope, or an earlier one that a start would give them
    (`config.claimable_owner_scopes`). Another account's chat is never the answer, also not when that
    account was deleted. Nothing is renamed."""
    from vaf.core.config import claimable_owner_scopes, get_local_admin_scope_id
    folder = default_sessions_dir()
    try:
        files = existing_session_files(folder, present, first=True)
        # Where the disk ignores case, the file of "admin" answers to "Admin" as well.
        if files and (not any(sid.casefold() == present.casefold() for sid in earlier)
                      or _id_and_owner(files[0])[0] == present):
            return present
        for sid in earlier:
            files = existing_session_files(folder, sid, first=True)
            if files:
                owner, me = _id_and_owner(files[0])[1], get_local_admin_scope_id()
                # A chat without an owner is the machine owner's.
                if owner in ("", me) or owner in claimable_owner_scopes(me):
                    return sid
    except Exception as e:  # noqa: BLE001 - a chat that cannot be read is nobody's
        import logging
        from vaf.core.path_jail import describe_error
        logging.getLogger(__name__).warning("An earlier chat is not looked at: %s", describe_error(e))
    return present


def _id_and_owner(path: Path) -> Tuple[str, str]:
    """The id and the owner a chat's record names."""
    seen = path.stat()
    return _read_id_and_owner(path, seen.st_mtime_ns, seen.st_size)


@functools.lru_cache(maxsize=4096)
def _read_id_and_owner(path: Path, _mtime_ns: int, _size: int) -> Tuple[str, str]:
    # Chat lists ask this for every chat, and a chat can be long.
    record = get_manager()._read_session_file(path)
    return str(record.get("id") or ""), str((record.get("metadata") or {}).get("user_scope_id") or "").strip()


def _owner_in(data: Dict[str, Any]) -> str:
    from vaf.core.config import get_local_admin_scope_id
    scope = (data.get("metadata") or {}).get("user_scope_id")
    return str(scope or "").strip() or get_local_admin_scope_id()


def _discard_waiting_drafts(session_id: str, owner: Optional[str], gone_at: float) -> None:
    """The drafts of a chat that is gone, dropped for the account its record named (`owner`).
    Without that name nothing is dropped: the chat id alone does not say whose drafts they are.
    What was written after the removal (`gone_at`) belongs to a new chat of the same id and stays.
    Best effort, a removed chat stays removed."""
    import logging
    log = logging.getLogger(__name__)
    if owner is None:
        log.warning("The record of deleted session %s could not be read; its drafts are kept",
                    session_id)
        return
    try:
        from vaf.core.config import resolve_caller_username
        from vaf.core.outbound_hold import discard_chat_drafts
        discard_chat_drafts(session_id, user_scope_id=owner, until=gone_at,
                            username=resolve_caller_username(None, owner, allow_lookup=True))
    except Exception:
        log.warning("Could not discard the drafts of deleted session %s", session_id, exc_info=True)


def _preserve_workspace_title(manager, session_id: str) -> None:
    """When a deleted chat leaves its workspace behind (it holds real content),
    save the chat's title as the workspace display label so the orphaned folder
    keeps its human name in the Data Explorer instead of falling back to the raw
    session-id folder name (the title lives in the session record, which is about
    to be removed). A user-set label is never overwritten (rename wins). Called
    from SessionManager.delete() AFTER the empty-workspace cleanup (an empty
    folder is gone by then, nothing to label) and BEFORE the record is removed -
    both the uid-scoped workspace lookup and the title need the session to still
    be loadable. Best-effort: never blocks the deletion."""
    try:
        path = get_session_workspace_dir(session_id, create=False)
        if not path or not path.is_dir():
            return
        if read_workspace_label(path):
            return  # explicit rename wins over the chat title
        # Read the title straight from the record file instead of manager.load():
        # load() always repoints manager._current at whatever it loads, and
        # deleting a background chat must not touch the active-session pointer.
        title = ""
        for fp in existing_session_files(manager.storage_dir, session_id, first=True):
            data = manager._read_session_file(fp)
            title = str((data or {}).get("name") or "").strip()
        if title:
            write_workspace_label(path, title)
    except Exception:
        pass


NO_CHAT_FOLDER = ("This chat has no folder to save into: it, or a folder above it, is a link. "
                  "Replace the link with an ordinary folder.")


def chat_output_dir(session_id: Optional[str] = None, *, user_scope_id: Optional[str] = None,
                    unsaved_scope_id: Optional[str] = None) -> Optional[Path]:
    """The chat's folder to save a file into, made when it is missing, or None without a chat.
    The one question every tool asks that saves into the chat it runs for.

    Raises `PathEscape`, whose text is the answer for the person, when the chat has a folder by
    name but none to save into: it, or a folder above it, is a link (`folder_where_it_lies`), or
    it could not be made. Never another folder instead. A chat that still has its folder from
    before the per-account level, and no newer one that could be made, saves there."""
    get_session_workspace_dir(session_id, create=True, user_scope_id=user_scope_id,
                              unsaved_scope_id=unsaved_scope_id)
    folder = get_session_workspace_dir(session_id, planned=True, user_scope_id=user_scope_id,
                                       unsaved_scope_id=unsaved_scope_id)
    if folder is None:
        return None
    if folder_where_it_lies(folder) is None:
        raise PathEscape(NO_CHAT_FOLDER)
    if not folder.is_dir():
        raise PathEscape("This chat has no folder to save into: it could not be made. Try again, "
                         "or name an absolute path.")
    return folder


def resolve_agent_output_dir(default: Path, session_id: Optional[str] = None, *,
                             user_scope_id: Optional[str] = None,
                             unsaved_scope_id: Optional[str] = None) -> Path:
    """Output dir for file-creating sub-agents: the chat's workspace when a
    session exists (so documents/reports land next to the chat's projects and
    show up in the WebUI workspace browser), otherwise the agent's legacy
    default directory. `user_scope_id`, when the caller holds it, skips reading
    the scope back off disk; `unsaved_scope_id` counts only while the chat has
    no record (see `get_session_workspace_dir`).

    Raises `PathEscape` for a chat that has no folder to save into (`chat_output_dir`): the
    default is no chat's folder, so a file saved there would be missing from the chat."""
    workspace = chat_output_dir(session_id, user_scope_id=user_scope_id,
                                unsaved_scope_id=unsaved_scope_id)
    if workspace is not None:
        return workspace
    default.mkdir(parents=True, exist_ok=True)
    return default


WORKSPACE_LABEL_FILE = ".vaf_workspace.json"

#: The editor's drafts inside a chat's workspace (headless_runner writes them). Deliberately
#: NOT a dot folder: the user may have edited and saved a draft, so it must show in the
#: workspace window and its search, survive deleting the chat like any other file, and stay
#: findable in the folder a deleted chat leaves behind.
DRAFTS_DIR = "drafts"


def get_user_projects_root(user_scope_id: Optional[str]) -> Optional[Path]:
    """Per-user root holding ALL of a user's chat workspaces: VAF_Projects/<uid8>/.

    The folder's name is `account_names.account_key`'s: the first 8 characters of the scope, or
    the whole id where another account has those. Returns None without a user_scope_id (no
    per-user root); raises `AccountFolderUndecided` while nobody can say whose the short name is,
    so no caller falls back to a folder that is not the account's."""
    from vaf.core.platform import Platform
    if not str(user_scope_id or "").strip(" -"):
        return None
    return Platform.documents_dir() / "VAF_Projects" / account_key(user_scope_id)


def former_account_folder(user_scope_id: Optional[str], chat_folder: str) -> Optional[str]:
    """The name below ``VAF_Projects`` of the folder a chat of the machine owner had under an
    earlier owner scope (`config.former_owner_scopes`), or None. Such a folder stays
    where it is when the chat gets its present owner (`SessionManager.claim_unscoped`), because the
    chat's messages and side panel hold absolute paths into it.

    Asked by everybody who builds a chat's folder from its owner: `get_session_workspace_dir`,
    `get_session_attachments_dir`, the coder and the workflow engine. While the earlier folder
    exists it is the answer, also when there is one under the present scope, so the chat never
    changes its folder in between."""
    from vaf.core.config import former_owner_scopes, get_local_admin_scope_id
    from vaf.core.platform import Platform
    if not chat_folder or str(user_scope_id or "") != get_local_admin_scope_id():
        return None
    projects = Platform.documents_dir() / "VAF_Projects"
    for scope in former_owner_scopes():
        name = account_key(scope, claim=False)
        if (projects / name / chat_folder).is_dir():
            return name
    return None


def folder_where_it_lies(folder) -> Optional[Path]:
    """The real path of a folder an account may use, or None when the folder is not where its
    name says: a folder below ``VAF_Projects`` counts only where it really lies, so a link at
    any level below it (an account's folder, a chat's, a room's) is no folder of that account.
    Whoever works in those folders can replace them, and what a link there leads to was never
    given to them.

    The one rule for every such folder: the file jail asks it for each allowed root
    (`vaf.tools.filesystem._jail_info_allows`, so everything that asks `jail_allows` or runs in
    `user_jail` has it), a room for its shared folder, `get_user_downloads_dir` for its own.

    ``VAF_Projects`` itself, and a Documents or home folder above it, may be reached through a
    link: they are the person's own. A folder named outside it (a skill's folder) is taken as it
    resolves. A folder that does not exist yet has an answer too. None as well when the path
    cannot be resolved.

    NAMED BOUNDARY: "below" is decided by the name, as `Platform.documents_dir` or its real path
    spells it. Every folder VAF hands to the jail is built from the first."""
    import os
    from vaf.core.platform import Platform
    try:
        named = Path(os.path.abspath(folder))
        real = named.resolve()
        if real == named:                          # no link on the way, the usual case
            return real
        projects = Platform.documents_dir() / "VAF_Projects"
        real_projects = projects.resolve()
    except (OSError, RuntimeError, ValueError):    # RuntimeError: a link loop, before Python 3.13
        return None
    for base in (Path(os.path.abspath(projects)), real_projects):
        if named.is_relative_to(base):
            return real if real == real_projects / named.relative_to(base) else None
    return real


def get_user_downloads_dir(user_scope_id: Optional[str]) -> Optional[Path]:
    """The account's own download folder, VAF_Projects/<uid8>/Downloads, created if missing.
    None without a scope. The one decision for every lane that delivers a download into it
    (the cloud tool's download and retrieve, the sandbox browser's download sweep).

    Raises `PathEscape` unless it is an ordinary folder, no link, in an account root that is
    no link either. The account can write its own root (a sandbox environment mounts it
    read-write, the coder's shell runs in it), so `Downloads` can be a link, and a write into
    it lands wherever the link points: `open_for_write` refuses a link at the file's name,
    not in the folder above it. Being "inside" is not the question: a link to another
    account's root, to VAF_Projects itself or to the owner's chat folders beside them stays
    inside every enclosing folder and still writes into someone else's files. So the folder
    must resolve to exactly the folder named, as seen from the resolved VAF_Projects: a link
    at either step changes the resolved path, wherever it points (`folder_where_it_lies`).
    The one link that resolves to its own name is a loop, and `mkdir` refuses it like a plain
    file of that name.

    Returns that REAL path (VAF_Projects resolved, the two names as they are), which is what a
    writer passes to `open_for_write(..., expect_folder=)`: a check made here is old by the
    time the bytes arrive (a cloud fetch, a container copy), and the folder can be swapped
    for a link in between. Ask this right before each write, and let the open compare the
    folder handle's kernel path with the answer, so a swap in between is refused, not
    followed."""
    root = get_user_projects_root(user_scope_id)
    if root is None:
        return None
    real = folder_where_it_lies(root / "Downloads")
    if real is None:
        raise PathEscape("the Downloads folder or its account folder is a link")
    try:
        real.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        raise PathEscape("Downloads is not a folder") from None
    return real


def own_folder_for_write(folder) -> Optional[str]:
    """The REAL path a file in ``folder`` must be written in, or None for a folder outside
    ``VAF_Projects``, which has no such rule. `path_jail.open_for_write` asks it for every file
    whose writer passed no ``expect_folder``.

    Below ``VAF_Projects`` the account's and the chat's folder (or the project folder that lies
    in their place) must be ordinary folders, and a folder further in must stay in them: a link
    there may lead to another place in the same chat's folder, as for an upload
    (`chat_folder_for_write`). Raises `PathEscape` otherwise, saying which folder and what to do.
    In a flat folder from before the per-account level the first name is the chat's.

    Decided by the folders themselves (`_relative_in`, `folder_below`), not by the spelling:
    another case or Unicode form on a volume that ignores them, ``//home`` or a second way to
    ``VAF_Projects`` names the same folder, and the answer is spelled as it is on the disk.

    NAMED BOUNDARIES: a path that never passes ``VAF_Projects`` (a link the person keeps
    elsewhere, the real path of a project outside) is not such a folder. A flat folder whose name
    is 8 or 32 hex digits is read as an account's: nothing on the disk tells the two apart, and
    the account's reading is the stricter one."""
    import os
    from vaf.core.path_jail import _within
    from vaf.core.platform import Platform
    projects = Platform.documents_dir() / "VAF_Projects"
    parts = _relative_in(Path(os.path.abspath(folder)), projects)
    if parts is None:
        return None
    base = real_folder(projects)

    def ordinary(*names) -> str:
        try:
            return folder_below(base, names)
        except PathEscape:
            raise PathEscape(
                f"{projects.joinpath(*names)} is a link or no folder, and files below "
                "VAF_Projects are saved only in ordinary folders. Replace it with an ordinary "
                "folder, or name the folder it leads to by its own path") from None
    own = parts[:1]
    lies = ordinary(*own)
    if own and ACCOUNT_FOLDER.fullmatch(os.path.basename(lies).lower()):
        own = parts[:2]
        lies = ordinary(*own)
    if parts == own:
        return lies
    real = real_folder(os.path.join(lies, *parts[len(own):]))
    if not _within(Path(real), Path(lies)):
        raise PathEscape(f"a link in it leads out of {lies}. Save into an ordinary folder, or "
                         "name the folder the link leads to by its own path")
    return real


def chat_folder_for_write(folder, subpath: str = "") -> str:
    """The REAL path of a chat's folder, made when it is missing, or of ``subpath`` in it: what
    a writer of a file there passes to `open_for_write(..., expect_folder=)`. The one answer for
    every lane that saves into a chat or account folder by itself: the editor's draft, the
    sandbox's exported files, uploads and attachments, the Veyllo App's files, a room's shared
    files, the folder's display label.

    Below ``VAF_Projects`` every level is judged by `folder_below`: a link at the account's
    folder, the chat's or one the lane adds (``drafts``, ``attachments``) raises `PathEscape`,
    because whoever works in these folders (a sandbox environment, the coder's shell) can
    replace them. ``VAF_Projects`` itself, and a home or Documents folder above it, may be a
    link: they are the person's own. A ``subpath`` is an existing folder a request names, held
    inside the folder by `contained_path`; a link in it that stays inside the chat's folder
    leads where it points. A folder outside ``VAF_Projects`` (a project recorded before the per-chat
    folders) is taken as it resolves.

    Ask it right before the write: the open compares the folder it opened with this answer, so
    a folder replaced in between is refused.

    NAMED BOUNDARY: not on the facade. The folder layout is VAF's own; an application keeps its
    own folders and passes their real path to ``vaf.open_for_write(expect_folder=)``."""
    import os
    from vaf.core.platform import Platform
    projects = Platform.documents_dir() / "VAF_Projects"
    parts = _relative_in(Path(folder), projects)
    if parts is None:
        os.makedirs(folder, exist_ok=True)
        real = os.path.realpath(folder)
    else:
        os.makedirs(projects, exist_ok=True)
        real = folder_below(real_folder(projects), parts, create=True)
    if not str(subpath or "").strip():
        return real
    inner = contained_path(real, subpath, must_exist=True)
    # Compared as text: a folder replaced by a link still is "the same folder" to the disk.
    if Path(real) not in (inner, *inner.parents):
        raise PathEscape("the folder was replaced while it was looked up")
    return str(inner)


def get_session_attachments_dir(
    session_id: Optional[str],
    user_scope_id: Optional[str] = None,
    create: bool = True,
) -> Optional[Path]:
    """Per-chat folder for uploaded image attachments: VAF_Projects/<uid8>/<session_id>/attachments/.

    Images are stored here as FILES (not base64 inline in session.json) so the chat stays lean,
    the agent can reference them by path (list_files / read_file / analyze_image), and the WebUI
    can serve them via /api/file. Takes user_scope_id EXPLICITLY (unlike get_session_workspace_dir,
    which reads it from saved session metadata) so it is correct on the very FIRST turn — before
    the session has been persisted with its scope. Falls back to the un-scoped
    VAF_Projects/<session_id>/ for the local-admin / no-scope case, matching get_session_workspace_dir.
    Returns None without a usable session_id, and while nobody can say which folder is the
    account's (`account_names.account_key`); with create=True the folder is created, and None
    is the answer as well when it cannot be, or when it or the chat's folder is a link."""
    folder = chat_folder_name(session_id)
    if not folder:
        return None
    try:
        base = get_user_projects_root(user_scope_id)
        if base is not None:
            base = base.parent / (former_account_folder(user_scope_id, folder) or base.name)
    except AccountFolderUndecided:
        return None
    if base is None:
        from vaf.core.platform import Platform
        base = Platform.documents_dir() / "VAF_Projects"
    target = base / folder / "attachments"
    if create:
        try:
            chat_folder_for_write(target)
            _apply_channel_workspace_label(target.parent, session_id)
        except Exception:
            return None
    return target


# The largest file a chat takes as an attachment. 100 MB raw leaves the web server's 200 MB
# WebSocket frame headroom after base64's ~1.37x inflation; the web UI asks the same number
# before it encodes.
MAX_ATTACHMENT_BYTES = 100 * 1024 * 1024


def save_chat_attachment(data: bytes, name: str, suffix: str, session_id: Optional[str],
                         user_scope_id: Optional[str], *, only_copy: bool = False) -> Optional[str]:
    """Saves a file attached to a chat in its attachments folder and returns the path, or None
    when the chat has no usable folder (`get_session_attachments_dir`). ``name`` is without the
    ``suffix``; only plain characters of both reach the disk, and a time stamp with a random
    part makes the file a new one every time. A write that fails is raised and leaves no file.
    ``only_copy`` waits until the bytes are on the disk itself: the caller drops its own then.

    The one writer of these files: chat pictures, attached documents, and a cloud file shown
    in the document viewer.

    NAMED BOUNDARY: not on the facade, like `chat_folder_for_write`: the folder layout is VAF's
    own. An application keeps its own folders and writes with ``vaf.open_for_write``."""
    import os
    from vaf.core.path_jail import discard_written, open_for_write
    folder = get_session_attachments_dir(session_id, user_scope_id, create=True)
    if folder is None:
        return None
    stem = re.sub(r'[^A-Za-z0-9._-]', '_', name)[:60] or "document"
    ending = re.sub(r'[^A-Za-z0-9._-]', '_', suffix)
    path = folder / f"{int(time.time())}_{uuid.uuid4().hex[:8]}_{stem}{ending}"
    with open_for_write(path, "wb", exclusive=True,
                        expect_folder=chat_folder_for_write(folder)) as file:
        try:
            file.write(data)
            file.flush()
            if only_copy:
                os.fsync(file.fileno())
        except OSError:
            discard_written(path, file)
            raise
    return str(path)


def attachments_on_disk(entries: List[Dict[str, Any]],
                        chat: Session) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The entries of ``chat``'s attachment list (`attachment_list.with_ids`) without the bytes
    older versions kept in them, and the files written for that, which the caller removes when
    the list is not stored (`discard_attachments`).

    Such an entry can hold the only copy: the ``path`` of a cloud file was a label, and a file
    on this computer can be gone. Those bytes are saved with the chat first, and ``path`` names
    the file. It goes to the account the chat belongs to, whoever acts in it: an administrator
    can open a member's chat, and the member could not read a file in the administrator's
    folder. A PDF is saved as one, whatever the entry is called: an Office file's bytes were
    once stored as the PDF made for the viewer, under the Office name. What cannot be saved, or is on the list of files known to be dangerous, stays in
    the entry as it is."""
    import base64
    import logging
    import os
    from vaf.core.attachment_list import as_stored
    from vaf.core.threat_db import refuse_known_bad
    result, written = [], []
    for entry in entries:
        data, path = entry.get("data"), entry.get("path")
        if data and not (isinstance(path, str) and os.path.isabs(path) and os.path.isfile(path)):
            name = str(entry.get("name") or "")
            try:
                raw = base64.b64decode(data.split(",", 1)[-1], validate=True)
                suffix = ".pdf" if raw.startswith(b"%PDF-") else Path(name).suffix or ".bin"
                saved = None if refuse_known_bad(raw, filename=name, origin="web_chat") else (
                    save_chat_attachment(raw, Path(name).stem, suffix, chat.id,
                                         _owner_in({"metadata": chat.metadata}), only_copy=True))
            except (AttributeError, ValueError, PathEscape, OSError) as e:
                logging.getLogger(__name__).warning("the file of an attachment stays in its chat: %s", e)
                saved = None
            if not saved:
                result.append(entry)
                continue
            written.append(saved)
            entry = {**entry, "path": saved}
        result.append(as_stored(entry))
    return result, written


def discard_attachments(paths: List[str]) -> None:
    """Removes files saved for a list that was then not stored: no chat names them, so nobody
    would find them again."""
    import os
    for path in paths:
        try:
            os.unlink(path)
        except OSError:
            pass


def path_in_folder(path, folder) -> bool:
    """Whether ``path`` lies in ``folder``, decided by the folders themselves: on a
    case-insensitive volume (macOS's default) ``ATTACHMENTS/x.xlsx`` opens the upload under
    ``attachments/`` while the two spellings compare as different paths, and
    ``os.path.realpath`` does not correct the case there."""
    return _relative_in(Path(path), Path(folder)) is not None


def _relative_in(path: Path, folder: Path) -> Optional[Tuple[str, ...]]:
    """The parts of ``path`` below ``folder`` (``()`` for the folder itself), None when it
    does not lie there; compared as paths first, then by the folders themselves."""
    import os
    try:
        return path.relative_to(folder).parts
    except ValueError:
        pass
    try:
        if not folder.is_dir():
            return None
        # From the top: a link further down may lead back to ``folder``.
        for parent in reversed(path.parents):
            if parent.is_dir() and os.path.samefile(parent, folder):
                return path.parts[len(parent.parts):]
    except OSError:
        return None
    return None


def is_chat_attachment(path, *, user_scope_id: Optional[str]) -> bool:
    """Whether ``path`` is a file the person attached to one of their chats: it lies in the
    ``attachments`` folder of a chat folder (`get_session_attachments_dir`) under the
    caller's own root, the one ``user_scope_id`` names (``VAF_Projects/<uid8>/<chat>/
    attachments/``), or in the flat ``VAF_Projects/<chat>/attachments/`` of a chat from
    before the per-account folders; for the machine owner also under an earlier owner scope
    (`former_account_folder`); without a scope, the local admin's ``VAF_Projects``,
    whose chats sit there directly or under an account's folder. Another account's
    ``<uid8>`` folder never counts for a scoped caller; that account's files are the write
    jail's to refuse. Decided on the real path, by the folders themselves (`path_in_folder`),
    and the folder's name ignoring case. Every widening only ever answers "attachment" more
    often: the safe direction, a copy instead of a write. Independent of any chat id, so a
    lane that runs without one (a workflow step, a sub-agent, an automation) still never
    writes an attachment. Never raises."""
    import os
    from vaf.core.config import former_owner_scopes, get_local_admin_scope_id
    from vaf.core.platform import Platform
    try:
        projects = Platform.documents_dir() / "VAF_Projects"
        roots = [(projects, (1, 2))]
        try:
            own = get_user_projects_root(user_scope_id)
            if own is not None:
                former = (former_owner_scopes() if str(user_scope_id) == get_local_admin_scope_id()
                          else ())
                roots = [(own, (1,)), (projects, (1,)),
                         *((projects / account_key(s, claim=False), (1,)) for s in former)]
        except AccountFolderUndecided:
            pass                                # any account's then: the wider answer
        real = Path(os.path.realpath(path))
        for root, depths in roots:
            parts = _relative_in(real, Path(os.path.realpath(root)))
            # <chat>/attachments/...; without a scope also <uid8>/<chat>/attachments/...
            if parts is not None and any(len(parts) > d + 1 and parts[d].casefold() == "attachments"
                                         for d in depths):
                return True
    except (OSError, ValueError, RuntimeError):
        return False
    return False


def chat_attachment_workspace(path, session_id: Optional[str], *,
                              user_scope_id: Optional[str]) -> Optional[Path]:
    """Where the edit of a chat attachment lands: the workspace of the chat ``session_id``
    when ``path`` is an attachment (`is_chat_attachment`), None for any other file and
    without a chat. The caller checks first that ``session_id`` is the caller's chat.

    An attachment is the file the agent was given as text when it arrived, so it is never
    written: the agent's spreadsheet tool and the grid editor both put the edit into the
    chat's own copy (`file_revision.workspace_copy_path`), and the text the agent holds
    stays true.

    NAMED BOUNDARY: not on the facade. An embedder decides its own output folders, and
    `docs/EMBEDDING.md` tells it to write `WorkbookEdit.data` itself after containing the
    path; this is VAF's own rule for its chats.

    Raises `PathEscape` for an attachment in a chat that has no folder to save into
    (`chat_output_dir`)."""
    if not str(session_id or "").strip() or not is_chat_attachment(
            path, user_scope_id=user_scope_id):
        return None
    try:
        return chat_output_dir(session_id, user_scope_id=user_scope_id)
    except PathEscape:
        raise
    except (OSError, ValueError, RuntimeError):
        return None


def read_workspace_label(folder: Path) -> Optional[str]:
    """User-set display label from <folder>/.vaf_workspace.json, or None. Fully exception-guarded.
    Read in the folder itself (`folder_where_it_lies`), never through a link."""
    from vaf.core.path_jail import open_for_read
    from vaf.core.secure_store import read_past_a_writer
    try:
        real = folder_where_it_lies(folder)
        if real is None or not (real / WORKSPACE_LABEL_FILE).is_file():
            return None
        p = real / WORKSPACE_LABEL_FILE

        def _read() -> bytes:
            with open_for_read(p, expect_folder=real) as f:
                return f.read()
        label = str((json.loads(read_past_a_writer(p, _read)) or {}).get("label") or "").strip()
        return label or None
    except Exception:
        return None


def write_workspace_label(folder: Path, label: str) -> bool:
    """Set the workspace display label (a small dotfile INSIDE the workspace, so it survives session
    deletion -> orphans stay renamable). Never renames the folder. Atomic write, only into the
    folder itself (`chat_folder_for_write`, `replace_below`) and never through a link. Returns
    success."""
    try:
        folder = Path(folder)
        if not folder.is_dir():
            return False
        label = str(label or "").strip()[:200]
        replace_below(chat_folder_for_write(folder), WORKSPACE_LABEL_FILE,
                      json.dumps({"label": label}, ensure_ascii=False).encode("utf-8"))
        return True
    except Exception:
        return False


def _apply_channel_workspace_label(workspace_root: Path, session_id: Optional[str]) -> None:
    """Give a freshly-created messaging-channel workspace a friendly display label
    ('Telegram'/'WhatsApp'/'Discord') instead of the raw 'telegram_<id>' folder name.
    The on-disk folder is never renamed (rename = label only, by design). Idempotent: a
    user-set (or already-applied) label is never overwritten. Fully exception-guarded."""
    try:
        sid = str(session_id or "")
        label = None
        for channel in CHAT_CHANNELS:
            if sid.startswith(f"{channel}_"):
                label = CHANNEL_LABELS[channel]
                break
        if not label:
            return
        if not (Path(workspace_root) / WORKSPACE_LABEL_FILE).exists():
            write_workspace_label(workspace_root, label)
    except Exception:
        pass


def resolve_workspace_display_name(folder: Path, session_id: str, live_title: Optional[str]) -> str:
    """Display-name precedence (locked decision: rename = display label only):
    explicit label file -> the linked live session's title -> the folder name (== session_id).
    Works for orphans (no live session) because it never requires one."""
    label = read_workspace_label(folder)
    # The name of a messenger is what the folder got when it was made, the same for each of its
    # chats: the chat's own title says more.
    if label and not (live_title and label in CHANNEL_LABELS.values()):
        return label
    if live_title and str(live_title).strip():
        return str(live_title).strip()
    return str(session_id)


def list_sessions(user_scope: Optional[str] = None, *, limit: int = 50) -> List[Dict]:
    """One account's conversations, newest first: the list an application shows to pick a
    chat from, and the ids `vaf.Agent(session=...)` and `Agent.load_session_context`
    accept for that account.

    No rooms, no messenger or thinking chats and no hidden ones. A chat without an owner is
    the machine owner's (`is_session_owner`). Only None is the machine owner, never every
    account: any other value is validated as `vaf.Agent(user_scope=...)` validates it
    (`identity_binding.parse_user_scope`), so a blank, whitespace or malformed scope raises
    ValueError instead of answering with the machine owner's chats, and the two accept the
    same scopes in the same canonical spelling. Each row is a dict with ``id``, ``name``,
    ``created_at``, ``updated_at``, ``model``, ``message_count``, ``summary`` and
    ``metadata``. ``limit`` counts the account's conversations, after the filter;
    ``limit <= 0`` gives ``[]``.
    """
    from vaf.core.identity_binding import parse_user_scope
    account = None if user_scope is None else str(parse_user_scope(user_scope))
    return SessionManager().list_conversations(account, int(limit))


@session_app.command("list")
def list_sessions_command(
    limit: int = typer.Option(20, "--limit", "-n", help="Maximum sessions to show")
):
    """List all saved sessions."""
    from vaf.core.terminal_text import TerminalConsole
    from rich.table import Table
    from rich.text import Text
    
    console = TerminalConsole()
    manager = get_manager()
    sessions = manager.list(limit=limit)
    
    if not sessions:
        console.print("[yellow]No saved sessions found.[/yellow]")
        return
    
    table = Table(title="Saved Sessions", show_header=True)
    table.add_column("ID", style="cyan")
    table.add_column("Name")
    table.add_column("Messages", justify="right")
    table.add_column("Updated")
    table.add_column("Summary")
    
    for s in sessions:
        updated = s["updated_at"][:10] if s["updated_at"] else "?"
        table.add_row(
            s["id"],
            Text(s["name"][:30]),
            str(s["message_count"]),
            updated,
            Text(s["summary"][:40]),
        )
    
    console.print(table)


@session_app.command("load")
def load_session(
    session_id: str = typer.Argument(..., help="Session ID to load")
):
    """Load a saved session."""
    from vaf.core.terminal_text import TerminalConsole, escape_markup
    
    console = TerminalConsole()
    manager = get_manager()
    
    try:
        session = manager.load(session_id)
        console.print(f"[green]✓ Loaded session: {escape_markup(session.name)} ({len(session.messages)} messages)[/green]")
    except FileNotFoundError:
        console.print(f"[red]✗ Session not found: {session_id}[/red]")
        raise typer.Exit(1)


@session_app.command("delete")
def delete_session(
    session_id: str = typer.Argument(..., help="Session ID to delete"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
    for_good: bool = typer.Option(False, "--for-good", help="Delete it with its attachments; it "
                                                            "cannot be brought back")
):
    """Delete a saved session. It can be brought back for a while (`vaf session restore`)."""
    from vaf.core import deleted_chats
    from vaf.core.terminal_text import TerminalConsole, escape_markup
    
    console = TerminalConsole()
    manager = get_manager()
    
    if not force:
        if not typer.confirm(deleted_chats.question(session_id, for_good=for_good)):
            console.print("[yellow]Cancelled.[/yellow]")
            return
    
    try:
        gone = manager.delete(session_id, for_good=for_good)
    except ChatNotRemoved as e:
        console.print(f"[red]✗ {escape_markup(str(e))}[/red]")
        raise typer.Exit(1)
    if gone:
        console.print(f"[green]✓ Deleted session: {session_id}[/green]")
        until = deleted_chats.recoverable_until(session_id)
        if until:
            console.print(f"It can be brought back until {_local_day(until)}: "
                          f"vaf session restore {session_id}", markup=False)
        else:
            console.print("It cannot be read, so VAF keeps it and cannot say when it can come back."
                          if deleted_chats.kept_unreadable(session_id) else "It is gone for good.")
    else:
        console.print(f"[red]✗ Session not found: {session_id}[/red]")


def _local_day(iso: Optional[str]) -> str:
    try:
        return datetime.fromisoformat(str(iso)).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return "?"


def _machine_owner() -> str:
    # The terminal has no sign-in: whoever is at it is the machine owner, and no command shows
    # the deleted chats of another account.
    from vaf.core.identity_binding import resolve_owner_identity
    return resolve_owner_identity().scope


@session_app.command("deleted")
def deleted_sessions_command():
    """List your deleted sessions that can still be brought back."""
    from vaf.core import deleted_chats
    from vaf.core.terminal_text import TerminalConsole

    console = TerminalConsole()
    if deleted_chats.keep_days() == 0:
        console.print("Deleted sessions are not kept on this installation.")
        return
    rows = get_manager().list_deleted(_machine_owner())
    if not rows:
        console.print("No deleted sessions.")
        return
    for row in rows:                # lines and no table: one cut the days off at 80 columns
        console.print(" ".join(row["name"].split())[:70], markup=False, highlight=False)
        console.print(f"  id {row['id']}", markup=False, highlight=False)
        console.print(f"  entry {row['entry']}", markup=False, highlight=False)
        count = row["message_count"]
        console.print(f"  deleted {_local_day(row['deleted_at'])}, " + (
            f"stays until {_local_day(row['until'])}, {count} message{'' if count == 1 else 's'}"
            if row["readable"] else "cannot be read now"), markup=False, highlight=False)
    console.print("Bring one back: vaf session restore <entry>", markup=False)


@session_app.command("restore")
def restore_session_command(
    entry: str = typer.Argument(..., help="The entry from `vaf session deleted`, or the session's id for "
                                     "the one deleted last")
):
    """Bring one of your deleted sessions back into the list."""
    from vaf.core.deleted_chats import DeletedChatError
    from vaf.core.terminal_text import TerminalConsole, escape_markup

    console = TerminalConsole()
    try:
        manager, owner = get_manager(), _machine_owner()
        named = next((r["entry"] for r in manager.list_deleted(owner) if r["id"] == entry), entry)
        session_id = manager.restore_deleted(named, owner)
    except (DeletedChatError, OSError) as e:
        console.print(f"[red]✗ {escape_markup(str(e))}[/red]")
        raise typer.Exit(1)
    if session_id is None:
        console.print(f"[red]✗ No deleted session of that name: {escape_markup(entry)}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]✓ The session is back: {session_id}[/green]")


@session_app.command("purge")
def purge_sessions_command(
    entry: str = typer.Argument(None, help="The entry from `vaf session deleted`"),
    everything: bool = typer.Option(False, "--all", help="All of your deleted sessions"),
    unreadable: bool = typer.Option(False, "--unreadable", help="The deleted sessions of this "
                                    "installation that cannot be read and are on nobody's list"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation")
):
    """Delete your deleted sessions for good, with their attachments."""
    from vaf.core.terminal_text import TerminalConsole, escape_markup

    console = TerminalConsole()
    from vaf.core import deleted_chats
    manager = get_manager()
    if [bool(entry), everything, unreadable].count(True) != 1:
        console.print("[red]✗ Name one entry, or --all, or --unreadable.[/red]")
        raise typer.Exit(2)
    if unreadable and not (count := len(deleted_chats.unreadable(manager))):
        console.print("There are none that cannot be read.")
        return
    if not force and not typer.confirm(
            "Delete all your deleted sessions for good?" if everything
            else f"Delete {count} unreadable deleted session(s) for good? Nobody can say whose they are."
            if unreadable else f"Delete {entry} for good?"):
        console.print("[yellow]Cancelled.[/yellow]")
        return
    try:
        gone = deleted_chats.delete_unreadable(manager) if unreadable else \
            manager.delete_deleted(None if everything else entry, _machine_owner())
    except deleted_chats.DeletedChatError as e:
        console.print(f"[red]✗ {escape_markup(str(e))}[/red]")
        raise typer.Exit(1)
    if not gone and entry:
        console.print(f"[red]✗ No deleted session of that name: {escape_markup(entry)}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]✓ Deleted for good: {gone}[/green]")


@session_app.command("export")
def export_session(
    session_id: str = typer.Argument(..., help="Session ID to export"),
    format: str = typer.Option("markdown", "--format", "-f", help="Export format (markdown, json)"),
    output: str = typer.Option(None, "--output", "-o", help="Output file path")
):
    """Export a session to file."""
    from vaf.core.terminal_text import TerminalConsole
    
    console = TerminalConsole()
    manager = get_manager()
    
    try:
        session = manager.load(session_id)
        content = manager.export(session, format=format)
        
        if output:
            with open(output, 'w', encoding='utf-8') as f:
                f.write(content)
            console.print(f"[green]✓ Exported to: {output}[/green]")
        else:
            # The session as written, in one write: no markup, no emoji codes, no wrapping
            # at the console width (a wrapped JSON export no longer parsed).
            console.print(content, markup=False, highlight=False, emoji=False, soft_wrap=True)
            
    except FileNotFoundError:
        console.print(f"[red]✗ Session not found: {session_id}[/red]")
        raise typer.Exit(1)


@session_app.command("search")
def search_sessions(
    query: str = typer.Argument(..., help="Search query"),
    limit: int = typer.Option(10, "--limit", "-n", help="Maximum results")
):
    """Search your own sessions by content."""
    from vaf.core.terminal_text import TerminalConsole, escape_markup
    from rich.table import Table
    from rich.text import Text
    from vaf.core.identity_binding import resolve_owner_identity

    console = TerminalConsole()
    manager = get_manager()

    # The CLI has no authentication: the local user is the machine owner, so the
    # search runs under the owner's scope rather than over the whole store.
    results = manager.search(query, limit=limit, user_scope_id=resolve_owner_identity().scope)

    if not results:
        console.print(f"[yellow]No sessions found matching: {escape_markup(query)}[/yellow]")
        return
    
    table = Table(title=f"Search Results: '{escape_markup(query)}'")
    table.add_column("Session ID", style="cyan")
    table.add_column("Name")
    table.add_column("Role")
    table.add_column("Match")
    
    for r in results:
        table.add_row(
            r["session_id"],
            Text(r["session_name"][:20]),
            r["role"],
            Text(r["match"][:50] + ("..." if len(r["match"]) > 50 else "")),
        )
    
    console.print(table)




def is_app_row_id(session_id: Any) -> bool:
    """Whether an id is the Veyllo App room's row id, which no session loader may take."""
    return str(session_id or "").startswith("app:")


def first_conversation_id(rows: List[Dict]) -> Optional[str]:
    """The id of the first row of a chat list that is a conversation: never an agent room,
    never the Veyllo App room. What a surface picks on its own (the connect auto-load) comes
    from here; ``rows[0]`` is a room for anybody who is in one."""
    for row in rows or []:
        if row.get("kind") in ("room", "app_room") or is_app_row_id(row.get("id")):
            continue
        sid = str(row.get("id") or "")
        if sid and not sid.startswith("room:"):
            return sid
    return None


def _app_room_rows(user_scope_id: Optional[str] = None) -> List[Dict]:
    """The Veyllo App room's row, for an account with a paired device; none otherwise. Never
    raises: a damaged device list must not cost the sidebar its conversations."""
    if not user_scope_id:
        return []
    try:
        from vaf.core.app_link import room
        row = room.list_row(user_scope_id)
    except Exception:
        return []
    return [row] if row else []


def _room_rows(user_scope_id: Optional[str] = None) -> List[Dict]:
    """The agent rooms a chat surface shows above the conversations.

    LIVE rooms only: a closed one is over and drops out, which is the only way a person
    has to clear this list. Its transcript stays readable through `vaf a2a log` and
    `vaf a2a export`.

    Both local lanes are looked up, because "my rooms" means the ones my agent joined
    AND the ones I joined from a terminal - they are different participants by design,
    and a person does not think of them as two lists.

    Never raises: a chat sidebar that cannot draw because a room directory is damaged
    would be a worse failure than a missing row.
    """
    try:
        from vaf.core.a2a.room import joined_rooms, participant_key
    except Exception:
        return []

    rows: List[Dict] = []
    seen = set()

    def _last_frame(room) -> Tuple[float, Optional[Dict]]:
        """The newest conversation frame, for a list that shows what was said last: the
        same frames the count reads, the same kinds the room view shows."""
        try:
            from vaf.core.a2a.room import NON_CONVERSATION_KINDS, derive_peer_id
            human = derive_peer_id(participant_key("cli", user_scope_id), room.room_id)
            # Conversation frames only, the same filter the unread count applies: a
            # bookkeeping frame (a ping, a cursor) is not "they spoke", and it must not
            # reopen a room the person marked done.
            frames = [f for f in room.store.frames() if f.kind not in NON_CONVERSATION_KINDS]
            last_ts = float(frames[-1].ts) if frames else 0.0
            for frame in reversed(frames):
                text = str((frame.body or {}).get("text") or "").strip()
                if not text:
                    continue
                return last_ts, {"kind": frame.kind, "text": text[:160], "sender": frame.sender,
                                 "mine": frame.sender == human, "ts": float(frame.ts)}
            return last_ts, None
        except Exception:
            return 0.0, None

    def _human_unread(room) -> int:
        """What the PERSON has not looked at yet, from their own reading position.

        The sidebar is the person's surface, so its badge must not count the
        AGENT'S backlog: that number stayed red after the person had read
        everything, because the agent's cursor only moves when its turn runs.
        The person's cursor is the cli lane's - the browser and the terminal
        share it on purpose - and it needs no membership: a reading position is
        the reader's own file. Bookkeeping frames, the room's own check-in lane
        and the person's own words are not news: the badge may only count what
        the room view would actually show as new. It counted `ping` frames once,
        which the view deliberately hides - so the dot lit up, the person opened
        the room, and nothing new was there.
        """
        try:
            from vaf.core.a2a.room import NON_CONVERSATION_KINDS, derive_peer_id
            human = derive_peer_id(participant_key("cli", user_scope_id), room.room_id)
            position = room.store.cursor(human)
            return len([f for f in room.store.read_since(position)
                        if f.kind not in NON_CONVERSATION_KINDS and f.sender != human])
        except Exception:
            return 0

    for lane in ("agent", "cli"):
        try:
            key = participant_key(lane, user_scope_id)
            for room, identity in joined_rooms(key):
                if room.room_id in seen:
                    continue
                seen.add(room.room_id)
                # A CLOSED room leaves this list. It is a live list of conversations a
                # person can still take part in, and a closed one is over: nothing more
                # can be written to it by anybody, including its host.
                #
                # The transcript is not lost and the promise it was closed under still
                # holds - `vaf a2a log <id>` and `vaf a2a export <id>` read it forever.
                # What was missing was any way to CLEAR the list at all: closing left
                # the row standing, so the bin promised removal and delivered a label.
                if room.closed:
                    continue
                last_ts, last = _last_frame(room)
                rows.append({
                    "id": f"room:{room.room_id}",
                    "kind": "room",
                    "room_id": room.room_id,
                    "name": room.manifest.get("topic") or room.room_id,
                    "room_kind": room.kind,
                    "role": identity.role,
                    "peer": identity.peer_id,
                    "unread": _human_unread(room),
                    "members": len(room.members()),
                    "closed": bool(room.closed),
                    "updated_at": "",
                    "message_count": len(room.store.frames()),
                    # For the inbox: when the room last spoke and what it said. The sidebar
                    # keeps sorting by its own rule, so `updated_at` stays as it is.
                    "last_ts": last_ts,
                    "last": last,
                })
        except Exception:
            continue
    # Rooms that have INVITED this person and are waiting for the answer. They are
    # not members yet and the row says so (`invited`), which is what lets the surface
    # draw the door instead of the room. Every consumer that reads this list to
    # decide MEMBERSHIP must skip such rows: `member_room_ids` below is that filter,
    # and the one answer to "is this user in that room" stays this function.
    try:
        from vaf.core.a2a.room import invited_rooms
        for room, invitation in invited_rooms(user_scope_id):
            if room.room_id in seen:
                continue
            seen.add(room.room_id)
            rows.append({
                "id": f"room:{room.room_id}",
                "kind": "room",
                "room_id": room.room_id,
                "name": room.manifest.get("topic") or room.room_id,
                "room_kind": room.kind,
                "role": "",
                "peer": "",
                "unread": 0,
                "members": len(room.members()),
                "closed": False,
                "updated_at": "",
                "message_count": 0,
                "invited": True,
                "invited_by": invitation.get("minted_by_label") or "",
                "invitation_id": invitation.get("id") or "",
                "expires_at": float(invitation.get("expires_at") or 0.0),
            })
    except Exception:
        pass
    # An open invitation stands above everything: it is the one row waiting for an
    # answer. Then the rooms with news, then the rest by id.
    rows.sort(key=lambda row: (0 if row.get("invited") else 1, -row["unread"], row["room_id"]))
    return rows


def member_room_ids(user_scope_id: Optional[str] = None) -> set:
    """The rooms this person is IN, as opposed to merely invited into.

    The same rows `_room_rows` builds, minus the invitations: the sidebar shows both,
    but reading a transcript, speaking, or opening the shared folder is for members.
    Five commands asked `_room_rows` this question with the same comprehension;
    when the invited rows arrived, every one of them would have let an invitee in.
    """
    return {row["room_id"] for row in _room_rows(user_scope_id) if not row.get("invited")}


def _matched_words(terms, text) -> List[str]:
    """The surface forms in `text` that the folded query terms hit.

    Lives next to the search because it answers the same question one step
    further on: not "does this match" but "which words did", which is what a
    highlight needs to be able to draw.
    """
    import re

    from vaf.core.cross_chat import _term_hits_word, fold

    out: List[str] = []
    # Over the ORIGINAL text, folding only for the comparison: `tokenize` returns
    # folded words, and handing "pruefung" to a highlight that has to find
    # "Prüfung" in the rendered message would mark nothing.
    for surface in re.findall(r"\w+", text or "", flags=re.UNICODE):
        folded = fold(surface).lower()
        if not folded:
            continue
        if any(_term_hits_word(term, folded) for term in terms):
            if surface not in out:
                out.append(surface)
    return out[:12]


def _passage_span(terms, content: str) -> List[int]:
    """`[start, end)` of the window `cross_chat._excerpt` would quote, on the RAW text.

    `_excerpt` builds its window on a whitespace-collapsed, folded copy, so its
    offsets do not address the original message. The viewer needs offsets that
    do, because it highlights the passage inside the message as rendered. Same
    window rule (`_SNIPPET_CHARS`, starting a third of it before the first
    match), applied to the text the reader is actually looking at.
    """
    import re

    from vaf.core.cross_chat import _SNIPPET_CHARS, _term_hits_word, fold

    position = -1
    for m in re.finditer(r"\w+", content or "", flags=re.UNICODE):
        folded = fold(m.group(0)).lower()
        if folded and any(_term_hits_word(term, folded) for term in terms):
            position = m.start()
            break
    if position < 0:
        return [0, min(len(content or ""), _SNIPPET_CHARS)]
    start = max(0, position - _SNIPPET_CHARS // 3)
    start = min(start, max(0, len(content) - _SNIPPET_CHARS))
    return [start, min(len(content), start + _SNIPPET_CHARS)]
