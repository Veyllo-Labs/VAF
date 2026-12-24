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
from vaf.core.completion import split_control_head
from vaf import list_sessions, returned_turn_copy, stored_turn_copy
from vaf.markers import ASYNC_ACK
from vaf.core.channel_ingress_policy import CHANNEL_TASK_SOURCES, MAIL_CHANNEL
from vaf.core.channels import channel_label
from vaf.cli.ui import UI
from vaf.core.log_helper import append_crash_log
from vaf.core.terminal_text import TerminalConsole, escape_markup, terminal_json
from vaf import own_links_as_labels, terminal_text
from vaf.core import agent_events
from vaf.core.narration import narrate_failed_turn
import threading


class _NullWebInterface:
    """No-op stand-in when the optional [server] extra is not installed."""

    def __getattr__(self, _name):
        return lambda *a, **k: None


def get_web_interface():
    """Real WebUI bridge when fastapi is installed; silent no-op on a slim install.

    Deliberately shadows vaf.harness.web_interface.get_web_interface and resolves it
    at call time: web_interface imports fastapi at module level, which a slim
    `pip install vaf` does not have. Chat telemetry must degrade to a no-op
    there, never crash the CLI turn.
    """
    try:
        from vaf.harness.web_interface import get_web_interface as _real
    except ModuleNotFoundError:
        return _NullWebInterface()
    return _real()


def _require_server_extra() -> None:
    """Friendly gate for slim installs, checked before any heavy startup of `--web`."""
    import importlib.util

    missing = [m for m in ("fastapi", "uvicorn") if importlib.util.find_spec(m) is None]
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
    path, where ``vaf.api.config_routes.get_current_user_or_local_admin`` resolves a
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
    (``config_routes.py``, the branch with no ``request.state.user``): binds the agent to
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
        from vaf.harness.web_interface import LOCAL_API_DOWN, _is_connect_failure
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
            if _is_connect_failure(exc):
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
                    result_preview = task.result[:500] if task.result else ""
                    has_more = len(str(task.result)) > 500 if task.result else False
                    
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
                    result_preview = task.result[:500] if task.result else ""
                    has_more = len(str(task.result)) > 500 if task.result else False
                    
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
            output_preview = output_str[:500]
            has_more = len(output_str) > 500
            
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

def _web_dashboard_address(service_runs: bool) -> tuple:
    """(URL, port) of the web interface for `vaf run --web`, which the backend serves itself,
    as configured. A running service: its plain local port (binding.frontend_port, 8005 with
    TLS on). This lane's own listener: 8001, over HTTPS when TLS is on. What actually listens
    decides in the end (`_served_scheme`): without a certificate run_server falls back to
    HTTP."""
    from vaf.core.config import Config
    if service_runs:
        from vaf.network.binding import frontend_port
        port = frontend_port()
        return f"http://localhost:{port}", port
    scheme = "https" if Config.get_bool("local_network_tls_enabled", False) else "http"
    return f"{scheme}://localhost:8001", 8001


def _served_scheme(port: int, timeout: float = 0.5):
    """Which protocol the listener on this machine's ``port`` speaks, for the line `vaf run
    --web` prints: "https", "http", or None while that is not known yet (nothing listens, a
    handshake that timed out). Verification stays on: a certificate the default trust refuses
    was still presented, which is the answer here. "http" only for a real HTTP answer, so a
    slow TLS handshake is never taken for plain HTTP. The answer's first five bytes are read
    until ``timeout`` runs out, as many reads as they take: a read returns what has arrived,
    which can be ``b"HT"`` of a real ``HTTP/``."""
    import socket
    import ssl
    try:
        raw = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except OSError:
        return None
    try:
        with ssl.create_default_context().wrap_socket(raw, server_hostname="localhost"):
            return "https"
    except ssl.SSLCertVerificationError:
        return "https"          # it presented a certificate: TLS answered
    except ssl.SSLError:
        pass                    # not a TLS answer; asked as plain HTTP below
    except OSError:
        return None             # a timeout or a reset: not known yet
    finally:
        raw.close()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as plain:
            plain.sendall(b"HEAD /api/version HTTP/1.0\r\nHost: localhost\r\n\r\n")
            deadline = time.monotonic() + timeout
            head = b""
            while len(head) < 5 and b"HTTP/".startswith(head):
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                plain.settimeout(left)
                chunk = plain.recv(5 - len(head))
                if not chunk:
                    break               # the peer closed before five bytes
                head += chunk
            return "http" if head == b"HTTP/" else None
    except OSError:
        return None


