# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Background host processes: started detached, read, written to, stopped - and a wake turn
in the chat that started them when they end.

A long command blocked the agent's whole turn: a local test server, an upload, a build that
outlives any sensible wait. This is a shell's ``&`` for the agent. ``start()`` runs the
command and returns at once; the output goes to a private log; the agent reads the log,
types into the process (a server console), stops it; and when the process exits on its own,
the chat it came from gets a new turn through the same wake lane a fired timer uses
(``task_queue.enqueue_wake_turn``), with the person's identity.

Boundaries, each deliberate:

- **One chat, one person.** A process is visible only to the (user scope, session) that
  started it; every lookup takes both, and a foreign id reads as unknown.
- **A private log.** ``<config dir>/processes/<session>/<id>.log``: the directory is
  owner-only, the file 0600, and neither sits in the project folder a person browses. The
  logs of this run are removed when VAF exits.
- **A cap.** At most ``MAX_PER_CHAT`` running processes per chat.
- **They end with VAF.** ``terminate_all()`` runs at exit (an atexit hook, and the tray's
  quit calls it before its hard exit). A crash that kills VAF without either leaves them
  running; the registry is in memory and cannot know them after a restart.
- **Not where nobody can be woken.** The wake turn reaches the chat through the process
  that started the command, so a messaging-channel session (no wake delivery there) and a
  sub-agent child process (it exits long before the command) are refused by the tool.
  ``background_refusal()`` is that one check, for every background lane: host commands
  here and runs in a sandbox environment (python_sandbox, vaf/core/environments.py).

The process tree is stopped with ``Platform.terminate_process_tree``, the same code that
stops sub-agent children: a command run through a shell is only the child of that shell.

``run_foreground()`` is the waiting counterpart (host_bash, python_exec): the call waits for
the command, and Stop ends the command and everything it started instead of only freeing
the agent.

Every command started for the agent gets its environment from ``agent_env()``, which marks
it (``AGENT_COMMAND_ENV``). VAF's terminal commands act as the machine owner and are for a
person at the terminal, so they refuse a caller that carries the mark (vaf/cli/gate.py): the
agent has tools of its own that know whose turn it is. NAMED BOUNDARY: a command that
deliberately clears its environment is not stopped by this; what an account with
``host_bash`` can do on this computer is an account permission (docs/security/SANDBOXING.md).
Not on the facade: its callers are VAF's own host tools (host_bash, python_exec, ``start``),
and the door it serves is VAF's own terminal. ``own_process_group()`` (the Popen arguments
that make a child lead its own process group) also serves the local MCP servers
(vaf/tools/mcp_client.py); it is three Popen arguments, not a primitive of its own.
"""
from __future__ import annotations

import atexit
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from vaf.core.work_folder import declared_work_folder

MAX_PER_CHAT = 8

# The mark on every command VAF starts for the agent; see the module docstring.
AGENT_COMMAND_ENV = "VAF_AGENT_COMMAND"

# How much of the log's end a wake turn carries. The agent reads more with the log action.
WAKE_TAIL_CHARS = 1500


class ProcessRefused(Exception):
    """A start that this module will not perform; the message says why, for the model."""


def agent_env(secret_env: Optional[Dict[str, str]] = None, **extra: str) -> Dict[str, str]:
    """The environment of a command started for the agent: this process's, UTF-8 output,
    ``extra``, the person's named credentials, the background run the command belongs to, and
    the mark.

    The run (``BackgroundRun.declaration_env``) is declared in the caller's context, which a
    process cannot inherit, and it is the whole answer: what this process inherited of an
    earlier run (a sub-agent carries its run in its environment) is left out, so a context that
    declares no run starts a command of no run, and one without an id passes on nobody's.
    Without the declaration a program built on VAF that an automation starts, and
    that names no ``run_kind``, would take itself for a person's: its agent would ask, and its
    prompt would count as the user's answer to a question that is still open."""
    from vaf.core.subagent_ipc import get_current_background_run
    run = get_current_background_run()
    inherited = {k: v for k, v in os.environ.items()
                 if k not in ("VAF_BACKGROUND_RUN", "VAF_BACKGROUND_RUN_ID")}
    return {**inherited, "PYTHONIOENCODING": "utf-8", **extra, **(secret_env or {}),
            **(run.declaration_env() if run is not None else {}), AGENT_COMMAND_ENV: "1"}


