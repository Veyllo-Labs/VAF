# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import sys

# Before any import from outside VAF: sys.path is put right first, for every way this module
# is started or imported (vaf/core/python_start.py).
from vaf.core.python_start import (child_env, drop_relative_pythonpath, leave_start_folder,
                                   neutral_folder, programs_from_path_only,
                                   start_library_helper, vaf_command)
if __name__ == "__main__":
    leave_start_folder()
else:
    programs_from_path_only()
    drop_relative_pythonpath()

import subprocess
import importlib.util
import os

# CRITICAL: Patch stdout/stderr/stdin for pythonw (no console) - must be before any print/input
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")
if sys.stdin is None:
    sys.stdin = open(os.devnull, "r")

# Windows consoles default to a legacy code page (cp1252) that raises
# UnicodeEncodeError in the logging StreamHandler on non-ASCII output (e.g.
# arrows in log messages). Force UTF-8 on the std streams so logging and print
# never crash regardless of the active console code page.
for _vaf_stream in (sys.stdout, sys.stderr):
    try:
        _vaf_stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

# The window this process was opened in gets its title here, for a sub-agent, a workflow and
# an automation alike.
from vaf.cli.autoclose import title_window
title_window()

def bootstrap():
    """Checks for ALL dependencies and auto-installs if confirmed."""
    # Safety hatch for App Bundles / CI
    if os.environ.get("VAF_SKIP_DEP_CHECK"):
        return

    # Source-checkout gate: a pip-installed VAF (site-packages) manages deps via
    # extras; never prompt or auto-run pip there. Only the git-checkout /
    # installer layout ships requirements.txt one level above the package (the
    # same file this bootstrap installs from, see below).
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.exists(os.path.join(base_dir, "requirements.txt")):
        return

    # Map: pip package name -> Python import name
    # Some packages have different names when importing
    DEPENDENCIES = {
        # Core CLI & UI
        "typer": "typer",
        "rich": "rich",
        "prompt_toolkit": "prompt_toolkit",
        "psutil": "psutil",
        # Networking & Web
        "requests": "requests",
        "beautifulsoup4": "bs4",           # pip name != import name
        "markdownify": "markdownify",
        "fastapi": "fastapi",
        "uvicorn": "uvicorn",
        "websockets": "websockets",
        "pydantic": "pydantic",
        "discord.py": "discord",
        # AI/ML
        "huggingface_hub": "huggingface_hub",
        "tqdm": "tqdm",  # Progress bars for downloads
        # Interactive CLI prompts
        "inquirer": "inquirer",
        # Only packages of requirements-headless.txt, the set every install lane installs
        # (tests/test_dependency_manifests_in_sync.py). The desktop-only ones (pystray,
        # SpeechRecognition, pywebview, PySide6) are not probed: a server leaves them out, so
        # probing them would prompt on every command there, and a desktop without them runs
        # without the tray icon or the terminal microphone, never without VAF.
        # pyaudio is NOT required here: it moved to the optional vaf[speech] extra (no wheels
        # for brand-new Pythons; source build needs portaudio headers). Requiring it would
        # recreate the infinite prompt documented in the rumps NOTE below, because the
        # auto-install runs `pip install -r` on a requirements file that does not contain it.
        # "onnxruntime": "onnxruntime",   # Optional/Unstable on Mac
        # Document Processing (PDF, Word, Excel, PowerPoint)
        "PyPDF2": "PyPDF2",
        "python-docx": "docx",             # pip name != import name
        "openpyxl": "openpyxl",
        "python-pptx": "pptx",             # pip name != import name
        # Code Quality & Linting
        "ruff": "ruff",
        # Images (icons, vision input, PDF OCR, 2FA QR codes)
        "pillow": "PIL",
    }
    
    # NOTE: do NOT special-case macOS to require rumps. rumps was removed (it conflicts with
    # pywebview for macOS main-thread ownership); the tray uses pystray on every platform, and
    # pystray + pyobjc-framework-Cocoa are in requirements.txt for darwin. Demanding rumps here
    # caused an infinite "missing rumps" prompt, since `pip install -r requirements.txt` never
    # installs it. pystray itself is not probed either (desktop only, see the map above).
    
    missing = []
    for pip_name, import_name in DEPENDENCIES.items():
        if importlib.util.find_spec(import_name) is None:
            missing.append(pip_name)
    
    # Check for optional extras (like hf_xet for huggingface_hub)
    optional_extras = []
    try:
        # Check if hf_xet is available (optional extra for huggingface_hub)
        import huggingface_hub
        try:
            import hf_xet
        except ImportError:
            # hf_xet is not installed, but huggingface_hub is
            # Add it to optional extras to install
            optional_extras.append("huggingface_hub[hf_xet]")
    except ImportError:
        pass  # huggingface_hub itself is missing, will be handled above
    
    if not missing and not optional_extras:
        return  # All good!
    
    # The file this installation installs: the headless set on a server, the full list
    # elsewhere. Imported only on this path and guarded: bootstrap runs before anything
    # else, and a missing dependency of that module falls back to the full list.
    req_file = os.path.join(base_dir, "requirements.txt")
    try:
        from pathlib import Path
        from vaf.core.update_check import requirements_file
        req_file = str(requirements_file(Path(base_dir)))
    except Exception:
        pass
    req_name = os.path.basename(req_file)
    
    print(f"\n{'='*60}")
    print("  VAF - Dependency Check")
    print(f"{'='*60}")
    
    if missing:
        print(f"\n  Missing packages ({len(missing)}):")
        for pkg in missing:
            print(f"    • {pkg}")
    
    if optional_extras:
        print(f"\n  Optional extras (recommended, {len(optional_extras)}):")
        for extra in optional_extras:
            print(f"    • {extra} (improves performance)")
    
    if not missing and not optional_extras:
        return  # All good!
    
    print()

    # Non-interactive environments (CI, piped stdin, cron, systemd) cannot answer the prompt.
    # Do not block or crash on input(); skip the auto-install and continue so meta-commands like
    # `vaf --version` / `vaf --help` still work. Users in a real terminal get the prompt as before.
    try:
        _interactive = sys.stdin.isatty()
    except Exception:
        _interactive = False
    if not _interactive:
        print("  Non-interactive environment — skipping auto-install.")
        print(f"  To install manually: pip install -r {req_name}")
        return
    try:
        response = input("  Auto-install via pip? [Y/n]: ").strip().lower()
    except EOFError:
        print("\n  No input available — skipping auto-install.")
        return

    if response in ('', 'y', 'yes', 'j', 'ja'):
        print("\n  Installing dependencies...")
        try:
            if os.path.exists(req_file):
                # Install the requirements file (includes all packages and extras)
                subprocess.check_call(
                    [sys.executable, "-m", "pip", "install", "-r", req_file, "-q"],
                    stdout=subprocess.DEVNULL, cwd=neutral_folder()
                )
            else:
                # Fallback: install missing packages directly
                packages_to_install = missing + optional_extras
                if packages_to_install:
                    cmd = [sys.executable, "-m", "pip", "install"] + packages_to_install
                    if sys.platform == "darwin":
                        cmd.append("--break-system-packages")
                    
                    subprocess.check_call(cmd, cwd=neutral_folder())
            print("  ✓ Installation complete!\n")
            importlib.invalidate_caches()
        except subprocess.CalledProcessError as e:
            # Check for externally managed environment error in specific valid cases
            # (Note: stdout is devnull, so we blindly guess or need to capture it. 
            #  Given we are in interactive TUI, capturing stderr is tricky impacting UI)
            print(f"  ✗ Install failed (Exit Code: {e.returncode})")
            
            # Suggest --break-system-packages for macOS users
            if sys.platform == "darwin" and "externally-managed-environment" in str(e): # Popen/run would be needed to capture this
                 pass # We can't see the output with check_call(..., stdout=DEVNULL)
            
            print(f"  Run manually: pip install -r {req_name}")
            if sys.platform == "darwin":
                 print(f"  Note: On macOS, you may need: pip install --break-system-packages -r {req_name}")
            sys.exit(1)
        except Exception as e:
            print(f"  ✗ Install failed: {e}")
            sys.exit(1)
    else:
        print("\n  Please install manually:")
        print(f"    pip install -r {req_name}")
        print("  or:")
        print(f"    pip install {' '.join(missing)}")
        sys.exit(1)

    # Check for Piper TTS if enabled
    try:
        from vaf.core.config import Config
        
        # Language & Speech Onboarding
        if not Config.get("speech_language"):
            print(f"\n{'='*60}")
            print("  VAF - Speech Setup")
            print(f"{'='*60}\n")
            
            try:
                import inquirer
                questions = [
                    inquirer.List('lang',
                                  message="Select your primary language (Speech Input/Output)",
                                  choices=[
                                      ('English (US)', 'en-US'),
                                      ('German (DE)', 'de-DE'),
                                      ('Turkish (TR)', 'tr-TR'),
                                      ('French (FR)', 'fr-FR'),
                                      ('Spanish (ES)', 'es-ES'),
                                      ('Chinese (CN)', 'zh-CN'),
                                      ('Italian (IT)', 'it-IT'),
                                      ('Portuguese (PT)', 'pt-PT'),
                                      ('Russian (RU)', 'ru-RU'),
                                      ('Arabic (AR)', 'ar-JO'),
                                      ('Catalan (CA)', 'ca-ES'),
                                      ('Czech (CS)', 'cs-CZ'),
                                      ('Welsh (CY)', 'cy-GB'),
                                      ('Danish (DA)', 'da-DK'),
                                      ('Greek (EL)', 'el-GR'),
                                      ('Persian (FA)', 'fa-IR'),
                                      ('Finnish (FI)', 'fi-FI'),
                                      ('Hungarian (HU)', 'hu-HU'),
                                      ('Icelandic (IS)', 'is-IS'),
                                      ('Georgian (KA)', 'ka-GE'),
                                      ('Kazakh (KK)', 'kk-KZ'),
                                      ('Luxembourgish (LB)', 'lb-LU'),
                                      ('Latvian (LV)', 'lv-LV'),
                                      ('Nepali (NE)', 'ne-NP'),
                                      ('Dutch (NL)', 'nl-NL'),
                                      ('Norwegian (NO)', 'no-NO'),
                                      ('Polish (PL)', 'pl-PL'),
                                      ('Romanian (RO)', 'ro-RO'),
                                      ('Slovak (SK)', 'sk-SK'),
                                      ('Slovenian (SL)', 'sl-SI'),
                                      ('Serbian (SR)', 'sr-RS'),
                                      ('Swedish (SV)', 'sv-SE'),
                                      ('Swahili (SW)', 'sw-CD'),
                                      ('Ukrainian (UK)', 'uk-UA'),
                                      ('Vietnamese (VI)', 'vi-VN'),
                                  ]
                    ),
                    inquirer.Confirm('enable_speech', message="Enable Speech Features (TTS/STT) now?", default=True)
                ]
                answers = inquirer.prompt(questions)
                if answers:
                    Config.set("speech_language", answers['lang'])
                    if answers['enable_speech']:
                        Config.set("speech_tts_enabled", True)
                        Config.set("speech_stt_enabled", True)
                        print("  ✓ Speech features enabled.\n")
                    else:
                        print("  ✓ Language saved (Speech disabled for now).\n")
            except Exception:
                pass # Skip if inquirer fails

        if Config.get("speech_tts_enabled", False):
            from vaf.core.speech import get_speech_manager
            # This will trigger auto-install of Piper and default voice if missing
            get_speech_manager()._check_piper()
            # Ensure at least German voice is ready
            get_speech_manager()._ensure_voice_model("de")
    except:
        pass

