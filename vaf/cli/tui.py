# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF TUI - Modern Terminal User Interface
Beautiful input box, panels, and interactive elements
"""
import os
import sys
import time
import threading
from contextvars import ContextVar
from rich.console import Group
from rich.panel import Panel
from rich.text import Text
from rich.align import Align
from rich.live import Live
from rich.layout import Layout
from rich.style import Style
from rich.box import ROUNDED, HEAVY, DOUBLE, MINIMAL
from rich.markdown import Markdown
from rich.syntax import Syntax
from rich.table import Table
from prompt_toolkit import PromptSession
from prompt_toolkit.history import FileHistory
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion, PathCompleter, WordCompleter, merge_completers
from prompt_toolkit.styles import Style as PTStyle
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.formatted_text import HTML, FormattedText
from prompt_toolkit.layout import Layout as PTLayout, HSplit, Window, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.input import create_input
from prompt_toolkit.output import create_output
from pathlib import Path

from vaf.cli.autosuggest import create_autosuggest, CombinedAutoSuggest
from typing import Optional, Callable
from datetime import datetime

from vaf.cli.themes import ThemeManager
from vaf.core.terminal_text import TerminalConsole, escape_markup
from vaf.core.narration import Narration
from vaf import terminal_text

# ═══════════════════════════════════════════════════════════════════════════════
# BOX STYLES (using built-in Rich boxes)
# ═══════════════════════════════════════════════════════════════════════════════

# Use built-in boxes from Rich
MODERN_BOX = ROUNDED  # Nice rounded corners
INPUT_BOX = ROUNDED   # For input fields

# ═══════════════════════════════════════════════════════════════════════════════
# LOGO ART (single source; color/markup is applied at the call site)
# ═══════════════════════════════════════════════════════════════════════════════

VAF_LOGO_ART = r"""
O))         O))       O))))))))
 O))       O))))      O))
  O))     O))  O))    O))
   O))   O))    O))   O))))))
    O)) O)) )))) O))  O))
     O))))        O)) O))
      O))          O))O))
""".strip("\n")

VAF_LOGO_SUBTITLE = "文 Veyllo Agentic Framework"

# The Veyllo mark as terminal art, converted from the logo. It is a line
# drawing: the characters trace the mark's edges and the interior stays open,
# so it reads as a drawing rather than as a slab, and it carries no block
# glyphs at all - which is also why no exporter has to guess how to tile it.
# Consumers: the TUI start banner and the `vaf top` header.
VEYLLO_MARK_ART = (
    "          @@@g",
    " __________@@@i___ _____",
    "@@@@@@@@@@W@@g@@@@R@@@@@@",
    ' """8@@@""""""""T@@@D""\'',
    "     B@@,       @W@@",
    "     '@@@,     g@@@",
    "      '@@@B  _@B@W",
    "        tB@RW@B@F",
    "         ]@@@@@L",
    "     _a@@@@@M@@@@@b__",
    '_@@@@@@@P"     <B@@WW@@@,',
    "'@@QB+             %Mg@B",
)

# ═══════════════════════════════════════════════════════════════════════════════
# TUI CLASS
# ═══════════════════════════════════════════════════════════════════════════════

