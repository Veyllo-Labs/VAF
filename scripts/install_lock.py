# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Install the locked packages into the Python that runs this script, every file hash-checked.

    venv/bin/python -I scripts/install_lock.py [--set desktop|headless|tray] [--root DIR] [--check]
                                               [--cache-dir DIR] [--force] [--no-project]
                                               [--project DIR]

install.sh, install.ps1, the dependency prompt of vaf/main.py, `vaf update`, every CI lane that
installs the lock and scripts/ci_check.sh run this file, so the steps live in one place.
`vaf update` runs the file of the version it goes to, from a folder of its own: an installed
version calls it with --set, --root, --project, --cache-dir and --check and reads the exit codes
and the last line, so those keep their meaning in every later version. Standard library only: it
runs before anything is installed. It stays in scripts/: started as a file in vaf/core, the
platform.py there would hide the standard library's. Its own output is ASCII, for a Windows
console on a legacy code page.

The sets: ``desktop`` is requirements.lock, ``headless`` is requirements-headless.lock, what a
server needs. When no file of a desktop package is found for this system (the Qt window on an
older Linux), the headless set is installed instead and the last line says so: VAF then opens in
the browser. Where an older version of the window is installed already, it stays and still opens
(measured with PySide6 6.8 beside the other packages of the lock), and the last line says that.

``tray`` (requirements-tray.lock) is PyGObject for the tray icon on Linux, a step of its own after
the desktop set. It has no wheel, so it is built here against the headers of the system: the build
tools first, then pycairo, which PyGObject's build looks for, then PyGObject, each by hash and
without pip's isolation. Where a header is missing the build fails (PyGObject's own settings forbid
it to clone the library instead). The icon is optional, so install.sh goes on after a failure,
except after a wrong checksum. `vaf update` does not run this step: an installed PyGObject depends on no locked version.

The steps, in order:
  1. pip, by hash (.github/requirements/pip.lock): the tool that checks every other hash must not
     be the one unchecked download, and PyPI lets a release gain new files after the fact, so a
     version pin alone is not an artefact pin.
  2. setuptools, by hash, from the lock, before anything is built. The lock holds a release with
     no wheel (proxy-tools), and pip builds an sdist in an isolated environment that it fills from
     PyPI with no pin and no hash. With the locked setuptools installed, steps 3 and 4 build
     without isolation and download nothing unlocked. An sdist that needs another build backend
     then fails here, which is the point.
  3. The lock, every file by hash.
  4. VAF itself, editable, with --no-deps: nothing outside the lock is resolved. ``--project``
     names its folder where the locks lie in another one (--root).
Any step that fails ends the run. There is no option to go on without the hashes. A setting of
pip's own can send the packages elsewhere, or keep pip from installing any, while pip reports
success (dry-run, target, prefix, root, python; from PIP_ variables or a pip.conf), so step 3 is
believed only when this Python has the locked versions afterwards.

A package that is installed at its locked version already is left as it is, and pip then checks no
hash. Deliberate: reinstalling everything would download about 0.5 GB and rewrite the venv in use
at every update, for packages that have run before. ``--force`` reinstalls all of them (CI does).
To start over, delete the venv folder and run the installer.

Without ``--cache-dir`` pip runs without its cache: it trusts a wheel it built and cached earlier
past --require-hashes. ``--check`` downloads and checks every file that an installation would
load, so not those of packages installed at their locked version (``--force``: every file), and
changes nothing; a later run with the same ``--cache-dir`` takes the files from there. It uses
the locked pip and setuptools from a temporary folder, so an older pip in the venv does not decide
how the lock is read.

pip's own settings (a mirror, a proxy) stay in force. A mirror that serves the published files
works, one that rebuilds them is refused by the hashes.

Exit codes: 0 done, 3 a file did not match its checksum, 4 no file of a package was found for this
system, 5 the packages could not be loaded, 1 anything else. The last line of the output is one
sentence for a person; on a failure pip's last lines come before it.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path

LOCKS = {"desktop": "requirements.lock", "headless": "requirements-headless.lock",
         "tray": "requirements-tray.lock"}
PIP_LOCK = Path(".github") / "requirements" / "pip.lock"

OK, FAILED, MISMATCH, NO_FILE, NO_DOWNLOAD = 0, 1, 3, 4, 5

