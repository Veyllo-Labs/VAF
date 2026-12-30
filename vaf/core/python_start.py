# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""How VAF's own Python processes start, so that their modules come from Python and VAF and
never from the current folder, and that the programs they start come from ``PATH``.

VAF is started through its package folder, ``python <checkout>/vaf <command>``
(``vaf/__main__.py``), a form that is the same on every supported Python and needs no
installation. ``leave_start_folder`` then puts ``sys.path`` right before anything else is
imported. ``vaf_command`` builds that command line for every VAF process VAF starts,
``child_env`` the environment, and ``neutral_folder`` is where every other Python program VAF
needs (pip, venv, the vLLM server, Python's own library helper) is started.

``programs_from_path_only`` does for programs what ``leave_start_folder`` does for modules:
from then on a bare name is looked up in the absolute folders of ``PATH`` and, on Windows, no
longer in the current folder. It acts on the whole process and what it starts, so a bare name
in a ``subprocess`` call needs nothing of its own. VAF's own lookup, ``Platform.which``
(vaf/core/platform.py), follows the same rule without it.

Importing ``vaf`` as a library changes neither ``sys.path`` nor ``PYTHONPATH``, ``PATH`` or
that Windows setting: a host program's environment is the host's. The VAF processes it starts
clean their own all the same, and a host that wants it calls ``programs_from_path_only``.

This module imports ``os`` and ``sys`` only, both loaded before any program runs. Not even
``from __future__``: that is an import too, and it would run before the path is right.

NAMED BOUNDARIES:

- What Python itself loads before the first statement of a program is not VAF's to decide.
  It follows ``PYTHONPATH`` as the person set it, which the shell launchers therefore filter
  first (scripts/clean_pythonpath.sh), and the start form, which is why launchers use the one
  above.
- Absolute parts of ``PYTHONPATH``, the user site and ``.pth`` files belong to the person's
  environment. So do absolute parts of ``PATH``, also one that names a project's folder.
- The shell that looks up ``vaf`` itself, and the shell launchers, run before VAF.
- ``python_exec`` and ``host_bash`` run code the person or a stored grant allowed, in the
  current folder on purpose.
- A library that starts worker processes of its own decides how. VAF uses none that does.
"""
import os
import sys


def package_folder() -> str:
    """The folder of the running ``vaf`` package, absolute."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _pythons_own_folders() -> set:
    """The standard library, its compiled modules and the site-packages folders. They are on the
    path for their own sake, also when a relative entry names one of them."""
    library = os.path.dirname(os.__file__)
    compiled = os.path.join(sys.base_exec_prefix, sys.platlibdir, os.path.basename(library))
    folders = [library, os.path.join(library, "lib-dynload"), os.path.join(compiled, "lib-dynload")]
    if os.name == "nt":
        folders += [sys.base_exec_prefix, os.path.join(sys.base_exec_prefix, "DLLs")]
    site = sys.modules.get("site")
    try:
        folders += [*site.getsitepackages(), site.getusersitepackages()]
    except Exception:       # python -S, or a site module without these
        pass
    return {_norm(f) for f in folders if f}


def _absolute_parts(value: str) -> str:
    return os.pathsep.join(p for p in value.split(os.pathsep) if os.path.isabs(p))


def fixed_path(path: str) -> bool:
    """Whether ``path`` names the same place from every current folder. On Windows that takes a
    drive or a network share: ``\\tools`` is on the current drive, and only from Python 3.13 on
    does ``isabs`` say so."""
    if os.name != "nt":
        return os.path.isabs(path)
    return (path[:2].replace("/", "\\") == "\\\\"
            or bool(os.path.splitdrive(path)[0]) and os.path.isabs(path))


def absolute_path_parts(value: str) -> list:
    """The parts of a ``PATH`` that do not depend on the current folder, in order and as
    written. An empty part means the current folder and is one of those left out.

    On Windows a part may be quoted, and may then hold a ``;``: cmd.exe reads it so, while
    ``CreateProcess`` cuts there all the same, so what it would read in between has to be
    absolute too. Elsewhere ``~`` and ``~/...`` are written out: bash takes them for the home
    folder, other programs for a folder of that name."""
    parts = value.split(os.pathsep)
    if os.name == "nt":
        if '"' in value and value.count('"') % 2 == 0:
            joined = []
            for part in parts:
                if joined and joined[-1].count('"') % 2:
                    joined[-1] += os.pathsep + part
                else:
                    joined.append(part)
            parts = joined
        return [part for part in parts if fixed_path(part.replace('"', ""))
                and all('"' in p or fixed_path(p) for p in part.split(os.pathsep))]
    home = os.environ.get("HOME", "")
    if os.pathsep in home:      # written out it would be two parts, the second a relative one
        home = ""
    return [part for part in (home + p[1:] if home and (p == "~" or p.startswith("~/")) else p
                              for p in parts) if fixed_path(part)]


def programs_from_path_only() -> None:
    """Look programs up in the absolute folders of ``PATH`` only, in this process and in those
    it starts, whatever the current folder holds.

    On Windows ``CreateProcess`` and cmd.exe search the current folder before ``PATH``, unless
    ``NoDefaultCurrentDirectoryInExePath`` exists in the environment. A relative or empty part
    of ``PATH`` names the current folder on every system, with that variable too, so these
    parts go. Where nothing is left, Python's own default takes the place on Linux and macOS:
    a shell that gets no ``PATH`` uses one of its own, which can hold ``.``.

    For VAF's own entry points, and for a host program that starts programs, or lets VAF do
    so, in a folder somebody else may have filled."""
    if os.name == "nt":
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    value = os.environ.get("PATH")
    kept = absolute_path_parts(value or "")
    if not kept and os.name != "nt":
        kept = absolute_path_parts(os.defpath)
    if kept:
        if os.pathsep.join(kept) != value:
            os.environ["PATH"] = os.pathsep.join(kept)
    elif value is not None:
        del os.environ["PATH"]


def child_env(base: "dict | None" = None) -> dict:
    """The environment for a VAF process VAF starts: ``base``, or this process's, with only the
    absolute parts of ``PYTHONPATH``. A VAF process cleaned its own at the start
    (``drop_relative_pythonpath``); a host program that imported ``vaf`` did not."""
    env = dict(os.environ if base is None else base)
    if "PYTHONPATH" in env:
        kept = _absolute_parts(env.pop("PYTHONPATH"))
        if kept:
            env["PYTHONPATH"] = kept
    return env


def drop_relative_pythonpath() -> None:
    """Take every empty or relative part out of ``PYTHONPATH``, for the processes started from
    here on, and the folders these parts stood for off this process's ``sys.path``. A folder
    that an absolute part names as well stays."""
    value = os.environ.get("PYTHONPATH")
    if value is None:
        return
    kept = _absolute_parts(value)
    if kept == value and value:
        return
    if kept:
        os.environ["PYTHONPATH"] = kept
    else:
        del os.environ["PYTHONPATH"]
    if not value:
        return      # an empty variable counts as unset: Python put nothing on the path for it
    try:
        gone = {_norm(p) for p in value.split(os.pathsep) if not os.path.isabs(p)}
        gone -= {_norm(p) for p in kept.split(os.pathsep) if p} | _pythons_own_folders()
        # As written too: Windows drops a blank at the end of a full path, so the entry Python
        # made of the part " " reads another way when it is made absolute once more.
        sys.path[:] = [e for e in sys.path if not isinstance(e, str)
                       or not {_norm(e), os.path.normcase(e)} & gone]
    except OSError:     # the current folder is gone: only a relative entry can still mean it
        sys.path[:] = [e for e in sys.path if not isinstance(e, str) or os.path.isabs(e)]


def leave_start_folder() -> None:
    """Take the folder Python put first on ``sys.path`` for this start off again, and what
    ``PYTHONPATH`` said about the current folder (``drop_relative_pythonpath``). Then make sure
    the folder holding ``vaf`` is on the path (a checkout that was never installed is on it
    only through the start), ahead of the installed packages but behind the standard library,
    which nothing in a checkout may shadow. Programs come from ``PATH`` from here on
    (``programs_from_path_only``).

    For VAF's own entry points, as their first statement and once per process."""
    programs_from_path_only()
    if getattr(sys, "frozen", False):
        return      # a bundle's path is the bundle's own; no folder was added for the start
    package = package_folder()
    parent = os.path.dirname(package)
    # Safe path mode (-P, -I, PYTHONSAFEPATH) adds nothing for -m; the first entry is then
    # Python's own, unless vaf/__main__.py put VAF's there.
    safe = getattr(sys.flags, "safe_path", False) or sys.flags.isolated
    if sys.path and (not safe or _norm(sys.path[0]) in {_norm(package), _norm(parent)}):
        del sys.path[0]
    drop_relative_pythonpath()
    if not any(isinstance(e, str) and _norm(e) == _norm(parent) for e in sys.path):
        at = next((i for i, e in enumerate(sys.path)
                   if os.path.basename(str(e)) in ("site-packages", "dist-packages")),
                  len(sys.path))
        sys.path.insert(at, parent)


def vaf_command(*args, python: "str | None" = None) -> list:
    """The command line that runs ``vaf <args>`` with this process's own code, whatever the
    child's current folder or ``PYTHONPATH`` holds.

    ``python``: another interpreter than this process's. Without ``vaf/__main__.py`` (``vaf
    update --tag`` to an older version replaced the package folder under this process) the
    older form ``-m vaf.main``, the only one that version knows."""
    package = package_folder()
    has_main = os.path.isfile(os.path.join(package, "__main__.py"))
    return [python or sys.executable, *([package] if has_main else ["-m", "vaf.main"]),
            *[str(a) for a in args]]


# For a line of its own below the commands: what stands behind a command is copied with it.
POWERSHELL_NOTE = "(This is for PowerShell. In cmd.exe, type powershell first.)"


def command_to_type(command: list) -> str:
    """``command`` as a person types it, on Windows for PowerShell: every argument that holds more
    than plain characters stands in single quotes, where nothing has a meaning except a quote,
    which is doubled (PowerShell takes the typographic ones for the same). A quoted program is a
    text there until the call operator stands in front of it."""
    if os.name != "nt":
        import shlex
        return shlex.join(command)
    import re
    line = " ".join(part if re.fullmatch(r"[A-Za-z0-9\\/:._-]+", part)
                    else "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", part) + "'" for part in command)
    return f"& {line}" if line.startswith("'") else line