class TUI:
    """Modern Terminal User Interface for VAF."""
    
    def __init__(self, theme: str = None):
        self.theme_name = theme or ThemeManager.current()
        self.theme = ThemeManager.get_theme(self.theme_name)
        self.console = TerminalConsole(
            force_terminal=True,
            color_system="truecolor"
        )
        self._setup_history()
        self._setup_autosuggest()
    
    def _setup_history(self):
        """Setup command history: the one file both terminal lanes share (vaf/cli/history.py,
        which also removes a credential the owner handed over in a chat from it)."""
        from vaf.cli.history import history_file
        self.history_file = history_file()
        self.history_file.parent.mkdir(exist_ok=True)
    
    def _setup_autosuggest(self):
        """Setup smart autosuggest."""
        history_dir = Path.home() / ".vaf"
        self.autosuggest = create_autosuggest(history_dir / "autosuggest.json")
    
    @property
    def primary(self) -> str:
        return self.theme["primary"]
    
    @property
    def secondary(self) -> str:
        return self.theme["secondary"]
    
    @property
    def accent(self) -> str:
        return self.theme["accent"]
    
    @property
    def text_color(self) -> str:
        return self.theme["text"]
    
    @property
    def muted(self) -> str:
        return self.theme["text_muted"]
    
    @property
    def border_color(self) -> str:
        return self.theme["border"]
    
    @property
    def bg(self) -> str:
        return self.theme["background"]
    
    # ═══════════════════════════════════════════════════════════════════════════
    # LOGO & BRANDING
    # ═══════════════════════════════════════════════════════════════════════════
    
    def logo(self, subtitle: str = None):
        """Display the VAF logo."""
        logo_art = f"""
[{self.primary}]
O))         O))       O))))))))
 O))       O))))      O))      
  O))     O))  O))    O))      
   O))   O))    O))   O))))))  
    O)) O)) )))) O))  O))      
     O))))        O)) O))       
      O))          O))O))      (OO ) 
[/{self.primary}][{self.muted}]文 Veyllo Agentic Framework [/{self.muted}]"""
        
        self.console.print(Align.center(logo_art.strip()))
        
        if subtitle:
            self.console.print(Align.center(f"[{self.muted}]{subtitle}[/{self.muted}]"))
        
        self.console.print()
        # Show shortcuts bar
        shortcuts = f"[{self.muted}][bold]S[/bold] Settings  [bold]C[/bold] Model  [bold]T[/bold] Theme  [bold]H[/bold] History  [bold]?[/bold] Help  [bold]/exit[/bold] Quit[/{self.muted}]"
        self.console.print(shortcuts, justify="center")
        self.console.print()
    
    def logo_minimal(self):
        """Show small VAF logo."""
        shortcuts = f"[{self.muted}][bold]S[/bold] Settings  [bold]C[/bold] Model  [bold]L[/bold] Voice  [bold]T[/bold] Theme  [bold]H[/bold] History  [bold]?[/bold] Help  [bold]/exit[/bold] Quit[/{self.muted}]"
        self.console.print(f"[{self.primary} bold]文 VAF[/{self.primary} bold] [{self.muted}]• Veyllo Agentic Framework[/{self.muted}]")
        self.console.print(shortcuts)
        self.console.print()
    
    # ═══════════════════════════════════════════════════════════════════════════
    # INPUT BOX
    # ═══════════════════════════════════════════════════════════════════════════
    
    def input_box(
        self, 
        prompt: str = "Message", 
        placeholder: str = "Type your message... (@ for files, / for commands, L + Enter for voice)",
        multiline: bool = False,
        check_for_auto_exit: bool = False,
        wake_word_event: Optional[threading.Event] = None
    ) -> Optional[str]:
        """
        Modern input box with styling.
        Returns user input or None if cancelled.
        If check_for_auto_exit is True, will automatically exit when sub-agent results are ready.
        """
        # Build completer with cross-platform path support
        class VAFCompleter(Completer):
            """A thin adapter over the shared completion core.

            Everything this used to do by hand - the quick-path table, the `@`
            split, folder/file markers with sizes, the `/command` matching - now
            lives in `vaf/cli/completion.py`, so the full-screen lane offers the
            same candidates and the command half can only suggest words that
            actually route.
            """

            def __init__(self, tui):
                pass

            def get_completions(self, document, complete_event):
                from vaf.cli.completion import complete as _complete
                for cand in _complete(document.text_before_cursor):
                    yield Completion(
                        cand.insert,
                        start_position=-cand.replace,
                        display=cand.label,
                        display_meta=cand.meta,
                    )

        # Custom key bindings
        kb = KeyBindings()
        
        @kb.add(Keys.Tab)
        def _(event):
            b = event.current_buffer
            # First try to accept auto-suggestion
            if b.suggestion:
                b.insert_text(b.suggestion.text)
            # Then try completion menu
            elif b.complete_state:
                b.complete_next()
            else:
                b.start_completion(select_first=False)
        
        @kb.add(Keys.Right)
        def _(event):
            b = event.current_buffer
            # Accept suggestion with right arrow at end of line
            if b.suggestion and b.cursor_position == len(b.text):
                b.insert_text(b.suggestion.text)
            else:
                # Normal right arrow behavior
                b.cursor_right()
        
        @kb.add(Keys.Escape)
        def _(event):
            event.app.exit(result=None)
        
        if multiline:
            @kb.add(Keys.ControlJ)  # Ctrl+Enter to submit in multiline
            def _(event):
                event.current_buffer.validate_and_handle()
        
        # Prompt toolkit style matching theme (no background for toolbar!)
        pt_style = PTStyle.from_dict({
            'prompt': self.primary,
            'bottom-toolbar': f'noinherit {self.muted}',  # No background, just dim text
        })
        
        # Sub-agent status function (for display above input)
        def _get_subagent_status():
            """Returns current sub-agent status string."""
            try:
                from vaf.core.subagent_ipc import get_ipc, get_current_session_id
                from datetime import datetime
                
                ipc = get_ipc()
                current_session = get_current_session_id()
                active = ipc.get_active_tasks(session_id=current_session) if current_session else []
                paused = ipc.get_all_paused_workflows()
                
                if not active and not paused:
                    return ""  # No status when nothing running
                
                # Format status parts
                parts = []
                for task in active:
                    start = datetime.fromisoformat(task.created_at)
                    secs = int((datetime.now() - start).total_seconds())
                    if secs < 60:
                        time_str = f"{secs}s"
                    else:
                        time_str = f"{secs // 60}m {secs % 60}s"
                    
                    # Check if this is a workflow (agent_type starts with "workflow:")
                    if task.agent_type.startswith("workflow:"):
                        workflow_name = task.agent_type.split(":", 1)[1]
                        parts.append(f"[>>] Workflow:{workflow_name} [{task.task_id[:8]}] {time_str}")
                    else:
                        parts.append(f"[>] {task.agent_type} [{task.task_id[:8]}] {time_str}")
                
                for wf in paused:
                    start = datetime.fromisoformat(wf.created_at)
                    secs = int((datetime.now() - start).total_seconds())
                    if secs < 60:
                        time_str = f"{secs}s"
                    else:
                        time_str = f"{secs // 60}m {secs % 60}s"
                    parts.append(f"[||] {wf.workflow_name} [{wf.waiting_for_task_id[:8]}] {time_str}")
                
                # Limit display to prevent overflow (show max 3, then "+N more")
                if len(parts) > 3:
                    shown = parts[:3]
                    remaining = len(parts) - 3
                    shown.append(f"+{remaining} more")
                    return " | ".join(shown)
                
                return " | ".join(parts)
            except Exception:
                return ""
        
        # Live toolbar function for prompt_toolkit (returns FormattedText)
        def _get_live_toolbar():
            """Returns status for live display - called every refresh_interval."""
            status = _get_subagent_status()
            
            # Clean up ANSI codes from status (rich might inject them)
            # prompt_toolkit doesn't support raw ANSI in FormattedText easily
            import re
            status = re.sub(r'\x1b\[[0-9;]*m', '', status)
            # Then every other control character: the status carries workflow and task names,
            # and prompt_toolkit replaces ESC with "?" but writes a C1 byte as it is.
            status = terminal_text(status)
            
            # CRITICAL: Check for pending sub-agent results while waiting for input
            # If results are ready, auto-exit the prompt to process them
            if check_for_auto_exit:
                try:
                    from vaf.core.subagent_ipc import get_ipc, get_current_session_id
                    ipc = get_ipc()
                    curr_sess = get_current_session_id()
                    if curr_sess:
                        res = ipc.get_pending_results(session_id=curr_sess)
                        if res:
                            # Results ready! Exit the prompt automatically
                            try:
                                # Method 1: Try to get app from prompt_toolkit
                                from prompt_toolkit import get_app
                                app = get_app()
                                if app and app.is_running:
                                    app.exit(result="__AUTO_EXIT_FOR_SUBAGENT__")
                                    return FormattedText([('class:status-bar', '✓ Processing results...')])
                            except Exception as e:
                                # Method 2: If that fails, use the stored session reference
                                if hasattr(self, '_current_session') and self._current_session:
                                    try:
                                        app = self._current_session.app
                                        if app and app.is_running:
                                            app.exit(result="__AUTO_EXIT_FOR_SUBAGENT__")
                                            return FormattedText([('class:status-bar', '✓ Processing results...')])
                                    except:
                                        pass
                except Exception as e:
                    pass
            
            # Check for Wake Word Trigger
            if wake_word_event and wake_word_event.is_set():
                try:
                    from prompt_toolkit import get_app
                    app = get_app()
                    if app and app.is_running:
                        app.exit(result="__WAKE_WORD_TRIGGERED__")
                        return FormattedText([('class:status-bar', '🎤 Wake Word Detected!')])
                except:
                    pass

            if status:
                return FormattedText([('class:status-bar', status)])
            return FormattedText([])  # Empty when no status
        
        # Create session with smart autosuggest
        try:
            # Update style to include status bar styling (no background for rprompt)
            pt_style = PTStyle.from_dict({
                'prompt': self.primary,
                'status-bar': f'{self.muted}',  # Dim text for status
            })
            
            # Create fresh input/output to avoid "No Windows console found" errors
            # This forces prompt_toolkit to re-acquire handles, essential after
            # external libraries (like inquirer) might have messed with them.
            pt_input = create_input()
            pt_output = create_output()

            session = PromptSession(
                input=pt_input,
                output=pt_output,
                history=FileHistory(str(self.history_file)),
                auto_suggest=self.autosuggest,  # Smart inline suggestions
                completer=VAFCompleter(self),
                style=pt_style,
                key_bindings=kb,
                complete_while_typing=True,
                multiline=multiline,
            )            
            # Print the input box header
            self._print_input_header(prompt)
            
            # Background thread for auto-exit when sub-agent results are ready
            exit_flag = threading.Event()
            
            def auto_exit_monitor():
                """Monitor for sub-agent results and trigger auto-exit."""
                while not exit_flag.is_set():
                    # 1. Check Sub-Agent Results
                    if check_for_auto_exit:
                        try:
                            from vaf.core.subagent_ipc import get_ipc, get_current_session_id
                            ipc = get_ipc()
                            curr_sess = get_current_session_id()
                            if curr_sess:
                                res = ipc.get_pending_results(session_id=curr_sess)
                                if res:
                                    # Results ready! Exit the prompt
                                    import time
                                    time.sleep(0.1)  # Small delay to ensure app is fully initialized
                                    try:
                                        from prompt_toolkit import get_app
                                        app = get_app()
                                        if app and app.is_running:
                                            app.exit(result="__AUTO_EXIT_FOR_SUBAGENT__")
                                            return
                                    except:
                                        pass
                        except:
                            pass
                    
                    # 2. Check Wake Word (CRITICAL - must work reliably)
                    if wake_word_event and wake_word_event.is_set():
                        try:
                            from prompt_toolkit.application import get_app
                            app = get_app()
                            if app and app.is_running:
                                # CRITICAL FIX: Use thread-safe exit call!
                                # app.exit() is NOT thread-safe. We must schedule it on the loop.
                                if app.loop:
                                    app.loop.call_soon_threadsafe(
                                        lambda: app.exit(result="__WAKE_WORD_TRIGGERED__")
                                    )
                                else:
                                    # Fallback (risky but better than nothing)
                                    app.exit(result="__WAKE_WORD_TRIGGERED__")
                                return
                        except Exception:
                            pass

                    exit_flag.wait(0.1)  # Check every 0.1 seconds
            
            # Start monitoring thread
            monitor_thread = threading.Thread(target=auto_exit_monitor, daemon=True)
            monitor_thread.start()
            
            # Store session reference for auto-exit functionality
            self._current_session = session
            
            # Get input with LIVE status on the RIGHT side (updates every second)
            try:
                from prompt_toolkit.patch_stdout import patch_stdout
                with patch_stdout():
                    result = session.prompt(
                        HTML(f'<style fg="{self.primary}">&gt;</style> '),
                        placeholder=HTML(f'<style fg="{self.muted}">{placeholder}</style>'),
                        rprompt=_get_live_toolbar,  # Live status on right side of input
                        refresh_interval=0.5,  # Refresh faster for responsiveness
                        mouse_support=False  # Explicitly disable mouse to avoid escape code leaks
                    )
            except Exception as e:
                # Fallback for environments without proper console support (e.g. IDEs, pipes)
                if "No Windows console found" in str(e) or "Inappropriate ioctl" in str(e):
                    self.console.print(f"[{self.muted}]Console not fully supported, falling back to standard input...[/{self.muted}]")
                    print(f"> {prompt}: ", end="", flush=True)
                    result = input()
                else:
                    raise e
            finally:
                # Stop monitoring thread
                exit_flag.set()
                monitor_thread.join(timeout=1.0)
                self._current_session = None
            
            # Check if auto-exit was triggered
            if result == "__AUTO_EXIT_FOR_SUBAGENT__":
                return ""  # Return empty string to signal auto-exit
            elif result == "__WAKE_WORD_TRIGGERED__":
                return "__WAKE_WORD_TRIGGERED__"
            
            # Learn from user input for better future suggestions
            if result:
                self.autosuggest.add_to_history(result)
            
            return result
            
        except KeyboardInterrupt:
            return None
        except EOFError:
            return None
    
    def _print_subagent_status(self):
        """Print sub-agent status as simple text (no background) above the prompt."""
        try:
            from vaf.core.subagent_ipc import get_ipc, get_current_session_id
            from datetime import datetime
            
            ipc = get_ipc()
            current_session = get_current_session_id()
            active = ipc.get_active_tasks(session_id=current_session) if current_session else []
            paused = ipc.get_all_paused_workflows()
            
            if not active and not paused:
                return  # Nothing to show
            
            # Format status parts
            parts = []
            for task in active:
                start = datetime.fromisoformat(task.created_at)
                secs = int((datetime.now() - start).total_seconds())
                if secs < 60:
                    time_str = f"{secs}s"
                else:
                    time_str = f"{secs // 60}m {secs % 60}s"
                
                # Check if this is a workflow (agent_type starts with "workflow:")
                if task.agent_type.startswith("workflow:"):
                    workflow_name = task.agent_type.split(":", 1)[1]
                    parts.append(f"[cyan][>>][/cyan] Workflow:{workflow_name} [{task.task_id[:8]}] {time_str}")
                else:
                    parts.append(f"[cyan][>][/cyan] {task.agent_type} [{task.task_id[:8]}] {time_str}")
            
            for wf in paused:
                start = datetime.fromisoformat(wf.created_at)
                secs = int((datetime.now() - start).total_seconds())
                if secs < 60:
                    time_str = f"{secs}s"
                else:
                    time_str = f"{secs // 60}m {secs % 60}s"
                parts.append(f"[yellow][||][/yellow] {wf.workflow_name} [{wf.waiting_for_task_id}] {time_str}")
            
            # Print as simple dim text
            status_line = " | ".join(parts)
            self.console.print(f"[dim]{status_line}[/dim]")
            
        except Exception:
            pass  # Silent fail
    
    def _print_input_header(self, prompt: str):
        """Print the input box header."""
        # Top border with prompt label
        width = self.console.width - 4
        label = f" {prompt} "
        
        # Calculate border parts
        label_len = len(label)
        left_border = "─" * 2
        right_border = "─" * (width - label_len - 4)
        
        header = f"╭{left_border}[{self.primary}]{label}[/{self.primary}]{right_border}╮"
        self.console.print(header, style=self.border_color)
    
    def input_simple(self, prompt: str = "vaf> ") -> Optional[str]:
        """Simple inline input without box."""
        try:
            session = PromptSession(
                history=FileHistory(str(self.history_file)),
                auto_suggest=self.autosuggest,  # Smart inline suggestions
            )
            result = session.prompt(HTML(f'<style fg="{self.primary}">{prompt}</style>'))
            if result:
                self.autosuggest.add_to_history(result)
            return result
        except (KeyboardInterrupt, EOFError):
            return None
    
    def listen_overlay(self) -> Optional[str]:
        """
        Activates listening mode UI and captures speech.
        Returns transcribed text or None.
        """
        try:
            from vaf.core.speech import get_speech_manager, stt_locale
            sm = get_speech_manager()
            
            if not sm.is_stt_enabled():
                self.warning("Speech Input is disabled. Enable in Settings (vaf settings).")
                return None
            
            # CRITICAL: Stop TTS before starting STT to prevent interference
            # If agent is speaking, we need to stop it so the microphone doesn't pick it up
            sm.stop()
                
            # Visual feedback
            self.console.print()
            self.console.rule("[bold red]● Recording[/bold red]", style="red")
            self.console.print(Align.center("[dim]Speak now... (Silence to finish)[/dim]"))
            
            # Capture; the capture paints nothing, this terminal paints its meter.
            locale = stt_locale()
            text = sm.listen(prompt="Listening...", timeout=5, lang=locale,
                             on_state=listen_meter(locale))
            
            # Clear UI artifacts (optional, or just show result)
            if text:
                self.console.print(Align.center(f"[green]✓ Heard:[/green] \"{text}\""))
                self.console.print()
                return text
            else:
                self.console.print(Align.center("[yellow]✗ No speech detected[/yellow]"))
                self.console.print()
                return None
                
        except ImportError:
            self.error("Speech module not available.")
            return None
        except Exception as e:
            self.error(f"Speech error: {e}")
            return None

    # ═══════════════════════════════════════════════════════════════════════════
    # PANELS & BOXES
    # ═══════════════════════════════════════════════════════════════════════════
    
    def panel(
        self, 
        content: str, 
        title: str = None, 
        style: str = "primary",
        expand: bool = True
    ):
        """Display content in a styled panel."""
        color = getattr(self, style, self.primary)
        
        panel = Panel(
            content,
            title=f"[bold]{title}[/bold]" if title else None,
            title_align="left",
            border_style=color,
            box=ROUNDED,
            expand=expand,
            padding=(0, 1),
        )
        self.console.print(panel)
    
    def message_box(
        self,
        content: str,
        role: str = "assistant",
        timestamp: datetime = None,
        title: str = None
    ):
        """Display a chat message in a styled box."""
        if role == "user":
            color = self.accent
            icon = "👤"
            default_title = "You"
        elif role == "assistant":
            color = self.primary
            icon = "🤖"
            default_title = "VAF"
        elif role == "system":
            color = self.muted
            icon = "⚙️"
            default_title = "System"
        else:
            color = self.secondary
            icon = "💬"
            default_title = role.title()
        
        # Use provided title or default
        display_title = title if title is not None else default_title
        
        time_str = ""
        if timestamp:
            time_str = f" [{self.muted}]{timestamp.strftime('%H:%M')}[/{self.muted}]"
        
        panel = Panel(
            Markdown(content) if role == "assistant" else escape_markup(content),
            title=f"{icon} [bold]{display_title}[/bold]{time_str}",
            title_align="left",
            border_style=color,
            box=ROUNDED,
            padding=(0, 1),
        )
        self.console.print(panel)
    
    def code_block(self, code: str, language: str = "python", title: str = None):
        """Display syntax-highlighted code."""
        syntax = Syntax(
            code,
            language,
            theme="dracula",
            line_numbers=True,
            word_wrap=True,
        )
        
        if title:
            panel = Panel(
                syntax,
                title=f"[bold]{title}[/bold]",
                title_align="left",
                border_style=self.primary,
                box=ROUNDED,
            )
            self.console.print(panel)
        else:
            self.console.print(syntax)
    
    # ═══════════════════════════════════════════════════════════════════════════
    # STATUS & EVENTS
    # ═══════════════════════════════════════════════════════════════════════════
    
    def event(self, type_name: str, message: str, style: str = "info"):
        """One narration line (``UI.event``): published on the event port, printed by the
        terminal printer (``_print_narration``) and shown by every other listener. `message`
        is text, never markup."""
        UI.event(type_name, message, style)
    
    def success(self, message: str):
        """Print success message."""
        self.event("Success", message, "success")
    
    def error(self, message: str):
        """Print error message."""
        self.event("Error", message, "error")
    
    def warning(self, message: str):
        """Print warning message."""
        self.event("Warning", message, "warning")
    
    def info(self, message: str):
        """Print info message."""
        self.event("Info", message, "info")
    
    def notification(self, message: str, style: str = "info"):
        """Print a subtle, non-blocking notification message."""
        color_map = {
            "info": self.primary,
            "success": self.theme["success"],
            "warning": self.theme["warning"],
            "error": self.theme["error"],
            "dim": self.muted,
        }
        color = color_map.get(style, self.muted)
        # Simple one-line notification that doesn't interfere with input
        self.console.print(f"[{self.muted}]→[/{self.muted}] [{color}]{escape_markup(message)}[/{color}]")
    
    # ═══════════════════════════════════════════════════════════════════════════
    # PROGRESS & LOADING
    # ═══════════════════════════════════════════════════════════════════════════
    
    def spinner(self, message: str = "Loading..."):
        """A console spinner that also narrates `message` once (source ``Agent``), so the
        chat's step list shows it. It never sets the chat's status: the turn host publishes
        ``status_update`` for the turn, and a reset here would end that state early."""

        class SpinnerContext:
            def __init__(self, tui, msg):
                self.tui = tui
                self.msg = msg
                # The narration line is text: the spinner's own markup is removed from it.
                import re
                self.clean_msg = re.sub(r'\[.*?\]', '', msg)
                self.console_ctx = tui.console.status(
                    f"[{tui.primary}]{msg}[/{tui.primary}]",
                    spinner="dots"
                )

            def __enter__(self):
                self.console_ctx.__enter__()
                from vaf.core.narration import narrate
                # The spinner shows this text on the terminal already: the printer leaves it
                # out, every other listener (the web's step list) still gets the line.
                token = _SHOWN_ON_TERMINAL.set(True)
                try:
                    narrate("Agent", self.clean_msg)
                finally:
                    _SHOWN_ON_TERMINAL.reset(token)
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                self.console_ctx.__exit__(exc_type, exc_val, exc_tb)

        return SpinnerContext(self, message)
    
    def progress_bar(self, current: int, total: int, label: str = "Tokens"):
        """Display a progress bar (right-aligned)."""
        percent = min(100, int((current / total) * 100))
        
        # Color based on progress
        if percent < 50:
            color = self.primary
        elif percent < 80:
            color = self.theme["warning"]
        else:
            color = self.theme["error"]
        
        # Create bar (10 circles)
        bar_width = 10
        filled = int((percent / 100) * bar_width)
        bar = "●" * filled + "○" * (bar_width - filled)
        
        self.console.print(
            f"[{self.muted}]{label}:[/{self.muted}] "
            f"[{color}]{bar}[/{color}] "
            f"[bold]{percent}%[/bold] ({current}/{total})",
            justify="right"
        )
    
    # ═══════════════════════════════════════════════════════════════════════════
    # LISTS & TABLES
    # ═══════════════════════════════════════════════════════════════════════════
    
    def list_items(self, items: list, title: str = None, numbered: bool = False):
        """Display a list of items."""
        if title:
            self.console.print(f"[{self.primary} bold]{title}[/{self.primary} bold]")
        
        for i, item in enumerate(items, 1):
            if numbered:
                prefix = f"[{self.muted}]{i:2}.[/{self.muted}]"
            else:
                prefix = f"[{self.primary}]•[/{self.primary}]"
            self.console.print(f"  {prefix} {item}")
        
        self.console.print()
    
    def table(self, headers: list, rows: list, title: str = None):
        """Display a table."""
        table = Table(
            title=title,
            title_style=f"bold {self.primary}",
            border_style=self.border_color,
            header_style=f"bold {self.primary}",
            box=ROUNDED,
        )
        
        for header in headers:
            table.add_column(header)
        
        for row in rows:
            table.add_row(*[str(cell) for cell in row])
        
        self.console.print(table)
    
    # ═══════════════════════════════════════════════════════════════════════════
    # DIALOGS
    # ═══════════════════════════════════════════════════════════════════════════
    
    def confirm(self, message: str, default: bool = True) -> bool:
        """Show a confirmation dialog."""
        default_str = "Y/n" if default else "y/N"
        self.console.print(f"[{self.primary}]?[/{self.primary}] {message} [{self.muted}]{default_str}[/{self.muted}] ", end="")
        
        try:
            response = input().strip().lower()
            if not response:
                return default
            return response in ('y', 'yes', 'ja', 'j')
        except (KeyboardInterrupt, EOFError):
            return False
    
    def select(self, options: list, title: str = "Select an option") -> Optional[int]:
        """Show a selection menu."""
        self.console.print(f"\n[{self.primary} bold]{title}[/{self.primary} bold]")
        
        for i, option in enumerate(options, 1):
            self.console.print(f"  [{self.muted}]{i}.[/{self.muted}] {option}")
        
        self.console.print()
        
        try:
            choice = input(f"[{self.primary}]Enter number: [{self.muted}]1-{len(options)}[/{self.muted}] ")
            index = int(choice) - 1
            if 0 <= index < len(options):
                return index
        except (ValueError, KeyboardInterrupt, EOFError):
            pass
        
        return None
    
    # ═══════════════════════════════════════════════════════════════════════════
    # UTILITIES
    # ═══════════════════════════════════════════════════════════════════════════
    
    def clear(self):
        """Clear the terminal - REAL clear, not just scroll."""
        import os
        import sys
        
        # Method 1: OS-specific command (most reliable)
        if sys.platform == "win32":
            os.system("cls")
        else:
            os.system("clear")
        
        # Method 2: ANSI escape codes (backup, works in most modern terminals)
        # \033[2J = clear screen, \033[H = cursor to home position
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    
    def print(self, text: str = "", **kwargs):
        """Print text with theme colors."""
        self.console.print(text, **kwargs)
    
    def rule(self, title: str = None):
        """Print a horizontal rule."""
        self.console.rule(
            title=title,
            style=self.border_color
        )
    
    def newline(self, count: int = 1):
        """Print newlines."""
        for _ in range(count):
            self.console.print()
    
    # ═══════════════════════════════════════════════════════════════════════════
    # SHORTCUT BAR
    # ═══════════════════════════════════════════════════════════════════════════
    
    def shortcuts_bar(self):
        """Display keyboard shortcuts bar."""
        shortcuts = [
            ("S", "Settings"),
            ("C", "Model"),
            ("T", "Theme"),
            ("H", "History"),
            ("?", "Help"),
        ]
        
        parts = []
        for key, label in shortcuts:
            parts.append(f"[{self.primary} bold]{key}[/{self.primary} bold] [{self.muted}]{label}[/{self.muted}]")
        
        self.console.print(" │ ".join(parts), justify="center")
        self.console.print()

