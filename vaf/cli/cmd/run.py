# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import click
import typer
from typer.core import TyperGroup
import sys
import os
import signal
import time
import requests
import platform
import re
import subprocess
from datetime import datetime
from rich.panel import Panel
from vaf.core.at_files import inline_at_files, read_at_files
from vaf.core.completion import open_reasoning_closer, split_control_head
from vaf import list_sessions, returned_turn_copy, stored_turn_copy
from vaf.markers import ASYNC_ACK, GENERATION_STOPPED
from vaf.cli.ui import UI
from vaf.core.helper_answer import person_text
from vaf.core.log_helper import append_crash_log
from vaf.core.terminal_text import TerminalConsole, escape_markup, terminal_json
from vaf import own_links_as_labels, terminal_text
from vaf.core import agent_events
import threading


def _require_server_extra() -> None:
    """Friendly gate for slim installs, checked before any heavy startup of `--web`."""
    import importlib.util

    missing = [m for m in ("fastapi", "uvicorn", "websockets") if importlib.util.find_spec(m) is None]
    if missing:
        console.print(
            f"[red]The Web UI needs VAF's optional server dependencies (missing: {', '.join(missing)}).[/red]"
        )
        # markup=False: rich would otherwise eat the [server]/[all] extras as tags.
        console.print(
            'Install with: pip install "vaf[server]"  (or the full product: pip install "vaf[all]")',
            markup=False,
        )
        raise typer.Exit(1)


def _make_cli_agent(verbose: bool = False, host_audio: bool = True, *,
                    ask_on_terminal: bool = False):
    """Create the interactive CLI agent and bind it to the local-admin identity.

    Why this exists
    ---------------
    The CLI has no authentication: the local user is always the admin. Unlike the web
    path, where ``vaf.auth.caller.request_account`` resolves a
    ``user_scope_id`` from the request's verified token, the CLI calls
    ``Agent.chat_step()`` directly and never resolves one. Without
    binding it here the agent runs under scope ``None`` -> the ``"default"`` bucket,
    which is a *different* identity from the admin scope the WebUI uses. Because
    ``last_interaction`` and memory/RAG are both keyed by ``user_scope_id``, this made
    the CLI show stale/empty context (e.g. "last interaction 10 days ago", "no memories
    about you") even though the same human was active in the WebUI.

    What it does
    ------------
    Applies the same fallback a tokenless local request already gets on the web side
    (``vaf/auth/caller.request_account``, a request without a sign-in): binds the agent to
    ``get_local_admin_scope_id()`` / ``get_local_admin_username()``. This is
    re-applied on *every* agent (re)creation — initial start and config/session reloads —
    because ``Agent.__init__`` does not set a scope, so a reload would otherwise drop back
    to ``"default"``.

    Scope note
    ----------
    CLI-only. The Web/Channel paths keep their server-validated JWT scope and are NOT
    affected; the multi-user separation there is untouched.

    ``ask_on_terminal`` registers the terminal prompt as the agent's confirmation
    responder (``vaf.cli.terminal_confirm``). Only the classic lane asks for it: it binds no
    chat, so nothing else could answer. The lanes that bind a chat put their questions on
    the store of open questions instead (the TUI's gate screen and the web UI answer there),
    and ``vaf prompt`` is non-interactive and refuses.

    NAMED BOUNDARY: the classic lane's session loads (eight sites in this module) keep the
    LOADED session's identity, without ``keep_identity``. The terminal app (agent_bridge)
    keeps the owner over every load; this lane does not, as before. Its agent is
    owner-bound (``_identity_is_owner_bound`` below), its role stays the one bound here, and
    the chats it creates have no owner, so the scope a load assigns is None, which every
    scoped store reads as the local admin. Keeping the owner here would change memory and
    file-jail scoping on this lane for a session another account owns, unmeasured.
    """
    # Imported here and nowhere at module level: a terminal attached to the service builds no
    # agent, and its start does not load the engine (tests/test_attached_start_imports.py).
    from vaf import CoreAgent
    # host_audio: the interactive CLI is the only lane with a human at this
    # machine's speakers; run_prompt (-p) passes False (machine/script lane).
    a = CoreAgent(verbose=verbose, run_kind="chat", host_audio=host_audio)
    try:
        from vaf.core.identity_binding import bind_identity, resolve_owner_identity

        # The scope is bound as configured, not parsed into a UUID: is_admin_identity
        # compares it against that same config value as a plain string, so parsing one
        # side only would demote the owner wherever the value is stored in a different
        # spelling. Memory search normalises and fails closed on its own.
        bind_identity(a, resolve_owner_identity())
        # This lane's caller is the machine owner and stays the machine owner, whatever
        # session is open. `load_session_context` assigns the LOADED session's owner to
        # the agent, so after `vaf run --session <id>` the bound scope can be another
        # tenant's. Anything that reads across sessions must follow the caller, not the
        # open file, and this flag is how it knows which lane it is in.
        a._identity_is_owner_bound = True
    except Exception:
        # Identity binding must never block the CLI from starting; fall back to defaults.
        pass
    # The web UI's tool cards, context updates and file chips reach it through the listener
    # its module registers when it is imported. The engine no longer imports it on its own,
    # so every CLI lane installs it before the agent's first turn, instead of relying on
    # whichever later call happens to import the module first.
    from vaf.cli.web_listener import install_web_listener
    install_web_listener()
    if ask_on_terminal:
        from vaf.cli.terminal_confirm import terminal_confirmation
        a.set_confirmation_responder(terminal_confirmation)
    return a


def _quiet_cli_http_logs() -> None:
    """Silence per-request httpx/httpcore INFO logs on the CLI console.

    The OpenAI/DeepSeek SDK logs every call as
    ``INFO:httpx:HTTP Request: POST .../chat/completions "HTTP/1.1 200 OK"``.
    Anything that puts the root logger at INFO routes those records to the console - a
    dependency calling ``logging.basicConfig`` at import time, or a server lane sharing
    the process. We raise the *logger* level (not the root logger) for httpx/httpcore so
    those INFO records are dropped at the source; that keeps working regardless of what
    the root logger is set to, and mirrors the existing approach in
    ``vaf.tools.research_agent``.

    Called only from the interactive CLI commands (``vaf run`` / ``vaf prompt``), never at
    import time, so the headless/server/tray processes keep their logging untouched.
    """
    import logging
    for _name in ("httpx", "httpcore"):
        logging.getLogger(_name).setLevel(logging.WARNING)


def _heartbeat_loop(interval=5, stop=None):
    """Background thread to send heartbeats to the persistent server (Tray App).

    Ends when `stop` (a threading.Event) is set; the owner of the thread sets it on its
    own shutdown, so a session that ended leaves no thread posting behind it.

    It dials every interval even while LOCAL_API_DOWN holds a pause: the tray judges a
    session idle after server_idle_timeout (15 s by default) without a heartbeat, and a
    heartbeat held back by a pause another sender started would stretch the gap to the
    pause plus the interval. It reports its outcome to the memory, so a heartbeat that
    gets through ends the push fallback's pause early and one that is refused starts it.
    Its own refused connect costs about a second on Windows, in this background thread."""
    import threading
    import uuid
    try:
        from vaf.core.parent_relay import internal_api_base
        from vaf.core.connection_failure import never_connected
        from vaf.harness.web_interface import LOCAL_API_DOWN
    except ImportError:
        # A slim install without the [server] extra (no fastapi) runs no local API to
        # signal; the heartbeat has nothing to do there and ends instead of dying.
        return
    stop = stop or threading.Event()
    client_id = str(uuid.uuid4())
    while not stop.is_set():
        # TLS-aware internal base: with local_network_tls_enabled the public
        # 8001 port speaks HTTPS - a hardcoded plain-HTTP POST dies silently.
        base = internal_api_base()
        try:
            requests.post(
                f"{base}/api/heartbeat",
                json={"client_id": client_id, "timestamp": time.time()},
                timeout=1
            )
            LOCAL_API_DOWN.reached(base)
        except Exception as exc:
            # Silence if the server is not running or unreachable.
            if never_connected(exc):
                LOCAL_API_DOWN.failed(base)
        stop.wait(interval)


class _RunGroup(TyperGroup):
    """`vaf run [MESSAGE]` and its subcommands share one group, and click lets the optional
    MESSAGE argument swallow a subcommand's name: `vaf run prompt -p "x"` made "prompt" the
    message and refused -p as an unknown option. A first token that names a subcommand is
    that subcommand; anything else is still the message."""

    def parse_args(self, ctx, args):
        if args and args[0] in self.commands:
            click.Command.parse_args(self, ctx, [])   # the group's own options at their defaults
            ctx._protected_args, ctx.args = [args[0]], list(args[1:])
            return ctx.args
        return super().parse_args(ctx, args)


app = typer.Typer(cls=_RunGroup)
console = TerminalConsole()


# ═══════════════════════════════════════════════════════════════════════════════
# SUB-AGENT STATUS FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def _check_subagent_results(tui, agent):
    """
    Check for completed sub-agent results and display them.
    Also resumes any paused workflows waiting for these results.
    Called at the beginning of each chat interaction.
    
    Returns:
        list: List of result texts (strings) found and processed
    """
    try:
        from vaf.core.subagent_ipc import get_ipc, get_current_session_id
        ipc = get_ipc()
        
        # CRITICAL: Only get results for CURRENT session (not old sessions!), and with no
        # session only the tasks this agent started: the queue is shared with the running
        # service, whose sessionless results (an agent room's) belong to nobody here.
        current_session = get_current_session_id()
        results = ipc.get_pending_results_for(
            current_session,
            own_task_ids=list(getattr(agent, "_async_subagent_tasks", {}) or {}))
        if not results:
            return []
        
        found_results_text = []
        
        for task in results:
            # Check if a paused workflow is waiting for this result, and CLAIM it before
            # acting on it. The headless/web drain can see the same finished task, and a
            # read-then-resume would let both replay the remaining steps.
            # claim_paused_workflow pops the record atomically: exactly one winner, and the
            # loser falls through to the ordinary result handling below.
            paused_wf = ipc.get_paused_workflow_for_task(task.task_id)
            if paused_wf is not None and task.status == "completed":
                paused_wf = ipc.claim_paused_workflow(paused_wf.workflow_id)

            if task.status == "completed":
                # Detect if this is a workflow result (agent_type starts with "workflow:")
                is_workflow = task.agent_type.startswith("workflow:")
                
                # A result, an error, an agent type and a workflow name are the sub-agent's
                # text: escaped where they enter the panels' markup, so "[/x]" cannot raise
                # before consume_result below (the same result would fail at every pass) and a
                # "[link=...]" stays text. The app's Textual lane renders these panels without
                # TerminalConsole, so this escape is the only protection there.
                if paused_wf:
                    tui.console.print()
                    tui.console.print(Panel(
                        f"[bold green][OK] Sub-Agent complete - resuming workflow[/bold green]\n\n"
                        f"[cyan]Task:[/cyan] {task.task_id}\n"
                        f"[cyan]Agent:[/cyan] {escape_markup(task.agent_type)}\n"
                        f"[cyan]Workflow:[/cyan] {escape_markup(paused_wf.workflow_name)}",
                        title="[>] Workflow Resuming",
                        border_style="green"
                    ))

                    # Resume the workflow (record already claimed above)
                    _resume_paused_workflow(tui, agent, paused_wf, task.result)
                elif is_workflow:
                    # Workflow completed in separate terminal
                    workflow_name = task.agent_type.split(":", 1)[1] if ":" in task.agent_type else task.agent_type
                    result_preview = person_text(task.result)
                    has_more = len(result_preview) > 500
                    result_preview = result_preview[:500]
                    
                    tui.console.print()
                    tui.console.print(Panel(
                        f"[bold green][OK] Workflow completed[/bold green]\n\n"
                        f"[cyan]Workflow:[/cyan] {escape_markup(workflow_name)}\n"
                        f"[cyan]Task:[/cyan] {task.task_id}\n"
                        f"[cyan]Duration:[/cyan] {_format_duration(task.created_at, task.completed_at)}\n\n"
                        f"[bold]Result:[/bold]\n{escape_markup(result_preview)}{'...' if has_more else ''}",
                        title="[OK] Workflow Complete",
                        border_style="green"
                    ))
                    
                    # Add short summary to history (workflow returns short summary, not full content)
                    agent.history.append({
                        "role": "system",
                        "content": f"**Workflow Result [{workflow_name}]** (Task: {task.task_id}):\n\n{task.result}"
                    })
                    
                    # Add to return list for main agent processing
                    found_results_text.append(f"Workflow '{workflow_name}' completed:\n{task.result}")
                else:
                    # Regular sub-agent result (not part of workflow)
                    result_preview = person_text(task.result)
                    has_more = len(result_preview) > 500
                    result_preview = result_preview[:500]
                    
                    tui.console.print()
                    tui.console.print(Panel(
                        f"[bold green][OK] Sub-Agent result received[/bold green]\n\n"
                        f"[cyan]Task:[/cyan] {task.task_id}\n"
                        f"[cyan]Agent:[/cyan] {escape_markup(task.agent_type)}\n"
                        f"[cyan]Duration:[/cyan] {_format_duration(task.created_at, task.completed_at)}\n\n"
                        f"[bold]Result:[/bold]\n{escape_markup(result_preview)}{'...' if has_more else ''}",
                        title="[OK] Sub-Agent Complete",
                        border_style="green"
                    ))
                    
                    # Add TRUNCATED result to history to avoid context overflow
                    # The full result is displayed above, so we just need a summary
                    result_len = len(str(task.result)) if task.result else 0
                    if result_len > 2000:
                        # For large results, only add first 2000 chars + note
                        truncated = task.result[:2000] + f"\n\n[... {result_len - 2000} more characters - see output above ... ]"
                        agent.history.append({
                            "role": "system",
                            "content": f"**Sub-Agent Result [{task.task_id}]** ({task.agent_type}):\n\n{truncated}"
                        })
                    else:
                        # Small results can be added fully
                        agent.history.append({
                            "role": "system",
                            "content": f"**Sub-Agent Result [{task.task_id}]** ({task.agent_type}):\n\n{task.result}"
                        })
                    
                    # Add to return list for main agent processing
                    found_results_text.append(f"Sub-Agent '{task.agent_type}' completed:\n{task.result}")
                
            elif task.status == "failed":
                tui.console.print()
                tui.console.print(Panel(
                    f"[bold red][X] Sub-Agent failed[/bold red]\n\n"
                    f"[cyan]Task:[/cyan] {task.task_id}\n"
                    f"[cyan]Agent:[/cyan] {escape_markup(task.agent_type)}\n\n"
                    f"[red]Error:[/red] {escape_markup(task.error)}",
                    title="[X] Sub-Agent Error",
                    border_style="red"
                ))
                
                if paused_wf:
                    # Remove the paused workflow - it failed
                    ipc.remove_paused_workflow(paused_wf.workflow_id)

                # WW B-track for the ASYNC lane: this CLI TUI drain consumes results
                # BEFORE the runner drain ever sees them, so it must attach the failed
                # tool's know-how itself (same shared helper as
                # Agent._process_subagent_result; fail-safe).
                _kh_block = ""
                try:
                    from vaf.whare_wananga.runtime import async_failure_hint
                    _kh = async_failure_hint(agent, task.agent_type, str(task.error or ""))
                    if _kh:
                        _kh_block = f"\n{_kh}"
                except Exception:
                    _kh_block = ""

                agent.history.append({
                    "role": "system",
                    "content": f"**Sub-Agent Error [{task.task_id}]** ({task.agent_type}):\n{task.error}"
                               + _kh_block
                })

                # Add to return list so main agent can comment on failure
                found_results_text.append(f"Sub-Agent '{task.agent_type}' FAILED:\n{task.error}")
                
            elif task.status == "timeout":
                tui.console.print()
                tui.console.print(Panel(
                    f"[bold yellow][!] Sub-Agent Timeout[/bold yellow]\n\n"
                    f"[cyan]Task:[/cyan] {task.task_id}\n"
                    f"[cyan]Agent:[/cyan] {escape_markup(task.agent_type)}",
                    title="[!] Timeout",
                    border_style="yellow"
                ))
            
            # Consume the result
            ipc.consume_result(task.task_id)
        
        return found_results_text
        
    except Exception as e:
        # Log error but don't crash
        import traceback
        traceback.print_exc()
        return []