bootstrap()

# Keep the evidence when a background thread dies. CPython's default
# threading.excepthook prints to stderr and returns, so in a terminal lane the
# only trace of a crashed thread scrolls away (live case: a thread killed by
# CPython bpo-15108 left nothing on disk). Installed at this funnel because
# every process lane the product starts passes through this module - console
# script, tray/web, subagent children (same coverage argument as the resolver
# registration below). Embedders never reach this line; they opt in via the
# facade export `vaf.install_thread_excepthook`.
from vaf import install_thread_excepthook
install_thread_excepthook()

# The harness's account-allowlist resolvers (tools AND saved workflows), registered on
# EVERY process lane that passes through this module: the console script (pyproject
# [project.scripts] vaf = "vaf.main:main"), tray/web (tray_command below; systemd and
# `vaf start` spawn `vaf tray`), and all subagent children (`vaf subagent run`; both built by
# vaf_command in vaf/core/python_start.py). Embedders import only `vaf` and never reach this
# line: unregistered = unrestricted is the documented library default.
# Deliberately OUTSIDE bootstrap(): its early returns (VAF_SKIP_DEP_CHECK, missing
# requirements.txt on pip installs) would silently skip registration exactly where
# enforcement matters. No try/except: a failed registration must crash the process, not
# degrade every tenant to "unrestricted". Wiring pinned by
# tests/test_account_allowlist_wiring.py.
from vaf.core.tool_dispatch import set_agent_persona_resolver, set_workflow_allowlist_resolver
from vaf import (set_account_allowlist_resolver, set_account_directory_resolver,
                 set_confirmation_bypass_resolver)