# ═══════════════════════════════════════════════════════════════════════════════
# ANIMATED HEADER (for Sub-Agent collaboration)
# ═══════════════════════════════════════════════════════════════════════════════

import time
import math

class AnimatedHeader:
    """Renders the collab art with a wave animation on the arrow."""
    def __init__(self, title: str, left_agt: str, right_agt: str):
        self.title = title
        self.left_agt = left_agt
        self.right_agt = right_agt
        self.arrow_chars = ["<", "=", "=", "=", "=", "=", ">"]
        
        # Get current theme colors
        from vaf.core.config import Config
        theme_name = Config.get("theme", "vaf")
        theme = ThemeManager.get_theme(theme_name)
        self.border_color = theme.get("border_active", theme.get("primary", "#00d4ff"))
        self.text_color = theme.get("primary", "#00d4ff")

    def __rich__(self) -> Panel:
        # Wave Animation Logic
        t = time.time() * 8
        pos = int(t) % 14 
        if pos > 6: pos = 12 - pos
        
        arrow_str = Text()
        for i, char in enumerate(self.arrow_chars):
            dist = abs(i - pos)
            if dist == 0:
                style = "bold white"
            elif dist == 1:
                style = f"bold {self.text_color}"
            else:
                style = f"dim {self.text_color}"
            arrow_str.append(char, style=style)

        art_grid = Text()
        art_grid.append(" \n")
        art_grid.append("   ( OO)     ", style="white")
        art_grid.append_text(arrow_str)
        art_grid.append("     (OO )\n", style="white")
        
        row3 = f" {self.left_agt:<13}           {self.right_agt:<12}"
        art_grid.append(row3 + "\n", style="white")

        return Panel(
            Align.center(art_grid),
            title=f"[bold {self.text_color}]{self.title}[/bold {self.text_color}]",
            border_style=f"bold {self.border_color}",
            padding=(0, 2)
        )


