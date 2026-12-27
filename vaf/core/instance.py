# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The running VAF instance: which process it is, and how it was started.

One VAF process serves the desktop window, the tray icon, the web UI and the
agent loop. Tooling outside that process - `vaf stop`, `vaf status`,
`vaf restart`, `vaf top` and the self-updater, whether typed in a terminal or
started from the web UI - needs two facts about it: which process to stop,
and how to start it again so it comes back the way it was.

WHICH process is answered by locate_processes(): the owner of the tray's
singleton port (an identity no command line can fake), or failing that every
process whose command line starts the tray (is_tray_entry): the package
folder (`python <checkout>/vaf tray`), the console script, or `-m vaf.main`
of an older start. This is the one implementation of that rule; the CLI's
finder reads through it. It is the answer for "what to stop", deliberately wide.
"Is VAF up?" is a different question with a strict answer, find_service():
only the singleton port counts, because argv cannot tell the service from a
terminal dashboard watching it.

HOW it was started is answered by the record the instance writes for itself
in `<vaf dir>/instance.json` once its singleton check passes: pid, mode,
interpreter and working directory. A launcher-written pid file cannot carry
that, and it only exists for the launches that write one (`vaf start`, the
tray dashboard); the app shortcut, run_vaf.sh and a bare `vaf tray --no-top`
write none, so the restart after an update used to have nothing to go on and
could only bring VAF back headless.

Modes:
  tray      `vaf tray`, run_vaf.sh, the app shortcut: desktop window + tray icon
  headless  `vaf start`, the systemd unit, the native wrapper: no window, no icon
A headless instance that opens a window later records itself as tray from then on.

A record can outlive its process (a crash, `kill -9`, a reboot that reuses the
pid), so readers trust it only while the pid is alive AND runs a tray entry
point; anything else is removed as stale. An instance started by a version
that kept no record is still found through locate_processes(), with its mode
read from the process environment where the platform allows it.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

RECORD_NAME = "instance.json"

MODE_TRAY = "tray"
MODE_HEADLESS = "headless"
MODES = (MODE_TRAY, MODE_HEADLESS)

# The env var that turns `vaf tray` into the headless entry point
# (vaf/main.py); the same one the systemd unit and `vaf start` set.
HEADLESS_ENV = "VAF_NATIVE_WRAPPER"

# Set by the macOS menu-bar app (scripts/macos/VAFTray.swift) on the headless VAF it starts,
# and by nothing else: `vaf start` and the systemd unit set HEADLESS_ENV alone. That app has an
# icon of its own.
OWN_ICON_ENV = "VAF_SKIP_TRAY"

# The tray's singleton listener (vaf/tray.py check_singleton). Owning this port
# is what makes a process THE service, whatever its command line looks like.
TRAY_SINGLETON_PORT = 8002

# What the port is asked: show the window. The message is this word and nothing else: every
# account of this computer can connect to the port, and so can a web page in the person's
# browser. The answer is lines of one word each: WINDOW_WAIT at once, then one of the others when
# the outcome is known. A VAF from before the answers closes the connection without a word.
ACTIVATE = b"ACTIVATE"
WINDOW_WAIT = "wait"                    # the request arrived, the outcome follows
WINDOW_SHOWN = "shown"                  # VAF has a window, and it is in front now
WINDOW_OPENED = "opened"                # VAF ran without a window; it has opened one
WINDOW_SLOW = "slow"                    # it is opening one, which has not come up in time
WINDOW_NO_SCREEN = "no-screen"          # it was started without access to a screen
WINDOW_NOT_INSTALLED = "not-installed"  # the packages for a window are missing
WINDOW_OWN_ICON = "own-icon"            # the macOS menu-bar app started it (OWN_ICON_ENV)
WINDOW_OTHER_ACCOUNT = "other-account"  # it opens no window for another account
WINDOW_FAILED = "failed"                # trying to open one failed
WINDOW_GONE = "gone"                    # it had one, which failed; only a restart brings it back
_WINDOW_OUTCOMES = frozenset({
    WINDOW_SHOWN, WINDOW_OPENED, WINDOW_SLOW, WINDOW_NO_SCREEN, WINDOW_NOT_INSTALLED,
    WINDOW_OWN_ICON, WINDOW_OTHER_ACCOUNT, WINDOW_FAILED, WINDOW_GONE})