from vaf.auth.permissions import (
    list_accounts as _account_directory_resolver,
    resolve_allowed_tools as _account_allowlist_resolver,
    resolve_allowed_workflows as _workflow_allowlist_resolver,
    resolve_confirmation_bypass as _confirmation_bypass_resolver,
)
from vaf.auth.user_workspace import agent_display_name as _agent_persona_resolver
set_account_allowlist_resolver(_account_allowlist_resolver)
set_workflow_allowlist_resolver(_workflow_allowlist_resolver)
set_confirmation_bypass_resolver(_confirmation_bypass_resolver)
# Who has an account here, by name: what "invite bob" resolves against and what the
# room panel's picker lists. Registered for the same reason as the allowlist above -
# the framework must not read the harness's auth store to answer it.
set_account_directory_resolver(_account_directory_resolver)
# Presentation, not policy: the room tools introduce the agent under its persona
# name, and the persona lives in the harness's user store - registered here for
# the same direction rule as the three above.
set_agent_persona_resolver(_agent_persona_resolver)

# Who may open a room connection. Registered for the same reason and in the same place:
# the framework must not import the auth layer, and an unregistered verifier refuses
# rather than waves people through. STRICTER than the WebUI socket by one demand - the
# token must be an ACCESS token, exactly what the HTTP middleware has always required -
# because a credential minted to renew a session should not open one.
from vaf.core.a2a.wire import set_credential_verifier as _set_credential_verifier


def _a2a_credential_verifier(credential: str, client_ip=None):
    from vaf.auth.crypto import decode_token, second_factor_done
    payload = decode_token(credential)
    if not payload or payload.get("type") != "access":
        return None
    # A token from before the second factor opens no room, as it opens no route.
    if not second_factor_done(payload):
        return None
    # The account must still stand and the token's session must not have ended, as on HTTP
    # and the WebUI socket: this door checked neither, so a deactivated account's token or a
    # signed-out one opened a room until it expired. The web server hands the handshake to a
    # worker thread (asyncio.to_thread(admit, ...)), so the check gets a loop of its own; a
    # call from a running loop raises, which the room door reads as a refusal.
    import asyncio
    from vaf.auth.middleware import token_account_stands
    # `client_ip`: a session of the window on this machine opens a room only for this machine.
    if not asyncio.run(token_account_stands(payload, credential, client_ip=client_ip)):
        return None
    return payload


_set_credential_verifier(_a2a_credential_verifier)

import typer
from vaf.cli.cmd import run, models, info, scaffold, generate, automate, debug, git, subagent, workflow, server, security, service, ww, update, memory, secure, setup, a2a, repair, health, usage, top, inbox, outbox, secrets, ssh, ftp, audit
from vaf.cli.cmd import env as env_cmd
from vaf.cli.cmd import users as users_cmd
from vaf.cli.cmd import backup as backup_cmd
from vaf.cli.cmd import profile as profile_cmd
from vaf.cli.cmd import engine as engine_cmd
from vaf.cli.cmd import providers as providers_cmd
from vaf.cli.cmd import devices as devices_cmd
from vaf.cli.cmd import relay as relay_cmd
from vaf.core.session import session_app
from vaf.core.snapshot import snapshot_app
from vaf.cli.cmd.automation import automation_app

app = typer.Typer(
    name="vaf",
    help="VAF - Veyllo Agentic Framework: Local AI tool for developers",
    no_args_is_help=True
)

# ═══════════════════════════════════════════════════════════════════════════════
# MAIN COMMANDS
# ═══════════════════════════════════════════════════════════════════════════════

# First run: create this machine's admin account. Deliberately top-level and
# listed before `run` - it is the first thing a fresh install needs, and burying
# it under a group would hide it from exactly the person looking for it.
app.add_typer(setup.app, name="setup", help="Create the admin account for this machine")

# Start agent (interactive chat)
app.add_typer(run.app, name="run", help="Start the agent")

# Model management
app.add_typer(models.app, name="models", help="Manage models")

app.add_typer(usage.app, name="usage", help="Token usage and spend records")

# Review a code change: findings, proven, with a fix prompt each (vaf.core.code_audit)
app.add_typer(audit.app, name="audit", help="Review a code change: findings with fix prompts")

# Project templates
app.add_typer(scaffold.app, name="scaffold", help="Create project templates")

# Code generation
app.add_typer(generate.app, name="generate", help="Generate code with AI")

# Automation
app.add_typer(automate.app, name="automate", help="Tests, builds, linting")

# Debugging
app.add_typer(debug.app, name="debug", help="AI error analysis")

# Git integration
app.add_typer(git.app, name="git", help="Git with AI support")
# Self-update (check for / apply new VAF releases)
app.add_typer(update.app, name="update", help="Check for and apply VAF updates")