class _StaticHeader:
    """Static version of AnimatedHeader (no movement)."""
    def __init__(self, title: str, left_agt: str, right_agt: str):
        self.title = title
        self.left_agt = left_agt
        self.right_agt = right_agt
        
        # Get current theme colors
        from vaf.core.config import Config
        theme_name = Config.get("theme", "vaf")
        theme = ThemeManager.get_theme(theme_name)
        self.border_color = theme.get("border_active", theme.get("primary", "#00d4ff"))
        self.text_color = theme.get("primary", "#00d4ff")

    def __rich__(self) -> Panel:
        # Static arrow
        arrow_str = Text("<=====>", style=f"bold {self.text_color}")

        art_grid = Text()
        art_grid.append(" \n")
        art_grid.append("   ( OO)     ", style="white")
        art_grid.append_text(arrow_str)
        art_grid.append("     (OO )\n", style="white")
        
        row3 = f" {self.left_agt:<13}           {self.right_agt:<12}"
        art_grid.append(row3 + "\n", style="white")

        return Panel(
            Align.center(art_grid),
            title=f"[bold {self.text_color}]{self.title}[/bold {self.text_color}]",
            border_style=f"bold {self.border_color}",
            padding=(0, 2)
        )


class _NoopLive:
    """A drop-in stand-in for Rich's `Live` that paints nothing.

    Lives here rather than beside any one tool: it is what `UI.live` hands back
    when a full-screen app owns the terminal, and every animating tool needs
    the same answer. Call sites keep calling update/stop unguarded.
    """

    def start(self, *args, **kwargs): pass
    def stop(self, *args, **kwargs): pass
    def update(self, *args, **kwargs): pass
    def refresh(self, *args, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): return False