#: What `ask_for_window` says when nothing came back over a connection that failed or stayed
#: open. Never sent.
WINDOW_NO_ANSWER = "no-answer"
#: How long the service may take to answer WINDOW_WAIT. An older VAF closes the connection
#: sooner; something that keeps it open and says nothing costs the caller this long.
WINDOW_ACK_S = 3.0
#: How long the outcome may take after that: longer than the service waits for its own window
#: (vaf/tray.py), so that the caller hears what it decided.
WINDOW_ANSWER_S = 45.0

#: How long `wait_until_serving` gives a service that already ran when the wait began: a
#: changed network setting restarts its web server in place.
SERVE_GRACE_S = 3.0
#: How long after its process start a service may take to open its web server: up to 25 s of
#: waiting for the database (vaf/tray.py start_uvicorn), plus the start itself.
START_WAIT_S = 40.0
#: A process start is read against the boot time, which systems keep in whole seconds, so a
#: process of this moment can seem to start up to a second from now. Later than this in the
#: future is a clock that was set back, and says nothing.
_CLOCK_SLACK_S = 2.0
_POLL_S = 0.25
#: After this long a wait tells its caller, once.
_TELL_AFTER_S = 1.0

# What `wait_until_serving` found.
SERVING = "serving"            # the service's own process listens on the port
STILL_STARTING = "starting"    # it had just started, and START_WAIT_S has passed without it
NOT_SERVING = "not serving"    # it runs, and does not listen there
GONE = "gone"                  # its process ended
OTHER_ACCOUNT = "other account"    # it runs as another user, or as one that cannot be read
OTHER_FOLDER = "other folder"      # it serves, and this data folder's record does not name it


@dataclass(frozen=True)
class Instance:
    pid: int
    mode: str
    python: str = ""
    cwd: str = ""
    started_at: str = ""
    # False when the instance was found in the process table rather than read
    # from its own record (started by a version that kept none).
    recorded: bool = True


def record_path() -> Path:
    from vaf.core.platform import get_vaf_dir
    return get_vaf_dir() / RECORD_NAME


# ── the instance's own side ──────────────────────────────────────────────────

def register(mode: str) -> Optional[Path]:
    """Record this process as the running instance. Returns the record's path,
    or None when it could not be written (a read-only home must not stop VAF
    from starting). A wrong mode is a programming error and does raise."""
    if mode not in MODES:
        raise ValueError(f"unknown instance mode {mode!r}; expected one of {MODES}")
    data = {
        "pid": os.getpid(),
        "mode": mode,
        "python": sys.executable or "",
        "cwd": _safe_cwd(),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        path = record_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)   # atomic: a reader never sees a half-written record
        return path
    except Exception:
        return None


def unregister() -> None:
    """Remove the record if it is this process's own. Never raises, and never
    removes another instance's record (a refused second instance must not
    erase the first one's)."""
    forget(os.getpid())


def forget(pid: int) -> None:
    """Remove the record when it names `pid`. The instance calls this for
    itself on a clean exit; the tooling that killed an instance calls it for
    the pid it killed, since a killed process removes nothing. Never raises."""
    try:
        path = record_path()
        raw = _load_raw(path)
        if raw is not None and int(raw.get("pid", -1)) == int(pid):
            path.unlink(missing_ok=True)
    except Exception:
        pass


# ── the tooling side ─────────────────────────────────────────────────────────

def read_record() -> Optional[Instance]:
    """The recorded instance while its process is alive and runs a tray entry
    point, else None. A record that names no such process (it is gone, its pid
    belongs to something else now, the file cannot be read as a record) is
    removed, but only while nothing answers on the singleton port and only
    while the file is still the one that was read. One look can miss a service
    that runs (a command line that could not be read once, another process
    namespace over the same home), a VAF that just started may have written
    its own record since the look, and a terminal attaches only to the service
    its record names. Named boundary: that last look and the removal are two
    steps, so a record written between them goes too; attaching works again
    after the next start of VAF. Never raises."""
    try:
        from vaf.core.secure_store import read_past_a_writer
        path = record_path()
        if not path.exists():
            return None
        seen = read_past_a_writer(path)
        raw = _parse_raw(seen) or {}
        try:
            pid = int(raw.get("pid"))
            mode = str(raw.get("mode") or "")
        except Exception:
            pid, mode = -1, ""
        if pid <= 0 or mode not in MODES or not is_live_vaf_pid(pid):
            if not singleton_listening() and path.read_bytes() == seen:
                path.unlink(missing_ok=True)
            return None
        return Instance(
            pid=pid, mode=mode,
            python=str(raw.get("python") or ""),
            cwd=str(raw.get("cwd") or ""),
            started_at=str(raw.get("started_at") or ""),
            recorded=True,
        )
    except Exception:
        return None


