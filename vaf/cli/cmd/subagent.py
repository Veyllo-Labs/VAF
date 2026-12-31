# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
CLI command for running sub-agents in separate terminal windows.
This allows each sub-agent to run in its own terminal window when invoked.

Uses IPC (Inter-Process Communication) to report results back to the main agent.
"""
import typer
import json
import signal
import sys
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Optional

# Fix Windows encoding issues - must be done BEFORE any output
if sys.platform == "win32":
    # Set UTF-8 encoding for subprocess output
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    # Enable Windows console UTF-8 mode if available
    try:
        import ctypes
        # Set console output code page to UTF-8 (65001)
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass

app = typer.Typer()

# The child owns its terminal window: closes on success, holds on failure or with
# --no-auto-close. Single implementation, shared with the workflow runner.
from vaf.cli.autoclose import AUTO_CLOSE_DELAY, finish_terminal  # noqa: F401
from vaf import terminal_text
from vaf.core.helper_answer import person_text


def _safe_print(*args, **kwargs):
    """Print that handles pipe/encoding errors (WebUI piped stdout). Every argument goes out
    without its control characters: what this terminal shows is the task's result, model
    text that a web page or a mail it read can steer."""
    try:
        print(*(terminal_text(str(arg)) for arg in args), **kwargs)
        sys.stdout.flush()
    except (BrokenPipeError, OSError, IOError):
        pass


def _publish_window_line(session_id, task_id, agent_type, status, presence) -> None:
    """One status line of the chat's Sub-Agent window (``subagent_update``) on the event port:
    the web listener installed in this process relays it to the server. ``taskId`` only when
    there is one, as the server's model dump left it. A literal at each call, in the wire's key
    order, so the field guard reads its keys (tests/test_live_view_wire_types.py)."""
    from vaf.core.agent_events import publish
    name = (agent_type or "sub-agent").replace("_", " ").title()
    if task_id:
        publish(None, "subagent_update",
                {"taskId": task_id, "agentName": name, "status": status, "presence": presence},
                session_id=session_id)
    else:
        publish(None, "subagent_update",
                {"agentName": name, "status": status, "presence": presence},
                session_id=session_id)


@contextmanager
def _ctrl_c_held_back():
    """Ctrl+C during the block is held back and raised as KeyboardInterrupt once the block is
    done. For the queue's moves of this window's task (mark_task_running, complete_task,
    fail_task): each takes the task out of one list and puts it into the next in two writes,
    and an interrupt between them left it in neither, a result lost and a step that no zombie
    check finds. Outside the main thread (a test calling run_subagent in
    a worker) nothing is held back. A block that raises drops a held Ctrl+C: its own
    exception goes on, and every path that handles one fails the task anyway."""
    pressed = []
    try:
        previous = signal.signal(signal.SIGINT, lambda *_args: pressed.append(True))
    except ValueError:
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
    if pressed:
        raise KeyboardInterrupt()


def _ignore_ctrl_c() -> None:
    """No further Ctrl+C: the interrupt handler records the failure in two writes too, and a
    held key repeats the signal within milliseconds."""
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:      # not the main thread
        pass


# The defaults are Python's own (Annotated), so a plain call that leaves an argument out gets the
# default and not typer's option object, which is truthy.
@app.command(name="run")
def run_subagent(
    agent_type: Annotated[str, typer.Argument(help="Sub-agent type: coding_agent, librarian_agent, research_agent, document_agent, or browser_agent")],
    task: Annotated[str, typer.Option("--task", "-t", help="Task for the sub-agent (by hand; a sub-agent VAF starts reads its task from the queue)")] = "",
    task_id: Annotated[Optional[str], typer.Option("--task-id", help="Task ID for IPC tracking; without --task or --topic the task is read from the queue by this ID")] = None,
    project_path: Annotated[Optional[str], typer.Option("--project-path", "-p", help="Project path (for coding_agent)")] = None,
    environment: Annotated[Optional[str], typer.Option("--environment", help="Sandbox environment id (for coding_agent)")] = None,
    deploy_to: Annotated[Optional[str], typer.Option("--deploy-to", help="The one server a coding_agent run may deploy to: user@host[:port]:/folder (ssh) or ftps://user@host[:port]/folder (ftp)")] = None,
    resume: Annotated[bool, typer.Option("--resume", help="Continue the plan stored in --project-path (for coding_agent)")] = False,
    topic: Annotated[Optional[str], typer.Option("--topic", help="Topic (for research_agent)")] = None,
    format: Annotated[Optional[str], typer.Option("--format", help="Output format (for research_agent/document_agent)")] = "html",
    max_results: Annotated[Optional[int], typer.Option("--max-results", help="Max results (for research_agent)")] = 5,
    no_auto_close: Annotated[bool, typer.Option("--no-auto-close", help="Don't auto-close terminal after completion")] = False,
):
    """
    Run a sub-agent in a separate terminal window.
    """
    # Ctrl+C in this window raises KeyboardInterrupt, which the handler below turns into a
    # failed step: vaf.cli.cmd.run installs, at import, a SIGINT handler that exits 0, and
    # every vaf command imports it.
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    except ValueError:      # not the main thread (a test calling this in a worker)
        pass

    # Mark that we're in a sub-agent terminal (enables TUI, IPC reporting)
    # NOTE: We do NOT set VAF_NONINTERACTIVE because the terminal IS interactive
    # and we WANT the Live TUI to work (Research Agent, Coding Agent animations)
    os.environ["VAF_IN_SUBAGENT_TERMINAL"] = "1"

    # Provide IDs for debug logger (so we can log actions+reactions per run)
    os.environ["VAF_AGENT_TYPE"] = str(agent_type or "")
    if task_id:
        os.environ["VAF_TASK_ID"] = str(task_id)
    elif not os.environ.get("VAF_TASK_ID"):
        # Direct CLI run without IPC task id: generate a local run id so this
        # process and the tool it hosts log into ONE debug directory. Setting it
        # in the env is safe here — this child process runs exactly one task.
        os.environ["VAF_TASK_ID"] = f"local-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"

    from vaf.core.config import Config
    from vaf.cli import agent_panels
    from vaf.cli.ui import UI
    from vaf.core.platform import Platform
    from vaf import set_current_session_id
    from vaf.core.subagent_ipc import get_ipc
    from vaf.core.subagent_debug import get_subagent_logger_from_env, summarize_result
    import traceback

    # Work where the caller works: terminal children start in $HOME on Linux
    # and macOS, so the coder never saw the project the main agent was started
    # in. BEFORE the debug logger, so the cwd it records is the adopted one.
    Platform.adopt_parent_cwd()

    # Restore session ID from environment (passed from main agent)
    session_id = os.environ.get("VAF_SESSION_ID", "").strip()
    if session_id:
        set_current_session_id(session_id)
    
    lg = get_subagent_logger_from_env(create_fallback=True, agent_type=agent_type)
    if lg:
        lg.event(
            "subagent_start",
            cwd=str(Path.cwd()),
            python=sys.executable,
            argv=list(sys.argv),
        )

    # Get IPC instance if we have a task_id
    ipc = get_ipc() if task_id else None
    # A Ctrl+C held back while the task was marked running (below), raised in the try.
    interrupted_at_start = False
    
    # ═══════════════════════════════════════════════════════════════════════════
    # HEARTBEAT THREAD
    # ═══════════════════════════════════════════════════════════════════════════
    if ipc and task_id:
        import threading
        
        def heartbeat_worker():
            # The pulse also carries this run's progress counts. They ride the write the
            # heartbeat already performs rather than getting one of their own: the record
            # is rewritten either way, and a second writer at a producer's loop speed
            # would multiply the mutation rate on a shared file. read_run_progress()
            # returns None until a producer parks something, and None leaves the record's
            # fields untouched.
            from vaf.core.progress import read_run_progress

            while True:
                try:
                    ipc.update_heartbeat(task_id, progress=read_run_progress())
                except:
                    pass
                time.sleep(3) # Pulse every 3 seconds
        
        # Start heartbeat in background daemon thread
        # It will die automatically when main process exits
        hb_thread = threading.Thread(target=heartbeat_worker, daemon=True)
        hb_thread.start()
        
        # Also mark as running immediately (in case startup takes time). It moves the task
        # from the pending list to the active one in two writes, so a Ctrl+C is held back
        # until both are done, outside the bare except that would swallow it, and then goes
        # to the interrupt handler below, which fails the task that is active by then.
        try:
            with _ctrl_c_held_back():
                try:
                    ipc.mark_task_running(task_id)
                    if lg:
                        lg.event("ipc_mark_task_running", ok=True)
                except: pass
        except KeyboardInterrupt:
            interrupted_at_start = True
    
    success = False
    # Set once the task is reported complete: an interrupt after that point fails nothing.
    delivered = False

    # What the tools of this process announce (file chips, opened documents, live cards)
    # reaches the browser through the web interface's listener, which posts it to the
    # server. Installed before the first tool runs: no tool imports the module on its own.
    from vaf.cli.web_listener import install_web_listener
    install_web_listener()

    try:
        if interrupted_at_start:
            raise KeyboardInterrupt()
        result = None

        # The text a parent hands over (a task, a topic, a job spec) travels through the
        # queue's task store, never the command line. An empty stored text is one (--resume
        # needs none); no text at all is a failed task, not an empty one.
        if ipc and not task and not topic:
            task = ipc.get_task_payload(task_id)
            if task is None:
                raise RuntimeError("The task's text could not be read. Start the task again.")

        if agent_type == "coding_agent":
            from vaf.tools.coder import CodingAgentTool
            tool = CodingAgentTool()
            kwargs = {"task": task}
            if project_path:
                kwargs["project_path"] = project_path
            if environment:
                kwargs["environment"] = environment
            if deploy_to:
                kwargs["deploy_to"] = deploy_to
            if resume:
                kwargs["resume"] = True
            result = tool.run(**kwargs)
            _safe_print(person_text(result))
            
        elif agent_type == "librarian_agent":
            from vaf.tools.librarian import LibrarianTool
            tool = LibrarianTool()
            # The librarian paints nothing; this window shows its header from the start,
            # with or without a chat.
            with agent_panels.librarian_window():
                result = tool.run(task=task)
            _safe_print(person_text(result))
            
        elif agent_type == "research_agent":
            from vaf.tools.research_agent import ResearchAgentTool
            tool = ResearchAgentTool()
            kwargs = {"topic": topic or task}
            if format:
                kwargs["format"] = format
            if max_results:
                kwargs["max_results"] = max_results
            # The research agent paints nothing; this window shows its panel from the start
            # and fills it from the run's live view and narration (vaf.cli.agent_panels).
            with agent_panels.research_window():
                result = tool.run(**kwargs)
            
            _safe_print()
            _safe_print("="*70)
            _safe_print(person_text(result))
            _safe_print("="*70)
        
        elif agent_type == "document_agent":
            from vaf.tools.document_agent import DocumentAgentTool
            tool = DocumentAgentTool()
            result = tool.run(task=task)

            _safe_print()
            _safe_print("="*70)
            _safe_print(person_text(result))
            _safe_print("="*70)

        elif agent_type == "browser_agent":
            from vaf.tools.browser_agent import BrowserAgentTool
            tool = BrowserAgentTool()
            # In this child process VAF_IN_SUBAGENT_TERMINAL=1 is set, so BrowserAgentTool.run
            # executes browser-use in-process here (no re-spawn) and streams its live frames
            # via the web interface; the final result is written to IPC by complete_task below.
            result = tool.run(task=task)
            _safe_print(person_text(result))

        elif agent_type == "learn_agent":
            # Batched document learning. The task is the machine-readable job
            # spec (JSON). Everything else is inherited: VAF_IN_SUBAGENT_TERMINAL arms
            # set_run_progress, the heartbeat stamps (done,total) onto the IPC
            # record every 3s (the TUI TasksLine renders it), complete_task
            # below delivers the result exactly once via the runner drain.
            from vaf.tools.learn_job import run_learn_job
            result = run_learn_job(task)
            _safe_print(person_text(result))

        else:
            try:
                UI.error(f"Unknown sub-agent type: {agent_type}")
            except (BrokenPipeError, OSError):
                pass
            if ipc and task_id:
                with _ctrl_c_held_back():
                    ipc.fail_task(task_id, f"Unknown sub-agent type: {agent_type}")
                if lg:
                    lg.event("ipc_fail_task", ok=True, error="Unknown sub-agent type")
            
            finish_terminal(success=False, no_auto_close=no_auto_close)
        
        # IPC first (file I/O) - MUST happen before any stdout writes
        if ipc and task_id and result:
            with _ctrl_c_held_back():
                ipc.complete_task(task_id, result)
                delivered = True
            if lg:
                lg.event("ipc_complete_task", ok=True, **summarize_result(result))
            try:
                UI.success(f"[OK] Result sent to Main Agent [Task: {task_id}]")
            except (BrokenPipeError, OSError):
                pass
        elif lg:
            lg.event("subagent_result_empty_or_none", ok=True, **summarize_result(result))

        # The Sub-Agent window's last line, for the chat (the port's web listener relays it).
        if session_id:
            _publish_window_line(session_id, task_id, agent_type,
                                 "Completed successfully", "idle")
        delivered = True

        success = True
            
    except Exception as e:
        error_msg = str(e)
        if lg:
            lg.event(
                "subagent_exception",
                ok=False,
                error=error_msg,
                traceback=traceback.format_exc()[:4000],
            )
        
        # IPC first (file I/O) - MUST happen before any stdout writes. A Ctrl+C meanwhile is
        # held back until the failure is recorded and the window shows it: this branch is no
        # interrupt handler's, so an interrupt between fail_task's two writes would leave the
        # task in neither list.
        with _ctrl_c_held_back():
            if ipc and task_id:
                try:
                    ipc.fail_task(task_id, error_msg)
                    if lg:
                        lg.event("ipc_fail_task", ok=True, error=error_msg)
                except Exception:
                    pass

            # The Sub-Agent window shows the error at once.
            if session_id:
                _publish_window_line(session_id, task_id, agent_type,
                                     f"ERROR: {error_msg[:120]}", "error")

        try:
            UI.error(f"Sub-agent execution failed: {error_msg}")
            traceback.print_exc()
        except (BrokenPipeError, OSError):
            pass
    except BaseException as e:
        # An interrupt (Ctrl+C in this window) or a cancel. The task is failed and the
        # window's step closes as failed before the interrupt goes on: otherwise the runner
        # waits on a heartbeat that has stopped, and the chat's step stays running.
        # SystemExit is not one: finish_terminal raises it inside this try for an unknown
        # agent type, whose task is failed already.
        if isinstance(e, SystemExit):
            raise
        _ignore_ctrl_c()
        if not delivered and ipc and task_id:
            # An interrupt inside complete_task, after its result was written and before it
            # returned, is after the delivery too. This process's own record says so even
            # when the parent consumed the result in between and the queue no longer knows
            # the task; otherwise the queue does.
            try:
                delivered = task_id in getattr(ipc, "completed_here", ())
            except Exception:
                pass
            if not delivered:
                try:
                    from vaf.core.subagent_ipc import SubAgentStatus
                    delivered = (ipc.get_task_status(task_id)
                                 == SubAgentStatus.COMPLETED.value)
                except Exception:
                    pass
        if delivered:
            # An interrupt after the task was delivered (while the window prints its success
            # line) leaves the completed step alone, and the process ends like a finished run:
            # exit code 0, because a parent that watches the exit code (the piped lane of
            # Platform.open_new_terminal) reports any other code as an error of the step.
            finish_terminal(success=True, no_auto_close=no_auto_close)
        stopped = ("Stopped: interrupted in the window (Ctrl+C)"
                   if isinstance(e, KeyboardInterrupt) else "Stopped")
        if lg:
            try:
                lg.event("subagent_interrupted", ok=False, error=type(e).__name__)
            except Exception:
                pass
        if ipc and task_id:
            try:
                ipc.fail_task(task_id, stopped)
                if lg:
                    lg.event("ipc_fail_task", ok=True, error=stopped)
            except Exception:
                pass
        if session_id:
            try:
                _publish_window_line(session_id, task_id, agent_type, stopped, "error")
            except Exception:
                pass
        raise
    
    # The window closes on success and holds on failure, so an error stays readable.
    finish_terminal(success=bool(success), no_auto_close=no_auto_close)


@app.command(name="status")
def check_status():
    """Check status of all sub-agent tasks."""
    from vaf.core.subagent_ipc import get_ipc
    from vaf.cli.ui import UI
    
    ipc = get_ipc()
    
    # Get active tasks
    active = ipc.get_active_tasks()
    if active:
        UI.section("[>] Active Sub-Agent Tasks")
        for task in active:
            UI.info(f"  [{task.task_id}] {task.agent_type}: {task.task_description[:50]}...")
    
    # Get pending results
    results = ipc.get_pending_results()
    if results:
        UI.section("[OK] Completed Tasks (waiting for Main Agent)")
        for task in results:
            status_icon = "[OK]" if task.status == "completed" else "[X]"
            UI.info(f"  {status_icon} [{task.task_id}] {task.agent_type}: {task.status}")
    
    # Get paused workflows
    paused = ipc.get_all_paused_workflows()
    if paused:
        UI.section("[||] Paused Workflows")
        for wf in paused:
            UI.info(f"  [{wf.workflow_id}] {wf.workflow_name} waiting for {wf.waiting_for_task_id}")
    
    if not active and not results and not paused:
        UI.info("No active or pending sub-agent tasks.")


@app.command(name="clear")
def clear_queue():
    """Clear all sub-agent queues (for debugging)."""
    from vaf.core.subagent_ipc import get_ipc
    from vaf.cli.ui import UI
    
    ipc = get_ipc()
    ipc.clear_all()
    UI.success("All sub-agent queues cleared.")


if __name__ == "__main__":
    app()