# Session management. Which groups get the door, and why the others deliberately do not:
# docs/security/ENCRYPTION_AT_REST.md, "The doors".
def _terminal_door() -> None:
    """The same door as the interactive run, in front of the chat-reading groups.

    `vaf session export/search/list/load` prints the very chats the encryption
    protects, so gating only `vaf run` left the front door locked and the window
    open. Installed HERE, at the CLI composition point: vaf/core must not import
    vaf.cli (Rule 0c), and a typer callback is the one place that covers every
    subcommand of a group at once.
    """
    import typer as _typer
    from vaf.cli.gate import require_admin_password
    if not require_admin_password():
        raise _typer.Exit(1)


app.add_typer(session_app, name="session", help="Manage conversations",
              callback=_terminal_door)
# The inbox prints the same chats across every channel: the same door.
app.add_typer(inbox.app, name="inbox", help="Your conversations across every channel",
              callback=_terminal_door)
# The outbox prints and sends what the agent prepared: the same door, for the same reason.
app.add_typer(outbox.app, name="outbox", help="Messages your agent prepared and has not sent",
              callback=_terminal_door)
# The credentials the agent's commands may use: the same door, because it writes them.
app.add_typer(secrets.app, name="secrets", help="Credentials your agent's commands may use",
              callback=_terminal_door)
# The agent's own SSH key and servers: the same door, because `key` may create one.
app.add_typer(ssh.app, name="ssh", help="The SSH key and servers your agent uses",
              callback=_terminal_door)
# The FTP servers it confirmed: the same door, because `forget` changes what it trusts.
app.add_typer(ftp.app, name="ftp", help="The FTP servers your agent confirmed",
              callback=_terminal_door)
# The Veyllo App's devices and its relay: the same door, because they cut devices off and
# change the relay's secret.
app.add_typer(devices_cmd.app, name="devices", help="Paired Veyllo App devices",
              callback=_terminal_door)
app.add_typer(relay_cmd.app, name="relay", help="The Veyllo relay for the Veyllo App",
              callback=_terminal_door)
# Sandbox environments hold the owner's code and run commands: the same door.
app.add_typer(env_cmd.app, name="env", help="Your sandbox environments: run, install and test code",
              callback=_terminal_door)
# Backups hold every key of the machine, encrypted to a key this machine has: the same door,
# asked by the group itself, because `restore` proves the person on its own (the admin
# password or the recovery key, which is the way in when that password is gone).
app.add_typer(backup_cmd.app, name="backup", help="Encrypted backups of everything VAF keeps")

# The accounts. NOT behind the group door: `reset-password` is the way back in when the
# admin password is gone, which is the password the door asks for, and the door opens for a
# caller without a terminal. The command demands a person at the terminal and its own proof
# (the admin password or the recovery key); `list` asks the door itself.
app.add_typer(users_cmd.app, name="users", help="The accounts that can sign in to this VAF")

# Snapshot/Undo
app.add_typer(snapshot_app, name="snapshot", help="Code snapshots and undo")

# Scheduled Automations
def _automation_lanes(ctx: typer.Context) -> None:
    """The web UI's listener for the two subcommands that run automations in this process.

    `vaf automation run` and `vaf automation start` store an automation's result in a chat
    and publish it on the event port (vaf/core/automation.py); nothing else in those
    processes imports the web interface, so without its listener a browser that has that chat
    open would see the result only after a reload. The listener posts the bubble to the
    server (its HTTP fallback); the unread mark has no such path from another process.
    Installed HERE, at the CLI composition point, because the engine (vaf/core) does not
    import vaf.cli, and only for those two: the other subcommands run nothing that publishes.
    """
    if ctx.invoked_subcommand in ("run", "start"):
        from vaf.cli.web_listener import install_web_listener
        install_web_listener()


app.add_typer(automation_app, name="automation", help="Time-based task automation",
              callback=_automation_lanes)

# Agent-to-agent rooms: the door a foreign agent walks through
app.add_typer(a2a.app, name="a2a", help="Agent-to-agent rooms: join, talk, read")

# Server/Hosting management
app.add_typer(server.app, name="server", help="Manage local network server mode")
app.add_typer(ww.app, name="ww", help="Whare Wananga tool self-learning (train / inspect)")

# Security diagnostics
app.add_typer(security.app, name="security", help="Run security diagnostics")

# Memory store maintenance (rekey after an encryption-key rotation)
app.add_typer(memory.app, name="memory", help="Memory store maintenance")
app.add_typer(secure.app, name="secure", help="Encryption, keys and database credentials")

# Sub-Agent execution (internal use - for separate terminal windows)
app.add_typer(subagent.app, name="subagent", help="Run sub-agents in separate terminals")

# Workflow execution (internal use - for separate terminal windows)
app.add_typer(workflow.app, name="workflow", help="Run workflows in separate terminals")

# ═══════════════════════════════════════════════════════════════════════════════
# STANDALONE COMMANDS
# ═══════════════════════════════════════════════════════════════════════════════

app.command(name="info")(info.info)
app.command(name="install-gpu")(info.install_gpu)
app.command(name="doctor")(security.doctor)
app.command(name="repair", help="Check and repair the Docker services")(repair.cmd_repair)
app.command(name="health", help="Is this installation healthy (exit 0 ok, 1 degraded, 2 down)")(
    health.cmd_health)
app.command(name="profile", help="Local models or none: what this installation runs itself")(
    profile_cmd.profile_cmd)
app.command(name="engine", help="The local engine: llama.cpp (GGUF) or vLLM")(
    engine_cmd.engine_cmd)
app.command(name="providers", help="Which provider and model does each job")(
    providers_cmd.providers_cmd)

app.command(name="start",   help="Start VAF as a background service")(service.cmd_start)
app.command(name="stop",    help="Stop the VAF background service")(service.cmd_stop)
app.command(name="restart", help="Restart the VAF background service")(service.cmd_restart)
app.command(name="status",  help="Show VAF service status")(service.cmd_status)
app.command(name="top",     help="Live server dashboard: uptime, config, utilization, services")(top.cmd_top)