def find_running() -> Optional[Instance]:
    """The running VAF instance, or None when nothing runs.

    The record answers first. Without one (an instance started by a version
    that kept none, or a record lost with its directory) the process table is
    asked through locate_processes(), and the mode is read from that process's
    environment where the platform allows it; an unreadable environment counts
    as headless, because a windowed VAF started headless still serves, while a
    headless one started windowed may have no display to open a window on."""
    inst = read_record()
    if inst is not None:
        return inst
    found = scan_processes()
    return found[0] if found else None


def locate_processes() -> list:
    """psutil.Process objects of the running service, or []. Never raises.

    The tray holds a singleton listener, so the process owning that port IS
    the service - an identity no command line can fake. Preferred over
    scanning argv, which cannot tell the service from a dashboard wrapper
    watching it (both run "vaf tray"). The scan that follows matches
    on exact argv ELEMENTS (is_tray_entry), not the joined string: a shell
    whose -c payload merely QUOTES "vaf tray" (a supervisor line, a grep, a
    script wrapper) must never count as VAF - stop would kill it and the
    dashboard would "attach" to it. Deliberately tray-only: `vaf run` is somebody's
    interactive session, not the background service, and stop must not end it.
    """
    try:
        import psutil
    except Exception:
        return []

    me = os.getpid()
    owner = _port_owner()
    if owner is not None:
        return [owner]

    found = []
    try:
        for proc in psutil.process_iter(["pid", "cmdline"]):
            try:
                if proc.info["pid"] == me:
                    continue
                if is_tray_entry(proc.info["cmdline"]):
                    found.append(proc)
            except Exception:
                continue
    except Exception:
        pass
    return found


def scan_processes() -> List[Instance]:
    """locate_processes() as unrecorded Instances, with the mode read from each
    process's environment. Never raises."""
    found: List[Instance] = []
    for proc in locate_processes():
        inst = _as_instance(proc)
        if inst is not None:
            found.append(inst)
    return found


def singleton_listening(timeout: float = 0.5) -> bool:
    """True when something accepts connections on the tray's singleton port.

    A connect, not a psutil lookup of the port's owner: listing sockets needs
    root on macOS, so there the owner lookup in locate_processes() always comes
    back empty. Connecting needs no privilege on any platform. The probe sends
    nothing, and the tray's listener acts only on an ACTIVATE it receives, so
    it opens no window. Never binds the port: holding it even for a moment
    would make a tray starting at that instant believe another one runs."""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", TRAY_SINGLETON_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def ask_for_window() -> str:
    """Ask the running VAF to show its window: one of the WINDOW_* outcomes, WINDOW_NO_ANSWER, or
    "" when it closed the connection without a word, which is what a VAF of an earlier version
    does after showing its window, if it has one. For a caller that knows whose VAF answers
    (`find_service`): the request puts a window on the screen of the account VAF runs as.
    Never raises."""
    import socket
    heard = b""
    try:
        with socket.create_connection(("127.0.0.1", TRAY_SINGLETON_PORT), timeout=WINDOW_ACK_S) as c:
            c.sendall(ACTIVATE)
            deadline = time.monotonic() + WINDOW_ACK_S
            # Until the outcome, not until the end: the caller hangs up first, see _hang_up in
            # vaf/tray.py.
            while len(heard) < 256 and not _outcome(heard):
                c.settimeout(max(0.01, deadline - time.monotonic()))
                part = c.recv(256)
                if not part:
                    return "" if not heard else WINDOW_NO_ANSWER
                if not heard:
                    deadline = time.monotonic() + WINDOW_ANSWER_S
                heard += part
    except OSError:
        pass
    return _outcome(heard) or WINDOW_NO_ANSWER