def _resume_paused_workflow(tui, agent, paused_wf, subagent_result: str):
    """
    Resume a paused workflow with the sub-agent's result.
    """
    try:
        from vaf.workflows.engine import WorkflowEngine
        
        # Create engine with agent's tools
        # The paused record carries the identity of whoever started the run; workflows/resume.py
        # already reads it here, this lane simply never did.
        from vaf.workflows.engine import identity_for_engine
        engine = WorkflowEngine(
            agent.tools,
            **identity_for_engine(
                getattr(paused_wf, "user_scope_id", None),
                getattr(paused_wf, "username", None),
                user_role=getattr(paused_wf, "user_role", None),
            ),
            authorize=getattr(agent, "_tool_authorizer", None),
        )
        engine._workflow_name = paused_wf.workflow_name
        # The start gate keys on the template id; a revocation between pause and resume
        # must bite here exactly as it does on a fresh start.
        engine._template_id = getattr(paused_wf, "template_id", "") or ""

        # Resume the workflow
        result = engine.resume_workflow(paused_wf, subagent_result)
        
        if result.paused:
            # Workflow paused again (another sub-agent call)
            tui.info(f"[||] Workflow paused again - waiting for next sub-agent [Task: {result.waiting_for_task}]")
        elif result.success:
            # Workflow completed!
            output_str = str(result.final_output) if result.final_output else ""
            shown = person_text(result.final_output) if result.final_output else ""
            output_preview = shown[:500]
            has_more = len(shown) > 500
            
            tui.console.print()
            tui.console.print(Panel(
                f"[bold green][OK] Workflow completed[/bold green]\n\n"
                f"[bold]Final Output:[/bold]\n{escape_markup(output_preview)}{'...' if has_more else ''}",
                title="[OK] Workflow Complete",
                border_style="green"
            ))
            
            # Add TRUNCATED result to history to avoid context overflow
            if len(output_str) > 2000:
                truncated = output_str[:2000] + f"\n\n[... {len(output_str) - 2000} more characters - see output above ... ]"
                agent.history.append({
                    "role": "system",
                    "content": f"**Workflow Completed** ({paused_wf.workflow_name}):\n\n{truncated}"
                })
            else:
                agent.history.append({
                    "role": "system",
                    "content": f"**Workflow Completed** ({paused_wf.workflow_name}):\n\n{output_str}"
                })
        else:
            # Workflow failed
            tui.error(f"Workflow failed: {result.error}")
            
    except Exception as e:
        tui.error(f"Failed to resume workflow: {e}")
        import traceback
        traceback.print_exc()


# Note: Static banner replaced by live-updating toolbar in tui.py
# The toolbar shows sub-agent status and updates every second


def _format_duration(start_time_str: str, end_time_str: str = None) -> str:
    """Format duration between two ISO timestamps, or from start to now."""
    try:
        start = datetime.fromisoformat(start_time_str)
        end = datetime.fromisoformat(end_time_str) if end_time_str else datetime.now()
        
        delta = end - start
        seconds = int(delta.total_seconds())
        
        if seconds < 60:
            return f"{seconds}s"
        elif seconds < 3600:
            return f"{seconds // 60}m {seconds % 60}s"
        else:
            hours = seconds // 3600
            minutes = (seconds % 3600) // 60
            return f"{hours}h {minutes}m"
    except Exception:
        return "?"

# Global reference for signal handling
global_agent = None


# ═══════════════════════════════════════════════════════════════════════════════
# Git Installation Check (OS-Independent)
# ═══════════════════════════════════════════════════════════════════════════════

def _check_git_installed() -> bool:
    """Check if Git is installed on the system. OS-independent."""
    try:
        kwargs = {'capture_output': True, 'text': True, 'timeout': 5}
        if platform.system() == "Windows":
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        result = subprocess.run(['git', '--version'], **kwargs)
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _get_git_install_instructions() -> str:
    """Get OS-specific Git installation instructions."""
    system = platform.system()
    
    if system == "Windows":
        return (
            "Git is not installed. To install Git on Windows:\n"
            "1. Download from: https://git-scm.com/download/win\n"
            "2. Or use winget: winget install Git.Git\n"
            "3. Or use chocolatey: choco install git\n"
            "After installation, restart the terminal and try again."
        )
    elif system == "Darwin":  # macOS
        return (
            "Git is not installed. To install Git on macOS:\n"
            "1. Using Homebrew: brew install git\n"
            "2. Or download from: https://git-scm.com/download/mac\n"
            "3. Or install Xcode Command Line Tools: xcode-select --install\n"
            "After installation, restart the terminal and try again."
        )
    else:  # Linux
        return (
            "Git is not installed. To install Git on Linux:\n"
            "1. Debian/Ubuntu: sudo apt-get update && sudo apt-get install git\n"
            "2. RHEL/CentOS/Fedora: sudo yum install git (or sudo dnf install git)\n"
            "3. Arch Linux: sudo pacman -S git\n"
            "4. openSUSE: sudo zypper install git\n"
            "After installation, restart the terminal and try again."
        )