def _stop_spawned_tray(proc) -> None:
    """Stop the tray we spawned for the dashboard - the whole session, so the
    frontend and supervisor children go down with it (SIGTERM first; the tray's
    own handlers stop the compose stack, same as a foreground Ctrl+C did)."""
    import signal
    from vaf.cli.ui import UI
    UI.info("Stopping VAF...")
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=15)
        UI.success("VAF stopped")
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        UI.warning("VAF did not stop in time - killed")
    try:
        from vaf.cli.cmd.service import _pid_file
        # Only drop the record if it is still OUR child's. Another terminal may
        # have restarted VAF meanwhile (vaf restart / vaf update); deleting that
        # newer service's pid file would make `vaf status` lie and let the next
        # `vaf start` launch a second instance beside it.
        pf = _pid_file()
        if pf.read_text().strip() == str(proc.pid):
            pf.unlink(missing_ok=True)
    except Exception:
        pass


def _reconcile_pid_file(proc, started) -> None:
    """After the start decision, the pid file names the service that runs. Our child
    failed: its pid goes. Another start won: the winner's pid replaces ours. Either
    only while the file still holds OUR child's pid - another launcher may have
    written it since, and that record is not ours to touch."""
    try:
        from vaf.cli.cmd.service import _pid_file
        pf = _pid_file()
        if pf.read_text().strip() != str(proc.pid):
            return
        if started is None:
            pf.unlink(missing_ok=True)
        elif started.pid != proc.pid:
            pf.write_text(str(started.pid))
    except Exception:
        pass


#: How long a spawned tray may take to reach its singleton check (imports, config).
#: Past it the dashboard takes over anyway, saying the service has not answered yet.
SPAWN_ANSWER_TIMEOUT_S = 60.0


def _await_spawned_tray(proc, log):
    """Wait until the spawned tray holds the singleton port. Returns the running
    service (ours, or another start's that won the race), or None after
    reporting why nothing runs. On timeout: a stand-in for our child, with a
    warning, so a slow first start still gets its dashboard."""
    import time
    from vaf.cli.ui import UI
    from vaf.core import instance
    deadline = time.monotonic() + SPAWN_ANSWER_TIMEOUT_S
    UI.info("Starting VAF...")
    while time.monotonic() < deadline:
        running = instance.find_service()
        if running is not None:
            return running
        code = proc.poll()
        if code is not None:
            running = instance.find_service()
            if running is not None:
                return running
            if instance.port_held_by_another():
                UI.error(f"VAF could not start: port {instance.TRAY_SINGLETON_PORT} is taken "
                         "by another program (or by a VAF of another user account).")
            else:
                UI.error(f"VAF exited while starting (exit code {code}). Log: {log}")
            return None
        time.sleep(0.5)
    UI.warning("VAF has not answered yet - the dashboard follows it while it starts.")
    return instance.Instance(pid=proc.pid, mode=instance.MODE_TRAY, recorded=False)


def _run_tray_with_dashboard() -> None:
    """`vaf tray` in a terminal: the real tray runs as a detached child writing
    the service log, and THIS process becomes the live dashboard following it.

    Leaving the dashboard with Ctrl+C stops the tray we spawned - the contract
    of the old foreground tray. An ALREADY running VAF is asked to show its
    window and followed (service.join_running), and leaving that stops nothing
    (we did not start that one).
    Closing the terminal window outright leaves VAF running (own session);
    `vaf stop` ends it.
    """
    from pathlib import Path
    from vaf.cli.cmd.service import _pid_file, join_running
    from vaf.cli.cmd.top import cmd_top
    from vaf.cli.ui import UI
    from vaf.core import instance

    # The strict answer (the singleton port), not the wide finder `vaf stop` uses:
    # the wide one also matches a dashboard left behind by an earlier start, whose
    # command line is this very one, and a start from the app icon then attached
    # to it, opened no window and said nothing (measured on macOS, where every
    # icon start runs through a terminal).
    running = instance.find_service()
    if running is not None:
        join_running(running, dashboard=True)
        return
    if instance.port_held_by_another():
        UI.error(f"Port {instance.TRAY_SINGLETON_PORT} is taken by another program (or by a VAF "
                 "of another user account) - VAF cannot start until it is freed.")
        return

    log = Path.home() / ".vaf" / "logs" / "vaf_run.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as lf:
        proc = subprocess.Popen(
            vaf_command("tray", "--no-top"),
            stdout=lf, stderr=subprocess.STDOUT,
            start_new_session=True, env=child_env(),
        )
    try:
        _pid_file().write_text(str(proc.pid))
    except Exception:
        pass
    # "Started" only once the child holds the singleton port. A child that fails its
    # singleton check exits at once, and the dashboard used to take over anyway,
    # claiming a VAF that did not exist.
    started = _await_spawned_tray(proc, log)
    _reconcile_pid_file(proc, started)
    if started is None:
        return
    if started.pid != proc.pid:
        # Another start won the race; ours exited on its singleton check.
        join_running(started, dashboard=True)
        return
    UI.success(f"VAF tray started (PID {proc.pid}) - dashboard takes over; Ctrl+C stops VAF.")
    try:
        cmd_top(interval=2.0, once=False, logs=True)
    except BaseException:
        # A broken VIEWER must never take the service down: only the deliberate
        # exit (Ctrl+C, which cmd_top swallows into a clean return) stops VAF.
        UI.warning("The dashboard failed - VAF keeps running in the background.")
        UI.info("Reattach with: vaf top    Stop with: vaf stop")
        raise
    else:
        _stop_spawned_tray(proc)


