# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The single agent lane behind the full-screen app.

One rule carries this module: there is NO second implementation of a turn. The
classic lane's functions are imported and driven through duck-typed surfaces -
`_process_agent_message` (streaming incl. the think-state machine, web
mirroring, session persistence) and `_check_subagent_results` (the exactly-once
drain with its atomic paused-workflow claim) run byte-identically here. The
bridge adds only what an app-mode UI needs around them: one worker lane so
turns and drains never interleave (chat_step is not reentrant, and Rule 4.3's
exactly-once delivery forbids concurrent drains), an event-sink dispatch, and
the gate responder.

THE GATE RESPONDER: an agent bound to a chat puts a question that needs a
person on the framework's store of open questions (`vaf.wait_for_confirmation`)
and waits up to 300 seconds for an answer - which the interactive lane always
has. The TUI subscribes to the `gate_required` sink event, shows its gate
screen, and answers through the public `vaf.answer_confirmation` with the id
of the question that screen shows, the same door the web UI and any
application use. The store is stdlib-only, so this works on an install
without the `[server]` extra.

All callbacks into the UI go through the `events` object the app injects; its
implementations marshal onto the UI thread themselves (tests pass a plain
recorder, so nothing here needs a running app).
"""
import contextlib
import queue
import threading
import time
from typing import Optional

from vaf.cli.tui_app.local_commands import (
    ENGINE_BROKE_NOTE, GGUF_UNDER_VLLM_NOTE, NOT_RESTORED_NOTE, RESTORED_NOTE,
    SESSION_MISSING_NOTE, SUCCESS_RING_S, LocalCommands, check_microphone, install_log)
from vaf.cli.tui_app.service_bridge import (
    ALREADY_STOPPING_NOTE, LOCAL_SWITCH_NOTE, NOTHING_RUNNING_NOTE, REPLY_NOTE, REPLY_PLAIN_NOTE,
    STOPPED_DROPPED_NOTE, STOPPED_KEPT_NOTE, STOPPED_NOTE, SWITCH_RUNNING_NOTE)
from vaf.core.at_files import inline_at_files, read_at_files


# Behind STOPPED_NOTE when the stop took a wake turn of the chat out of the task queue: a fired
# timer or a finished background command, which do not come back.
STOPPED_WAKES_DROPPED_NOTE = " A waiting timer or background result was dropped too."
# A stop that found no reply, only messages waiting behind a command, which goes on.
WAITING_DROPPED_NOTE = ("Your waiting message was dropped and will not run. The up arrow brings "
                        "it back.")
WAITING_DROPPED_MANY_NOTE = ("Your {n} waiting messages were dropped and will not run. The up "
                             "arrow brings them back, one after the other.")
STOP_FAILED_NOTE = ("The reply could not be stopped and goes on; nothing was dropped. Press esc "
                    "to try again.")
# A message or a command behind a switch, which can take minutes (an installation, a download).
QUEUED_SWITCH_NOTE = "queued, runs after the switch"
# What `clear` takes from the person besides the conversation: replies of before the reset.
CLEARED_RUNNING_NOTE = "cleared - the reply still running was discarded"
CLEARED_RUNNING_WAITING_NOTE = (CLEARED_RUNNING_NOTE
                                + ", and replies to waiting messages will be too")
CLEARED_WAITING_NOTE = "cleared - the reply to your waiting message will be discarded"
CLEARED_WAITING_MANY_NOTE = "cleared - the replies to your waiting messages will be discarded"
# A switch asked for before the lane has done the start's own work.
STARTING_NOTE = "This terminal is still starting; try again in a moment."
# How long the lane waits for the call that stops a reply before it takes its next work.
STOP_CALL_WAIT_S = 10.0


class _Stop:
    """One stop of the reply being written: the typed messages waiting behind it that it
    dropped, what `vaf.stop_session` answered, whether that call was made and whether it is
    over."""

    def __init__(self, dropped: list) -> None:
        self.dropped = dropped
        self.result: dict = {}
        self.called = False                     # its reply was still the current one
        self.done = threading.Event()


class _Turn:
    """One reply of the lane: a typed message that waits or runs, a wake turn, a summary."""

    def __init__(self) -> None:
        self.dropped = False                    # taken away by a stop while it waited
        self.stop: Optional[_Stop] = None       # the stop under way
        self.chat = ""                          # the chat it runs in, set when it starts


class _StreamSurface:
    """The 5-attribute duck `_process_agent_message` renders through.

    The classic callback prints two styles only: `"dim"` for think-stream text
    and `f"bold {tui.primary}"` for answer text - routing on "dim" is therefore
    the entire think/answer split, and a test pins it.
    """

    primary = "#ffffff"          # sentinel; only ever interpolated into a style string

    def __init__(self, bridge: "AgentBridge") -> None:
        self._bridge = bridge
        self.console = self

    def print(self, text="", end="\n", markup=True, style="", **_kw) -> None:
        text = str(text)
        if not text:
            return
        self._bridge._bubble_open = True
        if "dim" in (style or ""):
            self._bridge.events.agent_think(text)
        else:
            self._bridge.note_streaming_started()
            self._bridge.events.agent_chunk(text)

    def spinner(self, message: str = ""):
        bridge = self._bridge

        @contextlib.contextmanager
        def _ctx():
            bridge._presence("thinking")
            yield

        return _ctx()

    def newline(self) -> None:
        pass

    def error(self, message: str) -> None:
        self._bridge.events.event_note("Error", str(message), "error")


class _DrainSurface:
    """What `_check_subagent_results` renders through: result Panels and notes."""

    primary = "#ffffff"

    def __init__(self, bridge: "AgentBridge") -> None:
        self._bridge = bridge
        self.console = self

    def print(self, *renderables, **_kw) -> None:
        for r in renderables:
            if isinstance(r, str):
                if r.strip():
                    self._bridge.events.system_note(r.strip())
            else:
                self._bridge.events.renderable(r)

    def info(self, message: str) -> None:
        self._bridge.events.event_note("Info", str(message), "info")

    def error(self, message: str) -> None:
        self._bridge.events.event_note("Error", str(message), "error")

    def warning(self, message: str) -> None:
        self._bridge.events.event_note("Warning", str(message), "warning")


# The line before a request the agent of the user's Veyllo App wrote, in a replayed
# transcript (`_transcript_entries`).
APP_AGENT_TUI_LABEL = "[from the Veyllo agent of your app]"


def tool_args_preview(args) -> str:
    """A tool card's one-line input: the first three arguments, each value cut at 24
    characters. Shared by both bridges (the agent's sink event, the service's `tool_update`)."""
    if not isinstance(args, dict):
        return ""
    return ", ".join(f"{k}={str(v)[:24]}" for k, v in list(args.items())[:3])


def show_gate_event(events, evt: dict, chat: str) -> None:
    """Show the gate screen for a `gate_required` payload of `chat`, with the question it is
    (chat and id), which its answer names (`answer_gate`). One branch for both bridges: the agent's sink event and the service's frame carry
    the same fields (`vaf/core/confirmation_store.py` builds both)."""
    events.presence("waiting", "needs your permission")
    # The arguments were dropped here once: the modal asked the user to approve a tool NAME.
    # The preview is already neutralized and redacted by the gate, and the screen escapes it
    # again.
    notes = []
    if evt.get("args_preview_neutralized"):
        notes.append(f"{evt['args_preview_neutralized']} hidden char(s) shown")
    if evt.get("args_preview_redacted"):
        notes.append(f"{evt['args_preview_redacted']} secret(s) redacted")
    if evt.get("args_preview_truncated"):
        notes.append("truncated")
    if evt.get("command_categories"):
        notes.append(", ".join(evt["command_categories"]))
    offers, trusts = (evt.get(key) is not False
                      for key in ("offer_standing", "always_trusts_folder"))
    events.gate_required(str(evt.get("tool", "")),
                         str(evt.get("reason", "")),
                         str(evt.get("args_preview", "") or ""),
                         "; ".join(notes),
                         offer_standing=offers, trusts_folder=trusts,
                         # Which folder "always" trusts: attached, a question can be of a
                         # browser's turn, which works in another one than this terminal.
                         folder=str(evt.get("cwd") or "") if offers and trusts else "",
                         question=(str(chat or ""), str(evt.get("gate_id") or "")))


def _write_crash_log():
    """Append the current traceback to the dated crash log; return its path.

    The classic loop does this for every unexpected turn error (the same
    crash_<date>.log file, through the same append_crash_log writer). In app
    mode a printed traceback is worse than useless - it lands under the
    alternate screen - so the file IS the artifact, and only its path goes
    into the transcript. Returns None if even logging failed.
    """
    import traceback
    from vaf.core.log_helper import append_crash_log
    return append_crash_log("vaf run, app lane", traceback.format_exc())


class AgentBridge(LocalCommands):
    """Owns the agent lane; translates engine callbacks into UI events. What needs no agent
    is `LocalCommands`' (local_commands.py)."""

    def __init__(self, agent, session, session_mgr, events) -> None:
        self.agent = agent
        self.session = session
        self.session_mgr = session_mgr
        self.events = events
        # A hand-rolled daemon lane, deliberately NOT a ThreadPoolExecutor:
        # concurrent.futures joins its (non-daemon) workers in an atexit hook,
        # so quitting mid-turn would freeze the closed terminal until the turn
        # finished - up to the full 300 s gate wait. A daemon worker lets the
        # process exit; shutdown() below unblocks the gate case explicitly.
        self._queue: queue.Queue = queue.Queue()
        self._worker = threading.Thread(target=self._lane_loop, daemon=True,
                                        name="vaf-tui-lane")
        self._worker.start()
        # Ends the tray heartbeat boot_bridge starts for this bridge; without it the
        # thread posted for the rest of the process after the session ended.
        self._heartbeat_stop = threading.Event()
        self._busy = False
        self._tools_ran = False
        self._streaming = False
        self._ended_in_success = False
        self._work: object = None       # the piece of work the lane took last (`_submit`)
        # The replies of this lane, for a stop (`stop_turn`): the typed messages that have not
        # started, in order, and the one being written. `_busy` cannot say either: it is also
        # True for polls and commands, and still False just after a message was submitted.
        # `busy` and `clear_conversation` read them for the same reason.
        self._turns_lock = threading.Lock()
        self._waiting: list = []
        self._current: Optional[_Turn] = None
        # True until the lane has done what the app's start gave it (`refresh_context`).
        self._starting = False
        # What a second switch is told while one waits or runs on the lane, else "".
        self._switching = ""
        # Whether the reply has a bubble on screen that grows: a note would split it.
        self._bubble_open = False
        # Set while the app is tearing down, so no further queue work is claimed.
        # See begin_stopping(): the lane is FIFO, so a drain closure queued just
        # before the app exited still runs during teardown.
        self._stopping = threading.Event()
        self.farewell = ""            # printed by run_tui after the screen is free
        self.history: list = []       # (HH:MM, user text) for the history screen

    # ── lane plumbing ────────────────────────────────────────────────────────────────
    def _stamp_session_ctx(self) -> None:
        """Tell THIS thread which session it serves.

        The session id lives in a ContextVar, and a ContextVar set on the main
        thread (boot) is invisible to independently started threads - each one
        begins with a fresh context. Every bridge-owned thread that touches
        session-scoped state must therefore stamp itself. The live failure
        this fixes: tools executed on the lane read `None`, so working-memory
        writes landed in the legacy GLOBAL store while the plan gate read the
        (empty) session store - and bounced a fully-planned model until its
        loop-cap gave up.
        """
        try:
            from vaf import set_current_session_id
            set_current_session_id(str(self.session.id))
        except Exception:
            pass

    def _lane_loop(self) -> None:
        # Every turn and every submitted job runs on THIS thread: it must know
        # its session before the first tool executes.
        self._stamp_session_ctx()
        while True:
            fn = self._queue.get()
            if fn is None:
                return
            fn()

    def _submit(self, fn) -> None:
        def _wrapped():
            self._busy = True
            self._ended_in_success = False
            work = self._work = object()
            try:
                fn()
            except Exception as exc:               # a broken turn must not kill the app
                where = _write_crash_log()
                detail = f"turn failed: {exc}"
                self.events.event_note("Error", detail, "error")
                if where:
                    self.events.event_note("Error", f"traceback saved to {where}", "error")
            finally:
                self._busy = False
                if self._ended_in_success:
                    # Let the avatar's success ring render, then settle to idle: on the lane,
                    # which sends every state but a stop's, and only when it took nothing else
                    # meanwhile. Later work ends with a state of its own, and an old timer's
                    # would cover it.
                    def _settle():
                        if self._work is work:
                            self.events.presence("idle", "")
                    timer = threading.Timer(SUCCESS_RING_S, lambda: self._queue.put(_settle))
                    timer.daemon = True
                    timer.start()
                else:
                    self.events.presence("idle", "")

        self._queue.put(_wrapped)

    def _run_local(self, fn) -> None:
        self._submit(fn)

    def _export_source(self):
        # Read on the lane: a running turn mutates `self.session`, exactly the reason
        # `load_session` queues too.
        return lambda: (self.session_mgr, self.session, "")

    @property
    def busy(self) -> bool:
        """A reply is being written or a message waits for its turn, as in the attached bridge.
        Not `_busy`, which is the lane's own state: also true for the start, polls, commands and
        switches."""
        with self._turns_lock:
            return self._current is not None or bool(self._waiting)

    def queued_line(self) -> str:
        # The switch first: none runs behind a reply, so a message that waits as well waits for it.
        return QUEUED_SWITCH_NOTE if self._switching else super().queued_line()

    def command_refusal(self, word: str, *, toast: bool = False) -> str:
        """Why the command `word` cannot run now, or "": only a switch of the provider, the model
        or the engine (`model`) waits for something. `toast`: it is read over Settings.

        The lane alone keeps a switch out of a turn, both run on its one thread. The refusal is for
        the person: behind a reply the switch would come minutes later, unannounced. Work that is
        no reply and no switch (a poll, a list) refuses nothing, the switch just comes after it.
        Named boundary: a poll that finds a sub-agent's result goes on to write a summary, or
        resumes a paused workflow, and one that finds a fired timer runs its whole turn. A switch
        given in the moment before waits for that."""
        if word != "model":
            return ""
        if self._starting:
            return STARTING_NOTE
        if self._switching:
            return self._switching
        if not self.busy:
            return ""
        return (REPLY_PLAIN_NOTE if toast else REPLY_NOTE).format(what="switch")

    def _start_switch(self, running: str, work) -> None:
        """Do one switch at a time, on the lane. `running` is what a second one is told."""
        refusal = self.command_refusal("model")      # again: the picker may have been open long
        if refusal:
            self.events.system_note(refusal)
            return
        self._switching = running

        def _run():
            try:
                work()
            finally:
                self._switching = ""
        self._submit(_run)

    # ── turns ────────────────────────────────────────────────────────────────────────
    def submit_turn(self, text: str) -> None:
        self.history.append((time.strftime("%H:%M"), text))
        self.events.turn_started(text)
        turn = _Turn()
        with self._turns_lock:
            self._waiting.append(turn)
        self._submit(lambda: self._run_turn(text, turn=turn))

    @contextlib.contextmanager
    def _reply(self, turn: Optional[_Turn] = None):
        """The lane writes a reply for the `with` body, which `stop_turn` can stop. `turn` is
        the waiting typed message that starts now; the body gets False when a stop dropped it.
        Inside another reply (the summary in front of a typed message) it joins that one.

        The chat is declared running first and until the stop's call is over, so a stop finds
        something to arm from the moment the reply can be stopped, and one that comes late can
        never arm the flag for the next message."""
        if self._current is not None:               # written by this thread only
            yield True
            return
        from vaf.core.task_queue import TaskQueue
        chat = str(getattr(self.agent, "current_session_id", None)
                   or getattr(self.session, "id", "") or "")
        with TaskQueue().turn_running(chat):
            with self._turns_lock:
                live = turn is None or not turn.dropped
                if live:
                    if turn is None:
                        turn = _Turn()
                    else:
                        self._waiting.remove(turn)
                    turn.chat = chat
                    self._current = turn
            if not live:
                yield False
                return
            try:
                yield True
            finally:
                self._end_reply(turn)

    def _end_reply(self, turn: _Turn) -> None:
        """The reply is over: nothing can stop it any more, and a stop says what it did, below
        the closed bubble. The wait is bounded, so a call that hangs cannot hold the lane for
        good; it starts anew when the call was made only while the lane waited, and a call not
        made by its end is never made (`stop_turn`)."""
        self._bubble_open = False                   # also when the turn broke in the middle
        waited = None
        while True:
            with self._turns_lock:
                stop = turn.stop            # None again when its call failed
                if stop is None or (stop, stop.called) == waited:
                    self._current = None
                    break
                waited = (stop, stop.called)
            stop.done.wait(STOP_CALL_WAIT_S)
        if stop is None:
            return
        self._ended_in_success = False
        note = STOPPED_NOTE
        if stop.dropped:
            note += STOPPED_DROPPED_NOTE
        if stop.result.get("dropped"):
            note += STOPPED_WAKES_DROPPED_NOTE
        if stop.result.get("subagents_kept"):
            note += STOPPED_KEPT_NOTE
        self.events.system_note(note)

    def _being_stopped(self) -> bool:
        with self._turns_lock:
            return self._current is not None and self._current.stop is not None

    def _presence(self, state: str, detail: str = "") -> None:
        """The top bar during a reply. One that is being stopped says so (`stopping`) whatever
        it still does. Asked again behind the event: a stop pressed in between has shown its
        state first, and this one would cover it."""
        if not self._being_stopped():
            self.events.presence(state, detail)
            if not self._being_stopped():
                return
        self.events.presence("stopping", "")

    def _run_turn(self, text: str, *, inline_attachments: bool = True,
                  turn: Optional[_Turn] = None) -> None:
        """One turn, unless a stop dropped it while it waited (`turn`, a typed message)."""
        with self._reply(turn) as live:
            if live:
                self._answer(text, inline_attachments=inline_attachments)

    def _answer(self, text: str, *, inline_attachments: bool) -> None:
        """The turn itself. `inline_attachments` is False for text nobody typed.

        The `@path` inliner is a PROMPT affordance: it reads arbitrary files off
        disk into the prompt, which is a fair bargain for text a human put in the
        prompt box. A timer's text is authored by the model's own `set_timer` call
        and arrives through the queue, so running the inliner on it would turn an
        agent-authored string into a file read nobody asked for.
        """
        self._tools_ran = False
        self._streaming = False
        self._presence("thinking")
        self._barge_in_stop()

        # Pre-turn drain, exactly where the classic loop does it: results that
        # arrived while the user typed are summarized BEFORE the new turn.
        self._drain_once()
        if self._being_stopped():
            # The stop was meant for the message too, and the summary may have used the flag
            # up. Armed again, the turn below ends before it asks a model and keeps the message
            # with the stop notice. `_reply` takes the flag away again when nothing uses it.
            from vaf.core.task_queue import TaskQueue
            TaskQueue().request_stop(self._current.chat)

        expanded = (
            inline_at_files(text, read_at_files(
                text, lambda msg: self.events.event_note("Error", msg, "error")))
            if inline_attachments else text
        )
        # Caller-side contract, exactly like the classic loop: the USER message
        # is added here; _process_agent_message adds the assistant half.
        #
        # What gets STORED is what the user typed, not the @file expansion - the
        # same split the web lane makes (it saves the plain input and enriches only
        # the copy handed to the turn). Storing the expansion put whole files into
        # the session JSON under role "user", and anything that later reads other
        # chats - Cross Chat Hint, session search, an export - would then be reading
        # the contents of `@~/.env` as if the user had typed it.
        self.session.add_message("user", text)

        from vaf.cli.cmd.run import _process_agent_message
        self.events.agent_message_start()
        _process_agent_message(self.agent, expanded, _StreamSurface(self), self.session,
                               typed=text)
        self._bubble_open = False
        self.events.agent_message_done()

        self._refresh_context()
        self.events.turn_finished(self._tools_ran)
        if self._tools_ran:
            self._ended_in_success = True           # taken back when it was stopped
            self._presence("success")

    # ── the drain (exactly-once territory - imported, never re-implemented) ─────────
    def drain_tick(self) -> None:
        """Called by an app timer; enqueues a drain only when the lane is idle."""
        if self._busy:
            return
        self._submit(self._drain_and_summarize)

    def _drain_and_summarize(self) -> None:
        found = self._drain_once()
        if found:
            self._refresh_context()

    def _drain_once(self):
        from vaf.cli.cmd.run import _check_subagent_results
        surface = _DrainSurface(self)
        found = _check_subagent_results(surface, self.agent)
        if found:
            with self._reply():
                self._summarize_results(found, surface)
        return found

    # ── this process's task queue (its only producer is a fired timer) ──────────────
    def queue_tick(self) -> None:
        """Hand the process TaskQueue to the lane. Touches the queue not at all here.

        Contract, each choice against its failure mode:

        - NOTHING queue-related happens on this thread. `TaskQueue.get()` keys its
          claim on `threading.get_ident()`, and the stale-claim reaper reclaims only
          NUMERIC keys of DEAD threads. Textual's loop thread lives to interpreter
          exit, so a claim taken here would sit in the in-flight map for the life of
          the process. Release-on-next-get cannot heal it either: that fires when the
          same worker key asks again, and this key never would.
        - Its own 1.0 s interval, deliberately not folded into the 2.5 s sub-agent
          drain beside it. They answer different questions - "did a child finish"
          polls a shared file, "did something wake me" pops an in-memory heap - and a
          timer the user set for 60 seconds must not inherit the file poll's cadence.
        - Gated on `_busy`, which keeps the claim's lifetime and the tick in step.
          That only holds because the turn runs INLINE below; see there.
        """
        if self._stopping.is_set() or self._busy:
            return
        self._submit(self._drain_queue_once)

    def _drain_queue_once(self) -> None:
        """Take at most one task for THIS session and turn it, here, on this thread.

        Contract, each choice against its failure mode:

        - The turn runs INLINE, never through `self._submit`. `_wrapped` clears
          `_busy` in its finally the moment this returns, so a re-submitted turn
          would leave `_busy` False while the claim is still held - and the next
          tick's `get()` releases this worker's previous claim at the top and can
          then pop a second task for the same session. That release is a repair for
          consumers that forget `task_done()`; leaning on it here would turn it into
          a way to run two turns at once.
        - `task_done()` in a `finally`, never left to that self-heal. After the lane
          takes its stop sentinel there is no next `get()` for this key, so the final
          drain's claim would be the one nobody ever releases.
        - `_stopping` first, and again after `get()`. The lane is FIFO and returns
          only on the sentinel, so a closure queued just before the app exited still
          runs during teardown; past the first check it would otherwise start a full
          model turn against a released terminal, with every event dropped.
        - "My session" is `self.session.id`, NEVER `get_current_session_id()`. This
          thread was never told: the session context defaults to a sentinel, a fresh
          thread inherits an empty context, and no lane writes the environment
          variable any more - so that call answers None here and would drop every
          timer. And never `task.source`: a timer set from this very app carries
          "web", because the timer tool falls back to it and nothing under `vaf/cli`
          sets the chat source.
        - A dropped task is GONE, and the note says so rather than implying a retry.
          The scheduler removed the timer from its store before firing, and that
          store does not survive the process.
        - `timeout=0` is one non-blocking attempt, not a poll: the deadline is
          computed first and the pop is attempted before the expiry check, so the
          condition variable is never waited on and the lane is never held.

        NAMED BOUNDARY: no system-command handling (`is_system_command`). All four producers
        of those tasks (`enqueue_system_command`) live
        in the web server, which runs in the service's process alone, so no such task
        can reach this one. The branch lands when a producer does.
        """
        if self._stopping.is_set():
            return
        from vaf.core.task_queue import TaskQueue

        tq = TaskQueue()
        task = tq.get(timeout=0)
        if task is None:
            return
        try:
            if self._stopping.is_set():
                self.events.event_note(
                    "Timer", "a timer fired while VAF was quitting - it is gone "
                             "(timers live in memory and do not survive a restart)",
                    "warning")
                return
            mine = str(getattr(self.session, "id", "") or "")
            if str(task.session_id or "") != mine:
                self.events.event_note(
                    "Timer",
                    f"a timer for another session ({str(task.session_id or '')[:12]}) "
                    f"fired here and was dropped - it is gone, not deferred",
                    "warning")
                return
            text = str(task.input_text or "")
            if not text.strip():
                return
            from vaf.core.task_queue import wake_kind
            _kind = wake_kind(task.metadata)
            if _kind:
                # Same concept and same trigger the web lane already ships: it emits
                # the wake text as its own card before the turn, gated on this very
                # metadata. One vocabulary, two lanes. `_emit`, never a direct call -
                # an events object that predates this callback stays quiet instead of
                # raising into the turn.
                self._emit("wake_message", text, _kind)
            self._run_turn(text, inline_attachments=False)
        finally:
            tq.task_done(task=task)

    def begin_stopping(self) -> None:
        """No new queue work from here on. Called from the UI thread, app still alive.

        `shutdown()` is too late for this and always was: it runs from `run_tui`'s
        finally, AFTER `app.run()` returned, so no interval callback could fire past
        it anyway. What has to be stopped is the drain closure already sitting in the
        lane's FIFO ahead of the stop sentinel. A running voice capture ends too: nobody is
        left to read what it heard.
        """
        self._stopping.set()
        self.cancel_listen()

    def _summarize_results(self, found_results, surface) -> None:
        """The classic summary turn, ported byte-faithfully. Source of truth:
        the `if found_results:` block in run.py's interactive loop (directly
        after its `_check_subagent_results` call) - inline there, not
        importable."""
        self._presence("talking")
        try:
            user_lang = "auto"
            for msg in reversed(getattr(self.agent, "history", [])):
                if msg.get("role") == "user":
                    user_lang = self.agent._detect_user_language(msg.get("content", ""))
                    break

            native_lang = self.agent.LANGUAGE_NAMES_NATIVE.get(user_lang, user_lang)
            combined_results = "\n\n---\n\n".join(r[:1000] for r in found_results)

            if user_lang == "de":
                instruction_prompt = (
                    f"Hier sind die Ergebnisse der Sub-Agenten:\n\n"
                    f"{combined_results}\n\n"
                    f"Bitte erstelle eine KURZE ZUSAMMENFASSUNG dieser Ergebnisse für den Benutzer auf DEUTSCH.\n"
                    f"Konzentriere dich auf den Inhalt (was wurde gefunden/getan).\n"
                    f"Bleib prägnant aber informativ.\n"
                    f"Du kannst `read_file` nutzen, wenn du den Inhalt sehen musst.\n"
                    f"ANTWORTE AUSSCHLIESSLICH AUF DEUTSCH."
                )
            else:
                instruction_prompt = (
                    f"The sub-agent(s) have completed their tasks.\n\n"
                    f"**RESULTS:**\n{combined_results}\n\n"
                    f"Please provide a BRIEF SUMMARY of these results for the user in {native_lang}.\n"
                    f"Focus on the content (what was found/done).\n"
                    f"Keep it concise but informative.\n"
                    f"You may use `read_file` if you need to see the content before summarizing.\n"
                    f"RESPOND EXCLUSIVELY IN {native_lang.upper()}."
                )

            from vaf.cli.cmd.run import stop_notice_after
            streamed = []

            def _show(text):
                streamed.append(str(text))
                self._bubble_open = True
                self.events.agent_chunk(streamed[-1])

            self.events.agent_message_start()
            self.agent.chat_step(
                instruction_prompt,
                stream_callback=_show,
                skip_input=False,
                disable_workflows=True,
                disable_tools=False,
            )
            notice = stop_notice_after(self.agent, "".join(streamed))
            if notice:
                _show(notice)
            self._bubble_open = False
            self.events.agent_message_done()
        except Exception as exc:
            self.events.event_note("Error", f"result summary failed: {exc}", "error")

    # ── engine event sink ───────────────────────────────────────────────────────────
    def on_sink_event(self, evt: dict) -> None:
        """Wired via agent.set_event_sink; called on the agent lane thread."""
        try:
            etype = evt.get("type", "")
            if etype == "tool_start":
                self._tools_ran = True
                self._bubble_open = False               # the tool's card closes the bubble
                self.events.tool_start(str(evt.get("tool", "")),
                                       tool_args_preview(evt.get("args")))
                self._presence("working", str(evt.get("tool", "")))
            elif etype == "tool_end":
                ms = evt.get("duration_ms")
                duration = f"{ms / 1000:.1f}s" if isinstance(ms, (int, float)) else ""
                self.events.tool_end(str(evt.get("tool", "")),
                                     bool(evt.get("ok", True)), duration,
                                     str(evt.get("result", "") or ""))
                self._presence("thinking")
            elif etype == "gate_required":
                show_gate_event(self.events, evt,
                                getattr(self.agent, "current_session_id", None))
            elif etype == "gate_decision":
                self.events.gate_decision(str(evt.get("decision", "")),
                                          str(evt.get("gate_id") or ""))
            elif etype == "round_start":
                # A new generation of the turn: its reasoning and text start a bubble of
                # their own below whatever the previous one left (a re-run without a tool
                # call in between would otherwise grow the previous bubble).
                n = evt.get("round")
                if isinstance(n, int) and n > 1:
                    self._bubble_open = False
                    self._emit("agent_round", n)
            # llm_start/llm_end: enrichment only (local providers emit none) - ignored.
        except Exception:
            pass                                     # an observer must not fail a run

    # ── the gate responder ──────────────────────────────────────────────────────────
    DECISIONS = {"once": "allow_once", "chat": "allow_chat", "always": "allow_always",
                 "cancel": "cancel"}

    def answer_gate(self, word: str, question: tuple) -> None:
        """Answer `question`, the chat and id the gate screen carries, through
        `vaf.answer_confirmation`.

        Runs on its own short thread: the agent lane is the thread BLOCKED in the
        store's wait, and the UI thread must not sleep in the retry loop. The retry
        covers the few microseconds between the sink event that showed the screen
        and the store opening the question. When that question is no longer open, nothing is
        answered.
        """
        decision = self.DECISIONS.get(word, "cancel")
        session_id, gate_id = question

        def _resolve():
            from vaf import answer_confirmation
            for _ in range(40):
                try:
                    if answer_confirmation(session_id, decision, gate_id=gate_id):
                        return
                except Exception:
                    pass
                time.sleep(0.05)

        threading.Thread(target=_resolve, daemon=True, name="vaf-tui-gate").start()

    # ── commands that touch the agent ───────────────────────────────────────────────
    def clear_conversation(self) -> None:
        """`clear`: reset the agent's history to the system message.

        On the lane, because `init_chat()` rebuilds the prompt manager and
        re-reads the project context. The app has already emptied the
        transcript; this confirms when the agent side actually landed.

        Replies asked for before that are still written, and the app shows none of them: until
        `conversation_cleared`, which comes from the lane and so behind the last of them, also
        when a stop dropped them all or the reset failed.
        """
        with self._turns_lock:
            running, waiting = self._current is not None, len(self._waiting)
        if running:
            self.events.system_note(CLEARED_RUNNING_WAITING_NOTE if waiting
                                    else CLEARED_RUNNING_NOTE)
        elif waiting:
            self.events.system_note(CLEARED_WAITING_NOTE if waiting == 1
                                    else CLEARED_WAITING_MANY_NOTE)

        def _run():
            try:
                self.agent.init_chat()
            finally:
                self._emit("conversation_cleared")
            self.events.system_note("conversation cleared")
        self._submit(_run)

    def restore_context(self) -> None:
        """`restore`: the agent reads the stored chat again, after a compression or `clear`.
        On the lane, so after a reply that is being written."""
        def _run():
            if self.agent.restore_context():
                self.events.system_note(RESTORED_NOTE)
                self._refresh_context()
            else:
                self.events.event_note("Restore", NOT_RESTORED_NOTE, "warning")
        self._submit(_run)

    def show_context(self) -> None:
        """`context`: the tracked-state read-out, not just the token bar."""
        def _run():
            status = self.agent.get_context_status()
            self._emit("context_status", dict(status or {}))
        self._submit(_run)

    def show_tools(self) -> None:
        """`tools`: the agent's tools, as the rows the overlay shows."""
        from vaf.cli.tool_catalog import describe_tools
        self._emit("tool_rows", describe_tools(self.agent))

    def load_session(self, session_id: str) -> None:
        """`session <id>`: the COMPLETE swap via load_session_context - never
        the classic hand-rolled replay, which drops tool_calls and images."""
        def _run():
            try:
                session = self.session_mgr.load(session_id)
            except Exception as exc:
                self.events.event_note("Session", f"cannot load {session_id}: {exc}",
                                       "error")
                return
            self._switch_to(session)
        self._submit(_run)

    def _switch_to(self, session) -> None:
        """Make `session` the live one - the runtime counterpart of the boot
        sequence. Lane-side only (every caller is inside a _submit)."""
        previous = self.session
        self.session = session
        if previous is not None and str(previous.id) != str(session.id):
            if self._discard_if_untouched(previous):
                self.events.system_note(
                    "the empty session you left was discarded")
        # The load declares the session on this (the lane's) thread, so every
        # session-scoped IPC read (the tasks line, the queue drain) answers for
        # the new one. keep_identity: this lane is single-user by construction,
        # the machine owner bound at boot (_make_cli_agent) is the caller, and
        # the load would otherwise hand the agent the session file's owner.
        self.agent.load_session_context(session.id, keep_identity=True)
        self._emit("session_switched", session.id,
                   len(getattr(session, "messages", []) or []))
        # The transcript must FOLLOW the swap: without this the old
        # conversation stays on screen above the new session's turns.
        # fresh=True clears first - unlike the boot replay, which mounts
        # under the start banner.
        self._emit("transcript_replay", self._transcript_entries(session),
                   True)
        self._refresh_context()

    def new_session(self) -> None:
        """`session new` / the panel's `n`: create, persist, switch to it.

        The scope stamp mirrors the boot create: the local admin owns what
        this single-user lane creates, and the strict readers (`list_owned`,
        the Cross Chat Hint) see a chat only once it carries an owner.
        """
        def _run():
            try:
                from vaf.core.config import get_local_admin_scope_id
                try:
                    scope = str(get_local_admin_scope_id())
                except Exception:
                    scope = None
                session = self.session_mgr.new(user_scope_id=scope)
                self.session_mgr.save(session)
            except Exception as exc:
                self.events.event_note("Session",
                                       f"cannot create a session: {exc}", "error")
                return
            self._switch_to(session)
        self._submit(_run)

    def rename_session(self, session_id: str, new_name: str) -> None:
        """Rename on disk via the engine primitive; if it is the LIVE session,
        repair the in-memory copy too, so the exit save cannot write the old
        name back over the rename - the repair every interactive lane carries."""
        def _run():
            name = " ".join(str(new_name).split())
            if not name:
                self.events.event_note("Session", "a name cannot be empty",
                                       "warning")
                return
            if not self.session_mgr.rename(str(session_id), name):
                self.events.event_note(
                    "Session", f"cannot rename {str(session_id)[:12]}: not found",
                    "error")
                return
            if str(self.session.id) == str(session_id):
                self.session.name = name
            self.events.system_note(f"session renamed to {name}")
            self._emit("chrome_changed")
            self._emit("session_list", self.list_sessions())
        self._submit(_run)

    def delete_session(self, session_id: str) -> None:
        """Delete a session file. The LIVE session is refused honestly - the
        agent's history, the IPC scope and the transcript all point at it;
        switching away first keeps every one of them coherent."""
        def _run():
            if str(self.session.id) == str(session_id):
                self.events.event_note(
                    "Session", "cannot delete the session you are in - "
                               "switch to another one first", "warning")
                return
            try:
                ok = bool(self.session_mgr.delete(str(session_id)))
            except Exception as exc:
                self.events.event_note("Session", f"delete failed: {exc}",
                                       "error")
                return
            if ok:
                self.events.system_note(f"session {str(session_id)[:12]} deleted")
            else:
                self.events.event_note("Session",
                                       f"{str(session_id)[:12]} not found",
                                       "warning")
            self._emit("session_list", self.list_sessions())
        self._submit(_run)

    @staticmethod
    def _message_field(message, name: str, default=None):
        """One field of a stored message, whichever shape it arrives in.

        `Session.from_dict` rebuilds every entry as a `Message` dataclass, so
        the live lane always hands over objects. Tests and older callers pass
        plain dicts. Reading only one of the two shapes is how the transcript
        replay came to raise `'Message' object has no attribute 'get'` on
        every session switch while its test stayed green on dict fixtures.
        """
        if isinstance(message, dict):
            return message.get(name, default)
        return getattr(message, name, default)

    @classmethod
    def _transcript_entries(cls, session) -> list:
        """(role, text, HH:MM) rows for a transcript replay - user/assistant
        only, empty bodies dropped. The persisted timestamp is local ISO; its
        HH:MM is shown so a replayed head does not claim the message happened
        just now. A request the agent of the user's Veyllo App wrote is stored
        as a user message too; it gets a label line, so it does not read as the
        user's own words."""
        from vaf.core.agent_origin import APP_AGENT_KIND
        entries = []
        for m in getattr(session, "messages", []) or []:
            role = cls._message_field(m, "role")
            text = (cls._message_field(m, "content") or "").strip()
            if role not in ("user", "assistant") or not text:
                continue
            if role == "user" and cls._message_field(m, "kind") == APP_AGENT_KIND:
                text = f"{APP_AGENT_TUI_LABEL}\n{text}"
            ts = str(cls._message_field(m, "timestamp") or "")
            when = ts[11:16] if len(ts) >= 16 else ""
            entries.append((role, text, when))
        return entries

    def request_transcript_replay(self) -> None:
        """Boot: a resumed session's conversation appears under the start
        banner instead of an empty screen, and below it what this start has to
        say (`start_notes`). A session without messages replays nothing - a
        fresh start keeps its clean banner. Not on the lane: the message a
        start may bring (`vaf run "..."`) is shown right after this, and the
        conversation and the notes stand above it."""
        entries = self._transcript_entries(self.session)
        if entries:
            self._emit("transcript_replay", entries, False)
        self.say_start_notes()

    def _farewell(self, path) -> str:
        """What the classic lane printed on the way out, minus its blocking
        question: the id and the two ways back in.

        Not a `print` from here - the screen may still belong to the app when
        this runs, so `run_tui` shows it after the teardown.
        """
        session_id = str(getattr(self.session, "id", ""))
        count = len(getattr(self.session, "messages", []) or [])
        if not count:
            return ""
        lines = [f"Session saved ({count} messages)",
                 f"  id:   {session_id}"]
        if path:
            lines.append(f"  file: {path}")   # only when the save already landed
        lines += ["", "  To come back to it:",
                  f"    vaf run --session {session_id}",
                  f"    vaf session load {session_id}"]
        return "\n".join(lines)

    def _discard_if_untouched(self, session) -> bool:
        """Drop an abandoned session instead of leaving a husk behind.

        The question is `vaf.core.session.is_untouched`, the framework's one
        definition of "nobody put anything in here", which the browser's delete
        dialog and the husk cleanup ask too. This lane used to carry its own
        copy - no message with role "user" - and that copy discarded a chat
        holding an automation's proactive reply, or an attachment added but
        never sent, simply because the person had not answered yet.
        """
        from vaf.core.session import is_untouched

        if session is None or not is_untouched(session):
            return False
        try:
            self.session_mgr.delete(str(session.id))
            return True
        except Exception:
            return False

    def apply_provider_change(self, provider: str = "", model: str = "",
                              *, new_key: str = "") -> None:
        """Move the RUNNING agent onto a different provider or API model.

        The switch is `provider_switch.switch_provider`, the one implementation the
        terminal app, `vaf settings` and `vaf models config provider` share: the key
        gate (a provider without a key is REFUSED and nothing is written, or the next
        start would boot into a backend that cannot be built), the check of a typed
        key with one real request (`_check_key`, on this lane and never on the UI
        thread, before it is stored; a key the provider rejects changes nothing), the write and
        `reload_all_api_backends(force=True)`, which re-reads the config, rebuilds the
        backend under a lock and RE-ATTACHES the event sink. The gate is reached from
        here because every route converges here: the model overlay, the settings rows
        that open it, and `/model`.

        Never `init_chat()` here: that resets the history to the system message and
        would wipe the conversation behind the transcript.

        A switch to `local` from an API provider leaves the agent with nothing to
        serve (the reload drops the API backend, and nothing on this app's turn path
        loads a model), so the local model is loaded here, on the lane, through
        `reload_local_model`, which keeps the conversation.

        The key value never reaches an event, a note or the transcript.
        """
        def _run():
            from vaf.core import provider_switch
            from vaf.core.config import Config
            target = provider or str(Config.get("provider", "local") or "local")
            try:
                result = provider_switch.switch_provider(
                    target, model if provider else "", new_key=new_key,
                    verify=self._check_key)
            except Exception:
                self._switch_error()
                return
            if result.status != "done":
                self.events.event_note("Provider", result.text, "warning")
                return
            if result.note:
                self.events.event_note("Provider", result.note, "warning")
            agent = self.agent
            if result.provider == "local" and getattr(agent, "provider", None) == "local":
                self._serve_local(moved=result.code == "switched")
            elif result.code == "switched":
                self.events.system_note(f"switched to {model or result.provider}")
            else:
                label = model or provider or "configuration"
                self.events.event_note(
                    "Provider", f"{label} stored; the running agent kept its "
                                f"backend (restart VAF to apply)", "warning")
            self._emit("chrome_changed")
            self._refresh_context()

        self._start_switch(SWITCH_RUNNING_NOTE, _run)

    @staticmethod
    def _log_failure(what: str) -> None:
        """The traceback of a failure the person gets a plain sentence for."""
        import logging
        logging.getLogger(__name__).warning(what, exc_info=True)

    @staticmethod
    def _server_log() -> str:
        """Where the local engine's server writes its output (the place to look when it did
        not come up). vLLM writes one file; llama.cpp writes `server_last.log`, or a dated
        `server_*.log` with debug logs on, so its folder is named rather than a file."""
        from vaf.core import local_engine
        if local_engine.is_vllm():
            from vaf.core.vllm_server import log_path
            return f"the vLLM server log {log_path()}"
        from vaf.core.log_helper import get_app_log_dir
        return f"the llama.cpp server log in {get_app_log_dir()}"

    def _serve_local(self, *, moved: bool) -> None:
        """The agent is on `local` now: load the local model when it serves nothing (no
        API backend, no server, no in-process model), else say what serves. Runs on
        the lane: the weights block while they load.

        With llama.cpp and no GGUF set, the load first downloads the default model for this
        GPU (`ensure_model_available`), so the note says so instead of only "loading"."""
        from vaf.core import local_engine
        from vaf.core.config import Config
        agent = self.agent
        engine = local_engine.label()
        serving = any(getattr(agent, attr, None)
                      for attr in ("api_backend", "use_server", "llm"))
        if serving:
            if moved:
                self.events.system_note(f"switched to local · {engine}")
            else:
                self.events.system_note(f"local · {engine} is already in use")
            return
        if not local_engine.is_vllm() and not str(Config.get("model", "") or "").strip():
            self.events.event_note(
                "Provider", "no local model is set, so VAF first downloads its default model "
                            "for this machine; this can take a while. Choose another under "
                            "Settings > Select Active Model.", "info")
        else:
            self.events.event_note(
                "Provider", f"loading the local model ({engine}), this can take a while",
                "info")
        ok = False
        try:
            ok = bool(agent.reload_local_model())
        except Exception:
            import logging
            logging.getLogger(__name__).warning("local model load failed", exc_info=True)
        if ok:
            self.events.system_note(f"switched to local · {engine}")
        else:
            self.events.event_note(
                "Provider", f"the provider is local, but the local model ({engine}) did "
                            f"not come up. What happened is in {self._server_log()}; "
                            f"try again once it is fixed", "warning")

    def list_local_models(self):
        """`models/*.gguf`, for the settings submenu."""
        import os
        try:
            from vaf.core.backend import is_selectable_model
            return sorted(f for f in os.listdir(getattr(self.agent, "models_dir", ""))
                          if is_selectable_model(f))
        except Exception:
            return []

    def apply_local_model(self, filename: str) -> None:
        """Move the RUNNING local agent onto a different GGUF, live.

        Same shape as apply_provider_change: the engine primitive
        (`reload_local_model`) is the whole job - it re-resolves the file,
        swaps the ONE llama server, recomputes the parser identity and keeps
        the conversation. The swap blocks while the new weights load, which is
        exactly why it runs on the lane and is refused while a reply is written.

        With a non-local provider only the config moves (the classic contract):
        the file becomes active the next time the local provider serves.
        """
        from vaf.core import local_engine
        if local_engine.is_vllm():
            self.events.event_note("Model", GGUF_UNDER_VLLM_NOTE, "warning")
            return

        def _run():
            from vaf.core.config import Config
            Config.set("model", filename)
            if getattr(self.agent, "provider", "local") != "local":
                self.events.system_note(
                    f"model saved: {filename} - applies when the provider is local")
                self._emit("chrome_changed")
                return
            self.events.event_note(
                "Model", f"switching local model to {filename} - the new "
                         f"weights have to load, this can take a while", "info")
            ok = False
            try:
                ok = bool(self.agent.reload_local_model())
            except Exception:
                self._log_failure("local model switch failed")
                self.events.event_note("Model", "the local model switch failed on an "
                                                "internal error; try again",
                                       "error")
            if ok:
                self.events.system_note(f"switched to {filename}")
            else:
                self.events.event_note(
                    "Model", f"{filename} is stored, but the running agent could "
                             f"not switch - the server did not come up with it",
                    "warning")
            self._emit("chrome_changed")
            self._refresh_context()

        self._start_switch(LOCAL_SWITCH_NOTE, _run)

    def engine_state(self, model=None) -> dict:
        """What the engine and model submenus show (``local_engine.state``)."""
        from vaf.core import local_engine
        return local_engine.state(model)

    def apply_engine(self, engine: str, model=None, install: bool = False,
                     gpu_share=None, *, make_local: bool = False) -> None:
        """Switch the local engine (``local_engine.apply``) on the lane: an install and a
        model download take minutes, and a reply being written refuses it like a model swap. pip's
        output goes to ``logs/vllm_install.log`` (the alternate screen has no room for it);
        each phase is a note in the transcript. A running local agent is moved onto the new
        engine's model afterwards (``reload_local_model``). ``gpu_share`` is vLLM's GPU memory
        share (0 = automatic, None keeps the stored one).

        ``make_local``: the person picked the engine to RUN the chat on, so after a done
        switch an API provider is switched to ``local`` (``provider_switch``) and the model
        is loaded. A switch that did not finish leaves the provider where it was: the chat
        must not move onto an engine that is not there."""
        def _run():
            from vaf.core import local_engine
            try:
                result = local_engine.apply(engine, model=model, install=install,
                                            gpu_share=gpu_share, progress=self._engine_step,
                                            output=install_log())
            except Exception:
                self._log_failure("engine switch failed")
                self.events.event_note("Engine", ENGINE_BROKE_NOTE, "error")
                return
            if self._engine_done(result.to_dict()):
                moved = False
                if make_local and getattr(self.agent, "provider", "local") != "local":
                    from vaf.core import provider_switch
                    try:
                        switched = provider_switch.switch_provider("local")
                    except Exception:
                        switched = None
                        self._switch_error()
                    if switched is not None and switched.status != "done":
                        self.events.event_note("Provider", switched.text, "warning")
                    moved = switched is not None and switched.status == "done"
                    if moved and getattr(self.agent, "provider", "local") != "local":
                        # Stored, but this agent kept its backend (an agent pinned to its
                        # provider): say so, as a provider switch does.
                        self.events.event_note(
                            "Provider", "local stored; the running agent kept its backend "
                                        "(restart VAF to apply)", "warning")
                if getattr(self.agent, "provider", "local") == "local" and moved:
                    self._serve_local(moved=True)
                elif (getattr(self.agent, "provider", "local") == "local"
                        and result.code not in ("unchanged_llama",)):
                    try:
                        self.agent.reload_local_model()
                    except Exception:
                        self._log_failure("the running agent did not switch")
                        self.events.event_note(
                            "Engine", f"the running agent did not move to the new engine; "
                                      f"what happened is in {self._server_log()}", "warning")
            self._emit("chrome_changed")
            self._refresh_context()

        self._start_switch(LOCAL_SWITCH_NOTE, _run)

    def stop_speech(self, *, announce: bool = True) -> None:
        """`halt`/`stop`: silence the agent WHILE it is speaking.

        Its own short thread, not the lane: the lane is exactly the thread that
        is busy running the turn whose speech the user wants stopped.

        `announce=False` is the classic loop's UNCONDITIONAL barge-in: every
        submitted input silences running speech before it is even parsed, and
        says nothing about it - only the explicit `halt` command narrates.
        """
        def _run():
            try:
                from vaf.core.speech import get_speech_manager
                get_speech_manager().stop()
            except Exception:
                pass
            if announce:
                self.events.system_note("speech stopped")

        threading.Thread(target=_run, daemon=True, name="vaf-tui-halt").start()

    def stop_turn(self, *, from_key: bool = False) -> None:
        """esc / `interrupt`: stop the reply being written and drop the typed messages waiting
        behind it. Commands waiting on the lane still run, and the chat's sub-agents go on.

        The engine's own stop does the work (`vaf.stop_session`): the turn ends at its next
        check, and `_end_reply` says "Stopped." below the closed bubble. Until then only the top
        bar shows it: a note drawn now would seal the live bubble and split the reply. A second
        press does nothing, it would drop a message typed after the first; the command says that
        a stop is under way unless a bubble is open. With only waiting messages (a command holds
        the lane) those are dropped and named, the command goes on. With nothing to stop, the key
        says nothing (esc is pressed for many reasons) and the command says so.

        The call runs on a short thread of its own: it reads the sub-agent queue file and may
        wait for its lock, and this is the UI thread.

        Named boundaries: a paused workflow that the result drain resumes cannot be stopped
        (`WorkflowEngine.resume_workflow` asks for no stop, in the service neither), and a
        local model that still reads the prompt stops at its first output.

        A call that is late cannot reach the next reply: it is made only while its own reply is
        the current one, and the lane gives it STOP_CALL_WAIT_S from there. It arms the flag,
        drops the chat's queued turns and answers an open question first, all in memory, and
        reads the sub-agent file last, the one step that waits for others. Left over is a call
        that stands still for longer than that: on the file it takes none of the three from the
        next reply, but one that found no sub-agent can end one the next reply has started; in
        front of a step in memory (its thread gets no processor) it does that step to the next
        reply, because the engine's stop names a chat, not a reply."""
        with self._turns_lock:
            current = self._current
            already = current is not None and current.stop is not None
            if not already:
                dropped, self._waiting = self._waiting, []
                for turn in dropped:
                    turn.dropped = True
                if current is not None:
                    stop = current.stop = _Stop(dropped)
        if already:
            if not from_key and not self._bubble_open:
                self.events.system_note(ALREADY_STOPPING_NOTE)
            return
        if current is None:
            if dropped:
                self.events.system_note(WAITING_DROPPED_NOTE if len(dropped) == 1 else
                                        WAITING_DROPPED_MANY_NOTE.format(n=len(dropped)))
            elif not from_key:
                self.events.system_note(NOTHING_RUNNING_NOTE)
            return
        self.events.presence("stopping", "")

        def _run():
            try:
                from vaf import stop_session
                with self._turns_lock:
                    stop.called = self._current is current
                if not stop.called:                 # the lane has gone on without it
                    return
                stop.result = stop_session(current.chat, include_subagents=False) or {}
            except Exception:
                self._stop_failed(current, stop)
            finally:
                stop.done.set()

        try:
            threading.Thread(target=_run, daemon=True, name="vaf-tui-stop").start()
        except RuntimeError:                        # the system gives no more threads
            self._stop_failed(current, stop)
            stop.done.set()

    def _stop_failed(self, turn: _Turn, stop: _Stop) -> None:
        """The call that stops `turn` did not happen: the stop is taken back whole, so the next
        press works, the messages it dropped run after all, and nobody reads "Stopped."."""
        with self._turns_lock:
            if self._current is not turn or turn.stop is not stop:
                return
            turn.stop = None
            for waiting in stop.dropped:
                waiting.dropped = False
            self._waiting += stop.dropped       # the lane's own queue keeps their order
        self._presence("thinking")              # a new press may have come already
        self.events.event_note("Stop", STOP_FAILED_NOTE, "error")

    # ── chrome data ─────────────────────────────────────────────────────────────────
    def _refresh_context(self) -> None:
        try:
            used, total = self.agent.get_token_usage()
            self.events.context(int(used or 0), int(total or 0))
        except Exception:
            pass

    def refresh_context(self) -> None:
        """The app's start asks for the context figures: read on the lane (token counting may
        hit the tokenizer or the llama server; never on the UI thread). It is the last work the
        start gives the lane, so the terminal counts as starting until it is done. Not gated on
        `_busy`: the session list the start asked for just before may hold the lane, and the
        figures would then be missing until the first reply."""
        self._starting = True

        def _run():
            try:
                self._refresh_context()
            finally:
                self._starting = False
        self._submit(_run)

    def list_sessions(self) -> list:
        """The engine's ONE surface list (`list_ui`): channel and thinking
        sessions stay in their dashboards, exactly as the web sidebar shows
        it - the two lists rendering different sets was the divergence."""
        try:
            # No scope: list_ui reads None as the machine owner, this lane's caller.
            return self.session_mgr.list_ui(limit=20)
        except Exception:
            return []

    def request_session_list(self) -> None:
        """Read the session list on the lane and hand it back as an event.

        Listing touches the filesystem for every session file; doing that on
        the UI thread is the kind of jank that only shows up once a user has a
        few hundred sessions.
        """
        def _run():
            self._emit("session_list", self.list_sessions())
        self._submit(_run)

    def describe_session(self) -> None:
        """`session current`: the facts of THIS session as one note - above
        all the full id, which is what `vaf run --session <id>` needs and
        which the panel can only show truncated."""
        def _run():
            s = self.session
            parts = [f"id {getattr(s, 'id', '?')}"]
            name = getattr(s, "name", "") or ""
            if name:
                parts.append(f"name {name}")
            msgs = getattr(s, "messages", None)
            if msgs is not None:
                parts.append(f"{len(msgs)} messages")
            for label, attr in (("created", "created_at"), ("updated", "updated_at")):
                value = str(getattr(s, attr, "") or "")[:16]
                if value:
                    parts.append(f"{label} {value}")
            self.events.system_note(" · ".join(parts))
        self._submit(_run)

    # ── misc ────────────────────────────────────────────────────────────────────────
    def _barge_in_stop(self) -> None:
        """Typing interrupts speech - the classic loop's barge-in, verbatim
        (the `get_speech_manager().stop()` block on every user input)."""
        try:
            from vaf.core.speech import get_speech_manager
            get_speech_manager().stop()
        except Exception:
            pass

    def note_streaming_started(self) -> None:
        if not self._streaming:
            self._streaming = True
            self._presence("talking")

    def shutdown(self) -> None:
        """Ordered teardown after the app released the screen.

        Order matters: (1) a turn blocked at the gate is waiting in the
        store's `vaf.wait_for_confirmation` for up to 300 s - cancel its open
        question (`vaf.pending_confirmation`, then `vaf.answer_confirmation`
        with its id), or the finalizer below would wait its full grace
        period; (2) the lane gets its stop sentinel; (3) finalization (session
        save, sink off, agent shutdown) runs AFTER the lane is idle, never
        concurrently with a turn's own session save inside
        `_process_agent_message`. When a turn is still running the finalizer
        moves to a daemon thread with a short grace period, so quitting
        mid-turn never freezes the closed terminal.

        `_stopping` is set FIRST, so a direct shutdown() with no app behind it is
        covered too. On the normal path the app already set it from on_unmount,
        while its event loop was still alive - which is the only moment that can
        stop a queue tick, because this method runs after that loop is gone.
        """
        self.begin_stopping()
        self._heartbeat_stop.set()
        try:
            from vaf import answer_confirmation, pending_confirmation
            session_id = getattr(self.agent, "current_session_id", None)
            _open = pending_confirmation(session_id)
            if _open:
                answer_confirmation(session_id, "cancel", gate_id=_open["gate_id"])
        except Exception:
            pass
        # Composed BEFORE the finalizer, which may run on a daemon thread when
        # a turn is still in flight - the caller prints this as soon as
        # shutdown() returns, so it cannot wait for the save to finish.
        self.farewell = self._farewell(None)
        self._queue.put(None)

        def _finalize():
            # SCOPED, because this runs on its own daemon thread only when a
            # turn is still in flight - otherwise INLINE on the caller's
            # thread, and a permanent stamp there told the caller's context a
            # session it never declared (in tests: the main thread, killing
            # the env fallback for everything after). The shutdown path counts
            # active sessions, so it must know which one it is - for exactly
            # this block, and not a moment longer.
            from vaf import session_context
            with session_context(str(self.session.id)):
                _finalize_body()

        def _finalize_body():
            deadline = time.monotonic() + 5.0
            while self._busy and time.monotonic() < deadline:
                time.sleep(0.1)
            try:
                if self._discard_if_untouched(self.session):
                    pass                    # nothing was said: leave no husk
                else:
                    # The on-disk NAME wins at exit: every rename path writes
                    # the file (web included), and this full-object save must
                    # not resurrect the name this process booted with.
                    try:
                        disk = self.session_mgr.load(str(self.session.id),
                                                     restore_state=False,
                                                     repoint=False)
                        if disk.name and disk.name != self.session.name:
                            self.session.name = disk.name
                    except Exception:
                        pass
                    path = self.session_mgr.save(self.session)
                    self.farewell = self._farewell(path)
            except Exception:
                pass
            try:
                self.agent.set_event_sink(None)
            except Exception:
                pass
            try:
                self.agent.shutdown()
            except Exception:
                pass

        if self._busy:
            threading.Thread(target=_finalize, daemon=True,
                             name="vaf-tui-finalize").start()
        else:
            _finalize()


