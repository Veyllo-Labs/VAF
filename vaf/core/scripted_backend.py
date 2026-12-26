# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A model you can run without a model: `vaf.ScriptedBackend`.

Pass one to `vaf.Agent(backend=...)` (or `CoreAgent(backend=...)`) and the agent's turns are
answered from a script you write instead of a provider: text, tool calls the engine really
runs, failures. The model's requests need no key, reach no network and book nothing as
spend (the tools, and the lanes named below, do what they always do). What it is for: testing an
integration offline, running a demo or an example in CI, building a UI before a model is
configured. See docs/EMBEDDING.md, "Running without a model: `vaf.ScriptedBackend`".

How a request is answered. Every STREAMED request is one of the turn's generation rounds and
takes the next step of the script. Every request that is not streamed is an aside the engine
makes around the turn (the routers, the intent and reply classifiers, a compaction, the
empty-stream fallback) and gets `aside`, consuming no step. That is the one rule the
hand-written fakes in VAF's own suite approximated by sniffing `stream` or `tools`; `tools`
is the wrong half, because a round under `set_allowed_tools([])` offers none. One aside is
streamed: `complete()`, because the one-shot primitive under it streams for every provider.
The agent marks that call (`as_aside`), so it gets `aside` too and takes no step.

Why a subclass of `APIBackendManager`. It sits in the exact slot the engine fills with a real
manager, so the public `chat_completion` around it stays real (the `llm_start` / `llm_end`
events reach the agent's listeners), and only `_chat_completion_impl` is replaced. That is
also the safety: the failover chain and the provider call live below that method, so a
scripted agent can never fall over to a configured real provider, whatever the
configuration says. `_record_call_usage` books nothing, because a scripted reply costs
nothing and an estimated price would trip an application's spend cap with money nobody spent.

Named boundaries:
- Only a `ScriptedBackend` instance is accepted as `backend=`. A real backend of your own is
  not a seam: the chunk protocol between the backend and the engine (control frames as JSON
  strings) is internal, and freezing it as a contract would freeze the engine. A custom
  OpenAI-compatible server has its own lane (EMBEDDING.md, "A note on custom
  OpenAI-compatible endpoints").
- It is reachable only by passing the object. No configuration value and no environment
  variable selects it, and `"scripted"` is not a provider: a setting that makes the product
  answer canned text would be a hazard.
- One backend serves one engine: the first engine that binds it owns it, and its events
  carry that engine's stamp. A second engine binding the same instance raises ValueError.
  A voice turn engine is an owner too: `VoiceTurnEngine(backend=...)` binds it the same way.
- The voice turn takes one through `VoiceTurnEngine(backend=...)`: its reply layer then
  answers from the script. Lanes that build their own backend from the configuration
  (vision, the librarian, sub-agents and workflows in a process of their own) do not see it
  and use the configured provider.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import json
import math
import re
import threading
import time
import weakref
from dataclasses import dataclass
from typing import Any, Callable, Optional, Union

from vaf.core.api_backend import APIBackendManager

__all__ = ["ScriptedBackend", "as_aside", "text_chunks"]

# Set while a request the engine makes is an aside although it is streamed (`complete()`).
# A context variable and not a flag on the backend: the call runs on a deadline worker in a
# copy of the caller's context, while the turn may be streaming a round on the same backend.
_ASIDE = contextvars.ContextVar("vaf_scripted_aside", default=False)


@contextlib.contextmanager
def as_aside():
    """Requests made inside this block are asides, streamed or not: they get the backend's
    `aside` and take no step of the script."""
    token = _ASIDE.set(True)
    try:
        yield
    finally:
        _ASIDE.reset(token)

# What starts a chunk the engine reads as something other than content: a control frame
# (`{` and a JSON object), its own failure status `[Error]` and the provider failure sentinel
# `[API Error from` (both `[`). See text_chunks.
_FRAME_STARTS = ("{", "[")

# A word with the blanks after it, or a run of blanks with no word before it (the text's
# start). Together they cover every character, so the chunks join back to the text.
_WORDS = re.compile(r"\S+\s*|\s+")


def text_chunks(text: str) -> list:
    """The deltas a scripted text step streams: `"".join(chunks) == text`, always.

    Split at whitespace, so `on_token` sees several deltas and a Stop can land between
    them. A chunk whose text, without its leading blanks, would start with `{` or `[` is cut
    right after that character, and the rest is a chunk of its own (cut again where needed).
    So no content chunk can be read as a control frame, as the engine's `[Error]` status or
    as the `[API Error from` failure sentinel: content stays content, whatever the script
    says.
    """
    chunks = []
    for word in _WORDS.findall(text):
        # Walked by index, never by slicing off the rest: a run of n brackets with no blank
        # between them is n chunks, and re-slicing the remainder for each made it O(n^2).
        pos, end = 0, len(word)
        while pos < end:
            lead = pos
            while lead < end and word[lead].isspace():
                lead += 1
            if lead < end and word[lead] in _FRAME_STARTS:
                chunks.append(word[pos:lead + 1])
                pos = lead + 1
                continue
            chunks.append(word[pos:])
            break
    return chunks


def _json_object(arguments) -> dict:
    """A plain JSON copy of tool arguments, or TypeError. Checked when the step is written,
    never in the middle of a turn."""
    if arguments is None:
        return {}
    if not isinstance(arguments, dict):
        raise TypeError("tool_call() arguments must be a dict of JSON values")
    try:
        return json.loads(json.dumps(arguments, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise TypeError(f"tool_call() arguments must be JSON-serialisable: {exc}") from None


class ScriptedBackend(APIBackendManager):
    """A scripted model for `Agent(backend=...)`: answers from your script, offline.

    ``replies`` is either a sequence of steps, one per streamed round of the turn, or ONE
    callable ``reply(request) -> step`` asked for every round, which never runs out. A bare
    string is not a script and raises TypeError (pass ``["text"]``).

    A step is a ``str`` (the round's text), a ``ScriptedBackend.tool_call(...)``, a list or
    tuple of them (several calls in one round), a ``ScriptedBackend.failure(message)``, or a
    callable ``step(request) -> step`` resolved when its round comes.

    ``aside`` (a ``str`` or a callable ``aside(request) -> str``) answers every request that
    is not streamed: the routers, classifiers, compaction and ``Agent.complete``. The
    default ``""`` makes those fall back to their own defaults and ``complete()`` return
    None.

    ``pace`` is the time in seconds to wait before every chunk of a round's text but its
    first, so an interface sees the text grow and a Stop can land in the middle of it, as
    with a real model. The default ``0.0`` waits nowhere; an ``aside`` never waits.

    A sequence that runs out fails the round with ``"no scripted reply left for round
    <n>"``, so the turn fails visibly (``last_turn.failed``, ``vaf.is_error_reply``).
    ``requests`` holds every request seen, rounds and asides, in order.
    """

    @dataclass(frozen=True)
    class Request:
        """One request the engine made: the messages as sent (a copy), the names of the
        tools it offered, and ``streamed``: True for one of the turn's streamed rounds,
        False for an aside (a request that is not streamed, and ``complete()``)."""

        messages: list
        tools: tuple
        streamed: bool

    @dataclass(frozen=True)
    class ToolCall:
        """A tool call step: ``text`` is streamed first (it may be empty), then the call."""

        name: str
        arguments: dict
        text: str = ""

    @dataclass(frozen=True)
    class Failure:
        """A failing round: streamed as the provider failure sentinel, so the turn fails."""

        message: str

    def __init__(self, replies=(), *, aside: Union[str, Callable[..., Any]] = "",
                 pace: float = 0.0):
        # The manager's shared state, without a key and without a provider client: there is
        # nothing to call. An empty config of its own keeps the manager from reading the
        # on-disk configuration for anything.
        self._init_state("scripted", config={}, caller_config=None)
        self.api_key = ""
        self.provider = None
        if isinstance(replies, (str, bytes)):
            raise TypeError("replies must be a sequence of steps or one callable, "
                            "not a single string (pass [text])")
        if callable(replies):
            self._reply: Optional[Callable] = replies
            self._steps: list = []
        else:
            try:
                steps = list(replies)
            except TypeError:
                raise TypeError("replies must be a sequence of steps or one callable") from None
            for step in steps:
                self._check_step(step)
            self._reply = None
            self._steps = steps
        self._script_len = len(self._steps)
        if not (isinstance(aside, str) or callable(aside)):
            raise TypeError("aside must be a str or a callable")
        self._aside = aside
        if isinstance(pace, bool) or not isinstance(pace, (int, float)):
            raise TypeError("pace must be a number of seconds")
        if not math.isfinite(pace) or pace < 0:
            raise ValueError("pace must be a finite number of seconds, 0 or more")
        self._pace = float(pace)
        self._lock = threading.Lock()
        self._requests: list = []
        self._rounds = 0
        self._calls = 0
        self._owner: Optional[weakref.ref] = None

    # ── writing a script ─────────────────────────────────────────────────────

    @staticmethod
    def tool_call(name: str, arguments: Optional[dict] = None, *, text: str = "") -> "ScriptedBackend.ToolCall":
        """A step that calls the tool ``name`` with ``arguments`` (a dict of JSON values),
        after streaming ``text``. TypeError for a name that is not text or arguments that
        are not JSON."""
        if not isinstance(name, str) or not name.strip():
            raise TypeError("tool_call() needs the tool's name as text")
        if not isinstance(text, str):
            raise TypeError("tool_call() text must be a str")
        return ScriptedBackend.ToolCall(name, _json_object(arguments), text)

    @staticmethod
    def failure(message) -> "ScriptedBackend.Failure":
        """A step that fails its round with ``message``, as a provider failure would."""
        return ScriptedBackend.Failure(str(message))

    @property
    def requests(self) -> tuple:
        """Every request seen so far, rounds and asides, in order (`Request` objects)."""
        with self._lock:
            return tuple(self._requests)

    # ── the manager's seams ──────────────────────────────────────────────────

    def _chat_completion_impl(self, messages, temperature=0.7, max_tokens=4096, stream=True,
                              model=None, tools=None, tool_choice=None,
                              served: Optional[dict] = None):
        is_round = bool(stream) and not _ASIDE.get()
        request = ScriptedBackend.Request(
            messages=copy.deepcopy(list(messages or [])),
            tools=_tool_names(tools),
            streamed=is_round,
        )
        # Recording a request and taking its step happen together, so `requests` and the
        # steps agree in order even when an aside runs on a deadline worker meanwhile.
        with self._lock:
            self._requests.append(request)
            if not is_round:
                step = None
            else:
                self._rounds += 1
                round_no = self._rounds
                if self._reply is not None:
                    step = self._reply
                elif self._steps:
                    step = self._steps.pop(0)
                else:
                    step = ScriptedBackend.Failure(
                        f"no scripted reply left for round {round_no} (the script had "
                        f"{self._script_len} step{'' if self._script_len == 1 else 's'})")
        if not is_round:
            text = self._aside(request) if callable(self._aside) else self._aside
            if text is None:
                text = ""
            if not isinstance(text, str):
                raise TypeError("aside(request) must return a str")
            if text:
                if stream:
                    # complete(), the one streamed aside: its collector reads the deltas the
                    # way a round's are read, so the text is chunked like a round's. One
                    # chunk that looks like a control frame would be dropped as one.
                    yield from text_chunks(text)
                else:
                    yield text
            return
        # A callable is asked when its round comes, outside the lock: it is the
        # application's code and may take its time. What it raises or returns wrongly fails
        # the round, and the failure names the round, so the script's author finds the step.
        if callable(step):
            try:
                step = step(request)
            except Exception as exc:
                raise RuntimeError(f"the scripted step for round {round_no} raised "
                                   f"{type(exc).__name__}: {exc}") from exc
            if callable(step) and not isinstance(step, (str, list, tuple)):
                raise TypeError(f"the scripted step for round {round_no} returned another "
                                "callable; it must return a step")
        try:
            self._check_step(step)
        except TypeError as exc:
            raise TypeError(f"the scripted step for round {round_no}: {exc}") from None
        yield from self._stream_step(step)

    def _record_call_usage(self, before, model, *, messages=None, out_units: int = 0,
                           served: Optional[dict] = None) -> None:
        """Books nothing: a scripted reply costs nothing, and the estimate the real manager
        books for a call without a provider report would count toward a spend cap."""
        return None

    @staticmethod
    def list_models(provider: str = "scripted") -> list:
        """No models to list, and no network call to list them."""
        return []

    # ── internals ────────────────────────────────────────────────────────────

    def _bind(self, engine) -> None:
        """Bind this backend to the engine that will use it; ValueError when another engine
        already did. One backend, one engine: its event sink carries that engine's stamp, so
        a second engine on it would send its turns' events to the first one's listeners.
        Bound for good, also after the first engine is gone: when an engine is collected
        depends on the garbage collector, and a refusal that depends on it would not be
        one an application can rely on. A weak reference, so the backend never keeps an
        engine alive."""
        with self._lock:
            if self._owner is not None and self._owner() is not engine:
                raise ValueError("this ScriptedBackend already serves another agent or "
                                 "voice turn engine; build one ScriptedBackend per agent "
                                 "or engine")
            self._owner = weakref.ref(engine)

    @staticmethod
    def _check_step(step) -> None:
        if isinstance(step, (str, ScriptedBackend.ToolCall, ScriptedBackend.Failure)):
            return
        if callable(step):
            return
        if isinstance(step, (list, tuple)) and step and all(
                isinstance(call, ScriptedBackend.ToolCall) for call in step):
            return
        if isinstance(step, (list, tuple)):
            raise TypeError("a scripted step that is a list must be a non-empty list of "
                            "tool_call(...) steps")
        raise TypeError(
            "a scripted step is a str, a tool_call(...), a non-empty list of tool_call(...), "
            f"a failure(...) or a callable, not {type(step).__name__}")

    def _paced(self, chunks):
        """The chunks of one round's text, `pace` seconds apart."""
        for index, chunk in enumerate(chunks):
            if index and self._pace:
                time.sleep(self._pace)
            yield chunk

    def _stream_step(self, step):
        if isinstance(step, str):
            yield from self._paced(text_chunks(step))
            return
        if isinstance(step, ScriptedBackend.Failure):
            yield f"[API Error from scripted: {step.message}]"
            return
        calls = [step] if isinstance(step, ScriptedBackend.ToolCall) else list(step)
        yield from self._paced([chunk for call in calls for chunk in text_chunks(call.text)])
        frames = []
        with self._lock:
            for index, call in enumerate(calls):
                self._calls += 1
                frames.append({
                    "index": index,
                    "id": f"call_{self._calls}",
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                })
        yield json.dumps({"tool_calls": frames})
        yield json.dumps({"finish_reason": "tool_calls"})


def _tool_names(tools) -> tuple:
    """The names of the offered tools, in the order offered (OpenAI's shape, or a bare
    `name`)."""
    names = []
    for tool in tools or ():
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function")
        name = fn.get("name") if isinstance(fn, dict) else tool.get("name")
        if name:
            names.append(str(name))
    return tuple(names)