@app.command(name="tray")
def tray_command(
    show_top: bool = typer.Option(True, "--top/--no-top",
                                  help="In an interactive terminal: run the tray in the "
                                       "background and take over the terminal with the "
                                       "live dashboard (vaf top)"),
):
    """Start the VAF System Tray application (Persistent Background Service)."""
    if not isinstance(show_top, bool):
        show_top = True  # direct callers bypass typer; OptionInfo is not an answer

    # `vaf run`'s module sets a Ctrl+C handler for the whole CLI that ends the process at once.
    # The dashboard then never got to stop the VAF it had started, and said that it had failed.
    import signal
    signal.signal(signal.SIGINT, signal.default_int_handler)

    # Interactive terminal: the person WATCHES this terminal, so give them the
    # dashboard with the live log below instead of a raw scrollback. The real
    # tray runs as a detached child writing the service log; Ctrl+C on the
    # dashboard stops VAF, matching the old foreground contract. Every
    # non-interactive lane (systemd, vaf start, vaf.sh, supervisors - all
    # redirect stdout, so no TTY) keeps the classic direct run below.
    if show_top and os.isatty(1) and not os.environ.get("VAF_NATIVE_WRAPPER") \
            and not os.environ.get("VAF_LOG_TO_JOURNAL"):
        _run_tray_with_dashboard()
        return

    def _log_tray_error(msg: str, err: str = ""):
        """Write to logs/tray_startup_YYYY-MM-DD.txt for diagnostics (works even before tray import)."""
        try:
            from vaf.core.log_helper import get_dated_log_path
            fpath = get_dated_log_path("tray_startup", "txt")
            fpath.parent.mkdir(parents=True, exist_ok=True)
            import datetime
            ts = datetime.datetime.now().isoformat()
            with open(fpath, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] {msg}")
                if err:
                    f.write(f" | ERROR: {err}")
                f.write("\n")
        except Exception:
            pass

    # A VAF that already runs is asked from here. This process does not get as far as importing
    # vaf.tray, which arranges for the end of a VAF (its exit and signal handlers stop the model
    # server and the services) and clears away a model server that does not answer yet, whoever
    # started it. Whoever starts VAF without a window asks for none.
    from vaf.core import instance
    if instance.singleton_listening():
        _log_tray_error(f"Port {instance.TRAY_SINGLETON_PORT} is taken - not starting another VAF")
        if os.environ.get(instance.HEADLESS_ENV) == "1":
            print("VAF is already running.")
        else:
            from vaf.cli.cmd.service import join_running
            join_running()
        return

    try:
        _log_tray_error("Tray command started (main.py)")
        # Duplicate stdout/stderr into the service log (fd-level, children
        # included) so `vaf top` can follow a terminal- or desktop-started tray.
        # Skipped when a launcher already redirects to a file or systemd owns
        # the output - see vaf/core/stdio_tee.py for the rule.
        try:
            from vaf.core.stdio_tee import should_tee_stdio, tee_stdio_to_file
            if should_tee_stdio():
                from pathlib import Path as _Path
                tee_stdio_to_file(_Path.home() / ".vaf" / "logs" / "vaf_run.log")
        except Exception:
            pass
        # `vaf start`, the systemd unit and the macOS menu-bar app: no window, no icon
        if os.environ.get("VAF_NATIVE_WRAPPER") == "1":
            from vaf.tray import run_headless
            run_headless()
        else:
            from vaf.tray import run_app
            run_app()
    except ImportError as e:
        _log_tray_error("Tray ImportError", str(e))
        print(f"Error starting tray app: {e}")
        print("The tray/desktop app needs VAF's full dependency set:")
        print('  pip install:      pip install "vaf[all]"')
        print("  source checkout:  pip install -r requirements.txt")
    except Exception as e:
        import traceback
        _log_tray_error("Tray exception", f"{e}\n{traceback.format_exc()}")
        print(f"Tray app error: {e}")

# ═══════════════════════════════════════════════════════════════════════════════
# THEME COMMAND
# ═══════════════════════════════════════════════════════════════════════════════

@app.command(name="theme")
def theme_command(
    name: str = typer.Argument(None, help="Theme name to set"),
    list_themes: bool = typer.Option(False, "--list", "-l", help="List available themes")
):
    """
    Manage terminal themes.
    
    Examples:
        vaf theme --list        # List all themes
        vaf theme dracula       # Set Dracula theme
        vaf theme nord          # Set Nord theme
    """
    from vaf.cli.themes import ThemeManager
    from vaf.cli.tui import TUI
    from vaf.core.terminal_text import TerminalConsole
    from rich.table import Table
    
    console = TerminalConsole()
    
    if list_themes or not name:
        themes = ThemeManager.list_themes()
        current = ThemeManager.current()
        
        table = Table(title="Available Themes", show_header=True)
        table.add_column("Name", style="cyan")
        table.add_column("Description")
        table.add_column("Current")
        
        for theme_name in themes:
            theme_data = ThemeManager.get_theme(theme_name)
            is_current = "✓" if theme_name == current else ""
            table.add_row(
                theme_name,
                theme_data.get("name", theme_name.title()),
                is_current
            )
        
        console.print(table)
        console.print(f"\nUsage: [cyan]vaf theme <name>[/cyan]")
        
    else:
        if ThemeManager.set_theme(name):
            # Show preview
            tui = TUI(name)
            tui.logo_minimal()
            console.print(f"[green]✓ Theme set to: {name}[/green]")
            console.print()
            
            # Preview colors
            theme = ThemeManager.get_theme(name)
            console.print("[bold]Theme Preview:[/bold]")
            console.print(f"  [{theme['primary']}]Primary[/{theme['primary']}] | " +
                         f"[{theme['secondary']}]Secondary[/{theme['secondary']}] | " +
                         f"[{theme['accent']}]Accent[/{theme['accent']}]")
            console.print(f"  [{theme['success']}]Success[/{theme['success']}] | " +
                         f"[{theme['warning']}]Warning[/{theme['warning']}] | " +
                         f"[{theme['error']}]Error[/{theme['error']}]")
        else:
            console.print(f"[red]✗ Theme not found: {name}[/red]")
            console.print(f"Use [cyan]vaf theme --list[/cyan] to see available themes.")

# ═══════════════════════════════════════════════════════════════════════════════
# CHAT COMMAND (MODERN TUI)
# ═══════════════════════════════════════════════════════════════════════════════