def powershell_only(commands: list) -> bool:
    """Whether one of the lines a person types works in PowerShell only, see POWERSHELL_NOTE."""
    return os.name == "nt" and any("'" in c and not c.startswith("powershell ") for c in commands)


def neutral_folder() -> str:
    """A folder to start another Python program in: the interpreter's own, never the
    person's."""
    return sys.prefix


def start_library_helper() -> None:
    """On macOS: start the helper process of ``multiprocessing`` now, from ``neutral_folder()``.

    Python keeps one such helper per process and there starts it on a library's first request;
    started here, it works in the interpreter's folder for as long as this process lives. A
    helper that something ends before that is Python's to start again. Linux and Windows start
    none for what VAF's libraries use, and a bundle's executable is no interpreter to start one.

    For VAF's own entry point, before anything runs beside it: the current folder changes for
    the moment of the start. Where it could not be entered again, nothing is started."""
    if sys.platform != "darwin" or getattr(sys, "frozen", False):
        return
    try:
        here = os.open(".", os.O_RDONLY)
    except OSError:
        return
    try:
        from multiprocessing import resource_tracker
        os.chdir(neutral_folder())
        resource_tracker.ensure_running()
    except Exception:
        pass            # without it a library starts the helper itself, as in any program
    finally:
        os.fchdir(here)
        os.close(here)


def library_helper_pid() -> "int | None":
    """The pid of that helper, or None. It ends by itself with this process."""
    tracker = getattr(sys.modules.get("multiprocessing.resource_tracker"), "_resource_tracker", None)
    return getattr(tracker, "_pid", None)
