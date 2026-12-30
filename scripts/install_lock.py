# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Install the locked packages into the Python that runs this script, every file hash-checked.

    venv/bin/python -I scripts/install_lock.py [--set desktop|headless] [--root DIR] [--check]
                                               [--cache-dir DIR] [--force] [--no-project]

install.sh, install.ps1, the dependency prompt of vaf/main.py, every CI lane that installs the lock
and scripts/ci_check.sh run this file, so the steps live in one place. Standard library only: it
runs before anything is installed. It stays in scripts/: started as a file in vaf/core, the
platform.py there would hide the standard library's. Its own output is ASCII, for a Windows
console on a legacy code page.

The sets: ``desktop`` is requirements.lock, ``headless`` is requirements-headless.lock, what a
server needs. When a desktop package has no file for this system (the Qt window on an older
Linux), the headless set is installed instead and the last line says so: VAF then opens in the
browser. Both sets are locked.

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
  4. VAF itself, editable, with --no-deps: nothing outside the lock is resolved.
Any step that fails ends the run. There is no option to go on without the hashes.

A package that is installed at its locked version already is left as it is, and pip then checks no
hash. Deliberate: reinstalling everything would download about 0.5 GB and rewrite the venv in use
at every update, for packages that have run before. ``--force`` reinstalls all of them (CI does).
To start over, delete the venv folder and run the installer.

Without ``--cache-dir`` pip runs without its cache: it trusts a wheel it built and cached earlier
past --require-hashes. ``--check`` downloads and checks every file that an installation would need
and changes nothing; a later run with the same ``--cache-dir`` takes the files from there. It uses
the locked pip and setuptools from a temporary folder, so an older pip in the venv does not decide
how the lock is read.

pip's own settings (a mirror, a proxy) stay in force. A mirror that serves the published files
works, one that rebuilds them is refused by the hashes.

Exit codes: 0 done, 3 a file did not match its checksum, 4 a package has no file for this system,
5 the packages could not be loaded, 1 anything else. The last line of the output is one sentence
for a person; on a failure pip's last lines come before it.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path

LOCKS = {"desktop": "requirements.lock", "headless": "requirements-headless.lock"}
PIP_LOCK = Path(".github") / "requirements" / "pip.lock"

OK, FAILED, MISMATCH, NO_FILE, NO_DOWNLOAD = 0, 1, 3, 4, 5

SENTENCES = {
    FAILED: "The packages could not be installed. The lines above say why.",
    MISMATCH: ("A package did not match the checksum recorded for this VAF version, so it was not "
               "installed. Often a proxy, a package mirror or a virus scanner changed the download. "
               "Try again later or on another network. If it stays, please report it."),
    NO_FILE: ("{package} has no file for this system and Python version, so this VAF version "
              "cannot be installed here. docs/setup/INSTALLATION_GUIDE.md lists the supported "
              "systems."),
    NO_DOWNLOAD: ("The packages could not be downloaded. Check the internet connection, and the "
                  "proxy or package mirror if you use one, then try again."),
}
_NO_DESKTOP = ("The desktop window and the tray icon are not available for this system, so VAF "
               "opens in the browser.")

_TAIL = 40  # lines of pip's output shown on a failure
_LINE_MAX = 2000  # characters kept of one of them

_MISMATCH_TEXT = "DO NOT MATCH THE HASHES"
_NOT_FOUND = re.compile(r"No matching distribution found for ([A-Za-z0-9][A-Za-z0-9._-]*)")
_LOCAL_TROUBLE = ("[Errno 28]", "[Errno 13]", "No space left on device", "Permission denied")
_NETWORK_TROUBLE = ("Retrying (Retry(", "ReadTimeoutError", "ConnectTimeoutError", "ConnectionResetError",
                    "NewConnectionError", "NameResolutionError", "SSLError", "ProtocolError",
                    "IncompleteRead", "incomplete-download", "Temporary failure in name resolution")


class PipOutput:
    """What pip printed, read line by line: the last lines, and what they say about a failure."""

    def __init__(self):
        self.tail = deque(maxlen=_TAIL)
        self.package = None
        self._mismatch = self._none_found = self._local = self._network = False

    def feed(self, line: str) -> None:
        line = line.rstrip("\r\n")
        self.tail.append(line[:_LINE_MAX])
        self._mismatch = self._mismatch or _MISMATCH_TEXT in line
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
            # Without a connection pip knows no version at all; where only this system's file is
            # missing it lists the versions it found.
            return NO_DOWNLOAD if self._none_found else NO_FILE
        if self._local:
            return FAILED
        return NO_DOWNLOAD if self._network else FAILED