def _try_install_git() -> tuple[bool, str]:
    """
    Try to install Git automatically (OS-independent).
    Returns: (success, message)
    """
    system = platform.system()
    
    try:
        if system == "Windows":
            # Try winget first (Windows 10/11)
            try:
                result = subprocess.run(
                    ['winget', 'install', '--id', 'Git.Git', '--silent', '--accept-package-agreements', '--accept-source-agreements'],
                    capture_output=True,
                    text=True,
                    timeout=300,  # 5 minutes
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
                if result.returncode == 0:
                    return True, "✅ Git installed successfully via winget. Please restart your terminal."
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass

            # Try chocolatey
            try:
                result = subprocess.run(
                    ['choco', 'install', 'git', '-y'],
                    capture_output=True,
                    text=True,
                    timeout=300,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
                if result.returncode == 0:
                    return True, "✅ Git installed successfully via Chocolatey. Please restart your terminal."
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass

            return False, "❌ Could not install Git automatically. Please install manually."
            
        elif system == "Darwin":  # macOS
            # Try Homebrew
            try:
                result = subprocess.run(
                    ['brew', 'install', 'git'],
                    capture_output=True,
                    text=True,
                    timeout=300
                )
                if result.returncode == 0:
                    return True, "✅ Git installed successfully via Homebrew."
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass
            
            # Try xcode-select
            try:
                result = subprocess.run(
                    ['xcode-select', '--install'],
                    capture_output=True,
                    text=True,
                    timeout=10
                )
                if result.returncode == 0:
                    return True, "✅ Xcode Command Line Tools installation started. Please complete the installation."
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass
            
            return False, "❌ Could not install Git automatically. Please install manually."
            
        else:  # Linux
            # Try different package managers
            package_managers = [
                (['sudo', 'apt-get', 'update', '&&', 'sudo', 'apt-get', 'install', '-y', 'git'], 'apt-get'),
                (['sudo', 'yum', 'install', '-y', 'git'], 'yum'),
                (['sudo', 'dnf', 'install', '-y', 'git'], 'dnf'),
                (['sudo', 'pacman', '-S', '--noconfirm', 'git'], 'pacman'),
                (['sudo', 'zypper', 'install', '-y', 'git'], 'zypper'),
            ]
            
            for cmd, manager in package_managers:
                try:
                    # Check if package manager exists
                    check_cmd = cmd[0] if cmd[0] != 'sudo' else cmd[1]
                    check_result = subprocess.run(
                        ['which', check_cmd],
                        capture_output=True,
                        text=True
                    )
                    if check_result.returncode == 0:
                        # Try to install
                        result = subprocess.run(
                            cmd,
                            capture_output=True,
                            text=True,
                            timeout=300,
                            shell=True if '&&' in ' '.join(cmd) else False
                        )
                        if result.returncode == 0:
                            return True, f"✅ Git installed successfully via {manager}."
                except (FileNotFoundError, subprocess.TimeoutExpired):
                    continue
            
            return False, "❌ Could not install Git automatically. Please install manually."
            
    except Exception as e:
        return False, f"❌ Error during Git installation: {e}"


def _check_and_install_git(tui) -> bool:
    """
    Check if Git is installed, try to install if not, and return True if available.
    OS-independent.
    """
    tui.event("System", "Checking Git installation...", style="dim")
    
    if _check_git_installed():
        tui.event("System", "Git is installed", style="success")
        return True
    
    # Git not installed - try to install
    tui.event("Warning", "Git is not installed", style="warning")
    tui.event("System", "Attempting automatic installation...", style="dim")
    
    with tui.spinner("Installing Git..."):
        success, message = _try_install_git()
    
    if success:
        tui.event("System", message, style="success")
        # Wait a moment and check again
        time.sleep(2)
        if _check_git_installed():
            return True
        else:
            instructions = _get_git_install_instructions()
            tui.error("Git Installation Required")
            tui.info(instructions)
            tui.info("\nAfter installing Git, please restart VAF and try again.")
            return False
    else:
        instructions = _get_git_install_instructions()
        tui.error("Git Installation Required")
        tui.info(message)
        tui.info(instructions)
        tui.info("\nAfter installing Git, please restart VAF and try again.")
        return False


def _warmup_model(tui):
    """
    Send a minimal request to actually load the model into VRAM.
    This prevents "Model is loading..." message after first user prompt.
    """
    warmup_payload = {
        "model": "vq1-model",
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": 1,
        "temperature": 0.0,
    }
    
    # Inner function to do the actual warmup
    def do_warmup():
        # Check if server is alive first
        try:
            requests.get("http://127.0.0.1:8080/health", timeout=2)
        except:
            return "error:server_unreachable"

        # Try warmup with long timeout (loading large models can take minutes)
        for attempt in range(3):
            try:
                response = requests.post(
                    "http://127.0.0.1:8080/v1/chat/completions",
                    json=warmup_payload,
                    timeout=300 # 5 minutes max for initial load
                )
                
                if response.status_code == 200:
                    return "success"
                elif response.status_code == 503:
                    # Model still loading
                    time.sleep(2)
                    continue
                else:
                    return f"error:{response.status_code}"
                    
            except requests.exceptions.ConnectionError:
                time.sleep(2)
                continue
            except requests.exceptions.Timeout:
                # If 5 minutes wasn't enough, it's likely stuck or swapping heavily
                return "timeout"
            except Exception as e:
                return f"exception:{e}"
        
        return "timeout"
    
    # Run warmup with animated spinner
    with tui.spinner("Loading into VRAM..."):
        result = do_warmup()
    
    # Handle result after spinner ends
    if result == "success":
        tui.event("System", "Model ready!", style="green")
        return True
    elif result == "timeout":
        tui.event("Warning", "Model warmup timed out, continuing anyway...", style="warning")
        return False
    elif result.startswith("error:"):
        status = result.split(":")[1]
        tui.event("Warning", f"Warmup got status {status}", style="warning")
        return False
    else:
        error = result.split(":", 1)[1] if ":" in result else result
        tui.event("Warning", f"Warmup error: {error}", style="warning")
        return False

def _cleanup_stale_subagent_tasks() -> bool:
    """The terminal lanes' start-up sweep of the sub-agent queue (`cleanup_other_sessions`),
    run only while no VAF service runs on this machine. Returns whether it ran.

    The queue lives under the VAF home and is shared with the service: the sweep times out
    every other chat's running task, drops their undelivered results, their pending tasks and
    their paused workflows. With the service running those are the web chats' live work and
    its runner still delivers them, so a terminal start must not touch them. Without a
    service, the entries of other chats are the leftovers of earlier terminal sessions that
    nobody will deliver, and the sweep keeps their timeout notices out of this session.
    `find_service()` answers for the tray's singleton port (docs/platform/TUI.md)."""
    from vaf.core.instance import find_service
    if find_service() is not None:
        return False
    from vaf.core.subagent_ipc import cleanup_other_sessions
    cleanup_other_sessions()
    return True


# What `interrupt` says in the two prompt interfaces, which run a turn in the foreground: the
# word can only arrive while nothing runs, and neither can stop a reply (the modern lane's
# `interrupt` branch says why Ctrl+C is no stop either).
_NO_STOP_HERE = ("Nothing is running. This interface cannot stop a reply while it is written; "
                 "the terminal app (`vaf run`) can, with esc.")


def _cleanup_before_exit():
    """Helper to clean up empty sessions on exit."""
    try:
        from vaf.core.session import SessionManager
        count = SessionManager().cleanup_empty()
        if count > 0:
            print(f"\n[VAF] Cleaned up {count} empty session(s).")
    except:
        pass

def signal_handler(sig, frame):
    """Handles Ctrl+C to suppress Windows batch prompt and clean up."""
    if global_agent:
        try:
           global_agent.shutdown()
        except:
           pass
    
    _cleanup_before_exit()
    sys.exit(0)

# Register the signal handler immediately
signal.signal(signal.SIGINT, signal_handler)

@app.callback(invoke_without_command=True)
def run(
    ctx: typer.Context,
    message: str = typer.Argument(None, help="Initial message to the agent"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose logging"),
    classic: bool = typer.Option(False, "--classic", "-c", help="Use classic interface (no TUI)"),
    theme: str = typer.Option(None, "--theme", "-t", help="UI theme"),
    session: str = typer.Option(None, "--session", "-s", help="Load a previous session by ID"),
    web: bool = typer.Option(False, "--web/--no-web",
                             help="Start VAF when none runs, then chat with it; shows the web "
                                  "interface's address"),
    attach: bool = typer.Option(False, "--attach",
                                help="Use the running VAF service or stop; never run the agent "
                                     "in this terminal (with --web, VAF is started first)"),
    local: bool = typer.Option(False, "--local",
                               help="Run the agent in this terminal, also while the VAF "
                                    "service runs"),
):
    """
    Chat with the running VAF, or start an agent in this terminal when none runs.

    Opens the full-screen terminal app by default. Use --classic for the plain
    prompt, or set the tui_mode config key to "modern" for the previous lane;
    those two and a start without a terminal always run the agent here. Only
    --web never does without a terminal: it prints the address and ends.

    Examples:
        vaf run                      Chat with the running VAF (full-screen app)
        vaf run --session abc123     Resume session abc123
        vaf run --local              Run the agent in this terminal
        vaf run --classic            Use simple text interface
        vaf run --web                Start VAF when none runs and chat with it
    """
    from vaf.cli.reexec import RESTARTED_ENV
    restarted = os.environ.pop(RESTARTED_ENV, "")
    if restarted:
        message = None              # sent before the restart; a second time is a second order
        if restarted != "1":
            session = restarted     # the chat that was on screen (`reexec`)
    if ctx.invoked_subcommand:
        return

    # `is True`: called as a plain function (the dispatch tests, a wrapper), an argument left
    # out is typer's OptionInfo default, which is truthy.
    attach, local, web = attach is True, local is True, web is True
    terminal = True
    if web:
        from vaf.cli.gate import is_interactive
        terminal = is_interactive()
    clash = _flag_clash(attach=attach, web=web, classic=classic, local=local) or (
        WEB_MESSAGE_NEEDS_TERMINAL if message and not terminal else "")
    if clash:
        UI.error(clash)
        raise typer.Exit(1)

    # Slim-install gate: --web needs the [server] extra. Fail fast and friendly
    # here, before VAF is started.
    if web:
        _require_server_extra()

    # CLI-only: drop the noisy "INFO:httpx:HTTP Request ..." lines from the chat console.
    _quiet_cli_http_logs()

    from vaf.core.config import Config

    # UI mode: --classic, --attach and --web (the app) win, then the tui_mode config key.
    # "app" (default) is the full-screen terminal app; "modern" the previous
    # prompt-toolkit lane; "classic" the plain prompt.
    if classic or attach or web:
        ui_mode = "classic" if classic else "app"
    else:
        ui_mode = str(Config.get("tui_mode", "app") or "app").strip().lower()
        if ui_mode not in ("app", "modern", "classic"):
            ui_mode = "app"

    # Get theme from config if not specified
    if not theme:
        theme = Config.get("theme", "vaf")

    if not terminal:
        with _WebStart() as start:
            _show_web_address(start)
        return

    # Run appropriate interface
    if ui_mode == "app":
        # Lazy on purpose: textual loads only on this lane, so the slim import
        # graph of every other command stays flat.
        try:
            from vaf.cli.tui_app.app import run_tui
        except ImportError as e:
            if attach:
                UI.error(f"The full-screen app cannot load ({e}); `vaf run --attach` needs it.")
                raise typer.Exit(1)
            # Same degradation the modern lane grants itself: a missing or
            # broken UI dependency must not cost the user their chat.
            UI.warning(f"Full-screen app unavailable ({e}).")
            UI.info("Falling back to the previous interface...")
            ui_mode = "modern"
        else:
            with _WebStart() as start:
                _run_app(run_tui, message, theme, session, verbose=verbose, attach=attach,
                         local=local, web=start if web else None)
            return

    # One-line "update available" hint (throttled; opt out via update_check_on_start). The app
    # shows it in its transcript.
    try:
        from vaf.cli.cmd.update import maybe_notify_update
        maybe_notify_update()
    except Exception:
        pass

    # The prompt lanes need the stack as much as the full-screen app (which starts it in its
    # boot): the memory DB, the sandbox, speech. The launcher script no longer starts it for
    # every command, so these lanes do, in the background, like the app.
    from vaf.core.service_stack import start_service_stack_in_background
    if start_service_stack_in_background():
        UI.info("Starting Docker services in the background (memory, sandbox, speech)...")
    if ui_mode == "modern":
        _run_modern(message, verbose, theme, session)
    else:
        _run_classic(message, verbose, session)


# Why `vaf run` cannot attach, each a whole sentence: `--attach` prints it and ends, the default
# shows it in the transcript of the agent it starts instead (`_run_app`). The boot has the others
# (`AttachRefused` in vaf/cli/tui_app/service_bridge.py).
ATTACH_NO_SERVICE = ("No VAF service runs on this machine. Start it with `vaf start` or "
                     "`vaf tray`.")
ATTACH_PORT_TAKEN = ("Another program, or a VAF of another account of this computer, holds VAF's "
                     "port 8002.")
ATTACH_NEEDS_WEBSOCKETS = ("Attaching to the running VAF service needs the package websockets "
                           '(pip install "vaf[server]").')
LOCAL_INSTEAD = "The agent runs in this terminal instead."
LOCAL_HINT = "`vaf run --local` runs the agent in this terminal."

# What the start tells the person in the transcript, one per way the app can start.
# The first stands at every attached start but one that started VAF (WEB_STARTED_NOTE, which says
# the same): one line at 110 columns.
ATTACHED_NOTE = ("Attached to the running VAF: a reply goes on after you quit. `vaf run --local` "
                 "runs the agent here.")
LOCAL_BESIDE_SERVICE_NOTE = ("This terminal runs an agent of its own beside the VAF service. That "
                             "takes extra memory, and with a local model it can load the model "
                             "twice.")
# Behind it, when that is so: not beside the service of another account or data folder.
RUN_USES_SERVICE_NOTE = " `vaf run` uses the service."
VERBOSE_ATTACHED_NOTE = ("-v shows what an agent in this terminal does; use it with --local. "
                         "`vaf top` shows the service's log.")

# `--web`, each one line at 110 columns: behind ATTACHED_NOTE when VAF ran already, in place of it
# after a start, the last line of the terminal after a start (`at`: the address, while VAF serves
# it), and why there is no VAF to use. The address ends its line, so a terminal takes nothing else
# into the link and a script can cut it out.
WEB_NOTE = "The running VAF serves the web interface: {url}"
WEB_STARTED_NOTE = "VAF started and keeps running until `vaf stop`. Web interface: {url}"
KEEPS_RUNNING = "VAF keeps running{at}; `vaf stop` ends it."
VAF_ENDED = "VAF ended while it was starting. Its log says why: {log}. `vaf start` tries again."
VAF_SILENT = "VAF did not answer in time. `vaf status` shows its state, {log} its log."
VAF_SLOW = ("VAF is still starting. `vaf run --web` uses it once it answers; `vaf top` shows its "
            "log.")
WEB_MESSAGE_NEEDS_TERMINAL = ("`vaf run --web` sends a message only from a terminal; in a script "
                              "use `vaf prompt`.")


def _flag_clash(*, attach: bool, web: bool, classic: bool, local: bool) -> str:
    """What `--attach` and `--web` cannot be combined with, or "". The two go together."""
    if not (attach or web):
        return ""
    flag = "--attach" if attach else "--web"
    if local:
        return (f"--local and {flag} do not go together: --local runs the agent in this "
                f"terminal, {flag} uses the {'running ' if attach else ''}VAF service.")
    if classic:
        return (f"{flag} opens the full-screen app; the plain prompt (--classic) does not "
                "attach. Leave out one of the two.")
    return ""


def _service_to_attach_to():
    """The running VAF service, waiting for one that is just starting; None when none runs.
    Raises `AttachRefused` when something else holds its port, or when this install cannot
    speak to it."""
    import importlib.util

    from vaf.cli.tui_app.service_bridge import STARTING_NOTE, AttachRefused, _say_once
    from vaf.core import instance
    service = instance.await_service(on_wait=lambda: _say_once(STARTING_NOTE))
    if service is None:
        if instance.port_held_by_another():
            raise AttachRefused(ATTACH_PORT_TAKEN)
        return None
    if importlib.util.find_spec("websockets") is None:
        raise AttachRefused(ATTACH_NEEDS_WEBSOCKETS)
    return service


class _WebStart:
    """What `vaf run --web` does before the start `vaf run` has: the running VAF service, started
    as `vaf start` does it when none runs. The service outlives this terminal, because browsers,
    the Veyllo App, messengers or a second terminal may use it by then; on every way out after
    the start the last line says so (`KEEPS_RUNNING`), while the process it started is alive, and
    names the address, which stood only in the app."""

    def __init__(self) -> None:
        self.started = False
        self.said = False

    def __enter__(self) -> "_WebStart":
        return self

    def __exit__(self, *_exc) -> None:
        if self.started and not self.said:
            from vaf.cli.cmd.service import _running_pid, _web_ui_url
            from vaf.core import instance
            if _running_pid():
                print()                 # apart from the app's own last lines, which end in a command
                UI.info(KEEPS_RUNNING.format(
                    at=f" at {_web_ui_url()}" if _service_state() == instance.SERVING else ""))

    def service(self):
        """The service, looked for before anything is asked or started. Raises `AttachRefused`
        when something else holds its port, when it cannot be started or does not come up, and
        `AttachFailed` when the door does not open."""
        service = _service_to_attach_to()
        if service is not None:
            return service
        from vaf.cli.cmd.service import (_is_server_mode, _running_pid, log_place,
                                         start_service)
        from vaf.cli.tui_app.service_bridge import (STARTING_NOTE, AttachRefused, _say_once,
                                                    open_the_door)
        from vaf.core import instance
        open_the_door()
        self.started = True         # before the start: a Ctrl+C right behind it is a way out too
        why = start_service()
        if why:
            self.started = False
            raise AttachRefused(why)
        service = instance.await_service(on_wait=lambda: _say_once(STARTING_NOTE))
        if service is None:
            if _running_pid():
                raise AttachRefused(VAF_SLOW)
            # systemd starts its unit without service.pid, and VAF records itself only once it
            # holds its port: nothing tells an ended unit from a slow one here.
            raise AttachRefused((VAF_SILENT if _is_server_mode() else VAF_ENDED).format(
                log=log_place()))
        return service

    def note(self) -> str:
        """The web interface's address, for a service shown to be this account's and to serve."""
        from vaf.cli.cmd.service import _web_ui_url
        return (WEB_STARTED_NOTE if self.started else WEB_NOTE).format(url=_web_ui_url())


def _show_web_address(start: _WebStart) -> None:
    """`vaf run --web` without a terminal: the address, once the web interface answers there. The
    door lets a script through and refuses a command VAF started for the agent."""
    from vaf.cli.cmd.service import _web_ui_url
    from vaf.cli.tui_app.service_bridge import (AttachRefused, _check_serving, exit_on_signals,
                                                open_the_door)
    try:
        # The lane's guard here too: `vaf run`'s own SIGINT handler sweeps the service's chats.
        with exit_on_signals():
            service = start.service()
            open_the_door()
            _check_serving(service, _web_ui_url(), wait=True)
    except AttachRefused as exc:
        UI.error(exc.reason)
        raise typer.Exit(1)
    UI.info(start.note())
    start.said = True               # the note of a started VAF already says that it stays


def _service_state():
    """None when no VAF service runs, else what one look at its web server says (the words of
    `instance.wait_until_serving`)."""
    from vaf.core import instance
    from vaf.network.binding import frontend_port
    service = instance.find_service()
    return service and instance.wait_until_serving(service, frontend_port(), wait=False)


def _run_app(run_tui, message, theme, session, *, verbose: bool, attach: bool,
             local: bool, web: "_WebStart | None" = None) -> None:
    """The full-screen app, as a client of the running service or with an agent of its own.

    It attaches when a service runs and a person is at the terminal (the door's own rule: a
    script's or a pipe's start stays in this process and never looks for a service). When it
    cannot, the reason goes into the transcript of the in-process app; with `attach` the
    terminal ends instead, with exit 1 and no agent. A person who stopped the start, or whom the
    door refused, gets neither (`AttachFailed`). With `web` a missing service is started first,
    and the transcript names the address of the web interface.

    Everything up to the end of the attached app runs under the lane's own signal guard:
    `vaf run`'s SIGINT handler sweeps the session store's empty chats, which are the service's
    while attached (`service_bridge.exit_on_signals`). The in-process app starts after it, with
    `vaf run`'s handler as before."""
    from vaf.cli.cmd.update import update_notice
    from vaf.cli.gate import is_interactive
    from vaf.cli.tui_app.service_bridge import AttachFailed, AttachRefused, exit_on_signals
    from vaf.core import instance
    chat = {"message": message, "theme": theme, "session_id": session}
    first, update, refused = [], None, None
    if attach or (not local and is_interactive()):
        with exit_on_signals() as guard:
            try:
                service = web.service() if web else _service_to_attach_to()
                if service is not None:
                    update = update_notice()
                    run_tui(**chat, attach=True, service=service, new_if_missing=not attach,
                            start_notes=[note for note in (
                                "" if web and web.started else ATTACHED_NOTE,
                                web.note() if web else "",
                                VERBOSE_ATTACHED_NOTE if verbose is True else "",
                                update) if note])
                    return
                if attach:
                    raise AttachRefused(ATTACH_NO_SERVICE)
            except AttachRefused as exc:
                refused = exc
        if guard.signalled:
            raise AttachFailed()        # stopped while the refused start was cleaned up
        if attach:
            UI.error(refused.reason)
            if not refused.about_chat:
                UI.info(LOCAL_HINT)
            raise typer.Exit(1)
        if refused is not None:
            first = [f"{refused.reason} {LOCAL_INSTEAD}"]
            if web and _service_state() == instance.SERVING:
                first.append(web.note())
    elif local:
        state = _service_state()
        if state is not None:
            usable = state not in (instance.OTHER_ACCOUNT, instance.OTHER_FOLDER)
            first = [LOCAL_BESIDE_SERVICE_NOTE + (RUN_USES_SERVICE_NOTE if usable else "")]
    if update is None:
        update = update_notice()
    run_tui(**chat, verbose=verbose, start_notes=[*first, update] if update else first)


def prompt_text(positional, option) -> str:
    """The prompt of `vaf prompt` / `vaf run prompt`: as text (`vaf prompt "Hello"`, the form
    the README shows) or with -p. One of the two, not both."""
    if positional and option:
        raise typer.BadParameter("give the prompt either as text or with -p, not both")
    text = (option or positional or "").strip()
    if not text:
        raise typer.BadParameter("no prompt: pass it as text (vaf prompt \"...\") or with -p")
    return text


def prompt_once(prompt: str, output_format: str = "text", session: str = None,
                save_session: bool = False) -> None:
    """One non-interactive turn: the ONE implementation behind `vaf prompt` and
    `vaf run prompt` (scripting and subprocess integration, docs/OBSERVABILITY.md). Binds the
    local-admin identity like every other CLI lane (_make_cli_agent), never plays audio, and
    keeps the HTTP client logs out of the output."""
    from vaf.core.session import SessionManager

    # CLI-only: drop the noisy "INFO:httpx:HTTP Request ..." lines from the console.
    _quiet_cli_http_logs()

    fmt = (output_format or "text").strip().lower()
    if fmt not in ("text", "json", "stream-json"):
        raise typer.BadParameter("output-format must be one of: text, json, stream-json")

    os.environ["VAF_NONINTERACTIVE"] = "1"

    if fmt in ("json", "stream-json"):
        # Stdout carries the machine format alone: the narration printer, the one listener
        # that writes VAF's narration there, stops listening for the rest of this process.
        from vaf import remove_event_listener
        from vaf.cli.tui import _print_narration
        remove_event_listener(_print_narration)

    mgr = SessionManager()
    loaded_session = None
    if session:
        try:
            loaded_session = mgr.load(session)
        except FileNotFoundError:
            loaded_session = None

    # Non-interactive machine lane: never play audio on this host's speakers.
    agent = _make_cli_agent(verbose=False, host_audio=False)
    agent.init_chat()
    # Same local-mode guard as `vaf prompt` (main.py): without it every
    # local-mode run of this alias returned an empty answer.
    if agent.api_backend is None and not agent.llm and not agent.use_server:
        agent.load_model()

    if loaded_session:
        for m in loaded_session.get_history():
            if m.get("role") == "system":
                continue
            agent.history.append({"role": m.get("role", "user"), "content": m.get("content", "")})

    def ndjson_emit(evt: dict):
        line = terminal_json(evt)
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    if fmt == "stream-json":
        agent.set_event_sink(ndjson_emit)
        ndjson_emit({"type": "start"})
    
    # text and json print the turn's answer, the return value, once at the end. They still
    # hand chat_step a silent callback: without one it prints every raw chunk itself, think
    # blocks included, so the answer came twice and the json object was not alone on stdout.
    if fmt == "stream-json":
        callback = lambda s: ndjson_emit({"type": "text_delta", "text": s})  # noqa: E731
    else:
        callback = lambda s: None  # noqa: E731
    try:
        result_text = agent.chat_step(prompt, stream_callback=callback)

        if fmt == "text":
            if result_text:
                print(terminal_text(result_text))
            raise typer.Exit(0)

        if fmt == "json":
            payload = {"ok": True, "output": result_text or ""}
            print(terminal_json(payload))
            if save_session:
                s = mgr.new(model=agent.config.get("model", ""), project_path=os.getcwd(),
                            user_scope_id=None)
                s.add_message("user", prompt)
                # The stored text is the turn's return value: its control head comes off and
                # only the failed-turn mark applies.
                copy, meta = returned_turn_copy(result_text, agent.last_turn)
                s.add_message("assistant", copy, metadata=meta)
                mgr.save(s)
            raise typer.Exit(0)

    finally:
        _cleanup_before_exit()

    if save_session:
        # The machine owner's chat, as everything this command runs is the machine owner's.
        s = mgr.new(model=agent.config.get("model", ""), project_path=os.getcwd(),
                    user_scope_id=None)
        s.add_message("user", prompt)
        copy, meta = returned_turn_copy(result_text, agent.last_turn)
        s.add_message("assistant", copy, metadata=meta)
        mgr.save(s)
        ndjson_emit({"type": "session_saved", "id": s.id})

    ndjson_emit({"type": "end"})




@app.command("prompt")
def run_prompt(
    prompt_arg: str = typer.Argument(None, metavar="PROMPT", help="Prompt text (or use -p)"),
    prompt: str = typer.Option(None, "--prompt", "-p", help="Prompt text (non-interactive)"),
    output_format: str = typer.Option("text", "--output-format", help="text | json | stream-json"),
    session: str = typer.Option(None, "--session", "-s", help="Load an existing session ID"),
    save_session: bool = typer.Option(False, "--save-session", help="Save this interaction as a session"),
):
    """Non-interactive mode (scripting): the same command as `vaf prompt`."""
    prompt_once(prompt_text(prompt_arg, prompt), output_format, session, save_session)


def _open_chat(session_mgr, chat_id, user_scope_id):
    """The stored chat `chat_id`, or a new one under that id owned by `user_scope_id`, saved
    at once so the chat exists before its turn. Only a missing file creates
    (`SessionManager.load_or_new`); any other load failure raises and nothing is written, so
    a chat that cannot be read is never replaced by an empty one."""
    from vaf.core.session import existing_session_files
    session = session_mgr.load_or_new(chat_id, user_scope_id=user_scope_id)
    if not existing_session_files(session_mgr.storage_dir, session.id, first=True):
        session_mgr.save(session)
    return session


def _terminal_chat(agent, session_mgr, chat_id):
    """The terminal's own chat for a typed turn: its session, the one the turn is saved into,
    with the agent bound to that same chat.

    Queued web tasks run in this loop on their own chats and leave the agent and the session
    there, so every typed turn binds both back to the terminal's chat: the one `vaf run`
    opened, or the one `session <id>` switched to. A chat whose file is gone is created again
    under its id. Any other load failure raises: the turn is then not run, rather than saved
    into another chat or run on a history that is not this chat's."""
    session = _open_chat(session_mgr, chat_id, None)
    agent.load_session_context(session.id)
    return session


def _bind_terminal_chat(agent, session_mgr, chat_id, tui):
    """`_terminal_chat`, or None with the reason shown when the chat cannot be opened. Only a
    model turn needs the chat: the commands run without it, so `session <id>` and `quit`
    still work while the chat is unreadable, and no message is run until it can be read."""
    try:
        return _terminal_chat(agent, session_mgr, chat_id)
    except Exception as exc:
        tui.error(f"This chat cannot be opened ({chat_id}): {type(exc).__name__}: {exc}. "
                  "Messages are not sent and nothing is saved into it; switch with "
                  "`/session <id>` or quit.")
        return None


def _run_modern(message: str, verbose: bool, theme: str, session_id: str = None):
    """Run with modern TUI interface."""
    global global_agent
    
    # The door into the shield. Interactive terminal only: -p, the tray, the
    # headless runner and every automation run INSIDE the shield and are never
    # prompted, so an unattended machine keeps working after a reboot.
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        UI.error("Authentication failed.")
        raise typer.Exit(1)

    # At-rest migration + retention, on EVERY interactive lane. The modern lane
    # is not the default on every install, so wiring it there alone would be the
    # same "one lane only" repair this repo has shipped before.
    try:
        from vaf.core.at_rest_migration import run_once
        run_once()
    except Exception:
        pass
    # Embedding-model reconcile, same every-lane rule (spawns its worker and
    # returns; progress lands in the status file / maintenance state).
    try:
        from vaf.memory.reembed import ensure_embedding_model_current, read_status
        ensure_embedding_model_current()
        _reembed_status = read_status()
        if _reembed_status and _reembed_status.get("active"):
            UI.info("Database migration running in the background "
                    f"({_reembed_status.get('done', 0)}/{_reembed_status.get('total', 0)} rows); "
                    "memory search stays available.")
    except Exception:
        pass

    try:
        from vaf.cli.tui import TUI
        from vaf.cli.themes import ThemeManager
        from vaf.core.session import SessionManager
        from vaf.core.config import Config
    except ImportError as e:
        UI.error(f"Modern TUI not available: {e}")
        UI.info("Falling back to classic interface...")
        _run_classic(message, verbose, session_id)
        return
    
    # Set theme
    ThemeManager.set_theme(theme)
    tui = TUI(theme)
    
    # Session management
    session_mgr = SessionManager()
    
    # Note: After agent is created, we update session_mgr with state_registry
    # This is done later to enable automatic state sync on save/load
    
    # Load existing session or create new one
    if session_id:
        try:
            current_session = session_mgr.load(session_id)
            tui.success(f"Restored session: {current_session.name}")
            tui.info(f"  {len(current_session.messages)} previous messages loaded")
        except FileNotFoundError:
            tui.error(f"Session not found: {session_id}")
            tui.info("Starting new session...")
            current_session = session_mgr.new(user_scope_id=None)
            session_mgr.save(current_session) # Initial save
    else:
        # The terminal's own chat: the machine owner's, which a chat without an owner is.
        current_session = session_mgr.new(user_scope_id=None)
        session_mgr.save(current_session) # Initial save so it shows in Web UI
    
    # ═══════════════════════════════════════════════════════════════
    # SESSION-BASED SUB-AGENT CLEANUP
    # ═══════════════════════════════════════════════════════════════
    # Set current session ID for sub-agent tracking and clean up stale tasks, unless the
    # service runs and still owns them (_cleanup_stale_subagent_tasks).
    from vaf import set_current_session_id

    set_current_session_id(current_session.id)
    _cleanup_stale_subagent_tasks()

    # At-rest migration + retention. The web/tray lane runs the same call from its
    # lifespan; both are wired because a repair that lives in only one of them
    # simply never happens for users of the other.
    try:
        from vaf.core.at_rest_migration import run_once
        report = run_once()
        if report and not report.get("skipped") and report.get("sessions"):
            tui.event("Security", f"Encrypted stored data at rest: {report['sessions']}", style="dim")
    except Exception as e:
        tui.event("Warning", f"At-rest migration skipped: {e}", style="warning")


    # ═══════════════════════════════════════════════════════════════
    # LEHRE-CHAT CLEANUP - Delete all old empty sessions
    # ═══════════════════════════════════════════════════════════════
    # Clean up empty sessions (Lehre-Chats) from previous runs
    # This prevents accumulation of teaching sessions in the database
    # Note: Current session is excluded from cleanup to allow it to exist during runtime
    try:
        cleanup_count = session_mgr.cleanup_empty(exclude_session_id=current_session.id)
        if cleanup_count > 0:
            tui.event("Cleanup", f"Removed {cleanup_count} empty Lehre-Chat(s) from previous runs", style="dim")
    except Exception as e:
        # Don't block startup if cleanup fails
        tui.event("Warning", f"Cleanup warning: {e}", style="warning")
    from vaf.core import deleted_chats
    deleted_chats.purge_at_start()

    
    # Initialize agent
    tui.clear()
    tui.logo()
    tui.event("System", "Initializing VAF...", style="dim")
    
    # Start Heartbeat Thread (keeps persistent server model loaded)
    hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
    hb_thread.start()
    
    # ═══════════════════════════════════════════════════════════════
    # GIT CHECK - Must be installed before proceeding
    # ═══════════════════════════════════════════════════════════════
    if not _check_and_install_git(tui):
        tui.error("Cannot proceed without Git. Please install Git and restart VAF.")
        sys.exit(1)
    
    try:
        agent = _make_cli_agent(verbose=verbose)
        global_agent = agent
        
        # Connect agent's state registry to session manager for automatic state sync
        if hasattr(agent, 'state_registry'):
            session_mgr.state_registry = agent.state_registry
        
        # Initialize backend (local or API)
        if agent.provider == "local":
            # Download model first (if needed) - this shows tqdm progress bar
            # Do this BEFORE the spinner, so tqdm output is visible
            agent.ensure_model_exists()
            
            # Now load the model (this is fast if model already exists)
            # Skip download check since we already did it
            with tui.spinner("Loading model..."):
                agent.load_model(skip_download_check=True)
                agent.init_chat()
        else:
            # API provider - initialize API backend
            tui.event("System", f"Using API provider: {agent.provider.upper()}", style="dim")
            # load_model() also initializes API backend, so we need to call it
            agent.load_model(skip_download_check=True)
            agent.init_chat()
        
        # Show success after spinner ends (Backend Ready message moved here)
        if agent.use_server:
            tui.event("Server", "Backend Ready (GPU Accelerated)", style="success")
        elif agent.api_backend:
            tui.event("API", f"Backend Ready ({agent.provider.upper()})", style="success")
        
        # ═══════════════════════════════════════════════════════════════
        # MODEL WARMUP - Actually load model into VRAM before user prompt
        # Skip for API providers (no local model to warm up)
        # ═══════════════════════════════════════════════════════════════
        if not agent.api_backend:
            tui.event("System", "Warming up model...", style="dim")
            _warmup_model(tui)
            
            # Force tokenizer initialization here so the log message appears during boot
            # instead of during the first user interaction.
            agent.get_token_usage()
        else:
            tui.event("System", "API Backend ready - no warmup needed", style="dim")
        
        # ═══════════════════════════════════════════════════════════════
        # VOICE RESOURCE PRELOADING - Download/Init TTS/STT
        # ═══════════════════════════════════════════════════════════════
        # If TTS/STT are enabled, preload their resources NOW
        # (instead of lazy-loading mid-chat, which is disruptive)
        
        if agent.config.get("speech_tts_enabled", False):
            try:
                tui.event("Speech", "Preloading TTS resources...", style="dim")
                from vaf.core.speech import get_speech_manager
                sm = get_speech_manager()
                
                # Ensure Piper binary is installed
                sm._check_piper()
                
                # Download voice model for configured language
                lang = agent.config.get("speech_language", "en-US")[:2]  # Get language code (de, en, etc.)
                sm._ensure_voice_model(lang)
                
                tui.event("Speech", "TTS resources ready", style="success")
            except Exception as e:
                tui.warning(f"TTS preload failed: {e}")
        
        if agent.config.get("speech_stt_enabled", False):
            try:
                tui.event("Speech", "Checking STT microphone...", style="dim")
                from vaf.core.speech import get_speech_manager
                sm = get_speech_manager()
                
                # Verify microphone is accessible (triggers initialization)
                if sm.stt_mic:
                    tui.event("Speech", "STT microphone ready", style="success")
                else:
                    import importlib.util as _ilu
                    if _ilu.find_spec("pyaudio") is None:
                        # pyaudio is the optional speech extra now - without it the mic is not
                        # "missing", capture is simply not installed; say so instead of guessing.
                        tui.warning('STT enabled but pyaudio is not installed - CLI mic capture needs the optional speech extra: pip install pyaudio (or pip install "vaf[speech]")')
                    else:
                        tui.warning("STT enabled but no microphone detected")
            except Exception as e:
                tui.warning(f"STT check failed: {e}")
        
        # Preload Language Identification (if installed) to prevent lag during chat
        try:
            from vaf.vendor import langid
            tui.event("System", "Preloading language detection...", style="dim")
            langid.classify("test")
        except ImportError:
            pass

    except Exception as e:
        tui.error(f"Startup failed: {e}")
        sys.exit(1)
    
    # Welcome
    tui.clear()
    tui.logo()
    tui.newline()


    # Handle initial message
    if message:
        tui.message_box(message, role="user")
        _process_agent_message(agent, message, tui, current_session)
    
    # ═══════════════════════════════════════════════════════════════
    # PROACTIVE RESULT NOTIFIER (Background)
    # ═══════════════════════════════════════════════════════════════

    from prompt_toolkit.patch_stdout import patch_stdout
    
    def result_notifier():
        """Polls for results and notifies user while at prompt."""
        from vaf.core.subagent_ipc import get_ipc, get_current_session_id
        ipc = get_ipc()
        last_count = 0
        while True:
            try:
                # Only notify if session is active
                curr_sess = get_current_session_id()
                if curr_sess:
                    res = ipc.get_pending_results(session_id=curr_sess)
                    count = len(res)
                    if count > last_count:
                        # New results found!
                        tui.notification(f"✓ {count} Sub-Agent result(s) ready! → Press Enter to process")
                    last_count = count
                time.sleep(2) # Poll every 2 seconds (faster check)
            except:
                time.sleep(10)
    
    # Start polling thread
    notifier_thread = threading.Thread(target=result_notifier, daemon=True)
    notifier_thread.start()

    # The chat typed turns run in and are saved into: the one this run opened (`--session`
    # or the new chat saved above) until `session <id>` switches it (_terminal_chat).
    terminal_chat_id = current_session.id
    terminal_session = None

    # Interactive loop
    console_broken = False
    while True:
        try:
            # Note: Sub-agent status now shown in live toolbar (updates every second)
            
            # Show token usage (or message count for API)
            try:
                # The context figures of the event port's `stats` (one builder with the runner)
                stats = agent_events.context_stats(agent, request_tokens=False)
                used, total = stats["used"], stats["total"]
                
                if agent.api_backend:
                    tui.console.print(f"[dim]Tokens: In: {used:,} | Out: {total:,}[/dim]", justify="right")
                else:
                    tui.progress_bar(used, total, label="Tokens")
                
                # Published for the chat this prompt runs in (the web listener shows it)
                if current_session is not None:   # None: the chat cannot be opened
                    agent_events.publish(agent, "stats", {"stats": stats},
                                         session_id=current_session.id)
                
                # CRITICAL: Flush output before handing over control to prompt_toolkit
                # This prevents buffer conflicts on Windows
                sys.stdout.flush()
            except Exception:
                pass # Ignore rendering errors in status bar

            # CHECK FOR SUB-AGENT RESULTS before showing input prompt
            # This prevents unnecessary wait for user input when results are ready
            found_results = _check_subagent_results(tui, agent)
            if found_results:
                # Results available! Process immediately without waiting for user input
                tui.info("[i] Processing sub-agent results...")
                try:
                    user_lang = "auto"
                    for msg in reversed(agent.history):
                        if msg.get("role") == "user":
                            user_lang = agent._detect_user_language(msg.get("content", ""))
                            break
                    
                    native_lang = agent.LANGUAGE_NAMES_NATIVE.get(user_lang, user_lang)
                    combined_results = "\n\n---\n\n".join(r[:1000] for r in found_results)
                    
                    def simple_stream_callback(text):
                        tui.console.print(text, end="", markup=False, emoji=False, style=f"bold {tui.primary}")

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

                    response = agent.chat_step(
                        instruction_prompt,
                        stream_callback=simple_stream_callback,
                        skip_input=False,
                        disable_workflows=True,
                        disable_tools=False
                    )
                    # if response:
                    #    tui.message_box(response, title="Answer", role="assistant")
                except Exception as e:
                    tui.error(f"Error processing result: {e}")
                
                # After processing results, the conversation flow continues
                # Fall through to show input prompt for user's next message
                tui.console.print()

            # Show input prompt for user
            if console_broken:
                try:
                    tui.console.print("\n[dim]> (Standard Input Mode)[/dim]")
                    user_input = input("Message: ")
                except EOFError:
                    break
            else:
                try:
                    user_input = tui.input_box(
                        prompt="Message",
                        placeholder="Type your message... (@ for files, / for commands, L + Enter for voice)",
                        check_for_auto_exit=True,  # Enable auto-exit when sub-agent results are ready
                    )
                except Exception as e:
                    # Catch TUI errors (like NoConsoleScreenBufferError) and switch to fallback
                    tui.error(f"Console interaction failed: {e}")
                    tui.warning("Switching to standard input mode (no auto-complete/history)")
                    console_broken = True
                    try:
                        user_input = input("Message: ")
                    except EOFError:
                        break
            
            # CRITICAL: Stop TTS immediately upon any user input (Interruption)
            # This allows the user to "barge in" and stop the agent from speaking
            try:
                from vaf.core.speech import get_speech_manager
                get_speech_manager().stop()
            except Exception:
                pass

            # CRITICAL: Check again for sub-agent results AFTER user input
            # (in case results arrived while user was typing)
            immediate_results = _check_subagent_results(tui, agent)
            if immediate_results:
                # New results found! Process them immediately and loop back
                tui.info("[i] Processing new sub-agent results...")
                try:
                    # Same processing logic as above
                    user_lang = "auto"
                    for msg in reversed(agent.history):
                        if msg.get("role") == "user":
                            user_lang = agent._detect_user_language(msg.get("content", ""))
                            break
                    
                    native_lang = agent.LANGUAGE_NAMES_NATIVE.get(user_lang, user_lang)
                    combined_results = "\n\n---\n\n".join(r[:1000] for r in immediate_results)
                    
                    def simple_stream_callback(text):
                        tui.console.print(text, end="", markup=False, emoji=False, style=f"bold {tui.primary}")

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

                    response = agent.chat_step(
                        instruction_prompt,
                        stream_callback=simple_stream_callback,
                        skip_input=False,
                        disable_workflows=True,
                        disable_tools=False
                    )
                    # if response:
                    #    tui.message_box(response, title="Answer", role="assistant")
                except Exception as e:
                    tui.error(f"Error processing result: {e}")
                
                # Auto-continue immediately (no countdown needed)
                tui.console.print()
                continue
            
            if user_input is None:
                break
            
            user_input = user_input.strip()
            
            # If user pressed empty Enter, treat it as "check for more results"
            # This allows the loop to quickly re-check instead of waiting for manual input
            if not user_input:
                # Empty input - just loop back to check for results
                continue
            
            # Every typed turn runs in the terminal's own chat. A chat that cannot be read stops
            # the message below, never the commands.
            terminal_session = _bind_terminal_chat(agent, session_mgr, terminal_chat_id, tui)
            # None when it cannot be read: the copy held so far is stale, and a save of it on
            # quit would overwrite the file.
            current_session = terminal_session
            
            # ═══════════════════════════════════════════════════════════════
            # KEYBOARD SHORTCUTS (single letters)
            # ═══════════════════════════════════════════════════════════════
            
            if user_input.lower() in ("s", "settings"):
                from vaf.cli.cmd import settings
                reload_needed = settings.main_menu(agent=agent)
                
                # CRITICAL FIX: Restore original stdout handles
                # On Windows tqdm's import-time colorama.init() replaces sys.stdout with a
                # wrapper, which confuses prompt_toolkit.
                # We must reset to the raw stream to ensure Win32 APIs work.
                if hasattr(sys, '__stdout__'):
                    sys.stdout = sys.__stdout__
                
                tui.clear()
                tui.logo_minimal()
                
                if reload_needed:
                    tui.event("System", "Applying changes, reloading agent...", style="warning")
                    agent.shutdown()
                    agent = _make_cli_agent(verbose=verbose)
                    global_agent = agent
                    agent.load_model()
                    agent.init_chat()
                else:
                    tui.event("System", "Settings updated", style="dim")
                continue
            
            if user_input.lower() in ("c", "model"):
                from vaf.cli.cmd import settings
                settings.select_model_menu()
                
                # Re-initialize TUI to fix console state after inquirer usage
                tui = TUI(theme)
                
                tui.clear()
                tui.logo_minimal()
                
                tui.event("System", "Applying changes, reloading agent...", style="warning")
                agent.shutdown()
                agent = _make_cli_agent(verbose=verbose)
                global_agent = agent
                agent.load_model()
                agent.init_chat()
                continue
            
            if user_input.lower() in ("t", "theme"):
                from vaf.cli.cmd import settings
                settings.select_theme_menu()
                # Reload TUI with new theme
                from vaf.core.config import Config
                new_theme = Config.get("theme", "vaf")
                tui = TUI(new_theme)
                tui.clear()
                tui.logo_minimal()
                tui.success(f"Theme changed to: {new_theme}")
                continue
            
            if user_input.lower() in ("h", "history"):
                # Show session history: the owner's conversations, the list a chat is
                # picked from (no messenger or background chats, no other account's).
                sessions = list_sessions(limit=10)
                if sessions:
                    tui.table(
                        headers=["ID", "Name", "Messages", "Updated"],
                        rows=[[s["id"], s["name"][:25], s["message_count"], s["updated_at"][:10]] for s in sessions],
                        title="Recent Sessions"
                    )
                else:
                    tui.info("No saved sessions yet.")
                continue
            
            if user_input == "?":
                tui.panel("""
**Keyboard Shortcuts:**
  S  - Open Settings
  C  - Change Model  
  L  - Voice Input (STT)
  T  - Change Theme
  H  - Session History
  ?  - This Help

**Commands (with or without /):**
  exit, quit    - Exit VAF
  clear         - Clear conversation
  tools         - Show loaded tools
  help          - Show full help
  halt, stop    - Stop speech output (TTS)

**Special:**
  @filename     - Attach file content
  Tab           - Accept autocomplete
  ->            - Accept suggestion
                """, title="Help", style="info")
                continue
            
            # ═══════════════════════════════════════════════════════════════
            # SLASH COMMANDS (also works without / if typed alone)
            # ═══════════════════════════════════════════════════════════════
            
            # The catch set comes from the shared registry, never a local copy:
            # this list and the dispatch chain below had already drifted apart
            # (`restart` was dispatched but not recognised as a bare word).
            from vaf.cli.commands import bare_words
            KNOWN_COMMANDS = bare_words()
            
            # Check if input is a command (with / or standalone single word)
            is_command = False
            cmd = ""
            args = []
            
            if user_input.startswith("/"):
                # Traditional /command
                cmd = user_input[1:].lower().split()[0]
                args = user_input.split()[1:] if len(user_input.split()) > 1 else []
                is_command = True
            else:
                # Check if it's a single word that matches a known command
                words = user_input.strip().split()
                if len(words) == 1 and words[0].lower() in KNOWN_COMMANDS:
                    cmd = words[0].lower()
                    is_command = True
                elif len(words) >= 2 and words[0].lower() in {"theme"}:
                    # Special case: "theme dark" works without /
                    cmd = words[0].lower()
                    args = words[1:]
                    is_command = True
            
            if is_command:
                
                if cmd in ("exit", "quit", "q", "bye"):
                    _handle_exit(tui, session_mgr, current_session)
                    break
                
                elif cmd == "clear":
                    agent.init_chat()
                    tui.clear()
                    tui.logo_minimal()
                    tui.success("Conversation cleared.")
                    continue
                
                elif cmd in ("help", "?"):
                    tui.panel("""
**Commands (/ optional when typed alone):**

exit, quit      - Exit (saves session)
clear           - Clear conversation
help            - Show this help
settings        - Open settings
theme <name>    - Change theme (e.g., "theme dark")
tools           - Show loaded tools
listen, l       - Start voice input (STT)
halt, stop      - Stop speech output (TTS)
undo            - Undo last code change
context         - Show context status
restore         - Have the agent read the whole stored chat again

**Note:** Commands work without / when typed alone.
         "exit" = "/exit", but "I want to exit" -> sent to AI

**Shortcuts:**
@filename       - Attach file content
Tab             - Autocomplete
?               - Quick help
                        """, title="Help", style="info")
                    continue
                
                elif cmd == "settings":
                    from vaf.cli.cmd import settings
                    settings.main_menu(agent=agent)
                    tui.clear()
                    tui.logo_minimal()
                    
                    tui.event("System", "Reloading...", style="dim")
                    agent.shutdown()
                    agent = _make_cli_agent(verbose=verbose)
                    global_agent = agent
                    agent.load_model()
                    agent.init_chat()
                    continue
                
                elif cmd == "theme":
                    if args:
                        new_theme = args[0]
                        if ThemeManager.set_theme(new_theme):
                            tui = TUI(new_theme)
                            tui.success(f"Theme: {new_theme}")
                        else:
                            tui.error(f"Unknown theme: {new_theme}")
                    else:
                        themes = ", ".join(ThemeManager.list_themes())
                        tui.info(f"Themes: {themes}")
                    continue
                
                elif cmd == "export":
                    # The contract main.py always had: the path verbatim, no
                    # default filename, markdown. (A BARE `export notes.md`
                    # still goes to the model here - only `{"theme"}` is in
                    # the bare-with-args set, and main.py only ever handled
                    # the slash form.)
                    if current_session is None:
                        tui.warning("This chat cannot be opened, so there is nothing to "
                                    "export. Switch with `/session <id>`.")
                    elif args:
                        filepath = args[0]
                        content = session_mgr.export(current_session, format="markdown")
                        with open(filepath, 'w', encoding='utf-8') as f:
                            f.write(content)
                        tui.success(f"Exported to: {filepath}")
                    else:
                        tui.warning("Usage: /export <filename>")
                    continue

                elif cmd == "room":
                    # Same view the terminal app paints and `vaf a2a log` prints,
                    # rendered with this lane's own primitives. A room is not a
                    # session: it is shown, never switched to.
                    try:
                        from vaf import Room, joined_rooms, unread_counts
                        from vaf import StoreError, UnsafeName
                        from vaf.core.config import get_local_admin_scope_id
                        _key = str(get_local_admin_scope_id() or "local")
                        if not args:
                            _rooms = joined_rooms(_key)
                            if not _rooms:
                                tui.info("No agent rooms yet - `vaf a2a create` opens one")
                            else:
                                _pending = unread_counts(_key)
                                tui.list_items(
                                    [f"{r.room_id} ({r.kind}) as {i.role}"
                                     f" - {_pending.get(r.room_id, 0)} unread"
                                     for r, i in _rooms],
                                    title="Agent rooms", numbered=True)
                        else:
                            try:
                                _room = Room.open(args[0])
                            except (StoreError, UnsafeName):
                                tui.warning(f"No room '{args[0]}' on this machine")
                                continue
                            _rows = _room.transcript()
                            if not _rows:
                                tui.info(f"{args[0]} is empty")
                            else:
                                from vaf import describe_room_entry as _describe
                                for _entry in _rows:
                                    _label = f"{_entry['display']} [{_entry['role']}]"
                                    if _entry["kind"] != "say":
                                        _label += f" ({_entry['kind']})"
                                    tui.info(f"{_label}: {_describe(_entry)}")
                    except Exception as _room_err:
                        tui.warning(f"Rooms unavailable: {_room_err}")
                    continue

                elif cmd == "tools":
                    if hasattr(agent, 'tools'):
                        # Was a second, drifted copy: it listed update_intent,
                        # which the shared catalog hides, and grouped nothing.
                        from vaf.cli.tool_catalog import describe_tools, group_tools
                        from vaf.core.tool_contract import category_label
                        tools_list = []
                        for _cat, _rows in group_tools(describe_tools(agent)):
                            tools_list.append(f"[{category_label(_cat)}]")
                            tools_list.extend(f"  {r.name}: {r.description}" for r in _rows)
                        tui.list_items(tools_list, title="Loaded Tools", numbered=False)
                    else:
                        tui.warning("No tools loaded")
                    continue
                
                elif cmd == "undo":
                    try:
                        from vaf.core.snapshot import Snapshot
                        snap = Snapshot()
                        restored = snap.undo()
                        if snap.problem:
                            tui.warning(snap.problem)
                        elif restored:
                            tui.success(f"Undone to last snapshot{snap.came_back}")
                        else:
                            tui.warning("No snapshot available")
                    except Exception as e:
                        tui.error(f"Undo failed: {e}")
                    continue
                
                elif cmd == "restore":
                    from vaf.cli.tui_app.local_commands import NOT_RESTORED_NOTE, RESTORED_NOTE
                    if agent.restore_context():
                        tui.success(RESTORED_NOTE)
                    else:
                        tui.warning(NOT_RESTORED_NOTE)
                    continue
                
                elif cmd == "context":
                    # Show context status
                    status = agent.get_context_status()
                    usage_bar = "●" * int(status['usage_percent'] * 10) + "○" * (10 - int(status['usage_percent'] * 10))
                    tui.panel(f"""
**Context Status:**

Tokens: {status['tokens']:,} / {status['max_tokens']:,}
Usage:  [{usage_bar}] {status['usage_percent']:.0%}
Messages: {status['messages']}

**Tracked State:**
• Intent: {escape_markup(status['intent_goal']) or 'Not set'}
• Files touched: {status['files_touched']}
• Errors logged: {status['errors']}

**Commands:**
/restore - Have the agent read the whole stored chat again
/clear   - Clear all context
""", title="📊 Context Manager", style="info")
                    continue
                
                elif cmd in ("session", "sessions"):
                    # Session management
                    if not args:
                        # The owner's conversations (vaf.list_sessions).
                        sessions = list_sessions(limit=20)
                        if not sessions:
                            tui.info("No saved sessions found.")
                        else:
                            from rich.table import Table
                            table = Table(title="Saved Sessions", show_header=True, header_style="bold cyan")
                            table.add_column("ID", style="cyan", width=12)
                            table.add_column("Name", width=30)
                            table.add_column("Messages", justify="right", width=10)
                            table.add_column("Updated", width=12)
                            table.add_column("Summary", width=40)
                            
                            for s in sessions:
                                updated = s["updated_at"][:10] if s["updated_at"] else "?"
                                table.add_row(
                                    s["id"][:12],
                                    escape_markup(s["name"][:30]),
                                    str(s["message_count"]),
                                    updated,
                                    escape_markup(s["summary"][:40]) if s.get("summary") else "-"
                                )
                            
                            tui.console.print(table)
                            tui.info(f"\nUse: /session <id> to load a session")
                    elif args[0] == "list":
                        # Explicit list command; `vaf session list` is the store listing.
                        sessions = list_sessions(limit=50)
                        if not sessions:
                            tui.info("No saved sessions found.")
                        else:
                            from rich.table import Table
                            table = Table(title="All Saved Sessions", show_header=True, header_style="bold cyan")
                            table.add_column("ID", style="cyan", width=12)
                            table.add_column("Name", width=30)
                            table.add_column("Messages", justify="right", width=10)
                            table.add_column("Updated", width=12)
                            
                            for s in sessions:
                                updated = s["updated_at"][:10] if s["updated_at"] else "?"
                                table.add_row(
                                    s["id"][:12],
                                    escape_markup(s["name"][:30]),
                                    str(s["message_count"]),
                                    updated
                                )
                            
                            tui.console.print(table)
                    elif args[0] == "current":
                        # Show current session info
                        if current_session:
                            tui.panel(f"""
**Current Session:**
ID: {current_session.id}
Name: {escape_markup(current_session.name)}
Messages: {len(current_session.messages)}
Created: {current_session.created_at}
""", title="📋 Current Session", style="info")
                        else:
                            tui.warning("No active session")
                    else:
                        # Try to load session by ID
                        session_id = args[0]
                        try:
                            loaded_session = session_mgr.load(session_id)
                            tui.success(f"Loaded session: {loaded_session.name}")
                            tui.info(f"  {len(loaded_session.messages)} messages")
                            
                            # Ask if user wants to switch to this session
                            if tui.confirm("Switch to this session?", default=False):
                                current_session = loaded_session
                                # The engine's own replay: the history a model may read of the
                                # stored chat (session.model_text), tool calls and results kept
                                # together. A loaded chat holds Message objects, not dicts.
                                agent.load_session_context(loaded_session.id, force=True)
                                # The terminal's chat from now on: the next typed turn runs
                                # and is saved here (_terminal_chat).
                                terminal_chat_id = loaded_session.id
                                tui.success("Session restored to agent context!")
                        except FileNotFoundError:
                            tui.error(f"Session not found: {session_id}")
                        except Exception as e:
                            tui.error(f"Failed to load session: {e}")
                    continue
                
                elif cmd in ("listen", "l"):
                    # CRITICAL: Stop TTS before starting STT to prevent interference
                    try:
                        from vaf.core.speech import get_speech_manager
                        sm = get_speech_manager()
                        sm.stop()
                    except Exception:
                        pass  # Ignore errors, STT should work even if TTS fails to stop
                    
                    captured = tui.listen_overlay()
                    if captured:
                        user_input = captured
                        # Don't continue - fall through to message processing
                    else:
                        continue
                
                elif cmd in ("halt", "stop", "quiet", "stfu"):
                    # Stop TTS immediately
                    try:
                        from vaf.core.speech import get_speech_manager
                        sm = get_speech_manager()
                        sm.stop()
                        tui.success("🔇 Sprachausgabe gestoppt")
                    except Exception as e:
                        tui.error(f"Fehler beim Stoppen: {e}")
                    continue
                
                elif cmd in ("restart", "reload", "r"):
                    tui.event("System", "Restarting VAF...", style="warning")

                    # Restart Process
                    time.sleep(0.5)
                    
                    # Starts again what was started (`python -m vaf.main`, the console
                    # script, a wrapper's `python -m`); shared with the full-screen app.
                    try:
                        from vaf.cli.reexec import reexec
                        reexec()
                    except Exception as e:
                        tui.error(f"Restart failed: {e}")
                        continue

                elif cmd == "repair":
                    from vaf.cli.cmd.repair import print_step, print_status
                    from vaf.core.service_health import repair_service_stack
                    tui.event("System", "Repairing the Docker services...")
                    try:
                        result = repair_service_stack(progress=print_step)
                        print_status(result.get("status_after") or {})
                        if result.get("ok"):
                            tui.success("The service stack is healthy.")
                        else:
                            tui.warning("Some services still need attention.")
                    except Exception as e:
                        tui.error(f"Repair failed: {e}")
                    continue

                elif cmd == "interrupt":
                    # This lane runs a turn in the foreground, so the word arrives only while
                    # nothing runs. Ctrl+C during a reply is no stop either: the agent's SIGINT
                    # handler (`Agent.shutdown`) tears the agent down and then either returns,
                    # with the turn going on, or ends the process when it stops a local model
                    # server.
                    tui.info(_NO_STOP_HERE)
                    continue

                else:
                    tui.warning(f"Unknown command: /{cmd}")
                    continue

            # A message, not a command: it runs only in the terminal's own chat, and when
            # that chat could not be opened above, the reason is on screen and nothing runs.
            if terminal_session is None:
                continue

            # File attachments
            typed_input = user_input
            user_input = inline_at_files(user_input, read_at_files(user_input, tui.error))

            # Add to session: what the user TYPED, not the @file expansion. The web
            # lane makes the same split (plain input stored, enriched copy passed on).
            # Storing the expansion writes whole files into the session JSON under
            # role "user", where every later reader of other chats would treat them
            # as something this user said.
            current_session.add_message("user", typed_input)

            # Process with agent (user input already visible from input box)
            _process_agent_message(agent, user_input, tui, current_session, typed=typed_input)
            
        except KeyboardInterrupt:
            tui.newline()
            if tui.confirm("Exit?"):
                _handle_exit(tui, session_mgr, current_session)
                break
        except Exception as e:
            tui.error(f"Error in interaction loop: {e}")
            import traceback
            # Save traceback to crash_YYYY-MM-DD.log via the one crash writer
            crash_path = append_crash_log("vaf run, classic lane", traceback.format_exc())
            if crash_path:
                tui.info(f"Traceback saved to {crash_path}")
            else:
                # If logging fails, just print traceback
                traceback.print_exc()

    # Cleanup
    agent.shutdown()
    tui.print(f"\n[{tui.muted}]Goodbye![/{tui.muted}]")


def _handle_exit(tui, session_mgr, session):
    """Handle exit with session save prompt. `session` is None when the terminal's chat
    could not be opened (`_bind_terminal_chat`): nothing is saved, so the unreadable file is
    left as it is."""
    if session is None:
        tui.info("This chat could not be opened; nothing was saved.")
        return
    if not session.messages:
        tui.info("No messages to save.")
        return
    
    tui.newline()
    tui.print(f"[{tui.primary}]💾 Save Session?[/{tui.primary}]")
    tui.print(f"[{tui.muted}]   This session has {len(session.messages)} messages.[/{tui.muted}]")
    
    # Ask for confirmation
    save = tui.confirm("Save session before exit?", default=True)
    
    if save:
        # Save the session
        filepath = session_mgr.save(session)
        session_id = session.id
        
        tui.newline()
        tui.success(f"Session saved!")
        tui.print(f"   [{tui.muted}]ID:[/{tui.muted}] [{tui.accent}]{session_id}[/{tui.accent}]")
        tui.print(f"   [{tui.muted}]Location:[/{tui.muted}] {filepath}")
        
        tui.newline()
        tui.print(f"[{tui.primary}]📂 To restore this session later:[/{tui.primary}]")
        tui.print(f"   [{tui.accent}]vaf session load {session_id}[/{tui.accent}]")
        tui.print(f"   [{tui.muted}]or[/{tui.muted}]")
        tui.print(f"   [{tui.accent}]vaf run --session {session_id}[/{tui.accent}]")
        tui.newline()
    else:
        tui.info("Session not saved.")


def _reply_web_copy(text: str) -> str:
    """The copy of a terminal turn's reply that leaves the terminal: the live and the async
    acknowledgement mirror to the browser, and the copy the chat stores (`stored_turn_copy`).

    The reply as written: a reply is model text, and its brackets are text (`arr[i]`, a
    Markdown link, a task list's `[x]`, `app/[id]/page.tsx`, `[Generation stopped by user]`),
    which the browser renders as Markdown and a resumed chat replays. Only VAF's own file
    link, which the model may repeat from the coder's tool result, shows as the path it opens
    (`own_links_as_labels`).

    Reasoning is folded only where the model marked it: the engine streams a model's
    reasoning channel as `<think>`, and a model's own `<think>` tags pass through; both reach
    the browser's panel and the replay unchanged from here. Plain text is the reply, in any
    language. A word list cannot tell a model's English reasoning from an English answer that
    quotes German, or from a German sentence holding "also", and every wrong guess hid answer
    text in the browser and dropped it from what the model read after a reload."""
    if not text:
        return ""
    return own_links_as_labels(text)


def _typed_line(user_input: str, typed: "str | None") -> dict:
    """What a turn is told beside its input when files were put into it: the line as typed,
    which is what the turn keeps (`Agent.chat_step`, `typed_input`)."""
    return {"typed_input": typed} if typed and typed != user_input else {}


def stop_notice_after(agent, streamed: str) -> str:
    """What still has to follow the text `chat_step` streamed when the turn was stopped outside
    a stream (before a model was asked, between two rounds, at a tool call): the stop notice,
    which the engine writes only inside one; "" when nothing is missing. Whether the turn was
    stopped is the engine's word, never the text's, which may quote the notice."""
    if not agent.last_turn.stopped:
        return ""
    closer = open_reasoning_closer(streamed)
    if not closer and streamed.rstrip().endswith(GENERATION_STOPPED):
        return ""                   # inside open reasoning it is a quotation, not the notice
    text = streamed + closer
    if text.strip() and not text.endswith("\n\n"):
        text += "\n\n"
    return text[len(streamed):] + GENERATION_STOPPED


def _process_agent_message(agent, user_input: str, tui, session, *, typed: str = None):
    """Process a message through the agent. `typed`: the line as the person typed it, when
    `user_input` also holds the files it names."""
    from vaf.cli import agent_panels

    response_parts = []

    # Get session ID for scoped web interface updates
    session_id = session.id if session else None
    
    # The turn's display is published on the event port for its chat (the web interface is one
    # listener). The person's input is not narrated: the browser shows it as their message,
    # and a narration line would carry a credential the turn has not held for masking yet.
    agent_events.publish(agent, "status_update", {"status": "thinking"}, session_id=session_id)
    
    # State for styling <think> blocks
    think_state = {"active": False}
    # State for filtering "Resposta" artifact at start
    start_filter = {"buffer": "", "done": False}
    # The browser's copy of the reply so far, and how much of the reply AS STREAMED an update
    # already showed: a text still growing may end in the first characters of one of the
    # chat's credentials, which the masking cannot recognise yet, so those wait for the next
    # chunk (`forget_secrets.settled_length`, the rule the runner's streams follow) and the
    # stream's end shows the rest (`_publish_rest`). The cut is taken on the streamed text,
    # which only grows, never on the browser's copy, which shrinks when a file link closes
    # (`_reply_web_copy`): a floor counted on that copy would cover an open start.
    web_copy = {"text": "", "streamed": 0, "shown": 0}

    def _publish_rest():
        if web_copy["shown"] < web_copy["streamed"]:
            agent_events.publish(agent, "agent_message_update",
                                 {"role": "assistant", "content": web_copy["text"]},
                                 session_id=session_id)
            web_copy["shown"] = web_copy["streamed"]
    
    # Where each generation round began in `response_parts`, so a reply the engine takes back
    # leaves the stored and the browser's copy. Deliberately not a `clear` on the callback: the
    # engine calls that before the text after a tool call too, and what was written before the
    # call stays in this lane's copy, which has no rounds. Printed text is never taken back.
    round_marks = {}

    def _on_turn_event(event):
        kind = getattr(event, "type", None)
        if kind not in ("round_start", "clear_last_assistant"):
            return
        number = (event.data or {}).get("round")
        if number is None:
            return
        if kind == "round_start":
            round_marks[number] = len(response_parts)
        elif number in round_marks:
            del response_parts[round_marks[number]:]
            # All three together: the count of what was shown belongs to a text that is gone,
            # and kept it would let the start of a credential through in the next one.
            web_copy.update(text="", streamed=0, shown=0)

    import re

    def stream_callback(text):
        nonlocal response_parts
        response_parts.append(text)

        # Construct full text so far
        current_full_text = "".join(response_parts)

        # The browser's copy: the reply as written (see _reply_web_copy)
        def _browser_copy(raw):
            # UI FIX: Strip leading whitespace strings to prevent large gaps/bubbles
            # This handles "\n\nText" AND "<think>...</think>\n\nText"
            # Regex explanation:
            # ^(\s*<think>[\s\S]*?</think>)? : Group 1 (Optional) matches <think> block (and prec space)
            # \s+                            : Matches the whitespace FOLLOWING it (or start)
            def _cleanup_ws(m): return m.group(1) or ""
            return re.sub(r'^(\s*<think>[\s\S]*?</think>)?\s+', _cleanup_ws, _reply_web_copy(raw))

        clean_text = _browser_copy(current_full_text)

        # Force update to ensure frontend knows we are answering
        # Only emit if there is meaningful content (prevent empty bubbles)
        if clean_text and clean_text.strip():
            from vaf.core.forget_secrets import settled_length
            web_copy["text"], web_copy["streamed"] = clean_text, len(current_full_text)
            keep = settled_length(current_full_text, session_id, web_copy["shown"], agent=agent)
            # Nothing held back: the copy built above is the one to show, and building it
            # again doubled the per-chunk cost (most of it in own_links_as_labels).
            shown = (clean_text if keep == len(current_full_text)
                     else _browser_copy(current_full_text[:keep]))
            if shown.strip():
                agent_events.publish(agent, "agent_message_update",
                                     {"role": "assistant", "content": shown},
                                     session_id=session_id)
                web_copy["shown"] = keep
        
        # A panel of VAF's terminal draws (the coder's, the research agent's): stay off its
        # screen, whose frame a line printed above it breaks. The chunk is still read below,
        # so a `</think>` that came while the panel drew ends the reasoning for the next one.
        quiet = agent_panels.panel_open()

        def _show(piece, style):
            if not quiet:
                tui.console.print(piece, end="", markup=False, emoji=False, style=style)

        remaining_text = text
        
        # START FILTER: Handle "Resposta" artifact at the very beginning
        # The model sometimes outputs "Resposta" as the first word. User wants it gray/hidden.
        if not start_filter["done"]:
            start_filter["buffer"] += text
            buf = start_filter["buffer"]
            target = "resposta" 
            
            # Use a slightly loose check (ignore case)
            if len(buf) >= len(target):
                if buf[:len(target)].lower() == target:
                     # Match! Print "Resposta" part as DIM
                     _show(buf[:len(target)], "dim")
                     # Process rest normally
                     remaining_text = buf[len(target):]
                     start_filter["done"] = True
                else:
                     # Mismatch (e.g. "Hello") - flush buffer
                     remaining_text = buf
                     start_filter["done"] = True
            elif target.startswith(buf.strip().lower()) and len(buf) < 20: 
                # Prefix match (e.g. "Res"), wait for more. Limit length to avoid infinite buffering.
                return
            else:
                # Mismatch (e.g. "W") - flush
                remaining_text = buf
                start_filter["done"] = True
        
        # Parse <think> tags for styling. Every chunk prints as TEXT (markup and emoji codes
        # off): a reply is somebody's text, "arr[i]" and "[x]" are part of it, a split or a
        # foreign "[/link]" raised MarkupError out of the stream, and a "[link=...]" became a
        # link whose address the reader did not see.
        current_text = remaining_text
        while current_text:
            if not think_state["active"]:
                # Normal mode: search for start of thinking
                idx = current_text.find("<think>")
                if idx != -1:
                    # Found start tag - print prior part normally
                    if idx > 0:
                        _show(current_text[:idx], f"bold {tui.primary}")
                    
                    # Switch to thinking mode (print tag HIDDEN)
                    # tui.console.print("<think>", end="", markup=False, emoji=False, style="dim")
                    think_state["active"] = True
                    current_text = current_text[idx+7:] # +7 len of <think>
                else:
                    # No tag, print all normally
                    _show(current_text, f"bold {tui.primary}")
                    current_text = ""
            else:
                # Thinking mode: search for end of thinking
                idx = current_text.find("</think>")
                if idx != -1:
                    # Found end tag - print prior part dim
                    _show(current_text[:idx], "dim")
                    
                    # Print end tag also HIDDEN
                    # tui.console.print("</think>", end="", markup=False, emoji=False, style="dim")
                    
                    # Switch back to normal mode
                    think_state["active"] = False
                    current_text = current_text[idx+8:] # +8 len of </think>
                else:
                    # No end tag, print all dim
                    _show(current_text, "dim")
                    current_text = ""
    
    try:
        with tui.spinner("Thinking..."):
            pass  # Just show spinner briefly
        
        agent_events.add_agent_listener(agent, _on_turn_event)
        try:
            result_text = agent.chat_step(user_input, stream_callback=stream_callback,
                                          **_typed_line(user_input, typed))
        finally:
            agent_events.remove_agent_listener(agent, _on_turn_event)
        # Through the callback, so the screen, the stored message and the browser's copy end alike.
        notice = stop_notice_after(agent, "".join(response_parts))
        if notice:
            stream_callback(notice)
        # The stream is over: what it held back is shown (the masking hides a whole value).
        _publish_rest()
        
        # Recognize special async acknowledgment marker
        head, rest = split_control_head(result_text)
        is_async_ack = head == ASYNC_ACK
        if is_async_ack:
            result_text = rest
            
            # FIX: Ensure Web UI gets this update (since it wasn't streamed)
            # The async ack bypasses the normal stream loop in chat_step
            try:
                clean_ack = _reply_web_copy(str(result_text))
                agent_events.publish(agent, "agent_message_update",
                                     {"role": "assistant", "content": clean_ack},
                                     session_id=session_id)
            except: pass
        
        # IMPORTANT: Workflows may stream only progress ticks (e.g. "✓ Step 1/2: ...")
        # which are not the actual final answer. In that case, still print the returned result.
        if result_text:
            import re
            has_real_content = False
            for part in response_parts:
                p = str(part)
                # Treat workflow progress ticks as non-answer
                if re.search(r"✓\s*Step\s+\d+/\d+\s*:", p):
                    continue
                # Anything with non-whitespace counts as real content
                if p.strip():
                    has_real_content = True
                    break

            # If it's an async ack, we ALWAYS print it even if there was content
            if is_async_ack:
                tui.newline()
                tui.console.print(str(result_text), markup=False, emoji=False, style=f"bold {tui.primary}")
                # Ensure it's in the response parts for session saving
                response_parts.append(str(result_text))
            elif (not response_parts) or (not has_real_content):
                # Fallback print DISABLED to prevent duplicate output.
                # The agent.py streaming loop already handles printing to stdout (white).
                # This fallback was causing double printing (Blue) if response_parts logic failed.
                pass 
                # response_parts = [str(result_text)]
                # tui.console.print(str(result_text), markup=False, emoji=False, style=f"bold {tui.primary}")
        tui.newline()
        
        # Save response to session (USE CLEAN TEXT!)
        full_response_raw = "".join(response_parts)
        # The same copy the browser was shown: the stream as written, VAF's own file link as
        # its path (_reply_web_copy). A failure that followed an answer is the tail of the
        # stream; stored_turn_copy converts it apart from the answer and records it the way
        # this copy holds it, so a reader can take it off again (model_text).
        full_response_clean, _turn_meta = stored_turn_copy(
            full_response_raw, agent.last_turn, _reply_web_copy)
        
        # A failed turn is marked so a resumed chat does not replay it as an answer.
        session.add_message("assistant", full_response_clean, metadata=_turn_meta)
        
        # AUTO-SAVE SESSION (Critical for Web UI persistence)
        # We assume session object handles its own persistence path if it was loaded/created properly.
        # But session object doesn't know the manager. We need to save via manager or session method.
        # The session object is a simple data class usually.
        # We need to access the session manager to save.
        
        try:
            from vaf.core.session import SessionManager
            # Simple instantiation is cheap
            mgr = SessionManager()
            mgr.save(session)
        except Exception:
            pass # Don't crash chat if save fails
        
        agent_events.publish(agent, "status_update", {"status": "idle"}, session_id=session_id)
        # Clears Web UI "generating" / stop button (frontend listens for message_complete).
        agent_events.publish(agent, "message_complete", {"content": full_response_clean or ""},
                             session_id=session_id)

        # The context figures after the turn, as the runner sends them
        try:
            agent_events.publish(agent, "stats", {"stats": agent_events.context_stats(agent)},
                                 session_id=session_id)
        except Exception:
            pass # Ignore stats errors
        
    except Exception as e:
        tui.error(f"Agent error: {e}")
        agent_events.publish(agent, "status_update", {"status": "idle"}, session_id=session_id)
        agent_events.publish(agent, "message_complete", {"content": ""}, session_id=session_id)


def _run_classic(message: str, verbose: bool, session_id: str = None):
    """Run with classic interface."""
    global global_agent
    
    # The door into the shield. Interactive terminal only: -p, the tray, the
    # headless runner and every automation run INSIDE the shield and are never
    # prompted, so an unattended machine keeps working after a reboot.
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        UI.error("Authentication failed.")
        raise typer.Exit(1)

    # At-rest migration + retention, on EVERY interactive lane. The modern lane
    # is not the default on every install, so wiring it there alone would be the
    # same "one lane only" repair this repo has shipped before.
    try:
        from vaf.core.at_rest_migration import run_once
        run_once()
    except Exception:
        pass
    # Embedding-model reconcile, same every-lane rule.
    try:
        from vaf.memory.reembed import ensure_embedding_model_current, read_status
        ensure_embedding_model_current()
        _reembed_status = read_status()
        if _reembed_status and _reembed_status.get("active"):
            UI.info("Database migration running in the background "
                    f"({_reembed_status.get('done', 0)}/{_reembed_status.get('total', 0)} rows); "
                    "memory search stays available.")
    except Exception:
        pass

    # Session support for classic mode
    if session_id:
        UI.info(f"Session restore in classic mode not fully supported.")
        UI.info(f"Use: vaf run --session {session_id} (without --classic)")
    
    UI.event("System", "Initializing VAF...", style="dim")
    
    # ═══════════════════════════════════════════════════════════════
    # GIT CHECK - Must be installed before proceeding
    # ═══════════════════════════════════════════════════════════════
    # Create a simple TUI-like object for classic mode
    class SimpleTUI:
        def event(self, category, message, style="dim"):
            if style == "success":
                UI.success(f"{category}: {message}")
            elif style == "warning":
                UI.warning(f"{category}: {message}")
            elif style == "dim":
                UI.info(f"{category}: {message}")
            else:
                UI.info(f"{category}: {message}")
        
        def error(self, message):
            UI.error(message)
        
        def info(self, message):
            UI.info(message)
        
        def spinner(self, message):
            from contextlib import contextmanager
            @contextmanager
            def spinner_ctx():
                UI.info(message)
                try:
                    yield
                finally:
                    pass  # No cleanup needed
            return spinner_ctx()
    
    simple_tui = SimpleTUI()
    if not _check_and_install_git(simple_tui):
        UI.error("Cannot proceed without Git. Please install Git and restart VAF.")
        sys.exit(1)
    
    try:
        agent = _make_cli_agent(verbose=verbose, ask_on_terminal=True)
        global_agent = agent
        # Download model first (if needed) - this shows tqdm progress bar
        agent.ensure_model_exists()
        # Now load the model (skip download check since we already did it)
        agent.load_model(skip_download_check=True)
        agent.init_chat()
    except Exception as e:
        UI.error(f"Startup failed: {e}")
        sys.exit(1)

    UI.clear()
    UI.logo()
    
    # Check for direct message argument
    if message:
        UI.echo("User", message)
        agent.chat_step(message, stream_callback=lambda x: output_stream(x))
        
    # Interactive Loop
    while True:
        try:
            # Show token usage (or message count for API)
            used, total = agent.get_token_usage()
            if agent.api_backend:
                # For API: show as In[X] Out[Y]
                UI.console.print(f"[dim]                      Tokens: In: {used:,} | Out: {total:,}[/dim]", justify="right")
            else:
                # For local: show as token progress bar
                UI.print_usage_bar(used, total)
                
            UI.print()
            user_input = UI.prompt("vaf> ")
        except KeyboardInterrupt:
            UI.print("\n[yellow]Exiting...[/yellow]")
            agent.shutdown()
            sys.exit(0)
        except EOFError:
            break
            
        if not user_input:
             continue

        # ═══════════════════════════════════════════════════════════════
        # COMMANDS (work with or without / when typed alone)
        # ═══════════════════════════════════════════════════════════════
        
        input_lower = user_input.lower().strip()
        input_words = input_lower.split()
        
        # Single word commands (work without /)
        if len(input_words) == 1:
            single_cmd = input_words[0].lstrip('/')
            
            if single_cmd in ("exit", "quit", "q"):
                agent.shutdown()
                break
            
            elif single_cmd in ("settings", "s"):
                from vaf.cli.cmd import settings
                settings.main_menu(agent=agent if 'agent' in locals() else global_agent)
                UI.clear()
                UI.logo()
                UI.event("System", "Reloading Configuration...", style="dim")
                agent.shutdown()
                agent = _make_cli_agent(verbose=verbose, ask_on_terminal=True) 
                global_agent = agent
                agent.load_model()
                agent.init_chat()
                continue
            
            elif single_cmd in ("model", "c"):
                from vaf.cli.cmd import settings
                settings.select_model_menu()
                UI.clear()
                UI.logo()
                UI.event("System", "Reloading Configuration...", style="dim")
                agent.shutdown()
                agent = _make_cli_agent(verbose=verbose, ask_on_terminal=True)  
                global_agent = agent
                agent.load_model()
                agent.init_chat()
                continue
            
            elif single_cmd == "clear":
                agent.init_chat()
                UI.clear()
                UI.logo()
                UI.success("Conversation cleared.")
                continue
            
            elif single_cmd == "help":
                UI.panel("Available Commands (/ optional)", style="cyan")
                UI.print("  exit, quit     Exit VAF")
                UI.print("  clear          Reset conversation")
                UI.print("  settings       Open Settings")
                UI.print("  tools          Show loaded tools")
                UI.print("  listen, l      Start voice input (STT)")
                UI.print("  halt, stop     Stop speech output (TTS)")
                UI.print("  help           Show this help")
                UI.print("  @filename      Attach a file")
                UI.print("")
                UI.print("  [bold]TIP:[/bold] Use [cyan]vaf run --modern[/cyan] for new UI!")
                continue
            
            elif single_cmd == "tools":
                from vaf.cli.cmd import settings
                settings.show_tools_menu(agent)
                UI.clear()
                UI.logo()
                continue
            
            elif single_cmd in ("listen", "l"):
                # CRITICAL: Stop TTS before starting STT to prevent interference
                try:
                    from vaf.core.speech import get_speech_manager
                    sm = get_speech_manager()
                    sm.stop()
                except Exception:
                    pass  # Ignore errors, STT should work even if TTS fails to stop
                
                from vaf.cli.tui import get_tui
                captured = get_tui().listen_overlay()
                if captured:
                    UI.echo("User (Voice)", captured)
                    agent.chat_step(captured, stream_callback=lambda x: output_stream(x))
                    # Show Usage Bar (or message count for API)
                    used, total = agent.get_token_usage()
                    if agent.api_backend:
                        UI.console.print(f"[dim]                      Tokens: In: {used:,} | Out: {total:,}[/dim]", justify="right")
                        UI.print()
                    else:
                        UI.print_usage_bar(used, total)
                continue
            
            elif single_cmd in ("halt", "stop", "quiet", "stfu"):
                # Stop TTS immediately
                try:
                    from vaf.core.speech import get_speech_manager
                    sm = get_speech_manager()
                    sm.stop()
                    UI.success("🔇 Sprachausgabe gestoppt")
                except Exception as e:
                    UI.error(f"Fehler beim Stoppen: {e}")
                continue

            elif single_cmd == "interrupt":
                # A registry word (vaf/cli/commands.py): never a message to the model.
                UI.info(_NO_STOP_HERE)
                continue

            elif single_cmd == "install-gpu":
                from vaf.cli.cmd import info
                info.install_gpu()
                UI.console.input("[dim]Press Enter to reload...[/dim]")
                
                UI.clear() 
                UI.logo()
                
                UI.event("System", "Reloading...", style="dim")
                agent.shutdown()
                agent = _make_cli_agent(verbose=verbose, ask_on_terminal=True)
                global_agent = agent 
                agent.load_model()
                agent.init_chat()
                continue
            
            # Unknown single-word starting with / is an error
            elif user_input.startswith("/"):
                UI.error(f"Unknown command: {single_cmd}")
                continue
            
            # Otherwise, it's just a single word message to the AI
            # (fall through to chat)

        # File Attachments (@filename)
        typed_input = user_input
        user_input = inline_at_files(user_input, read_at_files(user_input, UI.error))

        agent.chat_step(user_input, stream_callback=lambda x: output_stream(x),
                        **_typed_line(user_input, typed_input))
        
        # Show Usage Bar (or message count for API); the figures of the event port's `stats`
        stats = agent_events.context_stats(agent, request_tokens=False)
        used, total = stats["used"], stats["total"]
        
        if agent.api_backend:
            # For API: show as In[X] Out[Y]
            UI.console.print(f"[dim]                      Tokens: In: {used:,} | Out: {total:,}[/dim]", justify="right")
            UI.print()
        else:
            # For local: show as token progress bar
            UI.print_usage_bar(used, total)
        # Published with the agent's own chat and account (the web listener shows it in that
        # chat). This lane opens no chat (see the session note at its start), and a `stats`
        # event without one is the machine's figure for every connection, so it is only
        # published while the agent serves a chat.
        if getattr(agent, "current_session_id", None):
            agent_events.publish(agent, "stats", {"stats": stats})

def output_stream(text):
    # A reply chunk is text, never markup (see the stream callback of _process_agent_message).
    # A chunk the terminal cannot print (a character its encoding lacks) is left out: raised,
    # it would end the turn and, with no handler around this lane's loop, the program.
    try:
        UI.console.print(text, end="", markup=False, emoji=False, style="bold cyan")
    except UnicodeEncodeError:
        pass