REPORT_URL = "https://github.com/Veyllo-Labs/VAF/issues"
SENTENCES = {
    FAILED: "The packages could not be installed. The lines above say why.",
    MISMATCH: ("A package did not match the checksum recorded for this VAF version, so it was not "
               "installed. Often a proxy, a package mirror or a virus scanner changed the download. "
               "Try again later or on another network. If it stays, please report it at "
               f"{REPORT_URL}."),
    NO_FILE: ("{package} was not found in the version VAF needs for this system and this Python. "
              "docs/setup/INSTALLATION_GUIDE.md lists the systems and Python versions VAF supports. "
              "If yours is one of them, try again later, and without a package mirror or proxy if "
              f"you use one. If it stays, please report it at {REPORT_URL}."),
    NO_DOWNLOAD: ("The packages could not be downloaded. Check the internet connection, and the "
                  "proxy or package mirror if you use one, then try again."),
}
_NO_DESKTOP = ("The packages for the desktop window, the tray icon and the terminal microphone are "
               "left out, because {package} was not found for this system. VAF opens in the browser. "
               "If you use a package mirror, try again without it.")
_OLDER_DESKTOP = ("The desktop window, the tray icon and the terminal microphone keep the versions that are "
                  "installed, because {package} was not found for this system in the version VAF needs. "
                  "If you use a package mirror, try again without it.")
_TRAY_DONE = "The packages for the tray icon are installed."
_NO_TRAY = "The packages for the tray icon could not be installed. The lines above say why."
_WINDOW = ("webview", "qtpy", "PySide6")  # what the desktop window needs, by module
# The order PyGObject has to be built in; everything else in its lock is a build tool.
_TRAY_BUILDS = ("pycairo", "pygobject")
_ELSEWHERE = ("pip reported no error, but the locked version of {package} is not in this Python. "
              "Often a setting of pip sends the packages elsewhere: look for dry-run, target, prefix, "
              "root and python in pip's configuration file and in the variables that start with PIP_.")

_SIZE = "about 0.5 GB for a new installation, on a slow connection this takes long"
_SIZE_CHECK = "only what changed is downloaded, on a slow connection this can take long"

_WRITING = "Writing the packages..."

_TAIL = 40  # lines of pip's output shown on a failure
_LINE_MAX = 2000  # characters kept of one of them

# The line with this text speaks of tampering and tells the reader to update the hashes, which is
# advice for whoever writes a lock. It is not shown: the lines after it name the package and both
# sums, and the sentence says what to do.
_MISMATCH_TEXT = "DO NOT MATCH THE HASHES"
_NOT_FOUND = re.compile(r"No matching distribution found for ([A-Za-z0-9][A-Za-z0-9._-]*)")
_LOCAL_TROUBLE = ("[Errno 28]", "[Errno 13]", "No space left on device", "Permission denied")
_NETWORK_TROUBLE = ("Retrying (Retry(", "ReadTimeoutError", "ConnectTimeoutError", "ConnectionResetError",
                    "NewConnectionError", "NameResolutionError", "SSLError", "ProtocolError",
                    "IncompleteRead", "incomplete-download", "Temporary failure in name resolution",
                    "Could not fetch URL")


class PipOutput:
    """What pip printed, read line by line: the last lines, what they say about a failure, and the
    packages the person added that do not fit the installed ones (``conflicts``)."""

    def __init__(self):
        self.tail = deque(maxlen=_TAIL)
        self.package = None
        self.conflicts: list = []
        self._mismatch = self._none_found = self._local = self._network = False

    def feed(self, line: str) -> None:
        line = line.rstrip("\r\n")
        if _MISMATCH_TEXT in line:
            self._mismatch = True
            return
        self.tail.append(line[:_LINE_MAX])
        if (" requires " in line and (", but you have " in line or ", which is not installed." in line)
                and len(self.conflicts) < _TAIL):
            self.conflicts.append(line[:_LINE_MAX])
        self._none_found = self._none_found or "(from versions: none)" in line
        self._local = self._local or any(t in line for t in _LOCAL_TROUBLE)
        self._network = self._network or any(t in line for t in _NETWORK_TROUBLE)
        if self.package is None and "No matching distribution" in line:
            found = _NOT_FOUND.search(line)
            self.package = found and found.group(1).rstrip("._-")

    def code(self, returncode: int) -> int:
        """The exit code for a pip run that ended with ``returncode``."""
        if returncode == 0:
            return OK
        if self._mismatch:
            return MISMATCH
        if self.package is not None:
            # pip knows no version ("none") without a connection, and also when no version has a
            # file for this system. Only its connection errors tell the two apart.
            return NO_DOWNLOAD if self._none_found and self._network else NO_FILE
        if self._local:
            return FAILED
        return NO_DOWNLOAD if self._network else FAILED


def say(text: str) -> None:
    print(text.encode("ascii", "backslashreplace").decode("ascii"), flush=True)


def progress(line: str) -> str | None:
    """What a line of pip's output says about a step that takes long: a file of a megabyte or more
    that is loaded now, or the writing of the packages at the end."""
    line = line.strip()
    if line.startswith("Downloading ") and line.endswith(("MB)", "GB)")):
        return line[:_LINE_MAX]
    return _WRITING if line.startswith("Installing collected packages:") else None