@app.command(name="chat")
def chat_command(
    theme: str = typer.Option("vaf", "--theme", "-t", help="UI theme"),
    model: str = typer.Option(None, "--model", "-m", help="Model to use"),
    session: str = typer.Option(None, "--session", "-s", help="Load existing session")
):
    """
    Start interactive chat with modern UI.
    
    Examples:
        vaf chat                  # Start new chat
        vaf chat --theme dracula  # Use Dracula theme
        vaf chat -s abc123        # Resume session
    """
    from vaf.cli.tui import TUI
    from vaf.core.session import SessionManager, Session
    from vaf.cli.themes import ThemeManager
    
    # Set theme
    ThemeManager.set_theme(theme)
    tui = TUI(theme)
    
    # Session management
    manager = SessionManager()
    
    if session:
        try:
            current_session = manager.load(session)
            tui.info(f"Loaded session: {current_session.name}")
        except FileNotFoundError:
            tui.warning(f"Session not found: {session}")
            current_session = manager.new(model=model or "", user_scope_id=None)
    else:
        # `vaf chat` runs for the machine owner: its chats carry no owner, which is that.
        current_session = manager.new(model=model or "", user_scope_id=None)
    
    # Welcome
    tui.clear()
    tui.logo()
    tui.rule("Interactive Chat")
    tui.newline()
    
    # Shortcuts info
    tui.print(f"[{tui.muted}]Commands: /help, /exit, /clear, /theme, /session, /undo[/{tui.muted}]")
    tui.print(f"[{tui.muted}]Press Tab for completion, @ for files[/{tui.muted}]")
    tui.newline()
    
    # Chat loop
    while True:
        try:
            user_input = tui.input_box(
                prompt="Message",
                placeholder="Type your message... (@ for files, / for commands)"
            )
            
            if user_input is None:
                # Ctrl+C or Escape
                break
            
            user_input = user_input.strip()
            
            if not user_input:
                continue
            
            # Handle commands
            if user_input.startswith("/"):
                cmd = user_input[1:].lower().split()[0]
                args = user_input[1:].split()[1:] if len(user_input.split()) > 1 else []
                
                if cmd in ("exit", "quit", "q"):
                    # Save session
                    if current_session.messages:
                        manager.save(current_session)
                        tui.info(f"Session saved: {current_session.id}")
                    break
                    
                elif cmd == "clear":
                    tui.clear()
                    tui.logo_minimal()
                    continue
                    
                elif cmd == "help":
                    tui.panel("""
**Available Commands:**

/exit, /quit    - Exit chat (saves session)
/clear          - Clear screen
/help           - Show this help
/theme <name>   - Change theme
/session list   - List saved sessions
/session save   - Save current session
/undo           - Undo last change
/model <name>   - Switch model
/export <file>  - Export conversation
                    """, title="Help", style="info")
                    continue
                    
                elif cmd == "theme":
                    if args:
                        new_theme = args[0]
                        if ThemeManager.set_theme(new_theme):
                            tui = TUI(new_theme)
                            tui.success(f"Theme changed to: {new_theme}")
                        else:
                            tui.error(f"Theme not found: {new_theme}")
                    else:
                        themes = ", ".join(ThemeManager.list_themes())
                        tui.info(f"Available themes: {themes}")
                    continue
                    
                elif cmd == "session":
                    if args and args[0] == "save":
                        path = manager.save(current_session)
                        tui.success(f"Session saved: {path}")
                    elif args and args[0] == "list":
                        # The owner's conversations; `vaf session list` is the store listing.
                        from vaf import list_sessions
                        sessions = list_sessions(limit=10)
                        if sessions:
                            tui.list_items(
                                [f"{s['id']} - {s['name']} ({s['message_count']} msgs)" for s in sessions],
                                title="Recent Sessions",
                                numbered=True
                            )
                        else:
                            tui.info("No saved sessions")
                    else:
                        tui.info(f"Current session: {current_session.id}")
                    continue
                    
                elif cmd == "undo":
                    from vaf.core.snapshot import Snapshot
                    snap = Snapshot()
                    restored = snap.undo()
                    if snap.problem:
                        tui.warning(snap.problem)
                    elif restored:
                        tui.success(f"Undone to last snapshot{snap.came_back}")
                    else:
                        tui.warning("No snapshot to undo")
                    continue
                    
                elif cmd == "export":
                    if args:
                        filepath = args[0]
                        content = manager.export(current_session, format="markdown")
                        with open(filepath, 'w', encoding='utf-8') as f:
                            f.write(content)
                        tui.success(f"Exported to: {filepath}")
                    else:
                        tui.warning("Usage: /export <filename>")
                    continue
                
                elif cmd in ("listen", "l"):
                    # Speech-to-Text Input
                    captured = tui.listen_overlay()
                    if captured:
                        # Replace user input with captured text and proceed to send
                        user_input = captured
                        # Don't continue - fall through to message processing
                    else:
                        continue
                    
                else:
                    tui.warning(f"Unknown command: /{cmd}")
                    continue
            
            # Add user message to session
            current_session.add_message("user", user_input)
            
            # Display user message
            tui.message_box(user_input, role="user")
            tui.newline()
            
            # TODO: Here you would call the actual LLM
            # For now, show a placeholder response
            with tui.spinner("Thinking..."):
                import time
                time.sleep(0.5)  # Simulated delay
            
            # Placeholder response
            response = f"I received your message: '{user_input[:50]}...'\n\nThis is a placeholder response. The actual LLM integration happens in `vaf run`."
            
            current_session.add_message("assistant", response)
            tui.message_box(response, role="assistant")
            tui.newline()
            
        except KeyboardInterrupt:
            tui.newline()
            if tui.confirm("Exit chat?"):
                if current_session.messages:
                    manager.save(current_session)
                    tui.info(f"Session saved: {current_session.id}")
                break
    
    tui.print(f"\n[{tui.muted}]Goodbye![/{tui.muted}]")

# ═══════════════════════════════════════════════════════════════════════════════
# PROJECT CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