def started_by_agent(environ: Optional[Dict[str, str]] = None) -> bool:
    """Whether this process runs inside a command VAF started for the agent."""
    return (os.environ if environ is None else environ).get(AGENT_COMMAND_ENV) == "1"


def in_subagent_process() -> bool:
    """Whether this process is a sub-agent child (``VAF_IN_SUBAGENT_TERMINAL``). Such a
    process ends with its run, long before a background job it started would."""
    return os.environ.get("VAF_IN_SUBAGENT_TERMINAL", "").strip().lower() in ("1", "true", "yes")


def background_refusal(session_id: Optional[str], source: str = "") -> Optional[str]:
    """Why a background job started from here could not report back, or None when it can.

    A background job's end reaches its chat as a wake turn queued in the process that
    started it. Nobody is told in four places: a call without a chat, a messaging-channel
    chat (no wake delivery there; ``source`` is the live chat source when the caller knows
    it, the session id's prefix is the other signal), a sub-agent child, whose process ends
    before the job does, and a process where no lane runs wake turns (the prompt interface;
    ``task_queue.declare_wake_runner``). Every background lane asks this one question:
    host_bash, sandbox_exec and python_sandbox."""
    from vaf.core.task_queue import wake_runner_here
    from vaf.core.tool_dispatch import is_channel_session

    sid = str(session_id or "").strip()
    if not sid:
        return "a background run needs a chat to report back to, and this call has none"
    if is_channel_session(source, sid):
        return "nobody could be told when it ends in a messaging-channel chat"
    if in_subagent_process():
        return ("a sub-agent's process ends before the run does (report that the main chat "
                "should start it)")
    if not wake_runner_here():
        return ("this terminal does not run the turns VAF starts by itself, so nobody would be "
                "told when it ends (VAF as a service runs them: vaf start)")
    return None


@dataclass
class BackgroundProcess:
    id: str
    command: str
    session_id: str
    user_scope_id: Any
    username: Optional[str]
    role: Optional[str]
    source: str
    log_path: Path
    started_at: float = field(default_factory=time.time)
    exit_code: Optional[int] = None
    finished_at: Optional[float] = None
    stopped_by_agent: bool = False
    popen: Any = None
    # The process group the command leads (POSIX, start_new_session: the pid). Recorded
    # at start, so a group whose leader has exited - a detached server left behind by the
    # shell - can still be stopped. After the leader has exited only the GROUP is ever
    # signalled, never the pid, which may belong to an unrelated process by then.
    pgid: Optional[int] = None
    # The folder the turn that started it worked in (vaf/core/work_folder.py), "" for the
    # process's own: the turn that reports its end goes on there.
    work_folder: str = ""
    # The stored credentials the command was handed (vaf/core/user_secrets.py), kept in memory
    # only, to scrub them from what is read back into the conversation.
    secret_env: Dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def describe(self) -> str:
        took = (self.finished_at or time.time()) - self.started_at
        state = "running" if self.running else (
            "stopped" if self.stopped_by_agent else f"exited with code {self.exit_code}")
        return f"{self.id}: {state}, {int(took)} s - {self.command[:120]}"


_lock = threading.Lock()
_registry: Dict[str, BackgroundProcess] = {}
_atexit_registered = False


def _owner_key(user_scope_id: Any, session_id: Optional[str]) -> tuple:
    from vaf.core.trust import _scope_key
    return (_scope_key(user_scope_id), str(session_id or "").strip())