# ═══════════════════════════════════════════════════════════════════════════════
# STATIC UI CLASS (Backward Compatibility)
# ═══════════════════════════════════════════════════════════════════════════════

class UI(Narration):
    """
    Static UI class for backward compatibility.
    Wraps TUI methods in static interface used by existing code. The narration calls
    (``event``, ``error``, ``warning``, ``success``, ``info``) are ``Narration``'s: they
    publish on the event port, and this module's ``_print_narration`` prints them.
    """
    from rich.theme import Theme as RichTheme
    
    theme = RichTheme({
        "info": "bold cyan",
        "warning": "bold yellow",
        "error": "bold red",
        "success": "bold green",
        "dim": "dim",
        "highlight": "bold magenta",
        "normal": "white"
    })
    console = TerminalConsole(theme=theme)

    @staticmethod
    def print(text: str = "", style: str = None, end: str = "\n"):
        UI.console.print(text, style=style, end=end, markup=True)

    @staticmethod
    def println(*args):
        text = "".join(str(arg) for arg in args)
        UI.console.print(text)

    @staticmethod
    def clear():
        """Clear the terminal - REAL clear, not just scroll."""
        import os
        import sys
        
        # OS-specific command (most reliable)
        if sys.platform == "win32":
            os.system("cls")
        else:
            os.system("clear")
        
        # ANSI escape codes (backup for modern terminals)
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()

    # A full-screen app owns the terminal while this is on: the narration printer
    # (`_print_narration`) prints nothing, and the app shows the lines itself as a listener of
    # the event port.
    _app_mode: bool = False

    @staticmethod
    def echo(type_name: str, text: str, style: str = "normal") -> None:
        """A line in the narration look that only this terminal shows: the person's own input
        (a spoken message), which is not narration. It is never published, so no listener
        gets it before the turn has held its credentials for masking, and the browser shows
        the message as the person's own. Printed only where the narration printer prints
        (`_terminal_free`)."""
        from vaf.core.narration import LEVELS
        if not _terminal_free():
            return
        _print_line(str(type_name).replace("|", "").strip(), text,
                    style if style in LEVELS else "normal")

    @staticmethod
    def set_app_mode(active: bool) -> None:
        UI._app_mode = bool(active)

    @staticmethod
    def app_mode_active() -> bool:
        """True while a full-screen app owns the terminal.

        The reader half of `set_app_mode`. Anything that would paint directly
        onto the terminal - a Rich `Live`, a progress bar, a raw print - has to
        ask this first, because in app mode the screen is not free.
        """
        return bool(UI._app_mode)

    @staticmethod
    def live(renderable=None, **kwargs):
        """A Rich `Live`, or a no-op stand-in when the screen is not ours.

        Every long-running tool that animates its own panel used to decide this
        for itself, and each got it wrong in a different way: the coder read an
        env var that also silenced this very narration channel, the librarian
        never asked at all, and the researcher tested `isatty()` - which is
        True under a full-screen app, so the check passed and the screen was
        overwritten anyway. One factory, one answer.

        The returned object supports start/stop/update/refresh and the context
        manager protocol either way, so no call site needs a guard.
        """
        if UI.app_mode_active():
            return _NoopLive()
        from rich.live import Live
        return Live(renderable, **kwargs) if renderable is not None else Live(**kwargs)

    @staticmethod
    def notification(message: str, style: str = "info"):
        """Print a subtle, non-blocking notification message."""
        color_map = {
            "info": "cyan",
            "warning": "yellow",
            "error": "red",
            "success": "green",
            "dim": "dim"
        }
        color = color_map.get(style, "dim")
        # Simple one-line notification that doesn't interfere with input
        UI.console.print(f"[dim]→[/dim] [{color}]{escape_markup(message)}[/{color}]")

    @staticmethod
    def prompt(prompt_text: str = "> ") -> str:
        """Smart input with autocomplete."""
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.completion import Completer, Completion, PathCompleter, WordCompleter
            from prompt_toolkit.styles import Style as PStyle
            from prompt_toolkit.document import Document
            from prompt_toolkit.key_binding import KeyBindings
            from prompt_toolkit.keys import Keys
            
            kb = KeyBindings()

            @kb.add(Keys.Tab)
            def _(event):
                b = event.current_buffer
                if b.complete_state:
                    b.complete_next()
                else:
                    b.start_completion(select_first=False)

            class VAFCompleter(Completer):
                """A thin adapter over the shared completion core.

                Everything this used to do by hand - the quick-path table, the `@`
                split, folder/file markers with sizes, the `/command` matching - now
                lives in `vaf/cli/completion.py`, so the full-screen lane offers the
                same candidates and the command half can only suggest words that
                actually route.
                """

                def __init__(self):
                    pass

                def get_completions(self, document, complete_event):
                    from vaf.cli.completion import complete as _complete
                    for cand in _complete(document.text_before_cursor):
                        yield Completion(
                            cand.insert,
                            start_position=-cand.replace,
                            display=cand.label,
                            display_meta=cand.meta,
                        )

            style = PStyle.from_dict({"prompt": "#5f5fff bold"})
            session = PromptSession(
                completer=VAFCompleter(), 
                style=style, 
                key_bindings=kb,
                complete_while_typing=True
            )
            return session.prompt(prompt_text)

        except ImportError:
            return UI.console.input(f"[dim]{prompt_text}[/dim]")
        except Exception:
            return UI.console.input(f"[dim]{prompt_text}[/dim]")

    @staticmethod
    def logo():
        """Display VAF logo."""
        logo_text = f"[bold cyan]{VAF_LOGO_ART}[/bold cyan]\n[dim]{VAF_LOGO_SUBTITLE}[/dim]"
        UI.console.print(Align.center(logo_text))
        UI.console.print("\n[dim]Shortcuts: [bold]S[/bold] Settings | [bold]C[/bold] Model | Type [bold]exit[/bold] to Quit[/dim]", justify="center")
        UI.console.print()

    @staticmethod
    def print_usage_bar(current: int, total: int):
        """Display token usage bar."""
        percent = min(100, int((current / total) * 100))
        
        color = "green"
        if percent > 70: color = "yellow"
        if percent > 90: color = "red"
        
        bar_length = 30
        filled = int((percent / 100) * bar_length)
        bar = "▰" * filled + "▱" * (bar_length - filled)
        
        text = f"[{color}]{bar}[/{color}]  [bold]{percent}%[/bold] ({current}/{total} Tok)"
        UI.console.print(f" Context: {text}", justify="right")
        UI.print()

    @staticmethod
    def panel(text: str, title: str = None, style: str = "info"):
        UI.console.rule(f"[{style}]{title or ''}[/{style}]", style=style)
        if text:
            UI.console.print(text, style=style, justify="center")
        UI.console.print()