def say(text: str) -> None:
    print(text.encode("ascii", "backslashreplace").decode("ascii"), flush=True)


def run_pip(args: list, pip: list, env: dict | None = None) -> PipOutput:
    """Run pip (``pip`` is how it is started) and return its output, with ``status`` set."""
    out = PipOutput()
    # -I: neither the folder VAF is started from nor PYTHONPATH decides which pip runs.
    proc = subprocess.Popen([sys.executable, "-I", *pip, *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    with proc:
        for raw in proc.stdout:
            out.feed(raw.decode("utf-8", "replace"))
    out.status = out.code(proc.returncode)
    return out


def setuptools_block(lock: str) -> str:
    """The lock's setuptools entry, as a requirements file of its own."""
    block = []
    for line in lock.splitlines():
        if line.startswith("setuptools=="):
            block.append(line)
        elif block and line[:1] not in ("", " "):
            break
        elif block:
            block.append(line)
    if not block:
        raise ValueError("the lock pins no setuptools; an sdist build would fetch one unpinned")
    return "\n".join(block) + "\n"


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked_names(lock: str) -> set:
    return {_canonical(m.group(1)) for m in re.finditer(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==",
                                                       lock, re.M)}


def _finish(out: PipOutput) -> int:
    for line in out.tail:
        say("    " + line)
    say(SENTENCES[out.status].format(package=out.package))
    return out.status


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
    setuptools = scratch / "setuptools.txt"
    try:
        setuptools.write_text(setuptools_block(lock.read_bytes().decode("utf-8")), encoding="utf-8")
    except ValueError as e:
        say(f"{lock}: {e}. Nothing was installed.")
        return FAILED

    hashed = ["install", "--disable-pip-version-check", "--no-input", "--progress-bar", "off",
              "--require-hashes"]
    hashed += ["--cache-dir", str(options.cache_dir.resolve())] if options.cache_dir else ["--no-cache-dir"]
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
        out = run_pip(args, pip)
        if out.status != OK:
            return _finish(out)

    if options.check:
        # A folder with a __main__ runs as a program. The build of an sdist is a child process
        # without -I, so it finds the locked setuptools through PYTHONPATH.
        pip, env = [str(tools / "pip")], {**os.environ, "PYTHONPATH": str(tools)}
        if options.force:
            hashed.append("--force-reinstall")
        hashed.append("--dry-run")
        say("Downloading and checking the packages (this can take several minutes)...")
    else:
        say("Downloading, checking and installing the packages (this can take several minutes)...")
    hashed.append("--no-build-isolation")
    out = run_pip([*hashed, "-r", str(lock)], pip, env)
    desktop_missing = False
    if out.status == NO_FILE and options.set == "desktop":
        headless = root / LOCKS["headless"]
        if headless.is_file() and _canonical(out.package) not in locked_names(
                headless.read_bytes().decode("utf-8")):
            desktop_missing = True
            say(f"{out.package} has no file for this system. Taking the packages without the desktop window...")
            out = run_pip([*hashed, "-r", str(headless)], pip, env)
    if out.status != OK:
        return _finish(out)

    if not options.check and not options.no_project:
        say("Installing VAF...")
        out = run_pip(["install", "--disable-pip-version-check", "--no-input", "--no-deps",
                       "--no-build-isolation", "-e", str(root)], pip)
        if out.status != OK:
            return _finish(out)
    done = ("Every package is available and matches its checksum. Nothing was changed."
            if options.check else "The packages of this VAF version are installed.")
    say(f"{done} {_NO_DESKTOP}" if desktop_missing else done)
    return OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Install VAF's locked packages into this Python.")
    parser.add_argument("--set", choices=sorted(LOCKS), default="desktop",
                        help="desktop (default), or headless for a server")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="the VAF folder whose locks are installed (default: this one)")
    parser.add_argument("--check", action="store_true",
                        help="download and check everything, change nothing")
    parser.add_argument("--cache-dir", type=Path, help="keep the downloads in this folder")
    parser.add_argument("--force", action="store_true", help="reinstall every package")
    parser.add_argument("--no-project", action="store_true", help="leave VAF itself out")
    options = parser.parse_args(argv)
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