def _outcome(heard: bytes) -> str:
    """The outcome among the whole lines received so far, or ""."""
    lines = heard.decode("ascii", "replace").split("\n")[:-1]
    return next((w for w in lines if w in _WINDOW_OUTCOMES), "")


def asked_by_this_account(conn) -> bool:
    """Whether the other end of `conn`, a connection accepted on 127.0.0.1, belongs to a process
    of the account this process runs as. Its socket is found by both of its addresses, ports
    and all: this side's socket is in the same table, always belongs to this account, and has the
    same two ports when a caller connects from 127.0.0.2 with VAF's own port. False when it
    cannot be read, and when the caller has already hung up. Never raises."""
    try:
        caller, here = conn.getpeername(), conn.getsockname()
        if sys.platform == "linux":
            return _socket_owner(caller, here) == os.geteuid()
        import psutil

        def is_caller(c):
            return (bool(c.laddr and c.raddr)
                    and (tuple(c.laddr), tuple(c.raddr)) == (caller, here))
        try:
            pids = [c.pid for c in psutil.net_connections(kind="tcp") if is_caller(c)]
        except psutil.AccessDenied:     # macOS without root: each process of our own is readable
            pids = [p.pid for p in psutil.process_iter() if _same_account(p) and any(
                is_caller(c) for c in _safe_call(lambda: _connections(p), ()))]
        return any(pid and _same_account(_process(pid)) for pid in pids)
    except Exception:
        return False


def _socket_owner(local, remote) -> Optional[int]:
    """The user id of the established IPv4 connection from `local` to `remote`, from the kernel's
    own table (Linux), or None. Only an established one: a socket its process has closed is
    listed with user id 0. One small file, so a flood of requests costs next to nothing;
    psutil finds the owner by reading every process."""
    import socket
    import struct

    def shown(address):
        host, port = address
        return "%08X:%04X" % (struct.unpack("=I", socket.inet_aton(host))[0], port)
    want = [shown(local), shown(remote), "01"]
    with open("/proc/net/tcp", encoding="ascii") as table:
        for line in table:
            fields = line.split()
            if fields[1:4] == want:
                return int(fields[7])
    return None


def find_service() -> Optional[Instance]:
    """The running SERVICE, strictly, or None: the answer for "is VAF up?".

    find_running() and locate_processes() answer "what to stop", and there a
    wide net is right: `vaf stop` must also catch a hung tray that lost its
    port. As an answer to "is VAF up?" the same net is wrong, because its
    argv half cannot tell the service from a terminal dashboard watching it
    (both run "vaf tray"), and a dashboard outlives its service - the
    dashboard's loop has no reason to end. Measured on macOS: the service
    exited, its dashboard ran on for a day and a half, and every start from
    the app icon since then "attached" to that dashboard as if VAF were
    running, opened no window and said nothing.

    So only the singleton port decides, the one identity no command line can
    fake: nothing accepts on it, nothing runs. While something does, a process
    is named only with EVIDENCE that it is the one listening, and it must run a
    tray entry point: the recorded instance, the port's owner, or a `vaf
    tray` process - each only when its own sockets include the listener. A
    process's own sockets can be read without root on macOS too, where the
    machine-wide owner lookup cannot; a record or a command line alone proves
    nothing (a recorded pid can be reused by a dashboard, whose command line
    matches). Something else holding the port is not VAF: the answer is None,
    and a caller that is about to start VAF says so (port_held_by_another()).
    A wrong "not running" costs nothing: the tray started next fails its own
    singleton check and exits. A wrong "running" locks the person out without
    a word. Never raises."""
    try:
        if not singleton_listening():
            return None
        recorded = read_record()
        if recorded is not None and _listens_on(_process(recorded.pid), TRAY_SINGLETON_PORT):
            return recorded
        candidates = []
        owner = _port_owner()
        if owner is not None:
            candidates.append(owner)
        candidates.extend(locate_processes())
        for proc in candidates:
            if is_live_vaf_pid(int(proc.pid)) and _listens_on(proc, TRAY_SINGLETON_PORT):
                return _as_instance(proc)
    except Exception:
        pass
    return None


