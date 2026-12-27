# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Platform - Cross-platform utilities
Handles OS-specific differences for Windows, macOS, and Linux
"""
import os
import sys
import platform
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Optional, Dict, Any, Sequence
import webbrowser

from vaf.core.python_start import absolute_path_parts, fixed_path

# Sub-agent child markers that must never survive into the MAIN app's process.
# The main entry points scrub them at birth via scrub_inherited_subagent_env().
_SUBAGENT_ENV_MARKERS = (
    "VAF_IN_SUBAGENT_TERMINAL",
    "VAF_TASK_ID",
    "VAF_AGENT_TYPE",
    "VAF_SPAWN_MODE",
    "VAF_PARENT_CWD",
    "VAF_WORK_FOLDER",
    "VAF_SESSION_ID",
    "VAF_ROOM_ID",
    "VAF_CONVERSATION_ID",
    "VAF_TERMINAL_TITLE",
    # The run a child belongs to: a main app that kept it would be that run for all its chats.
    "VAF_BACKGROUND_RUN",
    "VAF_BACKGROUND_RUN_ID",
)


def scrub_inherited_subagent_env() -> None:
    """Strip sub-agent child markers a MAIN app inherited from its parent shell.

    Measured live: the backend was restarted from the terminal a finished coder
    child had run in, inherited VAF_IN_SUBAGENT_TERMINAL=1 plus the child's
    stale task id, and from then on believed it WAS a sub-agent - it never
    spawned another child (every coder ran invisibly in-process under the stale
    id), the event bridge took the child branch inside the main process, and
    the whole live feed died. Rule 4.5 guards leaks WITHIN a process; this
    guards the same markers at process BIRTH, where only the environment of
    whatever shell launched us decides. A real sub-agent child never runs the
    main entry points that call this, so nothing legitimate is lost.
    """
    leaked = [k for k in _SUBAGENT_ENV_MARKERS if os.environ.get(k)]
    for key in leaked:
        os.environ.pop(key, None)
    if leaked:
        try:
            from vaf.core.log_helper import append_domain_log
            append_domain_log(
                "webui",
                "[startup] scrubbed inherited sub-agent env markers: "
                + ", ".join(leaked),
            )
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
# PLATFORM DETECTION
# ═══════════════════════════════════════════════════════════════════════════════

def env_folder(*names: str) -> Optional[str]:
    """The first of these environment variables that names a folder by a full path, or None.

    An empty value counts as not set, and so does a relative one, as the XDG base directory
    rules say: both would put VAF's folder into whatever folder the process works in."""
    for name in names:
        value = os.environ.get(name, "")
        if fixed_path(value):
            return value
    return None


def ignored_env_folders() -> list:
    """The folder variables that are set and do not count, because they hold no full path."""
    return [name for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "APPDATA",
                              "LOCALAPPDATA") if name in os.environ and not env_folder(name)]


