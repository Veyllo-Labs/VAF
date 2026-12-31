# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a terminal does itself, whoever runs the agent.

Voice input, `repair`, `undo`, `export`, the sub-agent tasks line and the narration listener
work on this machine's microphone, containers, folders and stores and never ask the agent, so
they are the same code whether the agent runs in this process (`AgentBridge`, agent_bridge.py)
or in the VAF service this terminal is attached to (`ServiceBridge`, service_bridge.py). Both
bridges inherit `LocalCommands`; a command defined here is defined in neither of them. A bridge
brings `events`, `session` and the hooks at the end of the class.

Named boundary: not on the public facade. The work itself is the core's (`SpeechManager.listen`,
`repair_service_stack`, `Snapshot`, `SessionManager.export`, the sub-agent queue); this module is
only its presentation in the full-screen app, and its two callers are VAF's own bridges.

Import-light: no textual, no agent; what a command needs is imported when it runs.
"""
import logging
import os
import threading

logger = logging.getLogger(__name__)

# How long the avatar shows that a turn which used tools worked, before it rests again.
SUCCESS_RING_S = 1.6
# The newest entries a replay draws: the messages of a stored chat, the steps of a reply that runs
# already. Enough to read back the working context; a widget costs time to mount, so hundreds of
# them would make every switch pay seconds for scrollback nobody reads.
REPLAY_CAP = 40


def emit_optional(events, name: str, *args) -> None:
    """An event a recorder or an older events object may not have; never raises."""
    fn = getattr(events, name, None)
    if callable(fn):
        try:
            fn(*args)
        except Exception:
            logger.debug("event %s failed", name, exc_info=True)


def start_folder() -> str:
    """The folder this terminal runs in, or "" once it was deleted: asking for it raises then,
    and on the app's thread that would end the app."""
    try:
        return os.getcwd()
    except OSError:
        return ""


def capture_problem(manager) -> str:
    """Why this machine cannot record now and what helps, or "". `ensure_stt_capture`, not a
    bare `stt_mic` read: with the docker engine the constructor skips the microphone, and the
    bare read called every docker-stack machine "no microphone"."""
    if manager.ensure_stt_capture():
        return ""
    import importlib.util
    missing = [name for name, module in (("SpeechRecognition", "speech_recognition"),
                                         ("pyaudio", "pyaudio"))
               if importlib.util.find_spec(module) is None]
    if missing:
        return (f"Voice input needs {' and '.join(missing)}, not installed here. Run "
                '`pip install "vaf[speech]"`, then start the terminal again.')
    return ("No microphone found on this machine. Connect one, or pick another under "
            "Settings › Voice.")


def check_microphone(ui, config=None) -> None:
    """The microphone check of a start, in the plain terminal: the audio library writes to the
    terminal directly, which would damage the full-screen app. With speech input off nothing is
    imported. `config`: anything with `get(key, default)`; without it, the stored
    configuration. Warns, never blocks a start."""
    if config is None:
        from vaf.core.config import Config as config
    if not (config.get("speech_stt_enabled", False) or config.get("stt_enabled", False)):
        return
    try:
        ui.event("Speech", "Checking STT microphone...", style="dim")
        from vaf.core.speech import get_speech_manager
        problem = capture_problem(get_speech_manager())
        if problem:
            ui.warning(problem)
        else:
            ui.event("Speech", "STT microphone ready", style="success")
    except Exception as exc:
        ui.warning(f"STT check failed: {exc}")


# The phases of an engine switch (`local_engine.PHASES`), as the chat names them.
ENGINE_PHASES = {
    "install_env": "creating the vLLM environment",
    "install_vllm": "installing vLLM (several GB, this takes minutes)",
    "install_probe": "checking that vLLM loads on the GPU",
    "download_model": "downloading the model",
    "handover": "stopping the llama server",
    "fit_check": "checking that the model fits",
    "first_start": "starting vLLM once to check that it runs",
    "stop_vllm": "stopping vLLM",
}
ENGINE_BROKE_NOTE = "the engine switch failed on an internal error; try again"
# The GGUF setting is llama.cpp's; under vLLM it would be stored and not run.
GGUF_UNDER_VLLM_NOTE = ("the local engine is vLLM; choose its model under Select Active Model")


def install_log() -> str:
    """Where pip's output of a vLLM installation goes: the app's screen has no room for it."""
    from vaf.core.log_helper import get_app_log_dir
    return str(get_app_log_dir() / "vllm_install.log")


# A message or a command behind a reply.
QUEUED_TURN_NOTE = "queued, runs after the current turn"

# What `restore` did, in both kinds of terminal and in the prompt interfaces.
RESTORED_NOTE = ("The agent has the whole stored chat again. What does not fit its context is "
                 "shortened again.")