# ═══════════════════════════════════════════════════════════════════════════════
# SINGLETON INSTANCE
# ═══════════════════════════════════════════════════════════════════════════════

_tui_instance: Optional[TUI] = None

def get_tui(theme: str = None) -> TUI:
    """Get or create TUI instance."""
    global _tui_instance
    if _tui_instance is None or theme:
        _tui_instance = TUI(theme)
    return _tui_instance


def listen_meter(locale: str) -> Callable[..., None]:
    """The classic terminal's level meter for one microphone capture, as the `on_state`
    callback of `SpeechManager.listen` (which paints nothing itself): the header line names
    the locale, then one line redrawn in place per level tick, then the closing line. The
    meter is raw cursor writes on stdout for a smooth redraw without a newline per tick, so it
    belongs to a plain terminal and never to an alternate screen. Plain text on the raw writes:
    markup there is printed literally, brackets and all."""
    state = {"header": False}

    def on_state(phase: str, energy: float = 0.0, threshold: float = 0.0) -> None:
        if phase == "calibrating":
            # A capture starts here, so the next "recording" is its header again.
            state["header"] = False
            UI.event("Speech", f"Listening ({locale})...", style="dim")
            # UI's console removes the CR of end="\r" like every control character; the
            # recording line below starts with its own "\r\033[K" anyway.
            UI.print("[dim]Calibrating noise...[/dim]", end="\r")
        elif phase in ("recording", "speaking"):
            if phase == "recording" and not state["header"]:
                state["header"] = True
                sys.stdout.write(f"\r\033[K● Recording ({locale})   ")
                sys.stdout.flush()
                return
            # Logarithmic bar; \033[K clears the line from the cursor to its end.
            bar_len = int(math.log(energy + 1) * 2)
            bar = "█" * min(bar_len, 20)
            status = "● SPEAKING " if phase == "speaking" else "● Recording"
            sys.stdout.write(f"\r\033[K{status} [{bar:<20}] ({int(energy)}/{int(threshold)}) ")
            sys.stdout.flush()
        elif phase == "timeout":
            sys.stdout.write("\r\033[K\n")
            UI.print("[yellow]Timeout: No speech detected.[/yellow]")
        elif phase == "processing":
            sys.stdout.write("\r\033[K")
            UI.print("[dim]Processing...[/dim]")

    return on_state