class Platform:
    """Cross-platform utilities and detection."""
    
    # Platform constants
    WINDOWS = "windows"
    MACOS = "darwin"
    LINUX = "linux"
    
    @staticmethod
    def current() -> str:
        """Get current platform name."""
        if sys.platform == "win32":
            return Platform.WINDOWS
        elif sys.platform == "darwin":
            return Platform.MACOS
        else:
            return Platform.LINUX
    
    @staticmethod
    def is_windows() -> bool:
        return sys.platform == "win32"
    
    @staticmethod
    def is_macos() -> bool:
        return sys.platform == "darwin"
    
    @staticmethod
    def is_linux() -> bool:
        return sys.platform.startswith("linux")
    
    @staticmethod
    def is_unix() -> bool:
        """Returns True for macOS and Linux."""
        return not Platform.is_windows()
    
    # ═══════════════════════════════════════════════════════════════════════════
    # DIRECTORIES
    # ═══════════════════════════════════════════════════════════════════════════
    
    @staticmethod
    def home_dir() -> Path:
        """Get user home directory (cross-platform)."""
        return Path.home()

    @staticmethod
    def documents_dir() -> Path:
        """
        Get the user's Documents directory (cross-platform best-effort).

        Note: This intentionally avoids OS-specific shell calls. Most platforms follow:
        - Windows: %USERPROFILE%\\Documents
        - macOS/Linux: ~/Documents
        """
        return Path.home() / "Documents"
    
    @staticmethod
    def downloads_dir() -> Path:
        """
        Get the user's Downloads directory (cross-platform best-effort).
        
        Returns:
            Path to user's Downloads folder
        """
        return Path.home() / "Downloads"
    
    @staticmethod
    def served_file_roots() -> list:
        """The folders the web UI's file routes read from and save into, resolved: Documents,
        Downloads, the data dir and the VAF output dir.

        For an admin these four are the whole answer; any other account is additionally held
        to its own file jail (``vaf.jail_allows``), see ``_allowed_file_path`` in
        web_server.py. The desktop's native save bridge copies only from these. ONE list: the
        routes carried four copies of it and the desktop bridge a fifth. A new entry is a
        security decision, pinned in tests/test_api_file_allowed_roots.py."""
        return [
            Platform.documents_dir().resolve(),
            Platform.downloads_dir().resolve(),
            Platform.data_dir().resolve(),
            Platform.get_vaf_output_dir().resolve(),
        ]

    @staticmethod
    def get_vaf_output_dir() -> Path:
        """
        Get the default output directory for agent-created files (cross-platform).
        Tries Documents/VAF first, then Downloads/VAF, then ~/.vaf/output as last resort.
        Creates the directory if it doesn't exist.
        """
        candidates = [
            Platform.documents_dir() / "VAF",
            Platform.downloads_dir() / "VAF",
            Path.home() / ".vaf" / "output",
        ]
        for candidate in candidates:
            try:
                candidate.mkdir(parents=True, exist_ok=True)
                return candidate
            except (PermissionError, OSError):
                continue
        # Absolute fallback: return the path even if mkdir failed
        return candidates[0]

    @staticmethod
    def get_research_dir() -> Path:
        """
        Get the directory for storing research reports.
        Tries Documents/VAF_Research first, falls back to Downloads/VAF_Research.
        Creates the directory if it doesn't exist.
        
        Returns:
            Path to research directory
        """
        # Try Documents first
        docs = Platform.documents_dir()
        if docs.exists():
            research_dir = docs / "VAF_Research"
            research_dir.mkdir(exist_ok=True)
            return research_dir
        
        # Fallback to Downloads
        downloads = Platform.downloads_dir()
        research_dir = downloads / "VAF_Research"
        research_dir.mkdir(exist_ok=True)
        return research_dir

    # ═══════════════════════════════════════════════════════════════════════════
    # UX HELPERS (Open Browser / File Explorer)
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def open_url(url: str, incognito: bool = True) -> bool:
        """
        Open a URL in the user's default browser (best-effort).
        
        Args:
            url: The URL to open
            incognito: If True, open in incognito/private mode (default: True for privacy)
        
        Returns:
            True if successful, False otherwise
        """
        try:
            if not url:
                return False
            
            # If incognito is disabled, use standard method
            if not incognito:
                return bool(webbrowser.open_new_tab(url))
            
            # Try to detect and use browser-specific incognito flags
            import subprocess
            
            # Common browser executables and their incognito flags
            browsers = []
            
            if Platform.is_windows():
                # Common Windows browser paths to check if not in PATH
                common_paths = [
                    os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
                    os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
                    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
                    os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
                    os.path.expandvars(r"%ProgramFiles%\Mozilla Firefox\firefox.exe"),
                    os.path.expandvars(r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe"),
                ]
                
                # Check PATH first, then common locations
                browsers = [
                    ("chrome.exe", ["--incognito", url]),
                    ("msedge.exe", ["--inprivate", url]),
                    ("brave.exe", ["--incognito", url]),
                    ("firefox.exe", ["-private-window", url]),
                ]
                
                # Add found absolute paths to the list
                for path in common_paths:
                    if os.path.exists(path):
                        # Determine flag based on browser name
                        lower_path = path.lower()
                        flag = "--incognito"
                        if "firefox" in lower_path: flag = "-private-window"
                        elif "edge" in lower_path: flag = "--inprivate"
                        
                        browsers.insert(0, (path, [flag, url])) # Prioritize found paths

            elif Platform.is_macos():
                browsers = [
                    # Chrome/Chromium
                    ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", ["--incognito", url]),
                    ("/Applications/Chromium.app/Contents/MacOS/Chromium", ["--incognito", url]),
                    ("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", ["--incognito", url]),
                    # Firefox
                    ("/Applications/Firefox.app/Contents/MacOS/firefox", ["-private-window", url]),
                    # Safari (macOS only)
                    ("/Applications/Safari.app/Contents/MacOS/Safari", ["--private", url]),
                ]
            else:  # Linux
                browsers = [
                    # Chrome/Chromium
                    ("google-chrome", ["--incognito", url]),
                    ("chromium-browser", ["--incognito", url]),
                    ("chromium", ["--incognito", url]),
                    ("brave-browser", ["--incognito", url]),
                    # Firefox
                    ("firefox", ["-private-window", url]),
                ]
            
            # Try each browser in order
            for browser_cmd, args in browsers:
                browser_path = Platform.which(browser_cmd) if not browser_cmd.startswith("/") else (browser_cmd if os.path.exists(browser_cmd) else None)
                
                if browser_path:
                    try:
                        # Use Popen to avoid blocking
                        subprocess.Popen(
                            [browser_path] + args,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True  # Detach from parent process
                        )
                        return True
                    except Exception:
                        continue  # Try next browser
            
            # Fallback: Use standard webbrowser (no incognito, but at least opens)
            return bool(webbrowser.open_new_tab(url))
            
        except Exception:
            # Final fallback: standard method
            try:
                return bool(webbrowser.open_new_tab(url))
            except Exception:
                return False

    @staticmethod
    def open_path(path) -> bool:
        """Show a folder in the system's file manager, or the folder a file lies in. Nothing is
        ever started: what is shown may have been written by a model, and "open" means
        something else for each system and name.

        - macOS: ``open`` starts a folder that is an application or another package (``x.app``,
          ``x.workflow``), whatever is in it. ``open -R`` selects the entry in the Finder and
          starts nothing, for every name.
        - Windows: the default action of a file runs it for ``.bat``, ``.js``, ``.lnk`` and
          more, so only folders are handed over, with a separator at the end: without it Windows
          may take ``demo`` for the ``demo.bat`` beside it.
        - Linux: ``xdg-open`` hands a folder to the file manager. A file would go to whatever
          is registered for it, which some desktops let run (``.desktop``), so it is not handed
          over either.

        False when there is nothing at the path or no file manager to show it. Not the web
        browser instead: a text browser would take over the terminal VAF runs in."""
        try:
            p = Path(path).expanduser().absolute()
            if not p.exists():
                return False

            import subprocess

            if Platform.is_macos():
                if not Platform.which("open"):
                    return False
                subprocess.Popen(["open", "-R", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True

            if not p.is_dir():
                p = p.parent

            if Platform.is_windows():
                # os.startfile is the most reliable on Windows
                os.startfile(os.path.join(str(p), ""))  # type: ignore[attr-defined]
                return True

            if Platform.is_linux() and Platform.which("xdg-open"):
                subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True

            return False
        except Exception:
            return False
    
    @staticmethod
    def config_dir() -> Path:
        """
        Get appropriate config directory for each platform.
        - Windows: %APPDATA%/vaf
        - macOS: ~/Library/Application Support/vaf
        - Linux: ~/.config/vaf
        """
        if Platform.is_windows():
            return Path(env_folder("APPDATA") or Path.home()) / "vaf"
        elif Platform.is_macos():
            # An explicitly SET XDG variable wins on macOS too (the common
            # cross-platform convention). It is the only isolation seam this
            # platform has: everything else here derives from HOME alone, so
            # a test run without a throwaway HOME wrote synthetic rows into
            # the REAL ~/Library store. Unset -> native default, unchanged.
            xdg_config = env_folder("XDG_CONFIG_HOME")
            if xdg_config:
                return Path(xdg_config) / "vaf"
            return Path.home() / "Library" / "Application Support" / "vaf"
        else:
            return Path(env_folder("XDG_CONFIG_HOME") or Path.home() / ".config") / "vaf"
    
    @staticmethod
    def data_dir() -> Path:
        """
        Get appropriate data directory for each platform.
        - Windows: %LOCALAPPDATA%/vaf
        - macOS: ~/Library/Application Support/vaf
        - Linux: ~/.local/share/vaf
        """
        if Platform.is_windows():
            return Path(env_folder("LOCALAPPDATA", "APPDATA") or Path.home()) / "vaf"
        elif Platform.is_macos():
            # SET XDG wins on macOS too - see config_dir for why.
            xdg_data = env_folder("XDG_DATA_HOME")
            if xdg_data:
                return Path(xdg_data) / "vaf"
            return Path.home() / "Library" / "Application Support" / "vaf"
        else:
            return Path(env_folder("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "vaf"
    
    @staticmethod
    def cache_dir() -> Path:
        """
        Get appropriate cache directory for each platform.
        - Windows: %LOCALAPPDATA%/vaf/cache
        - macOS: ~/Library/Caches/vaf
        - Linux: ~/.cache/vaf
        """
        if Platform.is_windows():
            return Path(env_folder("LOCALAPPDATA", "APPDATA") or Path.home()) / "vaf" / "cache"
        elif Platform.is_macos():
            # SET XDG wins on macOS too - see config_dir for why.
            xdg_cache = env_folder("XDG_CACHE_HOME")
            if xdg_cache:
                return Path(xdg_cache) / "vaf"
            return Path.home() / "Library" / "Caches" / "vaf"
        else:
            return Path(env_folder("XDG_CACHE_HOME") or Path.home() / ".cache") / "vaf"
    
    @staticmethod
    def vaf_dir() -> Path:
        """
        Get VAF directory (simplified, uses ~/.vaf on all platforms).
        This is the backward-compatible option.
        """
        return Path.home() / ".vaf"

    @staticmethod
    def get_context_log_dir() -> Path:
        """
        Directory for Soul/RAG context logs. Resolution order:
        1. VAF_LOG_DIR env (e.g. d:\\VAF\\logs)
        2. Platform.vaf_dir() / "logs"
        3. Repo root / logs (from this file: vaf/core/platform.py -> parents[2] = repo)
        """
        env_dir = os.environ.get("VAF_LOG_DIR")
        if env_dir:
            return Path(env_dir)
        try:
            return Platform.vaf_dir() / "logs"
        except Exception:
            pass
        return Path(__file__).resolve().parents[2] / "logs"

    # ═══════════════════════════════════════════════════════════════════════════
    # AUTOSTART (Tray)
    # ═══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _tray_command_args() -> list[str]:
        """Build the command used to launch the tray app."""
        python_bin = Path(sys.executable)
        if Platform.is_windows():
            if python_bin.name.lower() == "python.exe":
                candidate = python_bin.with_name("pythonw.exe")
                if candidate.exists():
                    python_bin = candidate
        from vaf.core.python_start import vaf_command
        return vaf_command("tray", python=str(python_bin))

    @staticmethod
    def _desktop_exec(args: list[str]) -> str:
        """The value of a desktop entry's Exec key (freedesktop.org, Desktop Entry
        Specification, "The Exec key"): every argument in double quotes, `"`, backtick, `$` and
        the backslash escaped by a backslash, a literal `%` doubled; and on top the escape every
        string value of the file has, which doubles each backslash once more. GLib and systemd
        look the first argument up without undoubling its `%`: an interpreter in a folder with
        a `%` in its name does not start at login."""
        def quoted(arg: str) -> str:
            for char in ("\\", '"', "`", "$"):
                arg = arg.replace(char, "\\" + char)
            return '"' + arg.replace("%", "%%") + '"'
        value = " ".join(quoted(str(arg)) for arg in args)
        return value.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")

    @staticmethod
    def set_tray_autostart(enable: bool) -> bool:
        """
        Enable/disable OS login autostart for the tray app.

        Returns:
            True if the change was applied successfully, False otherwise.
        """
        try:
            cmd_args = Platform._tray_command_args()
            if Platform.is_windows():
                startup_dir = Path(env_folder("APPDATA") or Path.home()) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
                startup_dir.mkdir(parents=True, exist_ok=True)
                entry_path = startup_dir / "VAF Tray.cmd"
                if enable:
                    # Every part: the package folder lies in the same checkout as the
                    # interpreter, so a space in one is a space in both. A batch file reads a
                    # single % as the start of a variable.
                    cmd_line = " ".join('"' + arg.replace("%", "%%") + '"' for arg in cmd_args)
                    entry_path.write_text(f"@echo off\nstart \"\" {cmd_line}\n", encoding="utf-8")
                else:
                    if entry_path.exists():
                        entry_path.unlink()
                return True

            if Platform.is_macos():
                agents_dir = Path.home() / "Library" / "LaunchAgents"
                agents_dir.mkdir(parents=True, exist_ok=True)
                entry_path = agents_dir / "com.vaf.tray.plist"
                if enable:
                    # plistlib and the desktop entry's own quoting below: the paths are the
                    # person's, and `&`, `%`, a quote or a space may be in them.
                    import plistlib
                    entry_path.write_bytes(plistlib.dumps({
                        "Label": "com.vaf.tray",
                        "ProgramArguments": cmd_args,
                        "RunAtLoad": True,
                    }))
                    if Platform.which("launchctl"):
                        try:
                            subprocess.run(["launchctl", "unload", str(entry_path)], check=False)
                            subprocess.run(["launchctl", "load", str(entry_path)], check=False)
                        except Exception:
                            pass
                else:
                    if entry_path.exists():
                        if Platform.which("launchctl"):
                            try:
                                subprocess.run(["launchctl", "unload", str(entry_path)], check=False)
                            except Exception:
                                pass
                        entry_path.unlink()
                return True

            if Platform.is_linux():
                config_dir = Path(env_folder("XDG_CONFIG_HOME") or Path.home() / ".config")
                autostart_dir = config_dir / "autostart"
                autostart_dir.mkdir(parents=True, exist_ok=True)
                entry_path = autostart_dir / "vaf-tray.desktop"
                if enable:
                    exec_cmd = Platform._desktop_exec(cmd_args)
                    desktop_entry = "\n".join([
                        "[Desktop Entry]",
                        "Type=Application",
                        "Name=VAF Tray",
                        f"Exec={exec_cmd}",
                        "X-GNOME-Autostart-enabled=true",
                        "NoDisplay=false",
                        ""
                    ])
                    entry_path.write_text(desktop_entry, encoding="utf-8")
                else:
                    if entry_path.exists():
                        entry_path.unlink()
                return True

            return False
        except Exception:
            return False
    
    # ═══════════════════════════════════════════════════════════════════════════
    # SHELL
    # ═══════════════════════════════════════════════════════════════════════════
    
    @staticmethod
    def default_shell() -> str:
        """Get the default shell for the current platform."""
        if Platform.is_windows():
            # Prefer PowerShell if available
            if Platform.which("pwsh"):
                return "pwsh"  # PowerShell Core
            elif Platform.which("powershell"):
                return "powershell"
            return "cmd"
        elif Platform.is_macos():
            # macOS Catalina+ uses zsh by default
            if os.path.exists("/bin/zsh"):
                return "/bin/zsh"
            return "/bin/bash"
        else:
            # Linux: bash or sh
            if os.path.exists("/bin/bash"):
                return "/bin/bash"
            return "/bin/sh"
    
    # ═══════════════════════════════════════════════════════════════════════════
    # COMMANDS
    # ═══════════════════════════════════════════════════════════════════════════
    
    @staticmethod
    def clear_command() -> str:
        """Get the clear screen command."""
        return "cls" if Platform.is_windows() else "clear"
    
    @staticmethod
    def list_command() -> str:
        """Get the list directory command."""
        return "dir" if Platform.is_windows() else "ls -la"
    
    @staticmethod
    def which(program: str, path: Optional[str] = None) -> Optional[str]:
        """The full path of ``program`` in the absolute folders of PATH, or of ``path`` when
        given; None when it is not there. Never one of the current folder, whatever PATH says.

        VAF's one lookup of a program, and deliberately not `shutil.which`, whose answer
        depends on more than PATH: it searches the current folder first on Windows (always on
        Python 3.10 and 3.11, later until `python_start.programs_from_path_only` was called)
        and takes one from there through a relative or empty part of PATH on every system; it
        does not see a quoted part, which cmd.exe reads; Python 3.13.0 answers with a file
        Windows cannot start; and before 3.12 a full path without its ending is not found.

        A name with a folder in it has to be a full path. On Windows the endings of PATHEXT
        are tried, and the name as written only when it carries one of them."""
        folder, name = os.path.split(program)
        if folder:
            folders = [folder] if fixed_path(program) else []
        else:
            folders = absolute_path_parts(os.environ.get("PATH", os.defpath) if path is None else path)
        endings = [""]
        if os.name == "nt":
            folders = [f.replace('"', "") for f in folders]
            endings = [e.rstrip(".") for e in (os.environ.get("PATHEXT") or
                                               ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if e]
            if name.lower().endswith(tuple(e.lower() for e in endings)):
                endings.insert(0, "")
        for folder in folders:
            for ending in endings:
                file = os.path.join(folder, name + ending)
                if os.path.exists(file) and os.access(file, os.X_OK) and not os.path.isdir(file):
                    return file
        return None

    @staticmethod
    def has_command(program: str) -> bool:
        """Check if a command is available."""
        return Platform.which(program) is not None
    
    @staticmethod
    def has_git() -> bool:
        """Check if Git is installed."""
        return Platform.has_command("git")
    
    @staticmethod
    def adopt_parent_cwd() -> bool:
        """Child-process bootstrap: work where the SPAWNING agent worked.

        `open_new_terminal` stamps the caller's cwd into the child env as
        VAF_PARENT_CWD (the cwd itself does not survive the spawn on Linux or
        macOS - see the comment there); the sub-agent and workflow entries call
        this once, early, so `os.getcwd()` answers the same everywhere - the
        coder's project-root check, VAF.md context, workspace tools. A missing
        or vanished directory is a quiet False: starting in $HOME as before is
        better than dying before the task is even read. The folder of the turn
        that started it (VAF_WORK_FOLDER) is taken over here as well.
        """
        from vaf.core.work_folder import adopt_inherited_work_folder
        adopt_inherited_work_folder()
        target = os.environ.get("VAF_PARENT_CWD", "").strip()
        if not target or not os.path.isdir(target):
            return False
        try:
            os.chdir(target)
            return True
        except Exception:
            return False

    @staticmethod
    def open_new_terminal(argv: Sequence[str], title: str = None, extra_env: dict = None) -> bool:
        """
        Run a program in a terminal window of its own, or piped into the web UI. OS-independent.

        No shell reads a line built here: the program gets its arguments as a list, whatever
        characters they hold. On macOS, where Terminal takes only a line to type, that line
        names a launch file (`_launch_file`).

        Args:
            argv: The program and its arguments, as a list. A string raises TypeError.
            title: Optional title for the terminal window
            extra_env: Per-spawn environment overrides for the CHILD (e.g. VAF_SESSION_ID /
                VAF_TASK_ID / VAF_AGENT_TYPE). Callers should pass session/task context here
                instead of mutating the parent's process-global os.environ, so concurrent worker
                threads (parallel_main_workers > 1) don't clobber each other's session context.
                When omitted, the values are read from os.environ as before (single-worker / legacy).

        Returns:
            True if successful, False otherwise
        """
        import subprocess
        from pathlib import Path
        import datetime

        if isinstance(argv, (str, bytes)) or not argv:
            raise TypeError("open_new_terminal takes the program and its arguments as a list")
        argv = [str(part) for part in argv]
        # A window title is one line of plain text: a name in it can come from a person or
        # the model.
        if title:
            from vaf.core.terminal_text import terminal_text
            title = " ".join(terminal_text(title).split())

        # Effective per-spawn context: prefer the explicit extra_env, fall back to the process
        # environment (so unmigrated callers and the single-worker default behave exactly as before).
        _ee = {k: str(v) for k, v in (extra_env or {}).items() if v is not None}
        # The child should work WHERE its caller works. Terminal children do not
        # inherit the cwd on Linux (gnome-terminal is a D-Bus client of a
        # long-lived server: they start in $HOME) or macOS (Apple event to the
        # running Terminal.app) - so the coder spawned from a project checkout
        # never saw that project and fell back to VAF_Projects. One producer
        # here for every spawn site; the child adopts it via adopt_parent_cwd().
        # setdefault: an explicit caller value wins.
        _ee.setdefault("VAF_PARENT_CWD", os.getcwd())
        # And a folder declared for this turn (vaf/core/work_folder.py) goes along on its own:
        # the child works in it like the caller, while the folder its process runs in, which
        # names the working memory of a run without a chat, stays the caller's. Set also when
        # empty, over a stale value this process inherited.
        from vaf.core.work_folder import WORK_FOLDER_ENV, declared_work_folder
        _ee.setdefault(WORK_FOLDER_ENV, declared_work_folder())
        # A process that refuses local inference by its environment keeps refusing it in the
        # children it opens: a terminal window's shell does not inherit this environment
        # (below), so the variable travels in the per-spawn values. Set, never setdefault:
        # it only narrows, and a caller's value must not lift it for the child.
        try:
            from vaf.core.inference_profile import NO_LOCAL_ENV, refused_by_environment
            if refused_by_environment():
                _ee[NO_LOCAL_ENV] = "1"
        except Exception:
            pass
        # A child spawned from inside a background run belongs to that run: it carries the run
        # (pro routing, the run id) and the run's own provider/model pins in ITS environment.
        # The run declares itself per context, never in this process's environment, so the
        # child of a chat turn running beside it gets none of this. setdefault: a value the
        # caller passed (a sub-agent provider of its own) wins.
        try:
            from vaf.core.subagent_ipc import get_current_background_run
            _bg_run = get_current_background_run()
            for _k, _v in (_bg_run.child_env() if _bg_run is not None else {}).items():
                _ee.setdefault(_k, _v)
        except Exception:
            pass
        # The child's PYTHONPATH: this process's, its absolute parts only (child_env). Set even
        # when empty, which Python reads as unset, because a terminal window's shell brings an
        # environment of its own.
        from vaf.core.python_start import child_env
        _ee["PYTHONPATH"] = child_env({**os.environ, **_ee}).get("PYTHONPATH", "")
        _eff_session = _ee.get("VAF_SESSION_ID") or os.environ.get("VAF_SESSION_ID", "")
        _eff_task = _ee.get("VAF_TASK_ID") or os.environ.get("VAF_TASK_ID", "")
        _eff_agent = _ee.get("VAF_AGENT_TYPE") or os.environ.get("VAF_AGENT_TYPE", "")

        # CRITICAL: Log IMMEDIATELY at function entry - NO try/except to ensure we see this
        log_dir = Path(os.environ.get("VAF_LOG_DIR", str(Path(__file__).resolve().parents[2] / "logs")))
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        date_str = datetime.datetime.now().strftime("%Y-%m-%d")
        platform_log = log_dir / f"platform_subprocess_{date_str}.log"
        with open(platform_log, "a", encoding="utf-8") as f:
            ts = datetime.datetime.now().isoformat()
            webui_check = os.environ.get("VAF_WEBUI_ACTIVE", "NOT SET")
            f.write(f"{ts} === open_new_terminal CALLED ===\n")
            f.write(f"{ts} Command: {repr(argv)[:500]}\n")
            f.write(f"{ts} VAF_WEBUI_ACTIVE={webui_check}\n")
            f.write(f"{ts} VAF_TASK_ID={_eff_task or 'NOT SET'}\n")
            f.write(f"{ts} VAF_SESSION_ID={_eff_session or 'NOT SET'}\n")

        try:

            # Piped (WebUI panel) or a real terminal window? An explicit per-spawn value
            # wins over the process environment, so a caller that KNOWS where its run
            # came from can say so instead of depending on ambient state.
            _mode = (_ee.get("VAF_SPAWN_MODE") or "").strip().lower()
            if _mode in ("piped", "terminal"):
                webui_active = (_mode == "piped")
            else:
                webui_active = (
                    (_ee.get("VAF_WEBUI_ACTIVE") or os.environ.get("VAF_WEBUI_ACTIVE", ""))
                    .strip().lower() in ("1", "true", "yes")
                )
            if webui_active:
                # Copy current environment and ensure all VAF_ vars are passed; per-spawn
                # overrides (session/task/agent) go into the CHILD env only, never the parent's.
                env = os.environ.copy()
                env.update(_ee)

                # stdout is piped (not a real terminal), so Rich Live TUI would
                # flood the pipe buffer (4 KB on Windows) and deadlock the process.
                env["VAF_NONINTERACTIVE"] = "1"

                # Say it explicitly rather than relying on os.environ.copy() having
                # picked it up: a GRANDCHILD spawn must make the same piped choice,
                # and the child's auto-close must know it has no window to hold.
                env["VAF_WEBUI_ACTIVE"] = "1"
                env["VAF_SPAWN_MODE"] = "piped"

                # Mark the child as a sub-agent FROM PROCESS BIRTH (cmd/subagent.py also sets
                # this, but only at runtime — AFTER the heavy imports whose startup trace would
                # otherwise flood the WebUI console with "[WebServer] Module load…"). Setting it
                # here means the import-time startup_logger suppression actually takes effect.
                env["VAF_IN_SUBAGENT_TERMINAL"] = "1"

                # Force Python to use unbuffered stdout in the child process.
                # Without this, piped stdout uses ~8 KB full buffering and the
                # parent's _stream_output thread sees nothing until the child exits.
                env["PYTHONUNBUFFERED"] = "1"

                # Log the command being executed for debugging
                import logging
                logger = logging.getLogger("vaf.platform")

                logger.debug(f"Spawning sub-agent command: {argv}")
                logger.debug(f"VAF_TASK_ID={env.get('VAF_TASK_ID', 'NOT SET')}")
                logger.debug(f"VAF_AGENT_TYPE={env.get('VAF_AGENT_TYPE', 'NOT SET')}")

                # own_process_group: the child leads a group, so Stop reaches what it started,
                # and on Windows it gets no console window of its own.
                from vaf.core.processes import own_process_group
                proc = subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,  # Explicitly pass environment
                    **own_process_group()
                )
                # Track spawned sub-agent process for hard-stop from Web UI.
                Platform.register_webui_subagent_process(
                    proc=proc,
                    session_id=_eff_session.strip() or None,
                    task_id=_eff_task.strip() or None,
                    command=repr(argv),
                )
                try:
                    import contextvars
                    from vaf.core.agent_events import publish
                    from vaf.core.config import Config, subagent_provider_override
                    session_id = _eff_session.strip()
                    task_id = _eff_task.strip()
                    agent_type = _eff_agent.strip()

                    try:
                        from vaf.core.subagent_ipc import get_current_room_id
                        _spawn_room = str(get_current_room_id() or "").strip()
                    except Exception:
                        _spawn_room = ""

                    def _send_web_update(event_type: str, data: dict):
                        # A room turn may spawn with NO session (the runner's
                        # room frame binds no chat) - measured live: this gate
                        # silently dropped the whole spawn feed of a room-
                        # ordered coder. The room is a full routing anchor of
                        # its own, so either identity is enough to send. The
                        # room travels in the event's stamp (the producing tool
                        # call's room turn, the same binding as `_spawn_room`),
                        # and the web listener routes the chat or that room.
                        if not session_id and not _spawn_room:
                            return
                        publish(None, event_type, data, session_id=session_id or None)

                    if session_id and (task_id or agent_type):
                        title = (agent_type or "Sub-Agent").replace("_", " ").title()
                        cfg = Config.load()
                        effective_provider = subagent_provider_override() or cfg.get("provider", "local")
                        if effective_provider != "local":
                            model = cfg.get(f"api_model_{effective_provider}", "") or cfg.get("model", "")
                        else:
                            model = cfg.get("model", "")
                        steps = [{
                            "id": task_id or "subagent",
                            "title": title,
                            "description": "Sub-agent running...",
                            "status": "running",
                            "actions": []
                        }]
                        _send_web_update("subagent_update", {
                            "agentName": title,
                            "status": "Running sub-agent task...",
                            "presence": "online",
                            "provider": effective_provider,
                            "model": model,
                            "file": "",
                            "code": "",
                            "steps": steps
                        })

                    def _stream_output():
                        if not proc.stdout:
                            return
                        import queue as _queue

                        output_lines = []
                        _line_q: _queue.Queue = _queue.Queue()

                        def _pipe_drain():
                            """Fast reader: drains OS pipe into unbounded in-memory queue
                            so the subprocess never blocks on a full pipe buffer."""
                            try:
                                for raw in proc.stdout:
                                    _line_q.put(raw)
                            except Exception:
                                pass
                            finally:
                                _line_q.put(None)

                        threading.Thread(target=_pipe_drain, daemon=True).start()

                        # The child's stdout is lines: no engine module paints a panel, and
                        # VAF's CLI prints the coder's lines plain in a piped child
                        # (vaf/cli/agent_panels.py). Each line goes to the browser as written.
                        # Rate cap + bounded dedup live in the ONE shared ticker
                        # (vaf/core/web_ticker.py). This lane used to push one frame per line
                        # with no cap at all, into the very same 400-line panel ring that the
                        # workflow mirror floods, and its dedup set grew without limit for the
                        # whole life of the run.
                        from vaf.core.web_ticker import ANSI_RE as _ansi_re, WebTicker

                        def _emit_web_line(line: str) -> None:
                            # Each key only when known: the server's model dump dropped the
                            # empty ones, and the listener pushes the frame as it is.
                            data = {"taskId": task_id} if task_id else {}
                            if agent_type:
                                data["agentType"] = agent_type
                            data["line"] = line
                            _send_web_update("subagent_output_stream", data)

                        _ticker = WebTicker(_emit_web_line, dedup_window=200)

                        while True:
                            raw = _line_q.get()
                            if raw is None:
                                break
                            clean = _ansi_re.sub('', raw).rstrip("\r\n")
                            if not clean:
                                continue

                            # Always keep the raw line for output_lines (used for error context)
                            output_lines.append(clean)
                            _ticker.feed(clean + "\n")

                        _ticker.close()

                        try:
                            proc.wait(timeout=900)
                        except subprocess.TimeoutExpired:
                            logger.warning(f"Sub-agent process {proc.pid} did not exit within 900s, killing")
                            proc.kill()
                            proc.wait(timeout=10)
                        try:
                            Platform.unregister_webui_subagent_process(proc.pid)
                        except Exception:
                            pass
                        if proc.returncode != 0:
                            error_msg = f"Sub-agent process exited with code {proc.returncode}"
                            if output_lines:
                                error_msg += f". Last output: {' | '.join(output_lines[-5:])}"
                            logger.error(error_msg)
                            try:
                                from vaf.core.subagent_ipc import get_ipc
                                ipc = get_ipc()
                                if task_id:
                                    ipc.fail_task(task_id, error_msg)
                            except Exception:
                                pass
                            _agent_title = (agent_type or "Sub-Agent").replace("_", " ").title()
                            _send_web_update("subagent_update", {
                                "agentName": _agent_title,
                                "status": f"Process exited with error (code {proc.returncode})",
                                "presence": "error",
                                "steps": [{
                                    "id": task_id or "subagent",
                                    "title": _agent_title,
                                    "description": "Process error",
                                    "status": "failed",
                                    "actions": [],
                                }],
                            })
                        else:
                            _agent_title = (agent_type or "Sub-Agent").replace("_", " ").title()
                            _send_web_update("subagent_update", {
                                "agentName": _agent_title,
                                "status": "Completed",
                                "presence": "idle",
                                "steps": [{
                                    "id": task_id or "subagent",
                                    "title": _agent_title,
                                    "description": "Completed",
                                    "status": "completed",
                                    "actions": [],
                                }],
                            })

                    import threading
                    # In a copy of the spawning context: the output lines and the last status
                    # line carry the spawning tool call's producer stamp (its account and its
                    # room turn), as the first line does. A bare thread starts with an empty
                    # context, and a room turn's lines without a chat would reach nobody.
                    threading.Thread(target=contextvars.copy_context().run,
                                     args=(_stream_output,), daemon=True).start()
                except Exception as e:
                    logger.error(f"Error setting up sub-agent streaming: {e}")
                return True
            if Platform.is_windows():
                # A console of its own for the child. It closes when the child ends; keeping
                # it open on a failure is the child's job (vaf/cli/autoclose.py), and so is
                # the title, which a process cannot be given at its start: title_window()
                # reads it from the environment.
                child = {**os.environ, **_ee}
                if title:
                    child["VAF_TERMINAL_TITLE"] = title
                subprocess.Popen(
                    argv,
                    cwd=os.getcwd(),
                    env=child,
                    creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10),
                )
                return True

            elif Platform.is_macos():
                # Terminal.app opens a window only for a line it types into the person's shell,
                # and that shell inherits Terminal.app's environment, not ours. The line names
                # a launch file that holds the values and the command, and reaches the script
                # as its argument: the script text is the same for every start.
                launch_file = Platform._launch_file(argv, _ee)
                try:
                    subprocess.Popen([
                        "osascript",
                        "-e", "on run argv",
                        "-e", 'tell application "Terminal"',
                        "-e", "activate",
                        "-e", "do script (item 1 of argv)",
                        "-e", "end tell",
                        "-e", "end run",
                        "/bin/sh " + shlex.quote(launch_file),
                    ])
                except Exception:
                    os.unlink(launch_file)
                    raise
                return True

            else:
                # Linux: Try different terminal emulators
                # The emulator runs the program itself, with no shell in front of it or after
                # it: a window whose command ends in an interactive shell can never close.
                # Keeping the window open on FAILURE is the child's job
                # (vaf/cli/autoclose.py): it is Python, so one implementation behaves the same
                # on Linux, macOS and Windows, unlike emulator hold flags (support varies and
                # x-terminal-emulator is an alternatives symlink to an unknown emulator).
                # Per-spawn values travel INSIDE the command, through `env`. gnome-terminal is
                # a thin D-Bus client of a long-lived gnome-terminal-server, so whether
                # the client's environment reaches the new window is version dependent,
                # and x-terminal-emulator is an alternatives symlink to an unknown
                # emulator. env= on the Popen would therefore be unreliable here.
                program = ["env", *(f"{k}={v}" for k, v in sorted(_ee.items()) if k)]
                if "=" in argv[0]:
                    # `env` takes every word with a "=" for a value until the first without one,
                    # so it would never reach a program in such a folder. `nice -n 0` only
                    # starts what follows it, at the priority it already has.
                    program += ["nice", "-n", "0"]
                program += argv
                terminals = [
                    ("gnome-terminal", [f"--title={title}"] if title else [], "--"),
                    ("xterm", ["-T", title] if title else [], "-e"),
                    ("konsole", [], "-e"),
                    ("x-terminal-emulator", [], "-e"),
                ]
                for term_name, title_args, run_option in terminals:
                    if Platform.has_command(term_name):
                        subprocess.Popen([term_name, *title_args, run_option, *program])
                        return True

                # No terminal emulator here: nothing was started.
                return False

        except Exception:
            return False

    @staticmethod
    def _launch_file(argv: Sequence[str], env: Dict[str, str]) -> str:
        """Write a POSIX shell file that deletes itself, sets `env` and becomes `argv`; its path.

        For macOS, where Terminal starts a program only through a line typed into the person's
        shell. Such a line passes the shell's line editor, which acts on control characters
        and cuts long lines, so the values and arguments stay out of it. In the file every one
        is quoted where it needs to be (shlex.quote), so the shell takes each byte as it is.

        Owner-only (mkstemp). Raises ValueError for a value no file or path can carry, and
        leaves no file behind when it raises.
        """
        import tempfile

        lines = ['rm -f -- "$0"']
        for key, value in sorted(env.items()):
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ValueError(f"not a variable name: {key!r}")
            lines.append(f"export {key}={shlex.quote(value)}")
        lines.append("exec " + " ".join(shlex.quote(part) for part in argv))
        data = os.fsencode("\n".join(lines) + "\n")
        if b"\0" in data:
            raise ValueError("a NUL character cannot be passed to a program")

        fd, path = tempfile.mkstemp(prefix="vaf-", suffix=".sh")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            if not path.isprintable():
                raise ValueError("the temporary folder's name cannot be typed into a terminal")
        except Exception:
            os.unlink(path)
            raise
        return path

    # Registry of sub-agent processes spawned from WebUI path.
    # Key: pid, Value: metadata dict
    _webui_subagent_processes: Dict[int, Dict[str, Any]] = {}
    _webui_subagent_lock = None

    @staticmethod
    def _get_webui_subagent_lock():
        if Platform._webui_subagent_lock is None:
            import threading
            Platform._webui_subagent_lock = threading.Lock()
        return Platform._webui_subagent_lock

    @staticmethod
    def register_webui_subagent_process(proc, session_id: Optional[str], task_id: Optional[str], command: str) -> None:
        """Register a spawned WebUI sub-agent process for stop/cancel handling."""
        if not proc or not getattr(proc, "pid", None):
            return
        lock = Platform._get_webui_subagent_lock()
        with lock:
            Platform._webui_subagent_processes[int(proc.pid)] = {
                "session_id": (session_id or "").strip(),
                "task_id": (task_id or "").strip(),
                "command": str(command or ""),
                "created_at": time.time(),
            }

    @staticmethod
    def unregister_webui_subagent_process(pid: int) -> None:
        lock = Platform._get_webui_subagent_lock()
        with lock:
            Platform._webui_subagent_processes.pop(int(pid), None)

    @staticmethod
    def stop_webui_subagent_processes(session_id: str = None) -> int:
        """
        Hard-stop tracked WebUI sub-agent processes.
        If session_id is None, stops ALL tracked processes (used on startup).
        If session_id is given, stops only processes for that session.
        Returns number of processes targeted.
        """
        lock = Platform._get_webui_subagent_lock()
        with lock:
            if session_id is None:
                matches = list(Platform._webui_subagent_processes.items())
            else:
                sid = (session_id or "").strip()
                if not sid:
                    return 0
                matches = [
                    (pid, meta)
                    for pid, meta in Platform._webui_subagent_processes.items()
                    if (meta.get("session_id") or "").strip() == sid
                ]
        if not matches:
            return 0

        stopped = 0
        for pid, _meta in matches:
            try:
                Platform.terminate_process_tree(pid)
                stopped += 1
            except Exception:
                pass
            finally:
                try:
                    Platform.unregister_webui_subagent_process(pid)
                except Exception:
                    pass
        return stopped

    @staticmethod
    def terminate_process_tree(pid: int, grace: float = 1.5, *, pgid: Optional[int] = None) -> None:
        """Stop a process AND everything it started: terminate, a grace period, then kill.

        One implementation for every caller that owns a child process tree - the sub-agent
        children and the agent's background host commands. A shell started with
        ``shell=True`` is only the parent of the real command, so stopping the parent alone
        would leave the work running.

        On POSIX the process GROUP the child leads is stopped too (both callers start their
        child with ``start_new_session``): a grandchild that detached from the tree - ``(
        server & )`` in a shell, a double fork - is no longer anybody's child, so the
        recursive child list misses it, but it keeps the group. ``pgid`` is the group the
        caller recorded when it started the child; with it the group is still reached after
        its leader has exited, which is exactly when a detached server is all that is left.
        Without it, the group is read from the live process. Our own group is never
        signalled. A process that has already exited counts as stopped. Without psutil:
        ``taskkill /T /F`` on Windows; elsewhere SIGTERM, the same grace period, then
        SIGKILL, to the group or the pid.
        """
        import signal as _signal

        group = None
        if not Platform.is_windows():
            if pgid is not None:
                try:
                    group = int(pgid)
                except (TypeError, ValueError):
                    group = None
                # The rule terminate_process_group keeps: killpg(0) is our own group, and
                # killpg(1) is kill(-1), every process this user may signal.
                if group is not None and group <= 1:
                    group = None
            else:
                try:
                    candidate = os.getpgid(pid)
                    group = candidate if candidate == pid else None
                except ProcessLookupError:
                    group = None
                except Exception:
                    group = None
            try:
                if group is not None and group == os.getpgrp():
                    group = None
            except Exception:
                group = None

        def _signal_group(name: str) -> None:
            """Signal the group by the signal's NAME. There is no group on Windows, and the
            name is looked up only past that point: `signal.SIGKILL` does not exist there,
            and reading it as an argument raised after the tree was already stopped, so
            every caller reported a failed stop (the Windows CI leg found it)."""
            if group is None:
                return
            try:
                os.killpg(group, getattr(_signal, name))
            except (ProcessLookupError, PermissionError):
                pass

        try:
            import psutil  # type: ignore
        except ImportError:
            psutil = None
        if psutil is not None:
            try:
                p = psutil.Process(pid)
            except psutil.NoSuchProcess:
                # The leader is gone; what it left in its group may not be.
                Platform.terminate_process_group(group, grace)
                return
            try:
                children = p.children(recursive=True)
            except psutil.NoSuchProcess:
                children = []
            for c in children:
                try:
                    c.terminate()
                except Exception:
                    pass
            try:
                p.terminate()
            except Exception:
                pass
            _signal_group("SIGTERM")
            _gone, alive = psutil.wait_procs([p] + children, timeout=grace)
            for a in alive:
                try:
                    a.kill()
                except Exception:
                    pass
            _signal_group("SIGKILL")
            return
        if Platform.is_windows():
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            return

        def _send(sig) -> bool:
            """Signal the group, or the pid; False once nothing is left to signal."""
            try:
                if group is not None:
                    os.killpg(group, sig)
                else:
                    os.kill(pid, sig)
                return True
            except ProcessLookupError:
                return False
            except PermissionError:
                return False

        if not _send(_signal.SIGTERM):
            return
        deadline = time.monotonic() + max(0.0, grace)
        while time.monotonic() < deadline:
            if not _send(0):
                return
            time.sleep(0.05)
        _send(_signal.SIGKILL)

    @staticmethod
    def terminate_process_group(pgid: Optional[int], grace: float = 1.0) -> None:
        """Stop what is left of a process group whose leader has already exited (POSIX).

        Signals the GROUP only, never a pid: once the leader has been reaped its pid may
        belong to an unrelated process by now, while the group id cannot be handed out
        again as long as any member of the group is alive. SIGTERM, the grace period, then
        SIGKILL. Our own group is never signalled; on Windows this does nothing.
        """
        import signal as _signal

        if pgid is None or Platform.is_windows():
            return
        try:
            pgid = int(pgid)
            if pgid <= 1 or pgid == os.getpgrp():
                return
            os.killpg(pgid, _signal.SIGTERM)
        except (ProcessLookupError, PermissionError, ValueError, TypeError):
            return
        deadline = time.monotonic() + max(0.0, grace)
        while time.monotonic() < deadline:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.05)
        try:
            os.killpg(pgid, _signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    @staticmethod
    def stop_webui_subagent_process_by_task(task_id: str) -> int:
        """
        Hard-stop the tracked sub-agent child process for ONE specific task_id (used by the
        watchdog "kill this unit" action). Returns the number of processes targeted (0 if none
        is tracked — e.g. it already exited; the caller should still fail the IPC task).
        """
        tid = (task_id or "").strip()
        if not tid:
            return 0
        lock = Platform._get_webui_subagent_lock()
        with lock:
            matches = [
                (pid, meta)
                for pid, meta in Platform._webui_subagent_processes.items()
                if (meta.get("task_id") or "").strip() == tid
            ]
        if not matches:
            return 0
        stopped = 0
        for pid, _meta in matches:
            try:
                Platform.terminate_process_tree(pid)
                stopped += 1
            except Exception:
                pass
            finally:
                try: Platform.unregister_webui_subagent_process(pid)
                except Exception: pass
        return stopped

    # ═══════════════════════════════════════════════════════════════════════════
    # PATHS
    # ═══════════════════════════════════════════════════════════════════════════
    
    @staticmethod
    def normalize_path(path: str) -> Path:
        """Normalize a path for the current platform."""
        p = Path(path)
        # Expand ~ on all platforms
        if str(p).startswith("~"):
            p = p.expanduser()
        return p.resolve()
    
    @staticmethod
    def to_posix(path: Path) -> str:
        """Convert path to POSIX format (forward slashes)."""
        return path.as_posix()
    
    @staticmethod
    def path_separator() -> str:
        """Get the path separator for the current platform."""
        return os.sep
    
    @staticmethod
    def pathlist_separator() -> str:
        """Get the PATH list separator (: on Unix, ; on Windows)."""
        return os.pathsep
    
    # ═══════════════════════════════════════════════════════════════════════════
    # SYSTEM INFO
    # ═══════════════════════════════════════════════════════════════════════════
    
    @staticmethod
    def info() -> Dict[str, str]:
        """Get system information."""
        return {
            "platform": Platform.current(),
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "python": platform.python_version(),
            "home": str(Platform.home_dir()),
            "shell": Platform.default_shell(),
            "git": "yes" if Platform.has_git() else "no",
        }
    
    @staticmethod
    def arch() -> str:
        """Get system architecture."""
        machine = platform.machine().lower()
        if machine in ("x86_64", "amd64"):
            return "x64"
        elif machine in ("arm64", "aarch64"):
            return "arm64"
        elif machine in ("i386", "i686", "x86"):
            return "x86"
        return machine
    
    # ═══════════════════════════════════════════════════════════════════════════
    # TERMINAL
    # ═══════════════════════════════════════════════════════════════════════════
    
    @staticmethod
    def supports_unicode() -> bool:
        """Check if terminal supports Unicode."""
        if Platform.is_windows():
            # Windows Terminal and modern consoles support Unicode
            return os.environ.get("WT_SESSION") is not None or \
                   os.environ.get("TERM_PROGRAM") == "vscode"
        return True  # Unix terminals generally support Unicode
    
    @staticmethod
    def supports_color() -> bool:
        """Check if terminal supports colors."""
        # Check NO_COLOR env var (standard)
        if os.environ.get("NO_COLOR"):
            return False
        
        # Check FORCE_COLOR env var
        if os.environ.get("FORCE_COLOR"):
            return True
        
        # Check if stdout is a TTY
        if not hasattr(sys.stdout, "isatty") or not sys.stdout.isatty():
            return False
        
        if Platform.is_windows():
            # Windows Terminal, VS Code, etc. support colors
            return os.environ.get("WT_SESSION") is not None or \
                   os.environ.get("TERM_PROGRAM") == "vscode" or \
                   os.environ.get("ANSICON") is not None
        
        # Unix: check TERM
        term = os.environ.get("TERM", "")
        return term != "dumb"
    
    @staticmethod
    def terminal_size() -> tuple:
        """Get terminal size (columns, lines)."""
        try:
            size = os.get_terminal_size()
            return (size.columns, size.lines)
        except OSError:
            return (80, 24)  # Default fallback

    @staticmethod
    def is_process_running(pid: int) -> bool:
        """
        Check if a process with the given PID is still running.
        Cross-platform implementation.
        """
        if pid <= 0:
            return False
        
        if Platform.is_windows():
            # Windows implementation
            try:
                # tasklist is slow, but available on all Windows versions
                # kernel32.OpenProcess is faster but requires ctypes
                import subprocess
                output = subprocess.check_output(
                    f'tasklist /fi "PID eq {pid}" /nh',
                    shell=True,
                    stderr=subprocess.STDOUT
                ).decode('utf-8', errors='ignore')
                return str(pid) in output
            except Exception:
                return True # Assume running on error
        else:
            # Unix implementation (macOS/Linux)
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False
            except Exception:
                return True


# ═══════════════════════════════════════════════════════════════════════════════
# CONVENIENCE FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def is_windows() -> bool:
    return Platform.is_windows()

def is_macos() -> bool:
    return Platform.is_macos()

def is_linux() -> bool:
    return Platform.is_linux()

def get_shell() -> str:
    return Platform.default_shell()

def get_vaf_dir() -> Path:
    return Platform.vaf_dir()