def await_service(*, on_wait=None) -> Optional[Instance]:
    """`find_service()`, waiting while a VAF that was started a moment ago (`vaf restart`, a
    login) has not reached its singleton port yet: importing the service takes seconds, and
    until then it looks like no VAF at all. Such a VAF is a tray process of this account
    younger than START_WAIT_S (`_vaf_starting`); without one the answer comes at once, and so it
    does when something else holds the port. START_WAIT_S after the first look the wait ends,
    whatever has started since. `on_wait()` is called once when it waits.

    NAMED BOUNDARY: without a service every call reads the start time of every process once
    (measured on Linux with 560 processes: about 35 ms; Windows and macOS not measured)."""
    deadline = time.monotonic() + START_WAIT_S
    told = False
    while True:
        service = find_service()
        if (service is not None or time.monotonic() >= deadline
                or port_held_by_another() or not _vaf_starting()):
            return service
        if on_wait is not None and not told:
            told = True
            on_wait()
        time.sleep(_POLL_S)


def startup_left(pid: int) -> float:
    """Seconds of START_WAIT_S process `pid` has left since its start; 0.0 for an older one, for
    one that cannot be asked, and for a start time in the future. A wait asks once and counts
    on its own (monotonic) clock from there: the time of day can be set back meanwhile."""
    proc = _process(pid)
    return _left_since(_safe_call(proc.create_time, None)) if proc is not None else 0.0


def _left_since(started: Optional[float]) -> float:
    age = time.time() - started if started else START_WAIT_S
    return min(START_WAIT_S, max(0.0, START_WAIT_S - age)) if age >= -_CLOCK_SLACK_S else 0.0


def _vaf_starting() -> bool:
    """Whether a tray process of this account is younger than START_WAIT_S. Another account's
    process is not waited for: a terminal does not use that VAF, and a command line proves
    nothing about a stranger. Reads the command line of the young processes only. Never
    raises."""
    try:
        import psutil
        for proc in psutil.process_iter(["create_time"]):
            if (_left_since(proc.info["create_time"])
                    and is_tray_entry(_safe_call(proc.cmdline, None)) and _same_account(proc)):
                return True
    except Exception:
        pass
    return False


def _same_account(proc) -> bool:
    """Whether `proc` runs as the user this process runs as: the real and the effective user id,
    on Windows the user name. False when it cannot be read. Never raises."""
    def account(p):
        if hasattr(p, "uids"):
            uids = p.uids()
            return uids.real, uids.effective
        return p.username()
    return _safe_call(lambda: account(proc) == account(_process(os.getpid())), False)


def wait_until_serving(inst: Instance, port: int, *, wait: bool = True, on_wait=None) -> str:
    """Whether the service's OWN process listens on `port` at an address that answers 127.0.0.1
    (SERVING), waiting for it until the later of SERVE_GRACE_S from now and START_WAIT_S from the
    process's start; else why not (the words above). Asked before a terminal sends the service
    something meant for it alone: that the port answers says nothing about who answers.
    `wait=False` looks once. `on_wait(starting)` is called once when the wait passes a second.

    Only a service of this account and this data folder counts. The account is asked because
    `find_service()` names another one's service to root, who can read every process (`vaf
    status` and `vaf backup` want that). The folder is asked through its record, which the
    service writes before it opens the web server: a terminal with another home folder has other
    keys, so no sign-in of it could work there."""
    left = startup_left(inst.pid) if wait else 0.0
    begun = time.monotonic()
    deadline = begun + (max(SERVE_GRACE_S, left) if wait else 0.0)
    told = False
    while True:
        proc = _process(inst.pid)
        if not is_live_vaf_pid(inst.pid):
            return GONE
        if not _same_account(proc):
            return OTHER_ACCOUNT
        if _listens_on(proc, port):
            record = read_record()
            return SERVING if record is not None and record.pid == inst.pid else OTHER_FOLDER
        now = time.monotonic()
        if now >= deadline:
            return STILL_STARTING if left else NOT_SERVING
        if on_wait is not None and not told and now - begun >= _TELL_AFTER_S:
            told = True
            on_wait(bool(left))
        time.sleep(min(_POLL_S, deadline - now))


