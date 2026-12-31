# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf automation`: scheduled automations from the terminal (list, create, run, delete, trash,
restore, start, enable, disable, reload).

The work is the engine's, `vaf.core.automation`: the store, the scheduler and the run. This
module is the CLI around it, like every other command group under `vaf/cli/cmd`. `run` is also
what `AutomationManager.run_task(new_terminal=True)` spawns into a terminal window, so it holds
or closes that window itself (`vaf.cli.autoclose.finish_terminal`). A spawned run must never
wait on a prompt, which is why this module does not import the CLI password gate.
"""
import time
from pathlib import Path
from typing import Optional

import typer

from vaf.core.automation import (
    AutomationClarifier,
    AutomationManager,
    AutomationTask,
    Frequency,
)

automation_app = typer.Typer(help="Manage scheduled automations")

# The CLI's own manager, built on first use. The process-wide scheduler is the engine's
# (`vaf.core.automation.ensure_scheduler_started`).
_manager: Optional[AutomationManager] = None


def get_manager() -> AutomationManager:
    global _manager
    if _manager is None:
        _manager = AutomationManager()
    return _manager


@automation_app.command("list")
def list_automations():
    """List all automation tasks."""
    from vaf.core.terminal_text import TerminalConsole
    from rich.table import Table
    from rich.text import Text
    
    from vaf.core.tool_dispatch import account_directory_once

    console = TerminalConsole()
    manager = get_manager()
    # The sort and every row's next run name the task's account from one directory read.
    with account_directory_once():
        tasks = manager.list()

        if not tasks:
            console.print("[yellow]No automations configured.[/yellow]")
            console.print("\n[dim]Create one with: vaf automation create[/dim]")
            return

        table = Table(title="⚡ Scheduled Automations", show_header=True)
        table.add_column("ID", style="cyan")
        table.add_column("Name")
        table.add_column("Frequency")
        table.add_column("Time")
        table.add_column("Next Run")
        table.add_column("Status")

        for task in tasks:
            status = "[green]●[/green] Active" if task.enabled else "[red]○[/red] Disabled"
            next_run = task.next_run_label

            table.add_row(
                task.id,
                Text(task.name[:20]),
                task.frequency,
                task.time or task.schedule_label,
                next_run,
                status
            )

    console.print(table)
    for task in tasks:
        if task.off_reason:
            console.print(f"{task.id}: {task.off_reason}", style="yellow", markup=False)


@automation_app.command("create")
def create_automation(
    name: str = typer.Option(..., "--name", "-n", prompt="Task name"),
    prompt: str = typer.Option(..., "--prompt", "-p", prompt="What should VAF do?"),
    frequency: str = typer.Option("daily", "--frequency", "-f", help="daily, weekly, hourly, monthly"),
    time: str = typer.Option("06:00", "--time", "-t", help="Execution time (HH:MM)"),
    output: str = typer.Option(None, "--output", "-o", help="Output directory"),
    on_room: str = typer.Option("", "--on-room", help="Run when something happens in this agent room (its id) instead of by the clock"),
    on_match: str = typer.Option("", "--on-match", help="With --on-room: only a message containing this text"),
    on_reaction: str = typer.Option("", "--on-reaction", help="With --on-room: a reaction instead of a message; an emoji, or 'any'"),
    on_from: str = typer.Option("", "--on-from", help="With --on-room: only frames from this peer handle"),
    on_frame: str = typer.Option("", "--on-frame", help="With --on-reaction: only a reaction on this message id"),
):
    """Create a new automation task."""
    from vaf.core.terminal_text import TerminalConsole
    
    console = TerminalConsole()
    manager = get_manager()
    
    # Extract and clarify parameters
    clarifier = AutomationClarifier()
    task_type = clarifier.detect_task_type(prompt)
    params = clarifier.extract_params(prompt)
    
    if task_type:
        missing = clarifier.get_missing_params(task_type, params)
        if missing:
            console.print(f"\n[yellow]{clarifier.build_clarification_prompt(task_type, missing)}[/yellow]\n")
            
            for param in missing:
                question = clarifier.QUESTIONS.get(param, f"Value for {param}?")
                value = typer.prompt(question)
                params[param] = value
    
    # An event trigger replaces the clock: no time, no clock job, due when the room says so.
    trigger = None
    if on_room:
        from vaf.core.automation_triggers import read_trigger
        trigger = read_trigger({"kind": "room_reaction" if on_reaction else "room_message",
                                "room_id": on_room, "match": on_match,
                                "emoji": "" if on_reaction.strip().lower() in ("any", "*") else on_reaction,
                                "from": on_from, "on_frame": on_frame})
        if trigger is None:
            console.print("[red]--on-room needs a room id that could be one (letters, digits, - _ .)[/red]")
            raise typer.Exit(1)
        frequency, time = Frequency.ON_EVENT.value, ""

    # Create task
    task = AutomationTask(
        name=name,
        prompt=prompt,
        frequency=frequency,
        time=time,
        output_path=output or str(Path.home() / "Desktop"),
        parameters=params,
        trigger=trigger,
    )
    
    task = manager.create(task)
    
    console.print(f"\n[green]✓ Automation created![/green]")
    console.print(f"  [dim]ID:[/dim] {task.id}")
    console.print(f"  [dim]When:[/dim] {task.schedule_label}")
    console.print(f"  [dim]Next run:[/dim] {task.next_run_label}")
    console.print(f"\n[dim]Start scheduler with: vaf automation start[/dim]")


@automation_app.command("run")
def run_automation(
    task_id: str = typer.Argument(..., help="Task ID to run")
):
    """Manually run an automation task."""
    from vaf.core.terminal_text import TerminalConsole, escape_markup
    
    console = TerminalConsole()
    manager = get_manager()
    
    # This command is ALSO what run_task spawns into a terminal window (new_terminal=True
    # builds "vaf automation run <id>"). That window used to be held open by the `; exec bash`
    # tail the Linux spawn appended; now that the tail is gone, the child owns its own window
    # and must say so explicitly, or a manual automation run would flash past unreadably.
    from vaf.cli.autoclose import finish_terminal

    task = manager.get(task_id)
    if not task:
        console.print(f"[red]Task not found: {task_id}[/red]")
        finish_terminal(success=False)

    console.print(f"\n[cyan]⚡ Running: {escape_markup(task.name)}[/cyan]\n")

    def print_output(text):
        # The run's output is the model's text: printed as written, never as markup.
        console.print(text, end="", markup=False, emoji=False)

    # The run's own verdict (`RunOutcome`): a run that failed or ran out of time holds the
    # window and exits 1 like a crash does, and so does a run that ended without one (skipped,
    # locked, its account's access taken away).
    outcomes = []
    ok = True
    try:
        # Don't open ANOTHER terminal - we may already be running inside one.
        returned = manager.run_task(task, callback=print_output, new_terminal=False,
                                    on_outcome=outcomes.append)
    except Exception as exc:
        ok = False
        console.print(f"\n[red]Automation failed: {escape_markup(exc)}[/red]")
    # Access taken away after the outcome was decided: the run delivered nothing and answered
    # with its revoked note, so a completed outcome does not make it a success.
    from vaf.core.revocation import is_revoked
    revoked = ok and is_revoked(getattr(task, "user_scope_id", None))
    completed = ok and not revoked and bool(outcomes) and outcomes[0].completed
    if ok and not completed:
        # The window is held with "the output above is the log", so the reason must be in
        # it: the outcome's text (a failure, the timeout note), or what run_task answered for
        # a run that never started or delivered nothing (skipped, locked, already run, its
        # account's access taken away). The stream printed above may hold none of it. Plain
        # text, never markup.
        reason = outcomes[0].text if (outcomes and not revoked) else str(returned or "")
        console.print("\n")
        console.print(reason, style="red", markup=False, emoji=False)
    console.print("\n")
    finish_terminal(success=completed)


@automation_app.command("delete")
def delete_automation(
    task_id: str = typer.Argument(..., help="Task ID to delete"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation")
):
    """Delete an automation task (it goes to the trash)."""
    from vaf.core.terminal_text import TerminalConsole, escape_markup
    
    console = TerminalConsole()
    manager = get_manager()
    
    task = manager.get(task_id)
    if not task:
        console.print(f"[red]Task not found: {task_id}[/red]")
        raise typer.Exit(1)
    
    if not force:
        confirm = typer.confirm(f"Delete automation '{task.name}'?")
        if not confirm:
            console.print("[yellow]Cancelled.[/yellow]")
            return
    
    if not manager.delete(task_id):
        console.print(f"[red]Not deleted: {escape_markup(task.name)}. Its file is in use, cannot "
                      f"be moved, or is gone already.[/red]")
        raise typer.Exit(1)
    console.print(f"[green]✓ Deleted: {escape_markup(task.name)}[/green]")
    console.print(f"[dim]It is in the trash. Bring it back with: vaf automation restore "
                  f"{escape_markup(task.id)}[/dim]")


@automation_app.command("trash")
def list_trash():
    """List the deleted automations that can be restored."""
    from vaf.core.terminal_text import TerminalConsole
    from rich.table import Table
    from rich.text import Text

    console = TerminalConsole()
    tasks = get_manager().list_trash()
    if not tasks:
        console.print("[yellow]The trash is empty.[/yellow]")
        return

    table = Table(title="Deleted Automations", show_header=True)
    for heading in ("ID", "Name", "When", "After restore"):
        table.add_column(heading)
    for task in tasks:
        # The names come from files a person or a model wrote: text, never markup.
        table.add_row(Text(task.id), Text(task.name[:40]), Text(task.schedule_label),
                      "on" if task.enabled else "off")
    console.print(table)
    console.print("[dim]Bring one back with: vaf automation restore <id>[/dim]")


@automation_app.command("restore")
def restore_automation(task_id: str = typer.Argument(..., help="Task ID to restore")):
    """Bring a deleted automation back from the trash."""
    from vaf.core.automation import _once_already_ran
    from vaf.core.terminal_text import TerminalConsole, escape_markup

    console = TerminalConsole()
    manager = get_manager()
    trashed = next((t for t in manager.list_trash() if t.id == task_id), None)
    if trashed is None:
        console.print(f"[red]Not in the trash: {escape_markup(task_id)}[/red]")
        console.print("[dim]See what is there with: vaf automation trash[/dim]")
        raise typer.Exit(1)
    if _once_already_ran(trashed):
        console.print(f"[red]Not restored: {escape_markup(trashed.name)} is a one-time automation "
                      f"that has already run. Create it again to run it once more.[/red]")
        raise typer.Exit(1)
    if not manager.restore_from_trash(task_id):
        reason = ("an automation with this ID exists" if manager.get(task_id)
                  else "its file could not be moved")
        console.print(f"[red]Not restored: {reason}.[/red]")
        raise typer.Exit(1)
    task = manager.get(task_id)
    console.print(f"[green]✓ Restored: {escape_markup(task.name)}[/green]")
    if task.enabled:
        console.print(f"It is switched on. Next run: {escape_markup(task.next_run_label)}")
    elif task.off_reason:
        console.print(f"It is {task.off_reason}.", markup=False)
    else:
        console.print(f"It is still switched off. Switch it on with: vaf automation enable "
                      f"{escape_markup(task.id)}")


@automation_app.command("start")
def start_scheduler():
    """Start the automation scheduler daemon."""
    from vaf.core.terminal_text import TerminalConsole, escape_markup

    console = TerminalConsole()
    
    manager = get_manager()
    tasks = manager.list(enabled_only=True)
    
    if not tasks:
        console.print("[yellow]No enabled automations to run.[/yellow]")
        return
    
    console.print(f"\n[cyan]⚡ Starting VAF Automation Scheduler[/cyan]")
    console.print(f"[dim]Running {len(tasks)} task(s). Press Ctrl+C to stop.[/dim]\n")
    
    for task in tasks:
        console.print(f"  • {escape_markup(task.name)} @ {task.time} ({task.frequency})")
    
    console.print()
    
    manager.start_scheduler()
    
    try:
        # Keep running with status updates
        while True:
            time.sleep(60)
            # Could add live status display here
    except KeyboardInterrupt:
        manager.stop_scheduler()
        console.print("\n[yellow]Scheduler stopped.[/yellow]")


@automation_app.command("enable")
def enable_automation(task_id: str = typer.Argument(..., help="Task ID")):
    """Enable an automation task."""
    manager = get_manager()
    task = manager.update(task_id, enabled=True)
    if task:
        print(f"✓ Enabled: {task.name}")
    else:
        print(f"Task not found: {task_id}")


@automation_app.command("disable")
def disable_automation(task_id: str = typer.Argument(..., help="Task ID")):
    """Disable an automation task."""
    manager = get_manager()
    task = manager.update(task_id, enabled=False)
    if task:
        print(f"✓ Disabled: {task.name}")
    else:
        print(f"Task not found: {task_id}")


@automation_app.command("reload")
def reload_automations():
    """Reload all automations from disk (useful after manual file edits)."""
    from vaf.core.terminal_text import TerminalConsole
    
    console = TerminalConsole()
    manager = get_manager()
    
    console.print("[cyan]Reloading automations...[/cyan]")
    manager.reload_tasks()
    
    tasks = manager.list()
    console.print(f"[green]✓ Reloaded {len(tasks)} automation(s)[/green]")
    
    # next_run is now calculated dynamically, so no corrections needed