# ═══════════════════════════════════════════════════════════════════════════════
# THE NARRATION PRINTER
# ═══════════════════════════════════════════════════════════════════════════════

# True while this thread publishes a line the terminal already shows another way (the
# spinner's own text): the printer leaves it out. A context variable, because delivery runs
# synchronously on the publishing thread and another thread's lines must still print.
_SHOWN_ON_TERMINAL: ContextVar = ContextVar("vaf_narration_shown_on_terminal", default=False)

# The source column: wide enough for every speaker VAF names (the longest, "Research Agent"
# and "Document Agent", have 14 characters), so the messages start in one column.
NARRATION_SOURCE_WIDTH = 14
# The longest message the printer lays out; the rest is counted, not printed.
NARRATION_PRINT_CAP = 4000

# A narration line's level as its terminal colour; "normal" (any style the caller named that is
# not a level) is white, as an unknown style always printed.
_NARRATION_COLORS = {"info": "cyan", "warning": "yellow", "error": "red", "success": "green",
                     "highlight": "magenta", "dim": "dim", "normal": "white"}


def _print_narration(event) -> None:
    """The terminal's listener of the event port: one ``new_log`` line (``vaf.core.narration``)
    as ``| Source  message`` on ``UI.console``, which the server's and the tray's stdout tee also
    writes to the service log. Silent where the terminal is not free: in a workflow or sub-agent
    terminal (read per line: the Rich console lock can be held there by a background thread,
    and the web interface shows those lines), while a full-screen app owns the screen
    (``UI.set_app_mode``; the app is a listener of its own), while VAF's coder draws its
    live panel, and while a panel of ``vaf.cli.agent_panels`` draws (it shows the line in its
    own log). Every other event type is not this listener's."""
    if getattr(event, "type", None) != "new_log":
        return
    entry = (getattr(event, "data", None) or {}).get("entry")
    if not isinstance(entry, dict):
        return
    if _SHOWN_ON_TERMINAL.get() or not _terminal_free():
        return
    _print_line(str(entry.get("source") or ""), entry.get("message"), entry.get("level"))