def _cleanup_stale_subagent_tasks() -> bool:
    """The terminal lanes' start-up sweep of the sub-agent queue (`cleanup_other_sessions`),
    run only while no VAF service runs on this machine. Returns whether it ran.

    The queue lives under the VAF home and is shared with the service: the sweep times out
    every other chat's running task, drops their undelivered results, their pending tasks and
    their paused workflows. With the service running those are the web chats' live work and
    its runner still delivers them, so a terminal start must not touch them. Without a
    service, the entries of other chats are the leftovers of earlier terminal sessions that
    nobody will deliver, and the sweep keeps their timeout notices out of this session.
    `find_service()` answers for the tray's singleton port; a `vaf run --web` that hosts
    the server itself holds no such port (its named boundary in docs/platform/TUI.md)."""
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
                 "the terminal app attached to the VAF service (`vaf run`) can, with esc.")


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
    web: bool = typer.Option(False, "--web/--no-web", help="Start Web UI server (default: False)"),
    attach: bool = typer.Option(False, "--attach",
                                help="Use the running VAF service or stop; never run the agent "
                                     "in this terminal"),
    local: bool = typer.Option(False, "--local",
                               help="Run the agent in this terminal, also while the VAF "
                                    "service runs"),
):
    """
    Chat with the running VAF, or start an agent in this terminal when none runs.

    Opens the full-screen terminal app by default. Use --classic for the plain
    prompt, or set the tui_mode config key to "modern" for the previous lane;
    those two, --web and a start without a terminal always run the agent here.

    Examples:
        vaf run                      Chat with the running VAF (full-screen app)
        vaf run --session abc123     Resume session abc123
        vaf run --local              Run the agent in this terminal
        vaf run --classic            Use simple text interface
        vaf run --web                Also start the Web UI (modern lane)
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
    attach, local = attach is True, local is True
    clash = _attach_clash(web=web, classic=classic, local=local) if attach else ""
    if clash:
        UI.error(clash)
        raise typer.Exit(1)

    # Slim-install gate: --web needs the [server] extra. Fail fast and friendly
    # here, before any heavy startup (this also prevents the tray auto-start path).
    if web:
        _require_server_extra()

    # CLI-only: drop the noisy "INFO:httpx:HTTP Request ..." lines from the chat console.
    _quiet_cli_http_logs()

    from vaf.core.config import Config

    # UI mode: --classic and --attach (the app) win, then the tui_mode config key.
    # "app" (default) is the full-screen terminal app; "modern" the previous
    # prompt-toolkit lane; "classic" the plain prompt.
    if classic or attach:
        ui_mode = "classic" if classic else "app"
    else:
        ui_mode = str(Config.get("tui_mode", "app") or "app").strip().lower()
        if ui_mode not in ("app", "modern", "classic"):
            ui_mode = "app"

    # Get theme from config if not specified
    if not theme:
        theme = Config.get("theme", "vaf")

    if web and not classic and ui_mode != "modern":
        # Named boundary: only the modern lane owns the web-server startup
        # wiring (the web-input watcher and the result notifier) - an explicit
        # --web therefore routes there, whatever tui_mode says. The --classic
        # FLAG keeps its long-standing behavior: plain prompt, web flag unused.
        #
        # SAID OUT LOUD, because the switch is otherwise invisible. A user who
        # knows the full-screen app types a flag they have used for months and
        # gets a different interface with no reason given, which reads as the
        # app being broken rather than as a boundary. `--help` says "(modern
        # lane)"; nobody reads help for a flag they already know.
        UI.info("--web runs in the previous prompt interface: the web server, "
                "its input watcher and the result notifier are wired there, "
                "not in the full-screen app.")
        ui_mode = "modern"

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
            _run_app(run_tui, message, theme, session, verbose=verbose, attach=attach,
                     local=local)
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
        _run_modern(message, verbose, theme, session, web_enabled=web)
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
# The first stands at every attached start: one line at 110 columns.
ATTACHED_NOTE = ("Attached to the running VAF: a reply goes on after you quit. `vaf run --local` "
                 "runs the agent here.")
LOCAL_BESIDE_SERVICE_NOTE = ("This terminal runs an agent of its own beside the VAF service. That "
                             "takes extra memory, and with a local model it can load the model "
                             "twice.")
# Behind it, when that is so: not beside the service of another account or data folder.
RUN_USES_SERVICE_NOTE = " `vaf run` uses the service."
VERBOSE_ATTACHED_NOTE = ("-v shows what an agent in this terminal does; use it with --local. "
                         "`vaf top` shows the service's log.")


def _attach_clash(*, web: bool, classic: bool, local: bool) -> str:
    """What `--attach` cannot be combined with, or ""."""
    if local:
        return ("--local and --attach do not go together: --local runs the agent in this "
                "terminal, --attach uses the running VAF service.")
    if web:
        return ("--attach and --web do not go together: --attach uses the VAF service that "
                "already runs, --web starts a server of its own.")
    if classic:
        return ("--attach opens the full-screen app; the plain prompt (--classic) does not "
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


def _run_app(run_tui, message, theme, session, *, verbose: bool, attach: bool,
             local: bool) -> None:
    """The full-screen app, as a client of the running service or with an agent of its own.

    It attaches when a service runs and a person is at the terminal (the door's own rule: a
    script's or a pipe's start stays in this process and never looks for a service). When it
    cannot, the reason goes into the transcript of the in-process app; with `attach` the
    terminal ends instead, with exit 1 and no agent. A person who stopped the start, or whom the
    door refused, gets neither (`AttachFailed`).

    Everything up to the end of the attached app runs under the lane's own signal guard:
    `vaf run`'s SIGINT handler sweeps the session store's empty chats, which are the service's
    while attached (`service_bridge.exit_on_signals`). The in-process app starts after it, with
    `vaf run`'s handler as before."""
    from vaf.cli.cmd.update import update_notice
    from vaf.cli.gate import is_interactive
    from vaf.cli.tui_app.service_bridge import AttachFailed, AttachRefused, exit_on_signals
    chat = {"message": message, "theme": theme, "session_id": session}
    first, update, refused = [], None, None
    if attach or (not local and is_interactive()):
        with exit_on_signals() as guard:
            try:
                service = _service_to_attach_to()
                if service is not None:
                    update = update_notice()
                    run_tui(**chat, attach=True, service=service, new_if_missing=not attach,
                            start_notes=[note for note in (
                                ATTACHED_NOTE, VERBOSE_ATTACHED_NOTE if verbose is True else "",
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
            UI.info(LOCAL_HINT)
            raise typer.Exit(1)
        if refused is not None:
            first = [f"{refused.reason} {LOCAL_INSTEAD}"]
    elif local:
        from vaf.core import instance
        from vaf.network.binding import frontend_port
        service = instance.find_service()
        if service is not None:
            usable = instance.wait_until_serving(service, frontend_port(), wait=False) not in (
                instance.OTHER_ACCOUNT, instance.OTHER_FOLDER)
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


def _declined_queue_task(task):
    """The terminal note for a queued task this lane does not run, or None to run it.

    `vaf run --web` takes the owner's browser chats and the web server's session commands from
    the in-process queue. A task a channel lane queued (a messenger bridge, the mail answering
    lane), and any task a contact sent, is answered on its channel by the queue runner alone:
    it holds the turn to the Front Office tool set, briefs the model on who is writing, pins
    the turn to the contact and delivers the reply. This loop has none of that, so it would
    run the sender's text as the owner's own turn with every tool, and the answer would reach
    the terminal and never the channel. The owner's own messenger tasks are declined too: a
    turn whose answer cannot reach its channel is no answer. The queue is in memory, so a
    declined task is gone; the message itself stays in its chat's history. The note never
    quotes the task's text, chat label, session id or chat name: the text and the label are
    the sender's words, the terminal prints with markup, and a session command of another
    account names that account's chat."""
    source = str(getattr(task, "source", "") or "").strip().lower()
    metadata = getattr(task, "metadata", None) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    from_contact = bool(metadata.get("from_contact"))
    if source in CHANNEL_TASK_SOURCES or from_contact:
        if source == MAIL_CHANNEL:
            where = "mail"
        elif source in CHANNEL_TASK_SOURCES:
            where = channel_label(source)
        else:
            where = "a contact"
        return (f"Not run here: a task from {where}. This terminal does not answer messengers or "
                "mail, and the task is not run later. To answer them, run VAF as a service: "
                "vaf start (or vaf tray).")
    # Everything else runs on this terminal's agent, which is bound to the machine owner
    # (_make_cli_agent) and cannot be bound per task: an account's chat would run with the
    # owner's identity and read the owner's other chats. So only the owner's own tasks run:
    # the local admin's scope. Deliberately not is_admin_identity: a second admin has admin
    # rights but is another person with chats of their own (config.is_local_admin_lane draws
    # the same line). A task with no scope is nobody's and is declined.
    from vaf.core.config import is_local_admin_lane
    from vaf.core.task_queue import SYSTEM_COMMAND_PREFIX, is_system_command, wake_kind
    scope = str(metadata.get("user_scope_id") or "").strip()
    owners = bool(scope) and is_local_admin_lane(scope)
    if is_system_command(task):
        name = str(task.input_text)[len(SYSTEM_COMMAND_PREFIX):].split(":", 1)[0].strip()
        # RELOAD_CONFIG re-reads the global config and moves no session; the web server queues
        # it without a scope. The session commands load, start or rename a chat in THIS
        # terminal, whose agent then runs the next turns in that chat as the owner: another
        # account's chat would be loaded into the owner's conversation. The web server stamps
        # them with the connection's scope (enqueue_system_command).
        if name == "RELOAD_CONFIG" or owners:
            return None
        return ("Not run here: another account opened, started or renamed a chat in its browser. "
                "This terminal follows only its owner's chats.")
    # A turn VAF starts by itself (a fired timer, a background command's or a draft's report)
    # runs in the queue runner bound as one: unattended for a timer, not a person's turn, the
    # report counted as evidence (_task_turn_binding). This loop would run the text as if the
    # owner had typed it, a report's command output included.
    kind = wake_kind(metadata)
    if kind is not None:
        what = {"timer": "a timer", "process": "a background command's report",
                "draft": "a draft's report"}.get(kind, "a turn VAF started by itself")
        return (f"Not run here: {what}. This terminal does not run the turns VAF starts by itself "
                "(timers, background command and draft reports), and this one is not run later. "
                "To have them run, run VAF as a service: vaf start (or vaf tray).")
    if owners:
        return None
    return ("Not run here: a chat from another account. This terminal answers only its owner's "
            "chats, and the task is not run later. To serve every account, run VAF as a "
            "service: vaf start (or vaf tray).")


def _terminal_echo(text) -> str:
    """Queued text as this terminal may print it: Rich markup escaped, so "[/]" or "[link=...]"
    is printed as written instead of raising or styling, and control characters removed
    (`terminal_text`), so no escape sequence the sender wrote reaches the terminal (clearing
    the screen, setting the title, moving the cursor)."""
    from rich.markup import escape
    return escape(terminal_text(text or ""))


def _queue_task_scope(task):
    """The account a queued task's chat is created for: the task's scope, None when it has
    none. `_declined_queue_task` lets only the local admin's own tasks through, so this is
    the owner the queue runner's `new_session_for_task` writes for the same task; naming it
    keeps the chat right if that rule is ever widened, where None would hand another
    account's chat to the machine owner."""
    metadata = getattr(task, "metadata", None) or {}
    if not isinstance(metadata, dict):
        return None
    return str(metadata.get("user_scope_id") or "").strip() or None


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


def _unreadable_chat_reason(exc):
    """Why a chat that exists did not open and what to do, in words the person who wrote
    into it can act on, as ``(reason, next_step)``; the reason is None when the kind of
    failure says nothing more than "cannot be read". Read from the exception's type, never
    its text: the text of an OSError names the chat file's absolute path, and a parser's
    names a character position. The kinds are the session
    load's (`SessionManager.load`): a JSON, text or gzip parse, a stored shape
    `Session.from_dict` cannot read, and `data_files.decrypt_bytes`, which raises a
    ValueError from the cipher's or the key's own error. The cipher cannot tell a damaged
    file from a key that does not open it, so that reason names both."""
    import gzip
    import json
    import zlib
    if isinstance(exc, (json.JSONDecodeError, UnicodeError, EOFError, zlib.error,
                        gzip.BadGzipFile, AttributeError, TypeError, KeyError)):
        return "its file is damaged", _FROM_BACKUP
    if isinstance(exc, OSError):
        # A permission or a lock: the file is likely intact, and a backup would replace it.
        return "its file cannot be opened", "check that its file can be read"
    if isinstance(exc, ValueError) and exc.__cause__ is not None:
        return "its file is damaged, or this machine's key does not open it", _FROM_BACKUP
    return None, _FROM_BACKUP


_FROM_BACKUP = "restore this one from a backup"


def _queued_chat(session_mgr, task):
    """`_open_chat` for a queued browser task, or None when its chat cannot be opened: the
    task is then not run, and the chat is left as it is. The person who wrote is told in the
    browser's chat, and the terminal prints the same line (`narrate_failed_turn`); the
    browser's turn is closed, so the page stops waiting for a reply that will not come. The
    chat's id and the exception go to this terminal only (`UI.echo`, never published).
    Nothing else may be published as a line for the chat right before it: the web interface
    keeps one line per chat in a short window and drops the rest, which would leave the
    browser without the reason."""
    try:
        return _open_chat(session_mgr, task.session_id, _queue_task_scope(task))
    except Exception as exc:
        reason, next_step = _unreadable_chat_reason(exc)
        narrate_failed_turn(task.session_id,
                            "This message was not run: the chat cannot be read"
                            + (f" ({reason})" if reason else "")
                            + f". The chat is left as it is. Open another chat, or "
                              f"{next_step}.")
        # A failure of the terminal's own line stays here (a console that cannot print, an
        # exception whose text cannot be built): raised, it would reach the prompt's handler,
        # which releases the task but gives up the prompt interface for the rest of the
        # session. The browser has its line and the turn's end already.
        try:
            # One sentence: the exception's own text often ends in a period.
            detail = str(exc).strip().rstrip(".")
            UI.echo("System", f"Chat {task.session_id} not opened: {type(exc).__name__}: "
                              f"{detail}.", "dim")
        except Exception:
            pass
        return None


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


def _run_modern(message: str, verbose: bool, theme: str, session_id: str = None, web_enabled: bool = False):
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
    
    # No tray auto-start here, deliberately. This lane hosts the web UI
    # itself (start_background_server below serves the API and the pages), and README
    # names `vaf run --web` as the way to get the dashboard WITHOUT the tray -
    # the dashboard ends with the session. An auto-started tray predates the
    # self-hosting and left a detached background service behind a command
    # that promised the opposite. Anyone who wants the persistent service
    # starts `vaf tray`. When one already runs, this lane starts no backend of
    # its own (the web UI block below asks find_service()): the server's
    # startup runs before uvicorn binds the port, so a second server failed only
    # after it had started a second set of messenger bridges, the mail sync and
    # the schedulers in this process.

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

    
    # Initialize agent
    tui.clear()
    tui.logo()
    tui.event("System", "Initializing VAF...", style="dim")
    
    # Check Config for Web UI preference (defaults to True)
    config_web_enabled = Config.get("web_ui_enabled")
    if config_web_enabled is None:
        config_web_enabled = True
    
    # The --web flag defaults to False (see the run() callback): the Web UI
    # starts only when explicitly requested, and even then the config key
    # web_ui_enabled can still veto it.
    if web_enabled:
        web_enabled = config_web_enabled
        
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
        
        # Register Agent with Web Interface for 2-way control
        try:
            get_web_interface().register_agent(agent)
        except Exception:
            pass
        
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

        # WEB UI STARTUP (Shared Logic)
        # ═══════════════════════════════════════════════════════════════
        if web_enabled:
            try:
                # Lazy: web_server imports fastapi at module level, which slim
                # installs lack. The --web gate in run() already fails friendly
                # there; this import only runs once the extra is present.
                from vaf.harness.web_server import start_background_server
                from vaf.core.instance import find_service

                # 1. Start Python Backend (FastAPI + WebSocket), unless VAF already runs:
                # uvicorn runs the server's startup BEFORE it binds port 8001, so a second
                # server would start a second copy of the messenger bridges, the mail sync
                # and the schedulers in this process and only then fail on the port.
                running_service = find_service()
                if running_service is not None:
                    tui.event("WebUI", f"VAF is already running (pid {running_service.pid}); it serves "
                              "the web UI, messengers and mail. This terminal starts no second server.",
                              style="warning")
                else:
                    # Respect local_network_enabled setting for host binding
                    local_network_enabled = Config.get("local_network_enabled", False)
                    api_host = "0.0.0.0" if local_network_enabled else "127.0.0.1"
                    tui.event("WebUI", f"Starting Backend API (Port 8001, Host: {api_host})...", style="dim")
                    start_background_server(host=api_host, port=8001)

                # 2. The backend serves the web interface itself (vaf/harness/ui_bundle.py),
                # so the dashboard's address is the backend's: this lane's own listener, or the
                # running service's plain local port.
                dashboard_url, dashboard_port = _web_dashboard_address(running_service is not None)
                served = None
                for _ in range(30):  # half a second apart, each probe up to half a second
                    served = _served_scheme(dashboard_port)
                    if served:
                        break
                    time.sleep(0.5)
                if served:
                    dashboard_url = f"{served}://localhost:{dashboard_port}"
                    tui.event("WebUI", f"Dashboard active at {dashboard_url}", style="success")
                    if served == "https":
                        tui.event("WebUI", "The browser warns about the certificate until it "
                                  "trusts VAF's authority (its fingerprint: vaf server ca).",
                                  style="dim")
                else:
                    tui.warning("The dashboard is not answering yet. It may still come up: "
                                f"open {dashboard_url} when it does.")

            except Exception as e:
                tui.error(f"Web UI Startup FAILED: {e}")
                import traceback
                traceback.print_exc()

    except Exception as e:
        tui.error(f"Startup failed: {e}")
        sys.exit(1)
    
    # Welcome
    tui.clear()
    tui.logo()
    tui.newline()

    # (Previous Web UI startup block removed from here)
    # ═══════════════════════════════════════════════════════════════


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

    # Flag used to break from input_box when Web UI sends a message (no wake word)
    wake_word_detected_flag = threading.Event()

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

            # Clear input-break flag from previous iteration (used by Web UI message path)
            wake_word_detected_flag.clear()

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
                    # Check for Web UI Input BEFORE blocking on keyboard
                    # We need a non-blocking check or a patched input_box that accepts external events
                    # Since prompt_toolkit is hard to interrupt, we use a simple polling loop here 
                    # if we are waiting.
                    
                    # BUT prompt_toolkit's session.prompt() is blocking.
                    # We can use the 'wake_word_event' mechanism we already have!
                    # We can set the event when web input arrives.
                    
                    # 1. Check queue immediately
                    from vaf.core.task_queue import TaskQueue, is_system_command
                    tq = TaskQueue()
                    is_web_input = False
                    
                    if tq.get_queue_size() > 0:
                        task = tq.get()
                        # The size check above and the get() below are two separate
                        # lock acquisitions, so the task can be gone by now - taken by
                        # another consumer, or parked because its session is in flight.
                        # Dereferencing the None cost the whole prompt: the AttributeError
                        # lands in the broad handler below, which sets console_broken and
                        # never clears it.
                        if task is None:
                            continue
                        # Taken from here on: whatever raises below (the session load, its
                        # fallback save, the echo) reaches the handler below with the task
                        # marked, and the handler releases it. Every release clears the mark,
                        # so no task is released twice.
                        is_web_input = True
                        # Before the session load: a declined task leaves no session behind.
                        _declined_note = _declined_queue_task(task)
                        if _declined_note:
                            tq.task_done(task=task)
                            is_web_input = False
                            tui.warning(_declined_note)
                            continue
                        # A command first, before anything is loaded for the task: its session
                        # is the shared command id, no chat. Loaded and synced like a chat, it
                        # left this terminal on a chat named `system`, created it when missing,
                        # and the next typed turn was saved there.
                        raw_input = str(task.input_text or "")
                        # Handle System Commands from Web UI
                        if is_system_command(task):
                            try:
                                cmd_parts = str(raw_input).strip().split(":")
                                if len(cmd_parts) < 2:
                                    continue
                                    
                                cmd_type = cmd_parts[1].strip()
                                
                                if cmd_type == "NEW_SESSION":
                                    # The owner's own command (_declined_queue_task): the
                                    # machine owner's chat, as the terminal's own are.
                                    current_session = session_mgr.new(user_scope_id=None)
                                    session_mgr.save(current_session) # Save immediately so ID is valid
                                    # Loaded, never init_chat: the agent must claim the chat whose history it
                                    # holds. A load of the chat it already claims returns early, so a claim
                                    # left on the previous chat ran that chat's next turn (another tab) on
                                    # this one's history.
                                    agent.load_session_context(current_session.id)
                                    tui.event("WebUI", "Started new session", style="success")
                                    continue # Loop back to prompt
                                    
                                elif cmd_type == "LOAD_SESSION":
                                    sid = cmd_parts[2].strip()
                                    try:
                                        current_session = session_mgr.load(sid)
                                        # The agent rebuilds the chat's history from the store, as the runner's
                                        # command does (headless_runner._handle_command).
                                        agent.load_session_context(current_session.id)
                                        tui.event("WebUI", f"Switched to session: {current_session.name}", style="success")
                                    except Exception as e:
                                        tui.error(f"Failed to switch session: {e}")
                                    continue # Loop back to prompt

                                elif cmd_type == "RENAME_SESSION":
                                    # Format: __CMD__:RENAME_SESSION:id:new_name
                                    try:
                                        cmd_parts = str(raw_input).split(":", 3)
                                        sid = cmd_parts[2].strip()
                                        new_name = cmd_parts[3].strip()
                                        if current_session and current_session.id == sid:
                                            current_session.name = new_name
                                            # tui.event("WebUI", f"Session renamed to: {new_name}", style="dim")
                                    except: pass
                                    continue

                                elif cmd_type == "RELOAD_CONFIG":
                                    # Delegate the backend swap to the agent (see the same
                                    # branch in headless_runner): this used to be a hand-rolled
                                    # copy missing the swap lock, the sub-agent pin and embedded
                                    # guards, the embedded-key path, the event-sink reattach,
                                    # stop_server (GGUF stayed in VRAM), the tokenizer reset and
                                    # the model-name refresh. force=True so a pure key change
                                    # is not swallowed by the no-op guard. Broadcast rather
                                    # than one instance: this process is single-agent today,
                                    # but "re-apply to the agent I happen to hold" is the
                                    # assumption that left four of five workers stale in the
                                    # headless pool, and it has no reason to survive here.
                                    try:
                                        tui.event("System", "Config updated from WebUI", style="dim")
                                        from vaf.core.config import Config
                                        from vaf.core.agent import reload_all_api_backends
                                        if hasattr(agent, "config"):
                                            agent.config = Config.load()
                                        if reload_all_api_backends(force=True):
                                            tui.event("System", f"Provider switched to {getattr(agent, 'provider', 'local').upper()}", style="dim")
                                    except Exception:
                                        pass
                                    continue
                                
                                else:
                                    # Consume unknown commands silently
                                    tui.warning(f"Ignored unknown command: {cmd_type}")
                                    continue

                            except Exception as e:
                                tui.error(f"Command processing error: {e}")
                                continue
                            finally:
                                tq.task_done(task=task)
                                is_web_input = False
                        
                        agent.load_session_context(task.session_id)

                        # Sync current_session with task session: a missing chat is created
                        # owned by the task's account; one that cannot be read is left as it
                        # is, the browser is told, and the task is released without a turn.
                        _task_chat = _queued_chat(session_mgr, task)
                        if _task_chat is None:
                            tq.task_done(task=task)
                            is_web_input = False
                            continue
                        current_session = _task_chat

                        # Normal Chat Input
                        user_input = raw_input
                        tui.console.print(f"\n[bold green]Web UI Input:[/bold green] {_terminal_echo(user_input)}")
                    else:
                        # 2. Wait for input with interrupt support
                        # We pass the queue to input_box to poll it internally? 
                        # Or simpler: we rely on the wake_word_flag to break the input loop!
                        
                        # Hack: We use a separate thread to set the wake_word_flag if web input arrives
                        # This breaks the prompt_toolkit loop, we check queue, and process.
                        
                        def web_input_watcher():
                            while True:
                                if tq.get_queue_size() > 0:
                                    wake_word_detected_flag.set() # Force exit from input_box
                                    break
                                time.sleep(0.2)
                                if wake_word_detected_flag.is_set(): # already set elsewhere (the name is historical - web input is the only setter)
                                    break
                        
                        # Start watcher just for this input cycle
                        watcher = threading.Thread(target=web_input_watcher, daemon=True)
                        watcher.start()
                        
                        user_input = tui.input_box(
                            prompt="Message",
                            placeholder="Type your message... (@ for files, / for commands, L + Enter for voice)",
                            check_for_auto_exit=True,  # Enable auto-exit when sub-agent results are ready
                            wake_word_event=wake_word_detected_flag
                        )
                        
                        # If we broke out due to flag, check if it was Web Input
                        if user_input == "__WAKE_WORD_TRIGGERED__":
                            if tq.get_queue_size() > 0:
                                task = tq.get()
                                # Same TOCTOU as the pre-prompt poll above. Here the wake
                                # came from web_input_watcher, which fires purely on queue
                                # depth - so an empty get() is a spurious wake, not speech.
                                # Clear the flag like every other exit of this block and
                                # take the next prompt cycle rather than opening the mic.
                                if task is None:
                                    wake_word_detected_flag.clear()
                                    continue
                                # Taken from here on, as in the poll above.
                                is_web_input = True
                                _declined_note = _declined_queue_task(task)
                                if _declined_note:
                                    tq.task_done(task=task)
                                    is_web_input = False
                                    tui.warning(_declined_note)
                                    wake_word_detected_flag.clear()
                                    continue
                                # A command first, before anything is loaded for the task: its session
                                # is the shared command id, no chat. Loaded and synced like a chat, it
                                # left this terminal on a chat named `system`, created it when missing,
                                # and the next typed turn was saved there.
                                raw_input = str(task.input_text or "")
                                # Handle System Commands (Copy logic from above)
                                if is_system_command(task):
                                    try:
                                        cmd_parts = str(raw_input).strip().split(":")
                                        if len(cmd_parts) < 2:
                                            continue
                                            
                                        cmd_type = cmd_parts[1].strip()
                                        
                                        if cmd_type == "NEW_SESSION":
                                            current_session = session_mgr.new(user_scope_id=None)
                                            session_mgr.save(current_session)
                                            # Loaded, never init_chat, as in the poll above.
                                            agent.load_session_context(current_session.id)
                                            tui.event("WebUI", "Started new session", style="success")
                                            wake_word_detected_flag.clear()
                                            continue
                                            
                                        elif cmd_type == "LOAD_SESSION":
                                            sid = cmd_parts[2].strip()
                                            try:
                                                current_session = session_mgr.load(sid)
                                                agent.load_session_context(current_session.id)
                                                tui.event("WebUI", f"Switched to session: {current_session.name}", style="success")
                                            except Exception as e:
                                                tui.error(f"Failed to switch session: {e}")
                                            wake_word_detected_flag.clear()
                                            continue

                                        elif cmd_type == "RENAME_SESSION":
                                            try:
                                                cmd_parts = str(raw_input).split(":", 3)
                                                sid = cmd_parts[2].strip()
                                                new_name = cmd_parts[3].strip()
                                                if current_session and current_session.id == sid:
                                                    current_session.name = new_name
                                            except: pass
                                            wake_word_detected_flag.clear()
                                            continue
                                        
                                        elif cmd_type == "RELOAD_CONFIG":
                                            # Same delegation as the sibling branch above - one
                                            # command, one implementation, in the agent.
                                            try:
                                                tui.event("System", "Config updated from WebUI", style="dim")
                                                from vaf.core.config import Config
                                                from vaf.core.agent import reload_all_api_backends
                                                if hasattr(agent, "config"):
                                                    agent.config = Config.load()
                                                if reload_all_api_backends(force=True):
                                                    tui.event("System", f"Provider switched to {getattr(agent, 'provider', 'local').upper()}", style="dim")
                                            except Exception:
                                                pass
                                            wake_word_detected_flag.clear()
                                            continue

                                        else:
                                            # Consume unknown commands silently
                                            tui.warning(f"Ignored unknown command: {cmd_type}")
                                            wake_word_detected_flag.clear()
                                            continue

                                    except Exception as e:
                                        tui.error(f"Command processing error: {e}")
                                        wake_word_detected_flag.clear()
                                        continue
                                    finally:
                                        tq.task_done(task=task)
                                        is_web_input = False
                                
                                agent.load_session_context(task.session_id)

                                # Sync current_session with task session, as in the poll above.
                                _task_chat = _queued_chat(session_mgr, task)
                                if _task_chat is None:
                                    tq.task_done(task=task)
                                    is_web_input = False
                                    wake_word_detected_flag.clear()
                                    continue
                                current_session = _task_chat

                                user_input = raw_input
                                tui.console.print(f"\n[bold green]Web UI Input:[/bold green] {_terminal_echo(user_input)}")
                                # Clear flag so we don't trigger voice logic
                                wake_word_detected_flag.clear()
                            # Else it was real voice (handled below)
                
                except Exception as e:
                    # Catch TUI errors (like NoConsoleScreenBufferError) and switch to fallback
                    tui.error(f"Console interaction failed: {e}")
                    tui.warning("Switching to standard input mode (no auto-complete/history)")
                    console_broken = True
                    # What follows is typed, also when the failure came after a queued task
                    # was taken: that task is lost with the failed prompt, and released.
                    if is_web_input:
                        tq.task_done(task=task)
                    is_web_input = False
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

            # Text from the queue is a chat message and nothing else, so it is handled before
            # anything below reads it. The microphone sentinel, the shortcuts, the slash
            # commands and the @file expansion act on the operator's terminal and disk (the
            # sentinel opens the microphone, quit ends this session, settings opens a menu
            # here, /export writes a file, @<path> reads one into the turn), and the text was
            # written in a browser. Typed input keeps all of them. An empty text (a frame that
            # carried only files) is no turn. The task is done when its turn ends, however it
            # ends, so its chat does not read as busy and its next message is not held back.
            if is_web_input:
                try:
                    queued_text = user_input.strip()
                    if queued_text:
                        current_session.add_message("user", queued_text)
                        _process_agent_message(agent, queued_text, tui, current_session)
                finally:
                    tq.task_done(task=task)
                continue

            # Handle Wake Word Trigger (Auto-Exit from Input Box)
            if user_input == "__WAKE_WORD_TRIGGERED__":
                wake_word_detected_flag.clear()
                
                # CRITICAL: Stop TTS before starting STT
                try:
                    from vaf.core.speech import get_speech_manager
                    sm = get_speech_manager()
                    sm.stop()
                except Exception:
                    pass

                # Start listening UI immediately
                captured = tui.listen_overlay()
                if captured:
                    # Spoken at this terminal: a turn of the terminal's chat, like a typed one.
                    terminal_session = _bind_terminal_chat(agent, session_mgr,
                                                           terminal_chat_id, tui)
                    current_session = terminal_session
                    if terminal_session is not None:
                        UI.echo("User (Voice)", captured)
                        _process_agent_message(agent, captured, tui, current_session)
                
                # Loop back immediately to skip normal input prompt logic
                continue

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
            
            # Context Isolation for TUI Input
            # If input was not fetched from TaskQueue (is_web_input=False), it came from TUI manually.
            # Ensure we are in the correct session context.
            if not is_web_input:
                # A queued web task ran on its own chat and left the agent and
                # current_session there: a typed turn returns to the terminal's chat. A
                # chat that cannot be read stops the message below, never the commands.
                terminal_session = _bind_terminal_chat(agent, session_mgr, terminal_chat_id,
                                                       tui)
                # None when it cannot be read: the copy held so far is that chat's stale one
                # (or a browser chat's), and a save of it on quit would overwrite the file.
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
restore         - Restore full context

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
                    # Restore full context from archive
                    if agent.restore_context():
                        tui.success("Full context restored from archive!")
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
• Archives available: {status['archives_available']}

**Commands:**
/restore - Restore full context after compression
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
                    wake_word_detected_flag.clear()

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
        
        result_text = agent.chat_step(user_input, stream_callback=stream_callback,
                                      **_typed_line(user_input, typed))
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
            
            # Notify Web UI about session list update (so the timestamp/preview
            # updates). Through the ONE projection and to ONE account, because
            # this row was hand-built and neither: it shipped id/title/date only,
            # so every browser read messageCount as undefined - which the trash
            # icon takes for "empty chat, delete it without asking" - and a room
            # row arrived without the kind that keeps it out of the session
            # loader. It was also a global broadcast of an unscoped listing, so
            # one account's chat titles reached every connected browser.
            try:
                from vaf.core.config import get_local_admin_scope_id
                from vaf.core.session import SESSION_LIST_LIMIT, session_list_payload
                scope = str((getattr(session, "metadata", None) or {}).get("user_scope_id")
                            or get_local_admin_scope_id() or "")
                get_web_interface().push_update_to_user(scope, {
                    "type": "session_list",
                    "sessions": session_list_payload(
                        mgr.list_ui(limit=SESSION_LIST_LIMIT, user_scope_id=scope)),
                })
            except Exception:
                pass
                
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