@app.command(name="init")
def init_project(
    language: str = typer.Option("auto", "--lang", "-l", help="Project language"),
    path: str = typer.Option(".", "--path", "-p", help="Project directory")
):
    """
    Initialize a vaf.config.json in the project.
    
    Examples:
        vaf init
        vaf init --lang python
    """
    from vaf.cli.ui import UI
    from vaf.core.project_config import ProjectConfig
    
    config_path = ProjectConfig.init(path, language)
    
    UI.success(f"Configuration created: {config_path}")
    UI.print()
    UI.print("[bold]Contents:[/bold]")
    
    config = ProjectConfig.load(path)
    for key, value in config.items():
        if not key.startswith("_"):
            UI.print(f"  [cyan]{key}[/cyan]: {value}")

# ═══════════════════════════════════════════════════════════════════════════════
# NON-INTERACTIVE PROMPT COMMAND (SCRIPTING)
# ═══════════════════════════════════════════════════════════════════════════════

@app.command(name="prompt")
def prompt_command(
    prompt_arg: str = typer.Argument(None, metavar="PROMPT", help="Prompt text (or use -p)"),
    prompt: str = typer.Option(None, "--prompt", "-p", help="Prompt text (non-interactive)"),
    output_format: str = typer.Option("text", "--output-format", help="text | json | stream-json"),
    session: str = typer.Option(None, "--session", "-s", help="Load an existing session ID"),
    save_session: bool = typer.Option(False, "--save-session", help="Save this interaction as a session"),
):
    """
    Non-interactive mode (scripting).

    Examples:
        vaf prompt "Explain this repo"
        vaf prompt -p "Explain this repo" --output-format json
        vaf prompt -p "Search latest release notes" --output-format stream-json
    """
    # One implementation with `vaf run prompt` (vaf/cli/cmd/run.py): the two copies had
    # drifted, and only the unreachable one bound the local-admin identity.
    from vaf.cli.cmd.run import prompt_once, prompt_text
    prompt_once(prompt_text(prompt_arg, prompt), output_format, session, save_session)

# ═══════════════════════════════════════════════════════════════════════════════
# TRUST COMMAND (Trusted folders / capability gating)
# ═══════════════════════════════════════════════════════════════════════════════

@app.command(name="trust")
def trust_command(
    path: str = typer.Argument(".", help="Folder to trust (default: current directory)"),
    list_trusted: bool = typer.Option(False, "--list", "-l", help="List standing grants: tools allowed always, and trusted folders"),
    remove: str = typer.Option(None, "--remove", "-r", help="Remove a trusted folder by exact path"),
    revoke_tool: str = typer.Option(None, "--revoke-tool", help="Take back a tool's \"always\"; it asks again (a chat grant lives in the running app and is revoked there)"),
    status: bool = typer.Option(False, "--status", help="Show whether current folder is trusted"),
):
    """
    Manage standing grants (the once/chat/always/cancel gate for risky tools) and trusted folders.
    """
    from pathlib import Path
    from vaf.cli.ui import UI
    from vaf.core.trust import is_trusted_dir
    from vaf import list_standing_grants, mark_trusted_dir, revoke_standing_grants

    if list_trusted:
        grants = list_standing_grants()
        if not grants["tools"] and not grants["dirs"]:
            UI.print("No standing grants.")
            raise typer.Exit(0)
        for name, how in grants["tools"].items():
            where = ["always"] if how["always"] else []
            if how["chats"]:
                where.append(f"{how['chats']} chat(s)")
            UI.print(f"- tool {name}: {', '.join(where)}")
        for p in grants["dirs"]:
            UI.print(f"- folder {p}")
        raise typer.Exit(0)

    if revoke_tool:
        if revoke_standing_grants(tools=[revoke_tool.strip()])["tools"]:
            UI.success(f"Revoked: {revoke_tool.strip()} asks again.")
        else:
            UI.warning("That tool had no standing grant.")
        raise typer.Exit(0)

    if remove:
        if revoke_standing_grants(dirs=[remove])["dirs"]:
            UI.success("Removed trusted folder.")
        else:
            UI.warning("Path not found in trusted folders.")
        raise typer.Exit(0)

    p = Path(path).expanduser().resolve()

    if status:
        UI.print(f"Trusted: {'yes' if is_trusted_dir(p) else 'no'}")
        raise typer.Exit(0)

    mark_trusted_dir(p)
    UI.success(f"Trusted folder added: {p}")
    UI.print("Tip: 'always' decisions in the gate will also mark the current folder trusted.")

# ═══════════════════════════════════════════════════════════════════════════════
# QUICK START ALIASES
# ═══════════════════════════════════════════════════════════════════════════════

@app.callback(invoke_without_command=True)
def callback(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", "-v", help="Show version")
):
    """VAF - Veyllo Agentic Framework"""
    if version:
        from vaf.cli.ui import UI
        from vaf import __version__
        UI.print("[cyan bold]VAF[/cyan bold] - Veyllo Agentic Framework")
        UI.print(f"Version: [green]{__version__}[/green]")
        UI.print("https://github.com/Veyllo-Labs/VAF")
        raise typer.Exit()

def main():
    """Entry point for console script."""
    start_library_helper()
    # Log lines on this terminal carry no escape sequences: a record's arguments are often
    # somebody else's text (a sender, a subject, a URL, the browser agent's next goal). Here
    # and not at import: it is a decision for the process this entry point starts, and it
    # puts a handler on the root logger, which a module import must not do to its importer.
    # Every lane VAF starts passes through here (console script, the package folder,
    # the sub-agent children, the frozen bundle).
    from vaf.core.terminal_text import install_terminal_logging
    install_terminal_logging()
    # VAF's narration (the router, the context, the runner's steps) reaches this terminal, and
    # in the server and the tray the service log their stdout is teed into, only through the
    # printer `vaf.cli.tui` registers on the event port when it is imported. Imported here, at
    # the one entry every lane passes, so no lane depends on which command happens to import it.
    import vaf.cli.tui  # noqa: F401
    # The research panel and the librarian header are a second listener, painted from the
    # agents' live views; the agents themselves paint nothing.
    import vaf.cli.agent_panels  # noqa: F401
    # Check if we are running in a Py2App bundle (Frozen)
    if getattr(sys, "frozen", False):
        tray_command()
    else:
        app()

if __name__ == "__main__":
    main()
