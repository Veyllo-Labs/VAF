# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The door for the interactive terminal: authenticate before entering the shield.

VAF's protection model is a shield around the running instance. Inside it, the
agents work unattended - automations fire, channels are answered, compaction
runs, and none of that may depend on someone typing a password after a reboot.
Everything arriving from OUTSIDE authenticates first: the web UI has always had
a login, and the terminal had nothing at all, because "the local user is the
admin" was true when the only local user was the owner.

So this is a DOOR, not a key. It does not unlock anything - the data keys are
machine-held either way - and the honest way to say what it buys is: it stops
the person who sits down at an already-unlocked machine from reading the
owner's chats by typing `vaf`. Against a stolen disk it does nothing; that is
what the at-rest encryption underneath is for.

Two rules follow from the shield model, and both are load-bearing:

- **Only interactive lanes ask.** `vaf run -p`, the tray, the headless runner,
  sub-agent spawns, the workflow engine and every automation run inside the
  shield already; prompting there would mean an unattended machine stops
  working after a reboot, which is the one thing the shield model must not cost.
- **The check is offline.** It verifies an Argon2 hash mirrored into the data
  keyring (vaf/auth/owner_password.py), not the auth database: the Postgres
  container is frequently down on a desktop, and a door that cannot be opened
  when the database is asleep is a lockout, not a security feature.