def run_pip(args: list, pip: list, env: dict | None = None, check: bool = False) -> PipOutput:
    """Run pip (``pip`` is how it is started) and return its output, with ``status`` set. For a
    ``check`` only the downloads are shown: what pip writes then is a temporary folder."""
    out = PipOutput()
    # -I: neither the folder VAF is started from nor PYTHONPATH decides which pip runs.
    proc = subprocess.Popen([sys.executable, "-I", *pip, *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    with proc:
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace")
            out.feed(line)
            if (text := progress(line)) and not (check and text == _WRITING):
                say("    " + text)
    out.status = out.code(proc.returncode)
    return out


def lock_entries(lock: str, wanted) -> str:
    """The entries of ``lock`` whose package name ``wanted`` accepts, as a requirements file."""
    kept, keep = [], False
    for line in lock.splitlines():
        if line[:1] not in ("", " "):
            entry = _ENTRY.match(line)
            keep = entry is not None and wanted(_canonical(entry.group(1)))
        if keep:
            kept.append(line)
    return "".join(line + "\n" for line in kept)


def setuptools_block(lock: str) -> str:
    """The lock's setuptools entry, as a requirements file of its own."""
    block = lock_entries(lock, "setuptools".__eq__)
    if not block:
        raise ValueError("the lock pins no setuptools; an sdist build would fetch one unpinned")
    return block


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


_ENTRY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==", re.M)


def locked_names(lock: str) -> set:
    return {_canonical(m.group(1)) for m in _ENTRY.finditer(lock)}


def not_installed(lock: str) -> str | None:
    """A package of ``lock`` whose locked version this Python does not have, or None.

    Only entries without a marker are read: they apply to every system, so nothing here has to
    decide whether one belongs to this machine. Every version found counts, because an interrupted
    pip can leave the metadata of an old one beside the new. A package may spell its version
    another way than the index, and a local build adds a label (``1.0+cpu``): both are the locked
    release."""
    # The version rules are PEP 440's, and pip carries their implementation.
    from pip._vendor.packaging.version import InvalidVersion, Version

    def release(text, public=False):
        try:
            version = Version(text)
            return Version(version.public) if public else version
        except (InvalidVersion, TypeError):  # no version at all in broken metadata
            return text

    importlib.invalidate_caches()
    have = set()
    for d in importlib.metadata.distributions():
        name = _canonical(d.metadata["Name"] or "")
        have |= {(name, release(d.version)), (name, release(d.version, public=True))}
    for m in re.finditer(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)[ \t]*\\?\r?$", lock, re.M):
        if (_canonical(m.group(1)), release(m.group(2))) not in have:
            return m.group(1)
    return None


def _finish(out: PipOutput) -> int:
    for line in out.tail:
        say("    " + line)
    say(SENTENCES[out.status].format(package=out.package))
    return out.status


def _pip_args(options: argparse.Namespace) -> list:
    args = ["install", "--disable-pip-version-check", "--no-input", "--progress-bar", "off",
            "--require-hashes"]
    return args + (["--cache-dir", str(options.cache_dir.resolve())] if options.cache_dir else ["--no-cache-dir"])


def install_tray(options: argparse.Namespace, lock: Path, scratch: Path) -> int:
    """The tray icon's packages, built from source in the order they need each other."""
    text = _text(lock)
    args = [*_pip_args(options), "--no-deps", "--no-build-isolation"]
    if options.force:
        args.append("--force-reinstall")
    # The build starts meson and ninja by name, and they lie beside this Python.
    env = {**os.environ, "PATH": os.pathsep.join([os.path.dirname(sys.executable), os.environ.get("PATH", "")])}
    say("Building the packages for the tray icon...")
    steps = [lambda name: name not in _TRAY_BUILDS, *(name.__eq__ for name in _TRAY_BUILDS)]
    for number, wanted in enumerate(steps):
        entries = scratch / f"tray-{number}.txt"
        entries.write_text(lock_entries(text, wanted), encoding="utf-8")
        out = run_pip([*args, "-r", str(entries)], ["-m", "pip"], env)
        if out.status == FAILED:
            for line in out.tail:
                say("    " + line)
            say(_NO_TRAY)
        if out.status != OK:
            return FAILED if out.status == FAILED else _finish(out)
    if missing := not_installed(text):
        say(_ELSEWHERE.format(package=missing))
        return FAILED
    say(_TRAY_DONE)
    return OK


def install(options: argparse.Namespace, scratch: Path) -> int:
    root = options.root.resolve()
    pip_lock, lock = root / PIP_LOCK, root / LOCKS[options.set]
    for path in (pip_lock, lock):
        if not path.is_file():
            say(f"{path} is missing, so the packages cannot be checked. Nothing was installed.")
            return FAILED
    if importlib.util.find_spec("pip") is None:
        say(f"The Python environment {sys.prefix} has no pip. Delete that folder and run the installer again.")
        return FAILED
    if options.set == "tray":
        return install_tray(options, lock, scratch)
    setuptools = scratch / "setuptools.txt"
    try:
        setuptools.write_text(setuptools_block(_text(lock)), encoding="utf-8")
    except ValueError as e:
        say(f"{lock}: {e}. Nothing was installed.")
        return FAILED

    hashed = _pip_args(options)
    pip, env = ["-m", "pip"], None
    if options.check:
        tools = scratch / "tools"
        hashed_tools = [*hashed, "--no-deps", "--target", str(tools)]
        steps = [("Checking the installer tools", [*hashed_tools, "-r", str(pip_lock), "-r", str(setuptools)])]
    else:
        if options.force:
            hashed.append("--force-reinstall")
        steps = [("Installing pip", [*hashed, "-r", str(pip_lock)]),
                 ("Installing setuptools", [*hashed, "--no-deps", "-r", str(setuptools)])]
    for title, args in steps:
        say(title + "...")
        out = run_pip(args, pip, check=options.check)
        if out.status != OK:
            return _finish(out)
    # Before the large download: a pip that puts setuptools elsewhere does so with the rest.
    arrived = (tools / "pip").is_dir() if options.check else not not_installed(_text(setuptools))
    if not arrived:
        say(_ELSEWHERE.format(package="pip" if options.check else "setuptools"))
        return FAILED

    if options.check:
        # A folder with a __main__ runs as a program. The build of an sdist is a child process
        # without -I, so it finds the locked setuptools through PYTHONPATH.
        pip, env = [str(tools / "pip")], {**os.environ, "PYTHONPATH": str(tools)}
        if options.force:
            hashed.append("--force-reinstall")
        hashed.append("--dry-run")
        say(f"Downloading and checking the packages ({_SIZE_CHECK})...")
    else:
        say(f"Downloading, checking and installing the packages ({_SIZE})...")
    hashed.append("--no-build-isolation")
    out = run_pip([*hashed, "-r", str(lock)], pip, env, options.check)
    left_out = None  # the desktop package that was not found
    if out.status == NO_FILE and options.set == "desktop":
        headless = root / LOCKS["headless"]
        if headless.is_file() and _canonical(out.package) not in locked_names(_text(headless)):
            left_out, lock = out.package, headless
            say(f"{left_out} was not found for this system. Taking the packages without the desktop window...")
            out = run_pip([*hashed, "-r", str(headless)], pip, env, options.check)
    if out.status != OK:
        return _finish(out)
    if not options.check and (missing := not_installed(_text(lock))):
        say(_ELSEWHERE.format(package=missing))
        return FAILED

    conflicts = out.conflicts
    if not options.check and not options.no_project:
        say("Installing VAF...")
        out = run_pip(["install", "--disable-pip-version-check", "--no-input", "--no-deps",
                       "--no-build-isolation", "-e", str((options.project or root).resolve())], pip)
        if out.status != OK:
            return _finish(out)
    if conflicts:
        say("Other packages in this environment do not fit VAF's versions, which were installed all the same:")
        for line in conflicts:
            say("    " + line)
    if not options.check:
        done = "The packages of this VAF version are installed."
    elif options.force:
        done = "Every package is available and matches its checksum. Nothing was changed."
    else:
        done = ("Every package that is not installed yet is available and matches its checksum. "
                "Installed ones were not checked again. Nothing was changed.")
    if left_out:
        importlib.invalidate_caches()
        older = all(importlib.util.find_spec(name) for name in _WINDOW)
        done += " " + (_OLDER_DESKTOP if older else _NO_DESKTOP).format(package=left_out)
    say(done)
    return OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Install VAF's locked packages into this Python.")
    parser.add_argument("--set", choices=sorted(LOCKS), default="desktop",
                        help="desktop (default), headless for a server, or tray for the tray icon on Linux")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="the VAF folder whose locks are installed (default: this one)")
    parser.add_argument("--check", action="store_true",
                        help="download and check what an installation would load, change nothing")
    parser.add_argument("--cache-dir", type=Path, help="keep the downloads in this folder")
    parser.add_argument("--force", action="store_true", help="reinstall every package")
    parser.add_argument("--no-project", action="store_true", help="leave VAF itself out")
    parser.add_argument("--project", type=Path, help="the VAF folder that is installed (default: --root)")
    options = parser.parse_args(argv)
    if options.check and options.set == "tray":
        parser.error("--check does not work with --set tray")
    try:
        with tempfile.TemporaryDirectory(prefix="vaf-install-") as scratch:
            return install(options, Path(scratch))
    except KeyboardInterrupt:
        say("Stopped.")
        return FAILED
    except OSError as e:
        say(f"The packages could not be installed: {e}")
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