def port_held_by_another() -> bool:
    """True when the singleton port answers but no VAF process can be shown to
    hold it: another program is sitting on VAF's port, and a tray started now
    would fail its singleton check. Also true for a VAF running under ANOTHER
    user account: its sockets are unreadable to us (measured on macOS: a
    process of the same user reads fine without root, another user's gives
    AccessDenied), and the right words for both are "the port is taken", said
    out loud rather than "not running". Server mode is unaffected: its unit is
    `systemctl --user`, the same account. Never raises."""
    try:
        return singleton_listening() and find_service() is None
    except Exception:
        return False


def is_tray_entry(argv) -> bool:
    """True for a command line that STARTS the tray entry point: VAF
    (vaf_arguments) with `tray` as its first argument. Finds the running tray,
    validates a record's pid, tells the tray whether its parent is the
    dashboard that started it, and tells tooling whether VAF runs.

    Positions matter because the words alone prove nothing: `pytest <checkout
    named VAF> -k tray`, `vaf run -p tray` (a chat whose prompt is the word), a
    sub-agent whose `--task` is `tray` and `python -c <code> vaf.main tray` all
    carry the words. Anything after `tray` is free (`--no-top`)."""
    args = vaf_arguments(argv)
    return bool(args) and args[0] == "tray"


def is_live_vaf_pid(pid: int) -> bool:
    """True when `pid` is alive, not a zombie, and runs a tray entry point. What
    makes a recorded pid VAF's: a record outlives its process, and the system gives the number
    to another program, which a pid alone would then stop. Signals nothing (os.kill(pid, 0) is
    no probe on Windows, where it ends the process). Never raises."""
    try:
        import psutil
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        return is_tray_entry(proc.cmdline())
    except Exception:
        return False


def vaf_arguments(argv) -> Optional[List[str]]:
    """What a command line passes to VAF, or None when it does not start VAF.

    Three shapes, and nothing else:
      package folder  `<python> [options] <checkout>/vaf ...`, how VAF starts
                      itself (vaf/core/python_start.py vaf_command)
      console script  `vaf ...` as the program, or behind a Python interpreter
                      like the package folder: how the kernel runs a shebang
                      script and pip's Windows launcher its Python child
      module form     `<python> [options] -m vaf.main ...` (or joined,
                      `-mvaf.main`): a VAF from before the package folder form,
                      or an autostart entry or launcher written back then

    The same words as arguments of something else are not a start: after `-c
    <code>`, after another script, or further on. In the module form argv[0] is
    not checked: the interpreter's name varies by platform and install, and the
    option grammar alone already separates the shapes above."""
    try:
        parts = [str(a) for a in (argv or [])]
    except Exception:
        return None
    if parts and _base(parts[0]) == "vaf":
        return parts[1:]
    i = 1
    while i < len(parts):
        tok = parts[i]
        if tok in _PY_LONG_VALUE_OPTS:
            i += 2
            continue
        if tok in ("-", "--"):
            return None  # a program from stdin, or the end of the options
        if not tok.startswith("-"):  # the script
            started = _INTERPRETER.fullmatch(_base(parts[0])) and _base(tok) == "vaf"
            return parts[i + 1:] if started else None
        if tok.startswith("--"):
            i += 1
            continue
        for j in range(1, len(tok)):
            letter, rest = tok[j], tok[j + 1:]
            if letter == "m":
                module, after = (rest, i + 1) if rest else (
                    parts[i + 1] if i + 1 < len(parts) else "", i + 2)
                return parts[after:] if module == "vaf.main" else None
            if letter in _PY_VALUE_OPTS:
                if not rest:
                    i += 1  # the value is the next element
                break
            if letter not in _PY_SWITCHES:
                return None  # -c, or no interpreter option at all
        i += 1
    return None


# ── internals ────────────────────────────────────────────────────────────────

# A Python interpreter as the program: python, python3, python3.13, the
# free-threaded python3.13t, Windows' pythonw, and the macOS framework binary
# `Python`. Matched against _base(), so `.exe` and the case are already gone.
_INTERPRETER = re.compile(r"python(\d+(\.\d+)*)?[tw]?")