NOT_RESTORED_NOTE = "This chat is not stored or cannot be read, so nothing was changed."

# `--session` named a chat the store does not hold; both kinds of start open a new one.
SESSION_MISSING_NOTE = "Session {id} not found; this is a new one."


class NothingToExport(Exception):
    """The chat has nothing to write yet; its text is what the person is told."""


class LocalCommands:
    """The bridge members that need no agent (module docstring)."""

    # One voice capture at a time; the Event is its cooperative cancel.
    _listen_stop = None
    # Single-flight for `repair`: a second run would fight the first one for
    # the same containers, and compose is only idempotent one caller at a time.
    _repair_running = False
    # What this start has to tell the person, in the transcript: a line printed before the app
    # takes the screen is out of sight until the terminal is quit.
    start_notes = ()

    def say_start_notes(self) -> None:
        """Say `start_notes`, once."""
        notes, self.start_notes = self.start_notes, ()
        for note in notes:
            self.events.system_note(note)

    def _emit(self, name: str, *args) -> None:
        """Optional event: a lane whose events object predates it stays quiet
        rather than raising into a command."""
        emit_optional(self.events, name, *args)

    def _check_key(self, provider: str, model: str = "", key: str = ""):
        """The check of a typed key (`provider_switch.check_key`), said before it starts. It is
        a real request, so it never runs on the UI thread; it is its own method so a test can
        answer it without going near the network."""
        from vaf.core import provider_switch
        self.events.system_note(provider_switch.CHECKING_KEY_NOTE)
        return provider_switch.check_key(provider, model, key)

    def _switch_error(self) -> None:
        """An exception inside a switch: the detail goes to the log, the note says what to
        do, without an exception text that means nothing to the person reading it."""
        logger.warning("provider switch failed", exc_info=True)
        self.events.event_note("Provider", "the provider switch failed on an internal "
                                           "error; try again", "error")

    def _engine_step(self, step) -> None:
        """One step of an engine switch, as a note: `step` is what `local_engine.apply` reports,
        and what the service's job carries."""
        phase = step.get("phase")
        if phase and not step.get("error") and step.get("step", 0) < step.get("steps", 0):
            self.events.event_note("Engine", f"{step['step'] + 1}/{step['steps']} "
                                             f"{ENGINE_PHASES.get(phase, phase)}", "info")

    def _engine_done(self, result, log: str = "") -> bool:
        """Say how an engine switch ended (`EngineSwitch.to_dict()`); whether it is done. `log`:
        where the installer's output went when this process did not run it."""
        text = str(result.get("text") or "")
        if result.get("status") == "done":
            self.events.system_note(text)
            return True
        if result.get("note"):
            self.events.system_note(str(result["note"]))
        text = " ".join(t for t in (text, str(result.get("detail") or "")) if t)
        if result.get("code") in ("install_failed", "cuda_probe_failed", "rocm_probe_failed",
                                  "vllm_libs_failed"):
            text += f" Details: {log or install_log()}"
        self.events.event_note("Engine", text, "error")
        return False

    def on_console_event(self, event) -> None:
        """A listener of the event port (`vaf.add_event_listener`, added by `run_tui`): the
        Router/Context/Memory narration, one `new_log` line as an event note, and the coder's
        `coder_output`, whose lines and finished files are `Coder` notes (the coder's panel
        does not draw under the app). Every other event type is not this one's; never
        raises."""
        try:
            kind = getattr(event, "type", None)
            if kind == "coder_output":
                from vaf.cli.agent_panels import coder_line
                text = coder_line(event.data)
                if text:
                    self.events.event_note("Coder", text, "dim")
                return
            if kind != "new_log":
                return
            entry = event.data.get("entry")
            if not isinstance(entry, dict):
                return
            self.events.event_note(str(entry.get("source", "")), str(entry.get("message", "")),
                                   str(entry.get("level", "info")))
        except Exception:
            pass

    # ── voice ───────────────────────────────────────────────────────────────────────
    def listen_voice(self) -> None:
        """`l`/`listen`: capture one utterance and send it as a turn.

        Its own daemon thread, not the agent lane: the classic contract is
        "listening works any time", and the capture blocks for up to
        timeout+utterance - parked on the serialized lane it would wait behind
        a running turn, and parked on the UI thread it would freeze the app.
        The captured text is then sent like any typed message, so a turn that
        is already running still goes first.

        Presentation is the caller's: `on_state` feeds the overlay through the
        event adapter (data, not painting - the reason the framework grew the
        callback), and `voice_done` closes it. Cancel is cooperative:
        `cancel_listen()` trips an Event that `should_stop` reads once per
        chunk. One capture at a time; a second press is told so.
        """
        if self._listen_stop is not None:
            self.events.event_note("Voice", "already listening", "warning")
            return
        stop = threading.Event()
        self._listen_stop = stop

        phase = ""

        def _on_state(now, energy=0.0, threshold=0.0):
            nonlocal phase
            phase = now
            self._emit("voice_level", now, energy, threshold)

        def _capture():
            try:
                from vaf.core.speech import get_speech_manager
                sm = get_speech_manager()
                if not sm.is_stt_enabled():
                    self._emit("voice_done", None,
                               "Speech input is disabled - Settings › Voice")
                    return
                problem = capture_problem(sm)
                if problem:
                    self._emit("voice_done", None, problem)
                    return
                sm.stop()          # never record the agent's own voice
                text = sm.listen(timeout=5, on_state=_on_state, should_stop=stop.is_set)
                if stop.is_set():
                    self._emit("voice_done", None, "cancelled")
                    return
                # The transcript goes back to the APP, which routes it through
                # the same send path a typed message takes - so the turn gets
                # its "You" bubble and its history entry, and the
                # review-before-send preference has one place to act. A direct
                # _run_turn from here streamed an answer into a transcript
                # with no visible question.
                # Nothing heard is what the wait for speech says; any other end without a
                # text was narrated by `listen` itself (a device error, a transcription that
                # failed).
                silent = text == "" or (text is None and phase == "timeout")
                self._emit("voice_done", text or None,
                           "no speech detected" if silent else "")
            except Exception as exc:
                self._emit("voice_done", None, f"speech error: {exc}")
            finally:
                self._listen_stop = None

        threading.Thread(target=_capture, daemon=True,
                         name="vaf-tui-listen").start()

    def cancel_listen(self) -> None:
        stop = self._listen_stop
        if stop is not None:
            stop.set()

    # ── commands ────────────────────────────────────────────────────────────────────
    def repair_stack(self) -> None:
        """`repair`: check the Docker services and put a broken one back.

        Its own thread, not the lane: starting a container engine can take
        minutes, and the lane is what every chat turn waits on. Each step is
        narrated as it finishes, because a run this long with a single line at
        the end is indistinguishable from a hang.
        """
        if self._repair_running:
            self.events.event_note("Repair", "a repair is already running", "warning")
            return
        self._repair_running = True

        def _run():
            try:
                from vaf.cli.cmd.repair import format_status, format_step
                from vaf.core.service_health import repair_service_stack

                self.events.system_note("checking the Docker services...")
                result = repair_service_stack(
                    progress=lambda step: self.events.system_note(format_step(step)))
                for line in format_status(result.get("status_after") or {}):
                    self.events.system_note(line)
                degraded = result.get("degraded") or []
                if result.get("ok") and not degraded:
                    self.events.event_note("Repair", "the service stack is healthy", "success")
                elif result.get("ok"):
                    self.events.event_note(
                        "Repair", "the core stack is up, still to look at: "
                        + ", ".join(degraded), "warning")
                else:
                    self.events.event_note(
                        "Repair", "some services still need attention", "warning")
            except Exception as exc:
                self.events.event_note("Repair", f"failed: {exc}", "error")
            finally:
                self._repair_running = False

        threading.Thread(target=_run, daemon=True, name="vaf-tui-repair").start()

    def undo_last_change(self) -> None:
        """`undo`: roll back the last snapshot of the folder this terminal runs in. Not on
        the UI thread - constructing a Snapshot touches disk and shells out to git."""
        def _run():
            # Asked again here: a reply may have started while the question was open, or
            # while another command ran before this one.
            refusal = self.command_refusal("undo")
            if refusal:
                self.events.system_note(refusal)
                return
            from vaf.core.snapshot import Snapshot
            where = self._undo_place()
            snapshot = Snapshot()
            restored = snapshot.undo()
            if snapshot.problem:
                self.events.event_note(
                    "Undo", f"{where.strip()}: {snapshot.problem}" if where
                    else snapshot.problem, "warning")
            elif restored:
                self.events.system_note(f"rolled back to the last snapshot{where}"
                                        f"{snapshot.came_back}")
            else:
                self.events.event_note("Undo", f"no snapshot available{where}", "warning")
        self._run_local(_run)

    def export_session(self, path: str) -> None:
        """`/export <file>`: the conversation as markdown (or json by
        extension), written where the user said.

        Written off the UI thread; which conversation it is comes from the bridge
        (`_export_source`). Failure is an Export note, never a crash-log path: a
        typo'd directory is an answer, not an incident. The path is taken from the
        folder this terminal runs in (and `~`), markdown is the default, and
        success says "Exported to: <path>" with the whole path.
        """
        read = self._export_source()

        def _run():
            from pathlib import Path
            try:
                fmt = "json" if str(path).lower().endswith(".json") else "markdown"
                target = Path(str(path)).expanduser()
                if not target.is_absolute() and not start_folder():
                    problem = ("the folder this terminal was started in no longer exists; "
                               "give a whole path")
                else:
                    # Not `os.path.abspath`: it drops ".." before a link is followed, so
                    # "link/../chat.md" would write another file than the one named.
                    target = target.absolute()
                    problem = (f"{target} is a folder; give a file name" if target.is_dir()
                               else "" if target.parent.is_dir()
                               else f"the folder {target.parent} does not exist")
                if problem:
                    self.events.event_note("Export", f"failed: {problem}", "error")
                    return
                manager, session, clause = read()
                content = manager.export(session, format=fmt)
                target.write_text(content, encoding="utf-8")
                self.events.system_note(f"Exported to: {target}{clause}")
            except NothingToExport as exc:
                self.events.event_note("Export", str(exc), "warning")
            except Exception as exc:
                self.events.event_note("Export", f"failed: {exc}", "error")
        self._run_local(_run)

    # ── the sub-agent tasks line ────────────────────────────────────────────────────
    def tasks_snapshot(self) -> list:
        """(marker, label, id8, elapsed, progress) rows for the TasksLine - session-scoped
        accessors only (Rule 4.4), unlike the classic toolbar's global paused read.

        `progress` is "done/total" or "" - never a percentage, and never "0/0". A child
        that reports no counts, and one that has not planned yet, both render as nothing:
        an empty column is honest, a 0% bar that never moves is not.
        """
        entries = []
        try:
            from datetime import datetime

            from vaf import session_context
            from vaf.core.subagent_ipc import get_ipc
            ipc = get_ipc()
            # SCOPED, not a permanent stamp: this runs on whatever thread
            # polls (the app's tasks thread live, the caller's thread in
            # tests), and a stamp that outlives the read leaks the session
            # onto a foreign thread - it killed the env fallback for every
            # later reader on that thread. session_context restores even the
            # "never told" state, which a save-and-restore from out here
            # cannot (told-None and never-told answer differently).
            with session_context(str(self.session.id)):
                return self._tasks_snapshot_rows(ipc, datetime)
        except Exception:
            pass
        return entries

    def _tasks_snapshot_rows(self, ipc, datetime) -> list:
        entries = []
        try:
            from vaf.core.subagent_ipc import get_current_session_id
            for task in ipc.get_active_tasks_for_current_session():
                elapsed = self._elapsed(datetime.fromisoformat(task.created_at))
                agent_type = task.agent_type
                done, total = task.progress_done, task.progress_total
                progress = f"{done}/{total}" if total else ""
                if agent_type.startswith("workflow:"):
                    entries.append(("[>>]", agent_type.split(":", 1)[1],
                                    task.task_id[:8], elapsed, progress))
                else:
                    entries.append(("[>]", agent_type, task.task_id[:8], elapsed, progress))
            for wf in ipc.get_paused_workflows_for_session(get_current_session_id()):
                elapsed = self._elapsed(datetime.fromisoformat(wf.created_at))
                entries.append(("[||]", wf.workflow_name,
                                wf.waiting_for_task_id[:8], elapsed, ""))
        except Exception:
            pass
        return entries

    @staticmethod
    def _elapsed(start) -> str:
        from datetime import datetime
        secs = int((datetime.now() - start).total_seconds())
        return f"{secs}s" if secs < 60 else f"{secs // 60}m {secs % 60}s"

    # ── what a bridge brings ────────────────────────────────────────────────────────
    def command_refusal(self, word: str, *, toast: bool = False) -> str:
        """Why the command `word` cannot run now, or "". `toast`: it is read over Settings."""
        return ""

    def queued_line(self) -> str:
        """What a message or a command given now is told when it has to wait, or ""."""
        return QUEUED_TURN_NOTE if self.busy else ""

    def command_question(self, word: str) -> str:
        """The question to ask before `word` when it is not the registry's, or ""."""
        return ""

    def _undo_place(self) -> str:
        """Which folder `undo` acted in, as the end of its note, or ""."""
        return ""

    def _run_local(self, fn) -> None:
        """Run `fn` off the UI thread, one after another; an exception becomes a note."""
        raise NotImplementedError

    def _export_source(self):
        """Asked on the UI thread, when the command is given: a function that reads (session
        manager, the chat to write, a clause for the "Exported to" note or "") off it, and
        raises `NothingToExport` for a chat with nothing in it."""
        raise NotImplementedError