# ── production boot (Phase A: plain terminal, before the app owns the screen) ───────

def boot_bridge(events, theme_key: str, session_id: Optional[str], verbose: bool) -> AgentBridge:
    """Build agent + session exactly the way the classic modern lane does,
    in the same ORDER (source of truth: the boot section of `_run_modern` in
    run.py, from SessionManager creation through the model warmup), then wire
    the sinks.

    Runs before `app.run()` on purpose: model loading writes C-level fd-2 noise
    (llama.cpp) that would corrupt an app-mode screen - boot order is the
    mitigation, not suppression.

    Two things the classic lane does here are NOT optional and are started
    below, because dropping them is invisible until it hurts: the heartbeat
    (the only signal the tray has that a CLI session is alive - without it the
    tray unloads the local model out from under the session) and the git
    preflight (git-dependent tools would otherwise fail deep inside a turn,
    and an install prompt only works while the terminal is still plain).

    Deliberately NOT started here, each a named boundary: the web server (the
    service's; `vaf run --web` starts it), the classic result-notifier
    thread (the drain timer replaces it - results mount into the transcript
    instead of breaking a prompt), and the classic lane's speech preloads - TTS
    engine warmup, the STT microphone check, and the langid preload - which
    land with the voice round; until then the first spoken reply pays the
    engine spin-up lazily.

    The app lane DOES consume this process's TaskQueue now (see queue_tick), and
    there is exactly one producer in that process: a fired timer. The web UI's
    session commands are deliberately not handled - all four of their producers
    live in the web server, which runs in the service's process, so no such task
    can reach here. That branch lands when a producer for it does.

    Raises SystemExit when the git preflight fails, exactly like the classic
    lane - the caller has not taken the screen yet, so the message is visible.
    """
    import threading

    from vaf.cli.cmd.run import (
        _check_and_install_git,
        _cleanup_stale_subagent_tasks,
        _heartbeat_loop,
        _make_cli_agent,
        _quiet_cli_http_logs,
        _warmup_model,
    )
    from vaf.cli.tui import TUI
    from vaf.core.session import SessionManager
    from vaf import set_current_session_id

    _quiet_cli_http_logs()
    boot_tui = TUI(theme_key)

    if not _check_and_install_git(boot_tui):
        boot_tui.error("Git is required. Install it and run `vaf run` again.")
        raise SystemExit(1)

    # The door comes FIRST: everything below this line reads or writes the
    # user's session records (the stack start, the session claim, the empty-chat
    # cleanup), and a door behind those has already let the visitor in.
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        boot_tui.info("Authentication failed.")
        raise SystemExit(1)

    # At-rest migration + retention, here too. This is the DEFAULT terminal lane
    # (tui_mode "app"), and it was the one lane that never ran it while the
    # modern and classic lanes both did - so a terminal-only user kept plaintext
    # chats indefinitely and the tolerant read never tightened. The same "one
    # lane only" repair this repo has shipped before, found by walking the start
    # paths per platform rather than by anyone hitting it.
    try:
        from vaf.core.at_rest_migration import run_once
        run_once()
    except Exception as _mig_err:
        boot_tui.info(f"At-rest migration skipped: {_mig_err}")
    # Embedding-model reconcile, same every-lane rule as run_once above.
    try:
        from vaf.memory.reembed import ensure_embedding_model_current
        ensure_embedding_model_current()
    except Exception as _reembed_err:
        boot_tui.info(f"Embedding-model reconcile skipped: {_reembed_err}")

    # The service stack (memory DB, sandbox, speech): the tray starts it and
    # STOPS it on quit, so a terminal-only start used to run against a dead
    # stack - memory_search then reported an empty memory that was in truth an
    # unreachable one. Same engine primitive as the tray, on a background
    # thread: the model load below must never wait on a compose up. No compose
    # file (a pip install has none) or no Docker -> honest quiet skip, and the
    # memory tool names the dead DB when asked. AFTER the git gate on purpose:
    # a boot that is about to abort must not leave containers starting.
    from vaf.core.service_stack import start_service_stack_in_background
    if start_service_stack_in_background():
        boot_tui.info("Starting Docker services in the background (memory, sandbox, speech)...")

    session_mgr = SessionManager()
    # A data repair for chats without an owner (from before scope stamping,
    # or saved by a lane that records none; see SessionManager.claim_unscoped):
    # the owner rule already makes them the machine owner's, the claim writes
    # that owner into the files. Before the chat is loaded: the bridge keeps that object
    # and saves it, and one from before the claim put the earlier owner back.
    try:
        from vaf.core.config import get_local_admin_scope_id
        claimed = session_mgr.claim_unscoped(str(get_local_admin_scope_id()))
        if claimed:
            boot_tui.info(f"Claimed {claimed} legacy session(s) for the machine owner.")
    except Exception:
        pass
    session = missing = None
    if session_id:
        try:
            session = session_mgr.load(session_id)
        except FileNotFoundError:
            missing = session_id
    if session is None:
        from vaf.core.config import get_local_admin_scope_id
        try:
            scope = str(get_local_admin_scope_id())
        except Exception:
            scope = None
        session = session_mgr.new(user_scope_id=scope)
        session_mgr.save(session)

    set_current_session_id(session.id)
    # The queue is shared with a running service, whose chats' tasks this must not end.
    _cleanup_stale_subagent_tasks()
    session_mgr.cleanup_empty(exclude_session_id=session.id)

    # The same repair for what is kept under the owner's former name. Not the WhatsApp login: a service
    # may be running beside this terminal and write into it.
    try:
        from vaf.auth.owner_claim import claim_names
        claim_names()
    except Exception:
        pass

    agent = _make_cli_agent(verbose=verbose)

    try:
        session_mgr.state_registry = agent.state_registry
    except Exception:
        pass

    # Backend init in the classic order (_run_modern's provider branch:
    # local downloads + loads + init_chat; API loads + init_chat; warmup
    # only when no API backend answered).
    if agent.provider == "local":
        agent.ensure_model_exists()
        with boot_tui.spinner("Loading model..."):
            agent.load_model(skip_download_check=True)
            agent.init_chat()
    else:
        agent.load_model(skip_download_check=True)
        agent.init_chat()
    if not agent.api_backend:
        _warmup_model(boot_tui)
        try:
            agent.get_token_usage()
        except Exception:
            pass

    # Speech preloads, in the boot phase ON PURPOSE: the terminal is still
    # plain here, so Piper's download progress, ALSA's fd-2 chatter and an
    # honest "pyaudio is not installed" all land where they are readable -
    # lazily inside the app they would surface mid-turn, or shred the
    # alternate screen. Ported from the classic boot; failures warn and never
    # block the chat.
    if agent.config.get("speech_tts_enabled", False):
        try:
            boot_tui.event("Speech", "Preloading TTS resources...", style="dim")
            from vaf.core.speech import get_speech_manager
            sm = get_speech_manager()
            sm._check_piper()
            sm._ensure_voice_model(agent.config.get("speech_language", "en-US")[:2])
            boot_tui.event("Speech", "TTS resources ready", style="success")
        except Exception as exc:
            boot_tui.warning(f"TTS preload failed: {exc}")
    check_microphone(boot_tui, agent.config)
    try:
        from vaf.vendor import langid
        boot_tui.event("System", "Preloading language detection...", style="dim")
        langid.classify("test")     # first call ~1.6s, every later one <1ms
    except ImportError:
        pass

    # The COMPLETE session swap - never the hand-rolled replay loops that the
    # classic lane still carries (those drop tool_calls, images and identity).
    # keep_identity: the machine owner _make_cli_agent bound stays the caller;
    # the load alone would name the session file's owner.
    agent.load_session_context(session.id, keep_identity=True)

    bridge = AgentBridge(agent, session, session_mgr, events)
    if missing:
        bridge.start_notes = (SESSION_MISSING_NOTE.format(id=missing),)
    agent.set_event_sink(bridge.on_sink_event)
    # The tray's liveness signal, started once the bridge that ends it exists: a boot
    # that stops earlier leaves no thread behind, and bridge.shutdown() stops this one.
    # Daemon so it never holds the process open.
    threading.Thread(target=_heartbeat_loop, kwargs={"stop": bridge._heartbeat_stop},
                     daemon=True, name="vaf-tui-heartbeat").start()
    return bridge
