# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""How VAF's own Python processes start, so that their modules come from Python and VAF and
never from the current folder.

VAF is started through its package folder, ``python <checkout>/vaf <command>``
(``vaf/__main__.py``), a form that is the same on every supported Python and needs no
installation. ``leave_start_folder`` then puts ``sys.path`` right before anything else is
imported. ``vaf_command`` builds that command line for every VAF process VAF starts,
``child_env`` the environment, and ``neutral_folder`` is where every other Python program VAF
needs (pip, venv, the vLLM server, Python's own library helper) is started.

Importing ``vaf`` as a library changes neither ``sys.path`` nor ``PYTHONPATH``: a host
program's path is the host's. The VAF processes it starts get a clean environment all the
same.

This module imports ``os`` and ``sys`` only, both loaded before any program runs. Not even
``from __future__``: that is an import too, and it would run before the path is right.

NAMED BOUNDARIES:

- What Python itself loads before the first statement of a program is not VAF's to decide.
  It follows ``PYTHONPATH`` as the person set it, which the shell launchers therefore filter
  first (scripts/clean_pythonpath.sh), and the start form, which is why launchers use the one
  above.
- Absolute parts of ``PYTHONPATH``, the user site and ``.pth`` files belong to the person's
  environment.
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
        sys.path[:] = [e for e in sys.path if not isinstance(e, str) or _norm(e) not in gone]
    except OSError:     # the current folder is gone: only a relative entry can still mean it
        sys.path[:] = [e for e in sys.path if not isinstance(e, str) or os.path.isabs(e)]


def leave_start_folder() -> None:
    """Take the folder Python put first on ``sys.path`` for this start off again, and what
    ``PYTHONPATH`` said about the current folder (``drop_relative_pythonpath``). Then make sure
    the folder holding ``vaf`` is on the path (a checkout that was never installed is on it
    only through the start), ahead of the installed packages but behind the standard library,
    which nothing in a checkout may shadow.

    For VAF's own entry points, as their first statement and once per process."""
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