def _log_dir(session_id: str) -> Path:
    from vaf.core.path_jail import safe_entry_name
    from vaf.core.platform import Platform
    from vaf.core.secure_store import harden_dir
    root = Platform.config_dir() / "processes"
    folder = root / safe_entry_name(session_id)
    folder.mkdir(parents=True, exist_ok=True)
    harden_dir(root)
    harden_dir(folder)
    return folder


def _open_private(path: Path):
    """The log file, created owner-only before anything is written into it."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(fd, "wb")


def own_process_group() -> Dict[str, Any]:
    """Popen arguments that make the child lead its own process group, so stopping it
    reaches everything it started (``Platform.terminate_process_tree``). Shared with the
    local MCP servers (vaf/tools/mcp_client.py)."""
    if os.name == "nt":
        return {"creationflags": (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                  | getattr(subprocess, "CREATE_NO_WINDOW", 0))}
    return {"start_new_session": True}


class ForegroundCancelled(subprocess.SubprocessError):
    """``run_foreground`` ended the command because its call was stopped."""

    def __init__(self, cmd, output=None, stderr=None):
        super().__init__(f"stopped before it finished: {cmd}")
        self.cmd, self.output, self.stderr = cmd, output, stderr


def run_foreground(command, *, timeout: float, env: Optional[Dict[str, str]] = None,
                   cwd: Optional[str] = None, shell: bool = True,
                   poll: float = 0.5) -> subprocess.CompletedProcess:
    """Run ``command`` and wait for it, as ``subprocess.run(capture_output=True, text=True)``
    does - but so that Stop reaches it.

    ``subprocess.run`` could not be stopped: Stop freed the agent (``run_bounded`` abandons
    the worker thread) while the command ran on until its own timeout, and at that timeout
    only the shell was killed - what the shell had started ran on. Here the command leads its
    own process group, the wait runs in ``poll``-second slices, and the whole tree is ended
    when the call is stopped (``bounded_run.cancel_requested``: the Stop button, an account
    whose access was taken away, the dispatcher's deadline) or ``timeout`` passes.

    stdin is empty: nobody can type into a foreground call, so a command that asks for
    input reads end-of-file at once instead of waiting out its timeout.

    Raises ``subprocess.TimeoutExpired`` at the deadline and ``ForegroundCancelled`` on a
    stop, each after the tree is gone and carrying the output read so far.

    Without ``cwd`` the command runs in the folder this turn works in
    (`vaf.core.work_folder`), as `start` does.
    """
    from vaf.core.bounded_run import cancel_requested
    from vaf.core.platform import Platform
    popen = subprocess.Popen(command, shell=shell, cwd=cwd or declared_work_folder() or None,
                             env=env, text=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, **own_process_group())
    deadline = time.monotonic() + max(1.0, float(timeout))
    while True:
        try:
            out, err = popen.communicate(timeout=poll)
            return subprocess.CompletedProcess(command, popen.returncode, out, err)
        except subprocess.TimeoutExpired:
            pass
        cancelled = cancel_requested()
        if cancelled or time.monotonic() >= deadline:
            break
    Platform.terminate_process_tree(popen.pid, grace=1.0,
                                    pgid=None if os.name == "nt" else popen.pid)
    try:
        out, err = popen.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        # Something that left the group still holds the pipes open; the tree is stopped,
        # so stop waiting for them.
        out = err = None
        for stream in (popen.stdout, popen.stderr):
            try:
                stream.close()
            except Exception:
                pass
    if cancelled:
        raise ForegroundCancelled(command, output=out, stderr=err)
    raise subprocess.TimeoutExpired(command, timeout, output=out, stderr=err)


def start(command: str, *, session_id: str, user_scope_id: Any = None,
          username: Optional[str] = None, role: Optional[str] = None,
          source: str = "web", cwd: Optional[str] = None,
          secret_env: Optional[Dict[str, str]] = None) -> BackgroundProcess:
    """Start ``command`` detached and return its record. Raises ProcessRefused."""
    global _atexit_registered
    command = str(command or "").strip()
    session_id = str(session_id or "").strip()
    if not command:
        raise ProcessRefused("no command given")
    if not session_id:
        raise ProcessRefused("a background command needs a chat to report back to, "
                             "and this call has none")
    owner = _owner_key(user_scope_id, session_id)
    with _lock:
        running = [p for p in _registry.values()
                   if _owner_key(p.user_scope_id, p.session_id) == owner and p.running]
        if len(running) >= MAX_PER_CHAT:
            raise ProcessRefused(
                f"this chat already runs {len(running)} background commands (the limit is "
                f"{MAX_PER_CHAT}); stop one first:\n" + "\n".join(p.describe() for p in running))

    proc_id = "p-" + uuid.uuid4().hex[:8]
    try:
        log_path = _log_dir(session_id) / f"{proc_id}.log"
        log_file = _open_private(log_path)
    except Exception as e:
        raise ProcessRefused(f"no private log could be created for it: {e}") from None
    kwargs: Dict[str, Any] = {
        "shell": True, "stdin": subprocess.PIPE, "stdout": log_file,
        "stderr": subprocess.STDOUT, "cwd": cwd or declared_work_folder() or None,
        "env": agent_env(secret_env, PYTHONUNBUFFERED="1"),
    }
    kwargs.update(own_process_group())
    try:
        popen = subprocess.Popen(command, **kwargs)
    except Exception as e:
        raise ProcessRefused(f"the command could not be started: {e}") from None
    finally:
        # The child holds its own handle now; ours is not needed after the spawn.
        try:
            log_file.close()
        except Exception:
            pass

    record = BackgroundProcess(
        id=proc_id, command=command, session_id=session_id, user_scope_id=user_scope_id,
        username=username, role=role, source=source or "web", log_path=log_path, popen=popen,
        pgid=None if os.name == "nt" else popen.pid, secret_env=dict(secret_env or {}),
        work_folder=declared_work_folder(),
    )
    with _lock:
        _registry[proc_id] = record
        if not _atexit_registered:
            atexit.register(terminate_all)
            _atexit_registered = True
    threading.Thread(target=_watch, args=(record,), name=f"vaf-process-{proc_id}",
                     daemon=True).start()
    return record


def _watch(record: BackgroundProcess) -> None:
    """Wait for the process; on its own exit, wake the chat it belongs to."""
    try:
        code = record.popen.wait()
    except Exception:
        code = -1
    with _lock:
        record.exit_code = code
        record.finished_at = time.time()
        woken_by_agent = record.stopped_by_agent
    try:
        if record.popen.stdin:
            record.popen.stdin.close()
    except Exception:
        pass
    if woken_by_agent:
        return   # the agent stopped it and already knows
    try:
        from vaf.core.task_queue import enqueue_wake_turn
        enqueue_wake_turn(
            kind="process", session_id=record.session_id, text=wake_text(record),
            source=record.source, user_scope_id=record.user_scope_id,
            username=record.username, role=record.role,
            extra={"process_id": record.id,
                   **({"work_folder": record.work_folder} if record.work_folder else {})},
        )
    except Exception:
        pass


def wake_text(record: BackgroundProcess) -> str:
    """What the agent reads when its background command has ended."""
    took = int((record.finished_at or time.time()) - record.started_at)
    tail = read_tail(record, max_chars=WAKE_TAIL_CHARS).strip() or "(no output)"
    return (
        f"⚙ Background command finished: {record.command[:160]} ({record.id}, exit "
        f"{record.exit_code}, after {took} s).\n"
        f"End of its output:\n{tail}\n\n"
        f"Continue with what it was started for, or tell the user how it went. "
        f"host_process(action=\"log\", id=\"{record.id}\") shows more of the output."
    )


def get(proc_id: str, *, session_id: Optional[str], user_scope_id: Any = None
        ) -> Optional[BackgroundProcess]:
    """The record, for its own chat and person only; None for anything else."""
    with _lock:
        record = _registry.get(str(proc_id or "").strip())
    if record is None:
        return None
    if _owner_key(record.user_scope_id, record.session_id) != _owner_key(user_scope_id, session_id):
        return None
    return record


def list_for(*, session_id: Optional[str], user_scope_id: Any = None) -> List[BackgroundProcess]:
    owner = _owner_key(user_scope_id, session_id)
    with _lock:
        return [p for p in _registry.values()
                if _owner_key(p.user_scope_id, p.session_id) == owner]


def list_for_scope(user_scope_id: Any) -> List[BackgroundProcess]:
    """Every RUNNING background command of one account, across its chats. For stopping an
    account whose access was taken away (vaf.core.revocation); Stop alone spares these."""
    from vaf.core.trust import _scope_key
    key = _scope_key(user_scope_id)
    with _lock:
        return [p for p in _registry.values() if _scope_key(p.user_scope_id) == key and p.running]


def read_tail(record: BackgroundProcess, *, max_chars: int = 4000) -> str:
    """The end of the log. A long log is read from its end, never loaded whole."""
    try:
        size = record.log_path.stat().st_size
        with open(record.log_path, "rb") as fh:
            fh.seek(max(0, size - max_chars))
            data = fh.read()
    except OSError:
        return ""
    from vaf.core.user_secrets import scrub
    text = scrub(data.decode("utf-8", errors="replace"), record.secret_env)
    if size > max_chars:
        cut = text.find("\n")
        text = f"... ({size - len(data)} earlier bytes not shown)\n" + (
            text[cut + 1:] if 0 <= cut < len(text) - 1 else text)
    return text


def write(record: BackgroundProcess, text: str) -> str:
    """Send one line to the process's standard input (a server console, a prompt)."""
    if not record.running:
        return f"{record.id} has already ended (exit {record.exit_code})."
    line = str(text or "")
    if not line.endswith("\n"):
        line += "\n"
    try:
        record.popen.stdin.write(line.encode("utf-8"))
        record.popen.stdin.flush()
    except Exception as e:
        return f"{record.id} did not accept the input: {e}"
    return f"sent to {record.id}: {line.strip()[:200]}"


def stop(record: BackgroundProcess) -> str:
    from vaf.core.platform import Platform
    if not record.running:
        # The command itself has ended; what it detached into its group may not have.
        try:
            Platform.terminate_process_group(record.pgid, grace=1.0)
        except Exception:
            pass
        return (f"{record.id} had already ended (exit {record.exit_code}); anything it left "
                f"running in its process group is stopped now.")
    with _lock:
        record.stopped_by_agent = True
    try:
        Platform.terminate_process_tree(record.popen.pid, grace=3.0, pgid=record.pgid)
    except Exception as e:
        return f"{record.id} could not be stopped: {e}"
    try:
        code = record.popen.wait(timeout=5)
    except Exception:
        code = None
    if code is not None:
        # Recorded here as well as by the watcher: both wake from the same wait, and on Windows
        # (no wait lock there) the caller could read "still running" before the watcher's
        # thread got to write it down. The watcher writes the same code again and, since the
        # agent stopped it, wakes nobody.
        with _lock:
            if record.exit_code is None:
                record.exit_code = code
                record.finished_at = time.time()
    return f"stopped {record.id}"


def terminate_all() -> int:
    """Stop every background process of this VAF and remove this run's logs."""
    with _lock:
        records = list(_registry.values())
        _registry.clear()
    from vaf.core.platform import Platform
    stopped = 0
    for record in records:
        was_running = record.running
        record.stopped_by_agent = True
        try:
            if was_running:
                Platform.terminate_process_tree(record.popen.pid, grace=2.0, pgid=record.pgid)
                stopped += 1
            else:
                # The shell has ended; its group may still hold what it detached (a server
                # started with "&"). The group only - the pid may not be ours any more.
                Platform.terminate_process_group(record.pgid, grace=1.0)
        except Exception:
            pass
        try:
            record.log_path.unlink()
        except OSError:
            pass
    return stopped
