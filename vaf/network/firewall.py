# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Network Firewall - Cross-Platform Firewall Rules

Creates OS-level firewall rules that open VAF's access port to the admitted networks only.
Supports Windows (netsh), macOS (pf), and Linux (firewalld, ufw, iptables).

This is Layer 1 of the network security model (docs/setup/NETWORK_FEATURES.md). It guards
the port only where the host firewall is on: an installed but switched-off ufw guards
nothing (`host_firewall()` says so), and VAF's own admission check is what refuses then.
"""

import os
import re
import shlex
import subprocess
import logging
import tempfile
import threading
import atexit
from pathlib import Path
from typing import Optional

from vaf.core.platform import Platform

logger = logging.getLogger(__name__)

# Windows: avoid flashing CMD windows when run from pythonw/tray
_WIN_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Skip further netsh attempts in this process after first failure (avoids repeated 0xc0000142 dialogs)
_windows_firewall_skip: bool = False

# Rule/anchor names for identification
FIREWALL_RULE_NAME = "VAF-LocalNetwork"

# What setup_firewall returns when the host firewall is installed but switched off: nothing
# was changed, and nothing guards the port. Not a success; every reader branches on it.
FIREWALL_INACTIVE = "inactive"

# ufw's own switch. World-readable on Ubuntu (measured: -rw-r--r-- root root), never
# translated, so reading it needs no root and parses no command output.
UFW_CONF = "/etc/ufw/ufw.conf"
# ufw's defaults, MANAGE_BUILTINS among them; world-readable as well (measured, Ubuntu 24.04).
# ufw-init sources this file first and ufw.conf after it, so a value in ufw.conf wins.
UFW_DEFAULTS = "/etc/default/ufw"


def ssh_session_port() -> Optional[int]:
    """The port this SSH session came in on (the last field of `SSH_CONNECTION`, which sshd
    sets for the session), or None outside one. ASCII digits in the port range only: a
    hand-set variable is not sshd's, and `str.isdigit` alone passes a superscript two, which
    `int()` then refuses."""
    parts = (os.environ.get("SSH_CONNECTION") or "").split()
    if len(parts) == 4 and parts[3].isascii() and parts[3].isdigit():
        port = int(parts[3])
        if 0 < port < 65536:
            return port
    return None


def ufw_off_advice(ssh_port: Optional[int] = None, *, switch_on: Optional[bool] = None,
                   unit_stopped: Optional[bool] = None,
                   manages_builtins: Optional[bool] = None) -> str:
    """What an operator does about a switched-off ufw; `vaf server provision` and `vaf doctor`
    both say it. SSH and the VPN first: `sudo ufw enable` with no allow for them cuts off the
    session that typed it, and the VPN everybody else comes in through. `ufw allow OpenSSH`
    opens port 22 only (its application profile), so an SSH on another port is named by its
    number: the one this session came in on when it is known.

    The steps follow the state ufw is in, read as `host_firewall()` reads it (`switch_on`:
    ufw's switch may say `ENABLED=yes`; `unit_stopped`: systemd says its unit is `inactive`;
    `manages_builtins`: `ufw_manages_builtins()`), all read here when not given. Measured in
    ufw's own code (0.36, Ubuntu 24.04):
    - `ufw enable` writes the switch and runs `ufw-init start` itself; it never starts or
      enables the unit, and only the unit loads the rules at boot. A stopped unit therefore
      also needs `sudo systemctl enable --now ufw` (its start finds the rules loaded and
      leaves them): until then systemd keeps saying `inactive`, which VAF reads as off, and a
      disabled unit does not load the rules at the next boot.
    - With the switch on and the unit stopped, which is what `systemctl disable --now ufw`
      leaves, `ufw allow` writes the IPv4 rule and then fails reloading the chains the stop
      deleted, before it writes the IPv6 one. `sudo ufw disable` first turns the switch off
      (its stop tolerates the missing chains), so the allows are recorded whole. A switch
      that cannot be read counts as on here: with `MANAGE_BUILTINS=no`, Ubuntu's default,
      `ufw disable` only flushes ufw's own chains and sets ACCEPT policies until the
      `ufw enable` that follows it.
    - With `MANAGE_BUILTINS=yes` ufw's stop and its start both flush every other iptables
      rule as well, Docker's included, and nothing in ufw restores them. There is no gentler
      sequence to give, since every ufw start flushes then (the one at boot too, before
      Docker writes its own), so the advice says so and adds `sudo systemctl restart docker`,
      which writes Docker's rules again; VAF's containers come back by their restart policy
      (`unless-stopped`). When the two files give no certain value (one unreadable, or a
      line `_ufw_settings` cannot be sure of), it says the same as a condition and names
      both files.
    """
    port = ssh_port if ssh_port is not None else ssh_session_port()
    if switch_on is None:
        switch_on = ufw_enabled() is not False
    if unit_stopped is None:
        unit_stopped = _ufw_unit_inactive()
    if manages_builtins is None:
        manages_builtins = ufw_manages_builtins()
    if port == 22:
        ssh = "`sudo ufw allow OpenSSH`"
    elif port:
        ssh = f"`sudo ufw allow {port}/tcp`, the port this SSH session uses"
    else:
        ssh = ("`sudo ufw allow OpenSSH` when it listens on port 22, else "
               "`sudo ufw allow <port>/tcp`")
    disable_first = bool(switch_on and unit_stopped)
    if disable_first:
        steps = ("run `sudo ufw disable` (with ufw's switch on and its unit stopped, "
                 f"`ufw allow` fails), then allow SSH ({ssh})")
    else:
        steps = f"allow SSH first ({ssh})"
    start = "`sudo ufw enable`"
    if unit_stopped:
        start += (" and `sudo systemctl enable --now ufw` (`ufw enable` does not start a "
                  "stopped unit, and only the unit loads the rules at boot)")
    advice = ("If the hosting provider's firewall or the router keeps the port closed, that is "
              f"enough. Otherwise {steps} and the VPN's own port (WireGuard: "
              "`sudo ufw allow 51820/udp`, or the ListenPort its configuration names; another "
              f"VPN: its own port), then {start}, then `sudo -v && vaf server provision`.")
    if manages_builtins is not False:
        flushes = ("`ufw disable` and `ufw enable` also flush" if disable_first
                   else "`ufw enable` also flushes")
        why = ("This ufw manages the built-in chains (`MANAGE_BUILTINS=yes`), so "
               if manages_builtins else
               "If `MANAGE_BUILTINS` ends up `yes` (set in /etc/default/ufw, or in "
               "/etc/ufw/ufw.conf, which is read last and wins), ")
        advice += (f" {why}{flushes} every other iptables rule, Docker's included: run "
                   "`sudo systemctl restart docker` after `sudo ufw enable` so Docker writes "
                   "its rules again.")
    return advice


def _sources(*, narrow_lan: bool = False) -> list:
    """The source networks to open, from the one admission decision (binding.inbound_policy)."""
    from vaf.network.binding import firewall_sources
    return firewall_sources(narrow_lan=narrow_lan)


# One elevation attempt per (port, port_frontend, sources) per PROCESS. Deliberate: a
# backend restart (a settings toggle) runs the setup again while an earlier attempt may
# still sit on its dialog, and the CLI and the web settings apply it too - without this
# claim the user can face TWO password dialogs for one change, and a CANCELLED dialog
# chains straight into the next one. The claim is taken at ENTRY (not on success) so a
# racing second call is deduplicated even while the first attempt still sits on the
# open dialog.
# Failures are deliberately not retried in-process for the same sources: a second
# unprompted dialog is exactly the annoyance this guards against. A change of the
# admitted networks is a new key, so an admin's change is applied without a restart.
# NAMED BOUNDARY, the second port: with TLS off it is `local_network_port_frontend`, on which
# nothing of VAF listens any more (the backend serves the web interface on its own port). It
# stays in the pair because a different pair is a new key, and a new key asks for the
# password again on every machine that already answered it.
_attempted_ports: dict = {}   # {(port, frontend, sources): "present"|"created"|True|False|None}
_attempt_lock = threading.Lock()
# Access ports whose "cannot gain root" line this process already wrote. Deliberate: the
# line states a fact of the process that does not change during its life, so a backend
# restart and every later re-apply for the same port add nothing to the journal; the
# per-change message belongs to the CLI and the web settings, which say it themselves.
_no_root_reported: set = set()


def apply_lan_firewall(log=None):
    """Open the access port for the admitted networks, if network mode and the firewall
    step are on. The one place both callers go through: the server's startup and a
    change of the admitted networks (vaf/tray.py). Blocking (it may wait for a password
    dialog), so callers run it in a thread. Returns what `setup_firewall` returned, or
    None when it was not asked to run. A process that cannot gain root at all (see
    `elevation_unavailable`, the server's systemd service) changes nothing and says so
    once per access port."""
    from vaf.core.config import Config
    say = log or (lambda msg: logger.info(msg))
    if not (Config.get_bool("local_network_enabled", False)
            and Config.get_bool("local_network_firewall_enabled", True)):
        return None
    from vaf.network.binding import resolve_lan_access_ports
    # In-process caller: wait for the proxy to report the port it ACTUALLY bound
    # (443->8443 fallback) instead of trusting the configured value.
    port, port_frontend = resolve_lan_access_ports(wait_for_proxy=True)
    result = setup_firewall(port, port_frontend)
    if result == "present":
        # No elevation ran: the rules were already in place. Kept apart from "created"
        # so a password dialog can be attributed from the log.
        say(f"Firewall rule already in place for port {port} - no password dialog needed")
    elif result == "in_flight":
        # An earlier call in this process is running this very setup; it reports the outcome.
        say(f"Firewall setup for port {port} is already running in this process")
    elif result == FIREWALL_INACTIVE:
        # Nothing was changed, so there is nothing to remove at exit either.
        say(f"Firewall not changed for port {port}: ufw is installed but switched off, so "
            "this machine's firewall does not guard the port. VAF's own admission check still "
            "refuses addresses it does not admit.")
    elif result:
        register_cleanup_on_exit()
        say(f"Firewall rules created for ports {port}, {port_frontend}")
    else:
        reason = elevation_unavailable()
        if reason:
            with _attempt_lock:
                first = port not in _no_root_reported
                _no_root_reported.add(port)
            if first:
                say(f"Firewall not changed for port {port}: this process cannot gain root "
                    f"({reason}). The installer and `vaf server provision` open it from a "
                    "login shell; a hosting provider's firewall needs nothing from VAF.")
        else:
            say(f"Firewall setup skipped for ports {port}, {port_frontend} - needs elevated "
                "privileges. Open the port manually for the networks `vaf server status` lists.")
    return result


def setup_firewall(port: int, port_frontend: int = 3000):
    """
    Setup OS firewall rules for network access.

    Creates rules that:
    - Allow connections from the admitted networks (binding.firewall_sources: the
      local networks or, with "VPN only", the VPN networks, plus an admin's additions)
    - Allow localhost connections
    - Block all other incoming connections on the specified ports

    Args:
        port: Backend port (default 8001)
        port_frontend: Frontend port (default 3000)

    Returns:
        Truthy if the rules are in place: "present" when nothing had to run
        (the marker says this install already set the rule up), "created" when
        the Linux firewalld path actually elevated, True from the other
        platform paths, "in_flight" when an earlier call in this process is
        still on the dialog. FIREWALL_INACTIVE ("inactive") when ufw is installed but switched
        off: nothing was changed and nothing guards the port, so it is not a
        success, and every reader branches on it before it tests truthiness.
        False on failure - INCLUDING a repeat call after this process
        already failed, so a cancelled dialog can never be logged as success.
    """
    # Both lists: firewalld opens the narrow one (the LAN subnet, a WireGuard /24), the
    # other backends the wide one, and a change can show in one only - a network an
    # admin adds inside 10.0.0.0/8 leaves the wide list as it was.
    # Unreadable admitted networks: nothing is applied, and nothing is recorded, so the
    # next call (the next start, the next admission change) tries again. No platform
    # setup runs either - every backend reads the same lists and would fail the same way.
    try:
        sources = (tuple(_sources()), tuple(_sources(narrow_lan=True)))
    except Exception as e:
        logger.warning("firewall: admitted networks unreadable (%s); no firewall rule was "
                       "applied, the next setup tries again", e)
        return False
    key = (int(port), int(port_frontend), sources)
    with _attempt_lock:
        if key in _attempted_ports:
            # Report what the first attempt ACTUALLY did, never a blanket
            # "present": if the user cancelled the dialog, a second call
            # would otherwise make the log say the rule is in place when the
            # port is closed. "in_flight" means the first attempt has not
            # answered yet (the dialog is still open).
            prior = _attempted_ports[key]
            logger.info("firewall: setup for ports %s already attempted in this "
                        "process (result: %s) - not asking again", key, prior)
            return prior if prior is not None else "in_flight"
        _attempted_ports[key] = None
    result = False
    try:
        if Platform.is_windows():
            result = _setup_firewall_windows(port, port_frontend)
        elif Platform.is_macos():
            result = _setup_firewall_macos(port, port_frontend)
        elif Platform.is_linux():
            result = _setup_firewall_linux(port, port_frontend)
        else:
            logger.warning(f"Unsupported platform for firewall: {Platform.current()}")
    except Exception as e:
        logger.error(f"Failed to setup firewall: {e}")
        result = False
    with _attempt_lock:
        _attempted_ports[key] = result
    return result


def cleanup_firewall() -> bool:
    """
    Remove VAF firewall rules.
    
    Should be called when:
    - Local Network mode is disabled
    - Application exits
    
    Returns:
        True if cleanup was successful
    """
    try:
        if Platform.is_windows():
            return _cleanup_firewall_windows()
        elif Platform.is_macos():
            return _cleanup_firewall_macos()
        elif Platform.is_linux():
            return _cleanup_firewall_linux()
        else:
            return False
    except Exception as e:
        logger.error(f"Failed to cleanup firewall: {e}")
        return False


def is_firewall_configured() -> bool:
    """
    Check if VAF firewall rules are currently active.
    
    Returns:
        True if firewall rules exist
    """
    try:
        if Platform.is_windows():
            result = subprocess.run(
                ['netsh', 'advfirewall', 'firewall', 'show', 'rule', f'name={FIREWALL_RULE_NAME}'],
                capture_output=True,
                text=True,
                creationflags=_WIN_CREATE_NO_WINDOW,
            )
            return result.returncode == 0 and FIREWALL_RULE_NAME in result.stdout
        elif Platform.is_macos():
            anchor_path = Path("/etc/pf.anchors/vaf")
            return anchor_path.exists()
        elif Platform.is_linux():
            result = subprocess.run(
                ['iptables', '-L', 'INPUT', '-n', '--line-numbers'],
                capture_output=True,
                text=True
            )
            return 'VAF' in result.stdout or 'vaf' in result.stdout.lower()
        return False
    except Exception:
        return False


# ═══════════════════════════════════════════════════════════════════════════════
# WINDOWS IMPLEMENTATION
# ═══════════════════════════════════════════════════════════════════════════════

def _setup_firewall_windows(port: int, port_frontend: int) -> bool:
    """
    Create Windows Firewall rules for LAN-only access.

    Uses netsh advfirewall to create inbound rules.
    """
    global _windows_firewall_skip
    if _windows_firewall_skip:
        logger.info("Skipping Windows Firewall setup - a previous netsh attempt in this process failed")
        return False
    logger.info("Setting up Windows Firewall rules for local network access")
    
    # First, remove any existing rules
    _cleanup_firewall_windows()
    
    # The admitted networks plus this machine, comma separated.
    remote_ips = ",".join([*_sources(), "127.0.0.1"])
    
    ports = [port, port_frontend]
    
    for p in ports:
        # Create allow rule for private IPs
        allow_cmd = [
            'netsh', 'advfirewall', 'firewall', 'add', 'rule',
            f'name={FIREWALL_RULE_NAME}-Allow-{p}',
            'dir=in',
            'action=allow',
            f'localport={p}',
            'protocol=tcp',
            f'remoteip={remote_ips}'
        ]
        
        try:
            result = subprocess.run(
                allow_cmd, capture_output=True, text=True, creationflags=_WIN_CREATE_NO_WINDOW
            )
        except Exception as e:
            logger.error(f"Failed to run netsh (firewall): {e}")
            _windows_firewall_skip = True
            return False
        if result.returncode != 0:
            err_detail = (result.stderr or result.stdout or "").strip()
            logger.error(f"Failed to create allow rule on port {p}: {err_detail}")
            _windows_firewall_skip = True
            return False
    logger.info(f"Windows Firewall allow rules created for ports {ports}")
    return True


def _cleanup_firewall_windows() -> bool:
    """Remove Windows Firewall rules."""
    logger.info("Cleaning up Windows Firewall rules")
    
    # Delete known rule names with our prefix (legacy + current ports)
    for rule_type in ['Allow', 'Block']:
        for port in [443, 8443, 8001, 8005, 3000]:
            subprocess.run(
                ['netsh', 'advfirewall', 'firewall', 'delete', 'rule',
                 f'name={FIREWALL_RULE_NAME}-{rule_type}-{port}'],
                capture_output=True,
                creationflags=_WIN_CREATE_NO_WINDOW,
            )
    
    return True


# ═══════════════════════════════════════════════════════════════════════════════
# MACOS IMPLEMENTATION
# ═══════════════════════════════════════════════════════════════════════════════

def _setup_firewall_macos(port: int, port_frontend: int) -> bool:
    """
    Create macOS pf firewall rules for LAN-only access.
    
    Uses pf (packet filter) via pfctl.
    Note: Requires root privileges to modify pf rules.
    """
    logger.info("Setting up macOS pf rules for local network access")
    
    # Build pf rules
    ports_spec = f"{{{port}, {port_frontend}}}"
    allow = "".join(f"pass in quick proto tcp from {cidr} to any port {ports_spec}\n"
                    for cidr in _sources())
    rules = (
        "# VAF Local Network Rules - Auto-generated\n"
        "# Allow localhost\n"
        f"pass in quick on lo0 proto tcp to any port {ports_spec}\n"
        "\n"
        "# Allow the admitted networks (vaf/network/binding.py inbound_policy)\n"
        f"{allow}"
        "\n"
        "# Block everything else on these ports\n"
        f"block in quick proto tcp to any port {ports_spec}\n"
    )
    
    try:
        # Write anchor file
        anchor_path = Path("/etc/pf.anchors/vaf")
        
        # Need to use sudo for /etc
        with tempfile.NamedTemporaryFile(mode='w', suffix='.conf', delete=False) as f:
            f.write(rules)
            temp_path = f.name
        
        # Copy to /etc/pf.anchors (requires sudo)
        result = subprocess.run(
            ['sudo', '-n','cp', temp_path, str(anchor_path)],
            capture_output=True,
            text=True
        )
        
        Path(temp_path).unlink()  # Clean up temp file
        
        if result.returncode != 0:
            logger.warning(f"Failed to create pf anchor (may need sudo): {result.stderr}")
            return False
        
        # Load the anchor
        subprocess.run(['sudo', '-n','pfctl', '-a', 'vaf', '-f', str(anchor_path)], capture_output=True)
        
        # Enable pf if not already enabled
        subprocess.run(['sudo', '-n','pfctl', '-e'], capture_output=True)
        
        logger.info("macOS pf rules created successfully")
        return True
        
    except Exception as e:
        logger.error(f"Failed to setup macOS firewall: {e}")
        return False


def _cleanup_firewall_macos() -> bool:
    """Remove macOS pf rules."""
    logger.info("Cleaning up macOS pf rules")
    
    try:
        # Flush the vaf anchor
        subprocess.run(['sudo', '-n','pfctl', '-a', 'vaf', '-F', 'all'], capture_output=True)
        
        # Remove anchor file
        anchor_path = Path("/etc/pf.anchors/vaf")
        if anchor_path.exists():
            subprocess.run(['sudo', '-n','rm', str(anchor_path)], capture_output=True)
        
        return True
    except Exception as e:
        logger.error(f"Failed to cleanup macOS firewall: {e}")
        return False


# ═══════════════════════════════════════════════════════════════════════════════
# LINUX IMPLEMENTATION
# ═══════════════════════════════════════════════════════════════════════════════

def ufw_enabled(paths: Optional[tuple] = None) -> Optional[bool]:
    """Whether ufw is switched on, read the way ufw-init reads it: /etc/default/ufw, then
    /etc/ufw/ufw.conf, the last assignment wins. True for `ENABLED=yes` or `ENABLED=YES` (the
    two words ufw-init's start accepts), False for any other value or no such line, None when
    a file is missing, empty or unreadable, or holds a line `_ufw_settings` cannot be sure of.

    Both files, because ufw-init runs under `set -e` and sources /etc/default/ufw between its
    two reads of ufw.conf: a line the shell fails on there aborts the start, and ufw stays off
    while ufw.conf alone says on (measured in dash: `IPV6 = yes` and a CRLF copy of the file
    each exit 127). An `ENABLED=yes` that sits in /etc/default/ufw alone switches ufw on.

    Deliberately not systemd's answer: on Ubuntu 24.04 `systemctl is-active ufw` says
    `active` and `is-enabled` says `enabled` while ufw itself is off (measured on a server
    whose ufw.conf said `ENABLED=no`), because the unit only loads the rules ufw would use.
    Not `ufw status` either: it needs root and prints translated text. The files are read by
    the shell's rules, because ufw-init sources them and that start is what loads the rules
    at boot: `enabled=yes` is another variable, `ENABLED=yes#note` is the value `yes#note`.
    """
    settings = _ufw_settings(*(paths or (UFW_DEFAULTS, UFW_CONF)))
    value = None if settings is None else _setting(settings, "ENABLED")
    if value is None:
        return None
    return value in ("yes", "YES")


def ufw_manages_builtins(paths: Optional[tuple] = None) -> Optional[bool]:
    """Whether ufw manages the built-in chains (`MANAGE_BUILTINS=yes`), read the way
    ufw-init reads it: /etc/default/ufw, then ufw.conf, the last assignment wins, and only
    the exact word `yes` counts (ufw-init compares `= "yes"`). None when a file cannot be
    read or `_ufw_settings` cannot be sure of it.

    It decides what `ufw disable` and `ufw enable` do to rules that are not ufw's: with `yes`
    both run `flush_builtins` (ufw-init-functions, in `ufw_stop` and `ufw_start`), which
    flushes every built-in chain and deletes every other chain, Docker's included. Ubuntu
    ships `no`, and then ufw touches only its own chains.
    """
    settings = _ufw_settings(*(paths or (UFW_DEFAULTS, UFW_CONF)))
    value = None if settings is None else _setting(settings, "MANAGE_BUILTINS")
    if value is None:
        return None
    return value == "yes"


# Characters that take a word out of the plain subset this reader follows: expansions, the
# backslash, operators, redirections, globs, tilde. A line holding one is not read further.
_SHELL_UNSURE = frozenset("$`\\;&|<>(){}*?[]~!")
# The key `_ufw_settings` uses for "every name": a line outside the plain subset was read, so
# no value is certain any more.
_UNSURE = "*"


def _shell_words(line: str):
    """One line split into words the way the shell splits a simple command, or None outside
    the plain subset. Words end at unquoted blanks (space, tab: a carriage return is part of
    the word, as in the shell); `'...'` is literal, `"..."` too unless it holds `$`, a
    backquote or a backslash, and adjacent pieces join (`"ye"s` is `yes`); `#` opens a
    comment only at the start of a word, so `yes#note` is one value. Returns
    `(raw, value)` pairs, raw being the word as written."""
    words, i, n = [], 0, len(line)
    while i < n:
        if line[i] in " \t":
            i += 1
            continue
        if line[i] == "#":
            break
        start, value = i, []
        while i < n and line[i] not in " \t":
            c = line[i]
            if c in "'\"":
                end = line.find(c, i + 1)
                inner = line[i + 1:end]
                if end < 0 or (c == '"' and any(ch in inner for ch in "$`\\")):
                    return None
                value.append(inner)
                i = end + 1
            elif c in _SHELL_UNSURE:
                return None
            else:
                value.append(c)
                i += 1
        words.append((line[start:i], "".join(value)))
    return words


def _ufw_settings(*paths: str) -> Optional[dict]:
    """The variables ufw's shell-sourced config files set, read in order the way ufw-init
    sources them (`. /etc/default/ufw`, then `. /etc/ufw/ufw.conf`), or None when one cannot
    be read or is empty (ufw-init-functions sources a file only when `[ -s ]` holds and
    aborts the start otherwise). Measured against dash, the shell ufw-init runs under on
    Ubuntu:
    - names are case-sensitive: `enabled=yes` is another variable than `ENABLED`;
    - a line is followed only when it is blank, a comment, or nothing but `NAME=value` words
      (`A=1 B=2` sets both); `NAME=value command` sets NAME for that command only, and
      `NAME = value` runs a command, so neither assigns.
    Any other line (a command, an expansion, `if`, a quote the reader does not follow) may
    change anything after it, an `if` block's assignments included, so from there on every
    name reads as unknown (`_setting` answers None): a doubtful file is never read as on."""
    settings: dict = {}
    for path in paths:
        try:
            data = Path(path).read_bytes()
        except OSError:
            return None
        if not data:
            return None
        text = data.decode("utf-8", "replace")
        if _UNSURE in settings:
            continue
        for line in text.split("\n"):
            words = _shell_words(line)
            names = [raw.partition("=")[0] for raw, _ in words or ()]
            if words is None or not all(
                    "=" in raw and name.isascii() and name.isidentifier()
                    for (raw, _), name in zip(words, names)):
                settings = {_UNSURE: None}
                break
            for (_, value), name in zip(words, names):
                settings[name] = value[len(name) + 1:]
    return settings


def _setting(settings: dict, name: str) -> Optional[str]:
    """A variable's value after `_ufw_settings`: "" when nothing set it (the shell's unset),
    None when the files left it unknown."""
    if _UNSURE in settings:
        return None
    return settings.get(name, "")


def _ufw_installed() -> bool:
    try:
        if subprocess.run(['which', 'ufw'], capture_output=True).returncode == 0:
            return True
    except Exception:
        pass
    return os.path.exists(UFW_CONF)


def _ufw_unit_state() -> str:
    """systemd's state of ufw's unit (`active`, `inactive`, `failed`, `activating`, ...): one
    of systemd's fixed words, not translated text, and "unknown" for an answer that is not
    one plain word. "" when systemctl is missing or prints nothing (no systemd)."""
    try:
        r = subprocess.run(['systemctl', 'is-active', 'ufw'], capture_output=True, timeout=5)
    except Exception:
        return ""
    state = (r.stdout or b"").decode("ascii", "replace").strip()
    if state and not (state.isascii() and state.isalpha() and state.islower()):
        return "unknown"
    return state


def _ufw_unit_inactive() -> bool:
    """Whether systemd says ufw's unit is `inactive`. Only that answer counts as off: `active`
    proves nothing (Ubuntu 24.04 says it while ufw.conf says `ENABLED=no`), but `inactive`
    is what `systemctl disable --now ufw` leaves, and that stop flushes ufw's rules
    (`ufw-init stop`) while ufw.conf keeps `ENABLED=yes`. False when systemctl is missing or
    does not answer. Any other state but `active` (`failed`, `activating`, `unknown`) is not
    off but unconfirmed (`ufw_switch_unconfirmed`)."""
    return _ufw_unit_state() == "inactive"


def _linux_host_firewall() -> str:
    if _firewalld_running():
        return "firewalld"
    if _ufw_installed():
        return "ufw_off" if ufw_enabled() is False or _ufw_unit_inactive() else "ufw"
    return "iptables"


def host_firewall() -> Optional[str]:
    """Which host firewall guards this machine: "firewalld" (running), "ufw" (installed and
    on, or its switch unreadable or not certain), "ufw_off" (installed but switched off, or
    its unit stopped: it guards nothing), "iptables" (neither), or None off Linux. The one
    answer for the setup and `vaf doctor`.

    A switched-off ufw is its own answer because rules added to it do nothing: VAF used to
    take ufw whenever the binary existed and report the port as opened (measured on an
    Ubuntu server: allows for the access port and 8001 recorded, ufw off). A ufw that is
    switched on but whose unit systemd reports `inactive` counts as off too
    (`_ufw_unit_inactive`): after `systemctl disable --now ufw` its rules are gone and it
    does not come back at the next boot.

    NAMED BOUNDARY: a switch that cannot be read with certainty (`ufw_enabled()` is None)
    still answers "ufw", so the setup adds its allow rule: ufw applies it at once to its own
    chains when its own command reads the switch as on and only records it otherwise (a
    switch line the command reads differently from the shell is unconfirmed, see
    `_ufw_command_reads_on`); answering "ufw_off" instead
    would leave the port closed to VPN clients on a ufw that is on. Besides its own allows
    and deletes the setup runs nothing on ufw, no `ufw reload` in particular (see
    `_setup_firewall_linux_ufw`). What is not known is never reported as guarded:
    `ufw_switch_unconfirmed()` tells provision and `vaf doctor` to say so and how to check.
    """
    if not Platform.is_linux():
        return None
    return _linux_host_firewall()


# The pattern ufw's own command reads its config files with (backend.py `_get_defaults`,
# ufw 0.36): a line counts only when it starts with NAME=value or NAME="value".
_UFW_COMMAND_LINE = re.compile(r'^\w+="?\w+"?')


def _ufw_command_reads_on(paths: Optional[tuple] = None) -> Optional[bool]:
    """Whether ufw's own command takes its switch as on. It does not read the files by the
    shell's rules but line by line with its own pattern: names lowercased, the text after the
    first `=` lowercased and stripped of quotes, the last line wins. Measured with those lines
    of ufw 0.36: `ENABLED=yes # note` gives `yes # note`; `ENABLED='yes'`, a leading blank
    and `A=1 ENABLED=yes` give nothing; `enabled=no` after `ENABLED=yes` gives `no`. Each is
    off for the command and on for the shell, so ufw-init loads the rules at boot while
    `ufw allow` only records a rule until ufw next starts. None when a file cannot be read."""
    values: dict = {}
    for path in paths or (UFW_DEFAULTS, UFW_CONF):
        try:
            text = Path(path).read_bytes().decode("utf-8", "replace")
        except OSError:
            return None
        # ufw opens the files in text mode: universal newlines.
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            if _UFW_COMMAND_LINE.search(line):
                parts = line.strip().split("=")
                values[parts[0].lower()] = parts[1].lower().strip("\"'")
    return values.get("enabled") == "yes"


def ufw_switch_unconfirmed(engine: Optional[str] = None) -> Optional[str]:
    """Why `host_firewall()` answers "ufw" while VAF cannot confirm that ufw guards anything,
    or None when nothing is in doubt:
    - its switch could not be read with certainty, by the shell's rules (`ufw_enabled()`) or
      by ufw's own command's (`_ufw_command_reads_on()`), or it reads as off by now;
    - ufw's own command reads the switch as off while the shell reads it as on
      (`_ufw_command_reads_on`), so `ufw allow` only records the rule until ufw next starts;
    - systemd reports its unit in a state other than `active`: `failed` is what ufw-init's
      start leaves when it aborts at boot, `activating` or `unknown` say no more, so which of
      ufw's rules are loaded is not known.
    A switch read as off or a unit read as `inactive` makes `host_firewall()` answer
    "ufw_off"; here they mean the state changed after the caller read `engine`, and a stop
    flushes ufw's rules, so neither is confirmed. A host without systemd (no systemctl, or no
    answer) is not counted: that would flag every ufw on such a host, and systemd's answer is
    only one of the signals here.
    The allow rule is added all the same; provision and `vaf doctor` put this reason in
    their warning instead of reporting the port as guarded, and both name `sudo ufw status`
    as the check. `engine` is `host_firewall()`'s answer when the caller already has it."""
    if (engine or host_firewall()) != "ufw":
        return None
    switch = ufw_enabled()
    command = _ufw_command_reads_on() if switch else None
    if switch is None or (switch and command is None):
        return (f"{UFW_DEFAULTS} or {UFW_CONF} could not be read with certainty (a file "
                "missing, empty or unreadable, or a line other than plain assignments)")
    if not switch:
        return "its switch reads as off (`ENABLED` is not `yes`)"
    if not command:
        return ("ufw's own command reads its ENABLED line as off (write it as `ENABLED=yes`, "
                "the form `ufw enable` writes), so it only records the rule until ufw next "
                "starts")
    state = _ufw_unit_state()
    if state not in ("", "active"):
        return f"systemd reports its unit as {state} (`systemctl status ufw` says why)"
    return None


def _setup_firewall_linux(port: int, port_frontend: int):
    """
    Open the access port on Linux with the host firewall that guards the machine
    (`host_firewall()`): firewalld, ufw or iptables. A switched-off ufw gets nothing and the
    answer is FIREWALL_INACTIVE. Note: requires root privileges.
    """
    logger.info("Setting up Linux firewall rules for local network access")
    engine = _linux_host_firewall()

    # Prefer firewalld when it's the active firewall (most modern Linux desktops). It supports a clean,
    # LAN-subnet-scoped rich rule and, crucially, pkexec elevation, which pops a NATIVE password dialog
    # in desktop mode instead of a dead `sudo` TTY prompt. iptables/ufw stay as the fallback.
    if engine == "firewalld":
        return _setup_firewall_linux_firewalld(port, port_frontend)

    # Every branch below runs `sudo -n`, which cannot work in a process that cannot gain
    # root; asking anyway only puts sudo's refusal into the journal at every start.
    reason = elevation_unavailable()
    if reason:
        logger.info("firewall: not running ufw or iptables, this process cannot gain root (%s)", reason)
        return False

    if engine == "ufw_off":
        logger.info("firewall: ufw is installed but switched off; no rule added for ports %s, %s",
                    port, port_frontend)
        return FIREWALL_INACTIVE
    if engine == "ufw":
        return _setup_firewall_linux_ufw(port, port_frontend)

    # Use iptables directly
    return _setup_firewall_linux_iptables(port, port_frontend)


# ── firewalld backend (modern Linux): LAN-subnet rich rule + pkexec GUI elevation ────────────────────

def _firewalld_running() -> bool:
    """True only if firewalld is installed AND running (so we don't try rich rules on an iptables-only box).

    Asks systemd, NOT `firewall-cmd --state`. Measured live (openSUSE): even
    `--state` is polkit action org.fedoraproject.FirewallD1.config, i.e. a root
    password dialog for an unprivileged caller - it was the last remaining
    prompt after the query was replaced by the marker file, firing on every
    start before the marker was even consulted. `systemctl is-active` is a
    plain status read with no polkit gate. Without systemctl (non-systemd box)
    this returns False and the iptables/ufw fallback takes over - `sudo -n`
    there fails fast and never prompts, which is the acceptable direction."""
    try:
        if subprocess.run(['which', 'firewall-cmd'], capture_output=True).returncode != 0:
            return False
        r = subprocess.run(['systemctl', 'is-active', '--quiet', 'firewalld'],
                           capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def _firewalld_zone_of(interface: str) -> Optional[str]:
    """The zone an interface is in, or None when it is in none. A free lookup for an
    unprivileged caller (only firewalld's CONFIG reads are polkit-gated)."""
    try:
        r = subprocess.run(['firewall-cmd', '--get-zone-of-interface', interface],
                           capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:
        pass
    return None


def _firewalld_zones() -> list:
    """Every zone a client's packet can be judged in: the zone of each LAN and VPN
    interface, and the default zone, which takes the interfaces in no zone (a fresh
    WireGuard or Tailscale interface usually is). A rule is restricted to its source
    either way, so putting it in one more zone admits nobody else."""
    zones = set()
    try:
        from vaf.network.binding import local_interfaces
        for iface in local_interfaces():
            zone = _firewalld_zone_of(iface.name)
            if zone:
                zones.add(zone)
    except Exception as e:
        logger.debug("firewalld: interface zones unreadable: %s", e)
    try:
        r = subprocess.run(['firewall-cmd', '--get-default-zone'], capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            zones.add(r.stdout.strip())
    except Exception:
        pass
    return sorted(zones) or ['public']


def _firewalld_rich_rule(subnet: str, port: int) -> str:
    return (f'rule family="ipv4" source address="{subnet}" '
            f'port port="{port}" protocol="tcp" accept')


def _firewalld_rules(port: int) -> list:
    """The (zone, rich rule) pairs that admit the admitted networks to `port`: the LAN
    subnets this machine sits on (never all of RFC 1918), the admitted VPN networks
    and an admin's additions, each in every zone of `_firewalld_zones`."""
    sources = _sources(narrow_lan=True)
    return sorted((zone, _firewalld_rich_rule(src, port))
                  for zone in _firewalld_zones() for src in sources)


def _firewalld_marker_path() -> Path:
    from vaf.core.config import Config
    return Config.APP_DIR / "firewalld_lan.json"


def _firewalld_marker_read() -> Optional[list]:
    """The (zone, rule) pairs this install put in place, or None when it has no record.

    The marker REPLACES asking firewalld: an unprivileged
    `firewall-cmd --query-rich-rule` is a CONFIG read, and distros ship that
    polkit action as auth_admin_keep (measured live on openSUSE:
    `org.fedoraproject.FirewallD1.config.info` = auth_admin_keep, only the
    runtime `.info` action is free) - so the presence CHECK itself raised the
    root password dialog on every app start, which is exactly what this
    function exists to avoid. The marker can go stale if a rule is removed
    behind our back; the failure direction is then a CLOSED port (safe), and
    deleting the marker file or toggling Local Network re-runs the setup.
    A marker from before the rule sets ({"zone", "rule"}) reads as a set of one."""
    try:
        import json
        data = json.loads(_firewalld_marker_path().read_bytes().decode("utf-8"))
        if isinstance(data.get("rules"), list):
            return sorted((str(z), str(r)) for z, r in data["rules"])
        if data.get("zone") and data.get("rule"):
            return [(str(data["zone"]), str(data["rule"]))]
    except Exception:
        pass
    return None


def _firewalld_marker_matches(rules: list) -> bool:
    """True when this install already put exactly these rules in place."""
    return _firewalld_marker_read() == sorted(rules)


def _firewalld_marker_write(rules: list) -> None:
    try:
        import json
        p = _firewalld_marker_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(json.dumps({"rules": [list(r) for r in sorted(rules)]}).encode("utf-8"))
    except Exception as e:
        logger.debug("firewalld: could not write the marker file: %s", e)


def elevation_argv() -> list:
    """How to gain root for a host change: pkexec in desktop mode (NATIVE polkit password dialog),
    otherwise non-interactive sudo (`sudo -n`) so a headless/server run fails fast instead of hanging on
    a TTY password prompt. The one elevation lane of the process: the firewall setup here and the
    service repair (vaf/core/service_health.py, the host's IP forwarding switch) both use it, so a
    platform that needs a different dialog changes one function. Whether the lane can work in this
    process at all is `elevation_unavailable()`; callers ask it first."""
    if (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and \
       subprocess.run(['which', 'pkexec'], capture_output=True).returncode == 0:
        return ['pkexec']
    return ['sudo', '-n']


def elevation_unavailable(status_path: str = "/proc/self/status",
                          uid_map_path: str = "/proc/self/uid_map") -> Optional[str]:
    """Why this process cannot gain root through `elevation_argv()`, or None when it may.

    The lane's helpers, sudo and pkexec, are setuid programs, and for a process that is not
    root already (euid 0 needs no helper and is never refused) two states of a Linux process
    rule every setuid elevation out, whatever sudoers says:
    - the no-new-privileges flag (`NoNewPrivs: 1` in /proc/self/status; systemd's
      `NoNewPrivileges=`): sudo refuses with "The "no new privileges" flag is set";
    - a user namespace that does not map root (no line of /proc/self/uid_map covers uid 0).
      A systemd USER service gets one for `PrivateTmp=` or `ProtectSystem=` alone: root-owned
      files then show the overflow uid 65534, sudo refuses because sudo.conf "is owned by uid
      65534", pkexec because it "must be setuid root".
    Measured with `systemd-run --user` and each of the server unit's hardening lines on its own
    (install.sh writes all three): every one of them makes sudo and pkexec fail, so passwordless
    sudo would not help either. Asking anyway only fills the journal with sudo's refusal.

    A file that cannot be read or parsed counts as unknown and does not refuse: the lane then
    runs as before (`sudo -n` fails fast), which keeps a desktop that can elevate working. A
    rootless container, whose map gives uid 0 to a non-root user, is not refused either. Never
    raises; not Linux is always None.

    Named boundary: not on the facade (`vaf/__init__.py`), like `elevation_argv`, which
    docs/EMBEDDING.md addresses by module path; no caller outside this tree is known. An
    embedder whose own lane needs no setuid helper replaces this function together with
    `elevation_argv`."""
    if not Platform.is_linux():
        return None
    try:
        if os.geteuid() == 0:
            # Already root: no setuid helper is needed, and sudo checks the flag only when
            # it is not running as root (sudo's ChangeLog: "If sudo is not set-user-ID root,
            # check for the no_new_privs flag"). A root-run unit or container keeps its lane.
            return None
    except Exception:
        pass
    try:
        with open(status_path, "rb") as fh:
            status = fh.read().decode("ascii", "replace")
        for line in status.splitlines():
            if line.startswith("NoNewPrivs:"):
                if line.split(":", 1)[1].strip() == "1":
                    return ("the no-new-privileges flag is set on this process, as "
                            "systemd's NoNewPrivileges= sets it")
                break
    except Exception:
        pass
    try:
        with open(uid_map_path, "rb") as fh:
            uid_map = fh.read().decode("ascii", "replace")
        root_mapped = False
        for line in uid_map.splitlines():
            fields = line.split()
            if not fields:
                continue
            inside, _outside, count = (int(f) for f in fields)
            if inside <= 0 < inside + count:
                root_mapped = True
                break
    except Exception:
        return None
    if not root_mapped:
        return ("this process runs in a user namespace that does not map root, as a "
                "systemd user service with PrivateTmp= or ProtectSystem= does")
    return None


# The older private name; the callers and tests that grew up with it keep working.
_elevation_argv = elevation_argv


def _setup_firewall_linux_firewalld(port: int, port_frontend: int):
    """Open ONLY the access port (the integrated HTTPS proxy port, e.g. 8443) for the admitted networks,
    via firewalld rich rules. The backend (8001) and frontend (3000) bind 127.0.0.1 and are unreachable
    from the network, so they are deliberately NOT opened. Idempotent without asking firewalld: a local
    marker file remembers the rules this install set up, so the normal start runs zero firewall-cmd
    config reads and can never raise a password dialog. Only a change (first run, another subnet, port
    or zone, an admin admitting or dropping a network) elevates - once, covering the checks, the adds
    and the removal of the rules this install had set up and no longer wants."""
    rules = _firewalld_rules(port)
    previous = _firewalld_marker_read() or []
    if previous == rules:
        logger.info("firewalld: access already set up by this install (%d rule(s), port %s)", len(rules), port)
        return "present"
    # After the marker check, so an install whose rules are in place still reports
    # "present"; before any elevation, which cannot work here. The marker is left as it
    # is: nothing was changed.
    reason = elevation_unavailable()
    if reason:
        logger.info("firewalld: the rules changed, but this process cannot gain root (%s)", reason)
        return False
    stale = [r for r in previous if r not in rules]
    if not rules:
        logger.warning("firewalld: no network is admitted besides this machine; opening nothing")
    logger.warning("firewalld: the rules changed, requesting elevation (%d to ensure, %d to remove)",
                   len(rules), len(stale))
    # ONE elevation covers everything: each query rides INSIDE it together with
    # the runtime and permanent adds. Deliberate: running the query unprivileged
    # is itself an auth_admin polkit action on common distros - the check would
    # cost the very password dialog it tries to avoid (live incident: a root
    # dialog on every start for weeks while the permanent rule existed the whole
    # time; every one of those passwords went into the CHECK, never into a change).
    # A removal asks first: a rule that is already gone (in the runtime or the permanent
    # set) is not an error, but a removal that FAILS fails the whole elevation, so the marker
    # keeps the rule and the next setup tries again. Swallowing it forgot the rule while its
    # permanent copy came back at the next boot.
    steps = []
    for zone, rule in stale:
        z, q = shlex.quote(zone), shlex.quote(rule)
        steps.append(f"{{ ! firewall-cmd --zone={z} --query-rich-rule={q} >/dev/null 2>&1 || "
                     f"firewall-cmd --zone={z} --remove-rich-rule={q}; }} && "
                     f"{{ ! firewall-cmd --permanent --zone={z} --query-rich-rule={q} >/dev/null 2>&1 || "
                     f"firewall-cmd --permanent --zone={z} --remove-rich-rule={q}; }}")
    for zone, rule in rules:
        z, q = shlex.quote(zone), shlex.quote(rule)
        steps.append(f"{{ firewall-cmd --zone={z} --query-rich-rule={q} || "
                     f"{{ firewall-cmd --zone={z} --add-rich-rule={q} && "
                     f"firewall-cmd --permanent --zone={z} --add-rich-rule={q}; }}; }}")
    inner = " && ".join(steps) if steps else "true"
    argv = _elevation_argv() + ['sh', '-c', inner]
    try:
        logger.info("firewalld: applying %d rule(s) for port %s via %s", len(rules), port, argv[0])
        subprocess.run(argv, check=True, timeout=120)
        logger.info("firewalld: access ensured (port %s, sources %s)", port,
                    sorted({r.split('source address="')[1].split('"')[0] for _, r in rules}))
        _firewalld_marker_write(rules)
        return "created"
    except subprocess.TimeoutExpired:
        logger.error("firewalld: elevation timed out (password dialog dismissed?)")
        return False
    except subprocess.CalledProcessError as e:
        logger.error("firewalld: could not apply the rich rules (dialog cancelled / no privileges?): %s", e)
        return False
    except Exception as e:
        logger.error("firewalld: setup error: %s", e)
        return False


def _setup_firewall_linux_iptables(port: int, port_frontend: int) -> bool:
    """Setup using iptables."""
    
    # First cleanup any existing rules
    _cleanup_firewall_linux()
    
    ports = [port, port_frontend]
    
    try:
        for p in ports:
            # Allow localhost
            subprocess.run([
                'sudo', '-n','iptables', '-A', 'INPUT',
                '-i', 'lo',
                '-p', 'tcp', '--dport', str(p),
                '-j', 'ACCEPT',
                '-m', 'comment', '--comment', f'VAF-localhost-{p}'
            ], check=True)
            
            # Allow the admitted networks
            for cidr in _sources():
                subprocess.run([
                    'sudo', '-n','iptables', '-A', 'INPUT',
                    '-p', 'tcp', '--dport', str(p),
                    '-s', cidr,
                    '-j', 'ACCEPT',
                    '-m', 'comment', '--comment', f'VAF-private-{p}'
                ], check=True)
            
            # Block all other incoming on this port
            subprocess.run([
                'sudo', '-n','iptables', '-A', 'INPUT',
                '-p', 'tcp', '--dport', str(p),
                '-j', 'DROP',
                '-m', 'comment', '--comment', f'VAF-block-{p}'
            ], check=True)
        
        logger.info(f"Linux iptables rules created for ports {ports}")
        return True
        
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to setup iptables: {e}")
        return False


def _ufw_marker_path() -> Path:
    from vaf.core.config import Config
    return Config.APP_DIR / "ufw_sources.json"


def _ufw_previous(ports: list) -> list:
    """The (port, source) pairs this install allowed through ufw last time.

    ufw only ever adds, so a network an admin dropped would stay open there. The marker
    lets the next setup delete exactly what it added, by the same rule spec, without
    parsing ufw's (translated) output. With no marker, the rules every version before
    the admitted networks added are assumed: RFC 1918 on both ports. Deleting a rule
    that is not there is harmless."""
    try:
        import json
        data = json.loads(_ufw_marker_path().read_bytes().decode("utf-8"))
        return [(int(p), str(s)) for p, s in data.get("rules", [])]
    except FileNotFoundError:
        from vaf.network.binding import PRIVATE_RANGES
        return [(p, str(n)) for p in ports for n in PRIVATE_RANGES]
    except Exception:
        return []


def _setup_firewall_linux_ufw(port: int, port_frontend: int) -> bool:
    """Setup using ufw (Uncomplicated Firewall): allow the admitted networks on both ports,
    and delete the allows this install made for networks that are no longer admitted."""
    
    ports = [port, port_frontend]
    wanted = [(p, cidr) for p in ports for cidr in _sources()]
    
    try:
        for p, cidr in _ufw_previous(ports):
            if (p, cidr) not in wanted:
                subprocess.run([
                    'sudo', '-n', 'ufw', 'delete', 'allow',
                    'from', cidr, 'to', 'any', 'port', str(p), 'proto', 'tcp',
                ], capture_output=True)
        for p, cidr in wanted:
            # Allow from the admitted networks (ufw skips a rule it already has)
            subprocess.run([
                'sudo', '-n','ufw', 'allow',
                'from', cidr,
                'to', 'any',
                'port', str(p),
                'proto', 'tcp',
                'comment', f'VAF-{p}'
            ], check=True)
            
            # Everything else is refused by ufw's default deny, which holds only while ufw
            # is enabled: _setup_firewall_linux never comes here for a switched-off ufw.

        # Deliberately no `ufw reload`. On an enabled ufw, `ufw allow` and `ufw delete` apply
        # the change at once to ufw's own user chains, and on a disabled one a reload does
        # nothing. A reload is a stop and a start (ufw 0.36, frontend.py `reload`), and with
        # MANAGE_BUILTINS=yes both flush every built-in chain, Docker's rules included.
        try:
            import json
            marker = _ufw_marker_path()
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_bytes(json.dumps({"rules": [list(r) for r in wanted]}).encode("utf-8"))
        except Exception as e:
            logger.debug("ufw: could not write the marker file: %s", e)
        
        logger.info(f"Linux ufw rules created for ports {ports}")
        return True
        
    except subprocess.CalledProcessError as e:
        logger.error(f"Failed to setup ufw: {e}")
        return False


def _cleanup_firewall_linux() -> bool:
    """Remove Linux firewall rules."""
    logger.info("Cleaning up Linux firewall rules")
    
    try:
        # Try to find and delete VAF rules from iptables
        # List rules with line numbers
        result = subprocess.run(
            ['sudo', '-n','iptables', '-L', 'INPUT', '-n', '--line-numbers'],
            capture_output=True,
            text=True
        )
        
        if result.returncode == 0:
            # Find lines with VAF comment and delete them (in reverse order)
            lines = result.stdout.split('\n')
            vaf_rules = []
            for line in lines:
                if 'VAF' in line:
                    parts = line.split()
                    if parts and parts[0].isdigit():
                        vaf_rules.append(int(parts[0]))
            
            # Delete in reverse order to preserve line numbers
            for rule_num in sorted(vaf_rules, reverse=True):
                subprocess.run(
                    ['sudo', '-n','iptables', '-D', 'INPUT', str(rule_num)],
                    capture_output=True
                )
        
        # Also try ufw cleanup
        subprocess.run(
            ['sudo', '-n','ufw', 'delete', 'allow', 'proto', 'tcp', 'to', 'any', 'port', '8001'],
            capture_output=True
        )
        subprocess.run(
            ['sudo', '-n','ufw', 'delete', 'allow', 'proto', 'tcp', 'to', 'any', 'port', '3000'],
            capture_output=True
        )
        
        return True
        
    except Exception as e:
        logger.error(f"Failed to cleanup Linux firewall: {e}")
        return False


# ═══════════════════════════════════════════════════════════════════════════════
# AUTO-CLEANUP ON EXIT
# ═══════════════════════════════════════════════════════════════════════════════

_cleanup_registered = False

def register_cleanup_on_exit():
    """
    Register cleanup function to run on application exit.
    
    This ensures firewall rules are removed when VAF shuts down.
    """
    global _cleanup_registered
    if not _cleanup_registered:
        atexit.register(cleanup_firewall)
        _cleanup_registered = True
        logger.debug("Firewall cleanup registered for application exit")