def _base(token: str) -> str:
    """The last path component of an argv element, lowercased and without a
    trailing `.exe`. Both separators: a Windows command line keeps its
    backslashes, and Windows names are case-insensitive (`VAF.EXE tray`)."""
    base = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


# CPython's own command-line options. `W` and `X` take a value, joined (`-Xutf8`)
# or as the next element (`-X utf8`); the other letters are switches and may be
# clustered (`-uB`). `-c` and `-m` end the options, and so does the first
# element that is no option: the script.
_PY_SWITCHES = frozenset("bBdEhiIOPqRsSuvVx?")
_PY_VALUE_OPTS = frozenset("WX")
_PY_LONG_VALUE_OPTS = frozenset({"--check-hash-based-pycs"})


def _port_owner():
    """The psutil.Process listening on the singleton port, or None - also where
    the platform does not let us see socket owners (macOS without root). Never
    raises."""
    try:
        import psutil
        me = os.getpid()
        for conn in psutil.net_connections(kind="tcp"):
            if (conn.status == psutil.CONN_LISTEN
                    and _answers_probe(conn.laddr, TRAY_SINGLETON_PORT)
                    and conn.pid and conn.pid != me):
                return psutil.Process(conn.pid)
    except Exception:
        pass
    return None


def _process(pid: int):
    """psutil.Process of `pid`, or None when it is gone. Never raises."""
    try:
        import psutil
        return psutil.Process(pid)
    except Exception:
        return None


def _listens_on(proc, port: int) -> bool:
    """True when `proc`'s OWN sockets include a listener on `port`.
    Readable for one's own processes on every platform, macOS included, where
    the machine-wide lookup in _port_owner() needs root. Never raises."""
    if proc is None:
        return False
    try:
        import psutil
        return any(c.status == psutil.CONN_LISTEN and _answers_probe(c.laddr, port)
                   for c in _connections(proc))
    except Exception:
        return False


def _connections(proc):
    """The TCP sockets of one process; `connections` before psutil 6."""
    read = getattr(proc, "net_connections", None) or getattr(proc, "connections")
    return read(kind="tcp")


#: The listener addresses that answer a connect to 127.0.0.1: loopback itself and the
#: wildcards. The tray binds its singleton port and its web server to 127.0.0.1; a process on
#: another address at the same port (a LAN interface) does not answer and is not the
#: listener.
_PROBE_ANSWERING_IPS = frozenset({"127.0.0.1", "0.0.0.0", "::", "::ffff:127.0.0.1",
                                  "::ffff:0.0.0.0"})


def _answers_probe(laddr, port: int) -> bool:
    """True when a listening address is the one a connect to 127.0.0.1:`port` reaches."""
    try:
        return (bool(laddr) and laddr.port == port
                and str(laddr.ip) in _PROBE_ANSWERING_IPS)
    except Exception:
        return False


def _as_instance(proc) -> Optional[Instance]:
    """An unrecorded Instance for a found process, or None when it vanished."""
    try:
        # No interpreter: argv[0] of a running process is not what to start
        # it with. A macOS venv python re-executes the framework binary, so
        # argv[0] names an interpreter that cannot see the venv. A relaunch
        # of a scanned instance uses the caller's interpreter instead; only
        # a record carries sys.executable.
        return Instance(
            pid=int(proc.pid),
            mode=_mode_of(proc),
            python="",
            cwd=_safe_call(proc.cwd, ""),
            started_at="",
            recorded=False,
        )
    except Exception:
        return None


def _mode_of(proc) -> str:
    try:
        env = proc.environ()
    except Exception:
        return MODE_HEADLESS
    return MODE_HEADLESS if env.get(HEADLESS_ENV) == "1" else MODE_TRAY


def _load_raw(path: Path) -> Optional[dict]:
    try:
        from vaf.core.secure_store import read_past_a_writer
        return _parse_raw(read_past_a_writer(path))
    except Exception:
        return None


def _parse_raw(text: bytes) -> Optional[dict]:
    try:
        data = json.loads(text.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _safe_cwd() -> str:
    try:
        return os.getcwd()
    except Exception:
        return ""


def _safe_call(fn, default):
    try:
        return fn()
    except Exception:
        return default