def _terminal_free() -> bool:
    """Whether a narration-look line may be printed now: not in a workflow or sub-agent
    terminal (read per line), not while a full-screen app owns the screen, not while VAF's
    coder draws its live panel, and not while a research panel of ``vaf.cli.agent_panels``
    draws: that panel shows the line in its log, and a second copy printed above it would
    be the line twice."""
    if (os.environ.get("VAF_IN_WORKFLOW_TERMINAL") == "1"
            or os.environ.get("VAF_IN_SUBAGENT_TERMINAL") == "1"):
        return False
    if UI._app_mode:
        return False
    try:
        if "vaf.tools.coder" in sys.modules:
            from vaf.tools.coder import CodingAgentTool
            if getattr(CodingAgentTool, "_active_instance", None) is not None:
                return False
    except Exception:
        pass
    try:
        # Looked up, not imported: the panels import this module, and a process that never
        # loaded them has no panel open.
        panels = sys.modules.get("vaf.cli.agent_panels")
        if panels is not None and panels.panel_open():
            return False
    except Exception:
        pass
    return True


def narration_capped(text: str) -> str:
    """``text`` cut at ``NARRATION_PRINT_CAP`` with the count of what was left out. Rich lays
    out one long word in quadratic time on the publishing thread (measured: 2.9 s at 20,000
    characters, 286 s at 200,000); the web and the other listeners keep the whole line."""
    if len(text) > NARRATION_PRINT_CAP:
        return (f"{text[:NARRATION_PRINT_CAP]} "
                f"({len(text) - NARRATION_PRINT_CAP} more characters)")
    return text


def _print_line(source: str, text, level) -> None:
    """One line in the narration look on `UI.console`: the printer's, and `UI.echo`'s."""
    color = _NARRATION_COLORS.get(level, "white")
    text = narration_capped("" if text is None else str(text))
    # The message is text: a page title, a search answer or an exception body in it is shown as
    # written (VAF's own file link, whose label is the path it opens, stays a link).
    message = escape_markup(text)
    # One line per message, never broken by Rich at the console width: the terminal wraps it
    # for the eye, and the service log, a pipe and a captured output keep the whole line, so
    # a phrase of it stays greppable.
    UI.console.print(f"[{color}]|[/{color}][dim] {source:<{NARRATION_SOURCE_WIDTH}}[/dim] "
                     f"[{color}]{message}[/{color}]", soft_wrap=True)


# Once per process, at import: every VAF lane passes `vaf.main.main()`, which imports this
# module, and an agent's tools import it through the coder's panel.
from vaf import add_event_listener as _add_event_listener  # noqa: E402

_add_event_listener(_print_narration)