A third rule closes what the first one opened: a caller without a terminal used to
be let through, and the agent's own commands (host_bash, python_exec) have none, so
`vaf session export`, `vaf outbox send` or `vaf secrets` ran as the machine owner
from any account's agent. Every command VAF starts for the agent carries a mark
(`vaf.core.processes.agent_env`), and the door refuses it before anything else,
whatever the gate setting: the agent is never the person at the terminal, and it has
tools of its own that know whose turn it is.
"""
from __future__ import annotations

import getpass
import logging
import os
import sys
import unicodedata

from vaf.auth import owner_password

logger = logging.getLogger("vaf.cli.gate")

_MAX_ATTEMPTS = 3
_unlocked = False


def is_interactive() -> bool:
    """A human at a terminal, able to answer a prompt.

    STDIN decides, and stdin alone. Requiring stdout to be a tty as well looked
    like the same question and was a way through the door: with a real terminal
    in front of them, a caller only had to redirect output -
    `vaf session export <id> > chat.txt` - and the gate concluded "not
    interactive" and let the export run unchallenged. That is the exact command
    the group gate was added for.

    Redirecting output does not stop anyone from answering: getpass reads the
    terminal directly (/dev/tty on POSIX, the console handle on Windows) and
    writes its prompt there too, so the pipe stays clean and the question still
    reaches the human. A pipeline that feeds stdin - `echo x | vaf ...` - has no
    tty there and is still treated as a script, which is the case this test is
    actually for.
    """
    from vaf.core.terminal_input import person_can_type
    return person_can_type()


def gate_enabled() -> bool:
    try:
        from vaf.core.config import Config
        return bool(Config.get("cli_password_gate", True))
    except Exception:
        return True


def _offer_setup() -> None:
    """No account on this machine yet - offer to create one right here.

    Only reached from the fresh-install branch, so `is_interactive()` has
    already been established: asking is safe.

    Three properties this must keep, because the door is the last thing that
    should ever break a first start:

    - The import of the setup engine happens INSIDE the yes-branch. This module
      is imported by every interactive lane and must stay light and offline
      capable; the setup pulls in Docker and database machinery.
    - Every failure path still lets the caller through. A fresh install has
      always been open (there is nothing to check a password against), and a
      failed or declined setup must not make the door tighter than it was.
    - Any failure to READ the answer counts as "no", not just EOF or Ctrl+C.
      A stdin that claims to be a terminal but cannot be read raises whatever
      the environment feels like - under pytest's capture it is an OSError -
      and none of those may turn a fresh start into a crash.
    """
    print("VAF: no admin account exists on this machine yet.", file=sys.stderr)
    try:
        answer = input("     Create it now? [Y/n] ").strip().lower()
    except Exception:
        print(file=sys.stderr)
        answer = "n"

    if answer in ("", "y", "yes", "j", "ja"):
        try:
            from vaf.cli.cmd.setup import SetupOutcome, run_first_account_setup
            if run_first_account_setup() == SetupOutcome.CREATED:
                return
        except Exception as e:
            logger.debug("The setup offer failed: %s", e)
            print(f"VAF: the setup could not run ({type(e).__name__}). "
                  "Start it yourself with `vaf setup`.", file=sys.stderr)
            return

    print("VAF: you can create it any time with `vaf setup`, or in the web UI.",
          file=sys.stderr)


def refuse_agent_command() -> bool:
    """True, with the reason said, when this process runs inside a command VAF started for
    the agent. Every terminal entry that acts as the machine owner asks it first."""
    from vaf.core.processes import started_by_agent
    if not started_by_agent():
        return False
    print("VAF: this command acts as the machine owner and is for a person at the terminal; "
          "it does not run from the agent's own commands. The agent has its own tools for "
          "this (chats, inbox, outbox, credentials, ssh, ftp, sandbox environments), or the "
          "person runs it in a terminal.", file=sys.stderr)
    return True


def name_to_type(name: str) -> str:
    """An account's name the way it is typed in a command, in quotes when it has blanks. Not
    replaced by question marks: that would name another account. A leading @ is quoted too: PowerShell
    reads @name as a variable. A name no shell reads the way it is written, or that starts with a
    mark for the letter before it, stays NAME (web/lib/resetCommand.ts is the same rule)."""
    name = str(name or "").strip()
    if not name or not (unicodedata.category(name[0])[0] in "LN" or name[0] in "_.@"):
        return "NAME"
    extra = {ch for ch in name if not (unicodedata.category(ch)[0] in "LMN" or ch in "_.@-")}
    if not extra and name[0] != "@":
        return name
    return f'"{name}"' if extra <= set(" '(),+") else "NAME"


def _note_a_temporary_password(stored: str) -> None:
    """Another administrator set the owner's password. Said and not refused: a new one needs the
    database, and the door has to open while that is down."""
    if not owner_password.is_temporary(stored):
        return
    from vaf.core.config import get_local_admin_username
    print("VAF: an administrator set this password. Choose your own in the web interface (sign in, "
          f"or Settings, Account). vaf users reset-password {name_to_type(get_local_admin_username())} "
          "does it too, but also resets 2FA and signs out every device.", file=sys.stderr)


def require_admin_password(*, force: bool = False) -> bool:
    """Ask for the admin password once per process. True = may proceed.

    Refuses a command VAF started for the agent, before anything else (see the module
    docstring). Returns True without asking when there is nothing to verify against (a
    fresh install whose web account was never created), when the gate is turned
    off, or when this is not an interactive terminal. Those are not silent
    weakenings: each is a case where prompting would lock a working setup out
    rather than keep an intruder in.
    """
    global _unlocked
    if refuse_agent_command():
        return False
    if _unlocked and not force:
        return True
    if not gate_enabled():
        return True
    if os.environ.get("VAF_SKIP_PASSWORD_GATE") == "1":
        # The escape hatch for wrappers and service units that ARE inside the
        # shield but still run on a tty (supervisor scripts, systemd with a pty).
        return True
    if not is_interactive():
        return True

    stored, unreadable = owner_password.stored_hash()
    if unreadable:
        print("VAF: the key store cannot be read, so the password cannot be checked. "
              "Refusing to start rather than opening the door on an error.",
              file=sys.stderr)
        return False
    if not stored:
        _offer_setup()
        _unlocked = True
        return True

    from vaf.auth.crypto import verify_password

    for remaining in range(_MAX_ATTEMPTS, 0, -1):
        try:
            entered = getpass.getpass("VAF admin password: ")
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        if entered and verify_password(stored, entered):
            _unlocked = True
            _note_a_temporary_password(stored)
            return True
        print(f"Wrong password. {remaining - 1} attempt(s) left.", file=sys.stderr)

    try:
        from vaf.core.security_events import log_security_event
        log_security_event("cli_password_gate_failed",
                           detail="Three failed admin password attempts at the terminal")
    except Exception:
        pass
    return False
