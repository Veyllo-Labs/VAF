# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Stage VAF's built web interface into the package, and check that a dist carries it.

A pip install has no ``web/`` and no Node.js, so the release ships the static export inside the
package: ``vaf/web_ui``, which ``vaf.harness.ui_bundle.PACKAGED_BUNDLE_DIR`` serves and the
``web_ui/**/*`` package-data entry in pyproject.toml puts into the sdist and the wheel.

    stage_web_ui.py [--source web/out] [--target vaf/web_ui] [--web web]
        Copy the export into the target, replacing an earlier staging, and write
        ``THIRD_PARTY_NOTICES.txt`` next to it. Refused (exit 1, nothing touched) when the
        export lacks ``index.html`` or ``login.html``, or holds a dot entry or a symlink (the
        server never serves a dot component, and a link would copy whatever it points at), and
        when ``web/node_modules`` lacks a production package the lockfile does not mark
        optional (the notices are read from the installed packages; npm skips the optional
        ones of other platforms).

    stage_web_ui.py --check-dist <dir> [--target vaf/web_ui]
        The one wheel and the one sdist in ``<dir>`` must carry exactly the staged file set
        under ``vaf/web_ui/``, and the staged notices, which list at least one package. Exit 0,
        or exit 1 naming what is missing or extra.

Relative paths are taken from the repository root. Standard library only (the release runs it
with the runner's own Python before anything is installed).

The target is replaced whole. It is resolved once, first, and every check and every step
uses only that resolved path: ``<folder>/<missing>/..`` names ``<folder>`` only once
``<missing>`` exists, so a check of the path as typed would pass where the removal hits
``<folder>``. Two checks stand before anything changes: the target may not be, contain or lie
inside the export, nor be or contain the web folder or the repository; and a target that exists
must be empty or an earlier staging (it holds the notices file). A wrong ``--target`` is
refused, never emptied. The copy is made into a new folder that is always a sibling of the
resolved target; the earlier staging is moved into it, the copy renamed into place, and the
earlier staging put back when that rename fails. So a failed run leaves the earlier staging as
it was.

Why the notices: once the wheel carries the minified npm code, VAF distributes a copy of it,
and MIT, ISC, BSD and Apache-2.0 ask for their notice in every copy. NAMED BOUNDARY: the file
lists every production package of ``web/package-lock.json`` that the build installed, which is
more than the bundle contains (native build-time packages are listed too). A list of exactly
what the bundler kept would need a bundler plugin; listing more satisfies the notices, listing
less would not.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTICES_NAME = "THIRD_PARTY_NOTICES.txt"
SOURCE_URL = "https://github.com/Veyllo-Labs/VAF"
# What a staged folder and a dist must hold by name, besides at least one asset.
REQUIRED = ("index.html", "login.html", NOTICES_NAME)
ASSET_PREFIX = "_next/static/"
WHEEL_PREFIX = "vaf/web_ui/"
# The top-level files of a package that carry its licence and notices: LICENSE, LICENCE,
# COPYING, NOTICE, and the third-party notices of code a package incorporates
# (monaco-editor's ThirdPartyNotices.txt, measured: the one production package with such a file).
_LICENCE_PREFIXES = ("LICEN", "COPYING", "NOTICE", "THIRD")
_BUILD_FIRST = "build the web interface first (cd web && npm ci && npm run build)"
_REBUILD_HINT = ("stage it with scripts/stage_web_ui.py before python -m build, and keep the "
                 "web_ui/**/* entry in [tool.setuptools.package-data] of pyproject.toml")
# The final rename, a name of its own so a test can make it fail.
_rename = os.replace


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


class StageError(Exception):
    """A refusal: the message names the path."""


class NothingBuilt(StageError):
    """--check-dist found neither a wheel nor an sdist."""


def _from_root(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def vaf_version(root: Path = ROOT) -> str:
    """``__version__`` of vaf/version.py, read as a literal (the package is never imported)."""
    tree = ast.parse((root / "vaf" / "version.py").read_bytes().decode("utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets):
            return str(ast.literal_eval(node.value))
    raise StageError(f"{root / 'vaf' / 'version.py'} names no __version__")


def _refusal(source: Path):
    """Why ``source`` cannot be staged, or None."""
    if not source.is_dir():
        return f"{source} is not a folder: {_BUILD_FIRST}"
    for name in ("index.html", "login.html"):
        page = source / name
        if page.is_symlink() or not page.is_file():
            return f"{page} is missing, so the export is incomplete: {_BUILD_FIRST}"
    for entry in sorted(source.rglob("*")):
        if entry.name.startswith("."):
            return (f"{entry} starts with a dot, and the server never serves such a file: "
                    "remove it from the export, or fix the build that writes it")
        if entry.is_symlink():
            return (f"{entry} is a symbolic link, and the bundle holds regular files only: "
                    "remove it from the export, or fix the build that writes it")
    return None


def _dependency_refusal(web: Path):
    """Why the notices cannot be written from ``web``, or None: the lockfile and every
    production package it does not mark optional must be installed."""
    if not (web / "package-lock.json").is_file():
        return f"{web / 'package-lock.json'} is missing: the notices are read from it"
    if not (web / "node_modules").is_dir():
        return (f"{web / 'node_modules'} is missing: the notices are read from the installed "
                f"packages; run npm ci in {web} first")
    lock = json.loads((web / "package-lock.json").read_bytes().decode("utf-8"))
    missing = sorted(key for key, entry in (lock.get("packages") or {}).items()
                     if key and isinstance(entry, dict) and entry.get("dev") is not True
                     and entry.get("optional") is not True and not (web / key).is_dir())
    if missing:
        named = ", ".join(missing[:3]) + (", ..." if len(missing) > 3 else "")
        verb = "is" if len(missing) == 1 else "are"
        return (f"{_count(len(missing), 'production package', 'production packages')} of the "
                f"lockfile {verb} not installed in {web} ({named}): run npm ci in {web} again")
    return None


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _target_refusal(target: Path, source: Path, web: Path):
    """Why ``target`` may not be replaced (see the module docstring), or None."""
    resolved = target.resolve()
    if _overlaps(resolved, source.resolve()):
        return f"{target} overlaps the export {source}"
    for words, folder in (("the web folder", web), ("the repository", ROOT)):
        folder = folder.resolve()
        if resolved == folder or resolved in folder.parents:
            return f"{target} is or contains {words} ({folder})"
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        return f"{target} exists and is not a folder"
    if target.is_dir() and any(target.iterdir()) and not (target / NOTICES_NAME).is_file():
        return (f"{target} holds files but is no earlier staging (it has no {NOTICES_NAME}): "
                "name another --target, or remove the folder yourself if it is meant to be "
                "replaced")
    return None


def _package_name(key: str, entry: dict) -> str:
    name = entry.get("name")
    if isinstance(name, str) and name:
        return name
    return key.rsplit("node_modules/", 1)[-1]


def production_packages(web: Path) -> list:
    """``(key, name, version, licence)`` of every non-dev entry of the lockfile whose folder
    exists under ``web``, sorted by key."""
    lock = json.loads((web / "package-lock.json").read_bytes().decode("utf-8"))
    found = []
    for key, entry in (lock.get("packages") or {}).items():
        if not key or not isinstance(entry, dict) or entry.get("dev") is True:
            continue
        if not (web / key).is_dir():
            continue
        licence = entry.get("license")
        found.append((key, _package_name(key, entry), str(entry.get("version") or "unknown"),
                      str(licence) if licence else "no licence named"))
    return sorted(found)


def _licence_files(folder: Path) -> list:
    return sorted((p for p in folder.iterdir()
                   if p.is_file() and p.name.upper().startswith(_LICENCE_PREFIXES)),
                  key=lambda p: p.name)


def notices_text(web: Path, version: str) -> tuple:
    """The notices file and the number of packages it lists."""
    packages = production_packages(web)
    out = [
        "Third-party notices for VAF's web interface",
        "",
        "The web interface in this folder is VAF's own web/ (AGPL-3.0-or-later), built for",
        f"VAF {version}. Its source is at {SOURCE_URL} under the tag v{version}.",
        "It was built with the npm packages below, whose licence texts follow.",
        "Every production package installed for the build is listed, which is more than the",
        "bundle contains.",
        "",
    ]
    for key, name, version_of, licence in packages:
        out.append(f"==== {name}@{version_of} ({licence}) ====")
        files = _licence_files(web / key)
        if not files:
            out.append(f"(no licence file in the package; its package.json names: {licence})")
        for path in files:
            out.append(f"---- {Path(key, path.name).as_posix()} ----")
            out.append(path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
                       .rstrip("\n"))
        out.append("")
    return "\n".join(out) + "\n", len(packages)


def stage(source: Path, target: Path, web: Path) -> tuple:
    """Replace ``target`` with a copy of ``source`` plus the notices: (files, packages)."""
    if target.is_symlink():
        raise StageError(f"{target} is a symbolic link: name the folder itself")
    target = target.resolve()
    why = _refusal(source) or _target_refusal(target, source, web) or _dependency_refusal(web)
    if why is not None:
        raise StageError(why)
    notices, packages = notices_text(web, vaf_version())
    if not packages:
        raise StageError(f"the lockfile of {web} names no installed production package, so the "
                         f"notices would be empty: run npm ci in {web} first")
    target.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix=f".{target.name}-", dir=str(target.parent)))
    try:
        built = fresh / "web_ui"
        shutil.copytree(source, built, copy_function=shutil.copy2)
        (built / NOTICES_NAME).write_bytes(notices.encode("utf-8"))
        earlier = None
        if target.exists():
            earlier = fresh / "earlier"
            os.replace(target, earlier)
        try:
            _rename(built, target)
        except OSError:
            if earlier is not None:
                os.replace(earlier, target)
            raise
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return len(staged_files(target)), packages


def staged_files(target: Path) -> set:
    """The staged file set: names relative to ``target``, as POSIX strings."""
    return {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}


def _required_missing(names: set) -> list:
    missing = [name for name in REQUIRED if name not in names]
    if not any(name.startswith(ASSET_PREFIX) for name in names):
        missing.append(ASSET_PREFIX + "*")
    return missing


def _compare(label: str, carried: set, expected: set) -> list:
    if not carried:
        return [f"{label} carries no {WHEEL_PREFIX} files ({len(expected)} expected)"]
    problems = {f"{label} lacks {name}" for name in _required_missing(carried)}
    problems.update(f"{label} lacks {name}" for name in expected - carried)
    problems.update(f"{label} carries {name}, which the staged folder does not have"
                    for name in carried - expected)
    return sorted(problems)


def check_dist(dist: Path, target: Path) -> list:
    """What the dist in ``dist`` lacks or carries beyond the staged folder; [] when it matches."""
    if not target.is_dir():
        return [f"{target} is not a staged folder: run scripts/stage_web_ui.py first"]
    expected = staged_files(target)
    problems = [f"the staged folder lacks {name}" for name in _required_missing(expected)]
    notices = target / NOTICES_NAME
    staged_notices = notices.read_bytes() if notices.is_file() else b""
    if notices.is_file() and b"\n==== " not in staged_notices:
        problems.append(f"{notices} lists no package: stage again from an installed web/ "
                        "(npm ci)")
    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    if not wheels and not sdists:
        raise NothingBuilt(f"{dist} holds no wheel and no sdist: nothing was built there; run "
                           "python -m build (after staging) first")
    if len(wheels) != 1 or len(sdists) != 1:
        return problems + [f"{dist} holds {len(wheels)} wheels and {len(sdists)} sdists, "
                           "not one of each"]
    with zipfile.ZipFile(wheels[0]) as wheel:
        in_wheel = {n[len(WHEEL_PREFIX):] for n in wheel.namelist()
                    if n.startswith(WHEEL_PREFIX) and not n.endswith("/")}
        wheel_notices = (wheel.read(WHEEL_PREFIX + NOTICES_NAME)
                         if NOTICES_NAME in in_wheel else None)
    problems += _compare(f"the wheel {wheels[0].name}", in_wheel, expected)
    prefix = sdists[0].name[:-len(".tar.gz")] + "/" + WHEEL_PREFIX
    with tarfile.open(sdists[0], "r:gz") as sdist:
        members = {m.name[len(prefix):]: m for m in sdist.getmembers()
                   if m.isfile() and m.name.startswith(prefix)}
        sdist_notices = (sdist.extractfile(members[NOTICES_NAME]).read()
                         if NOTICES_NAME in members else None)
    problems += _compare(f"the sdist {sdists[0].name}", set(members), expected)
    for label, carried in ((f"the wheel {wheels[0].name}", wheel_notices),
                           (f"the sdist {sdists[0].name}", sdist_notices)):
        if carried is not None and carried != staged_notices:
            problems.append(f"{label} carries another {NOTICES_NAME} than the staged one")
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--source", default="web/out", help="the static export (web/out)")
    parser.add_argument("--target", default="vaf/web_ui", help="the staged folder (vaf/web_ui)")
    parser.add_argument("--web", default="web", help="the web folder with package-lock.json")
    parser.add_argument("--check-dist", metavar="DIR",
                        help="check the wheel and the sdist in DIR against the staged folder")
    args = parser.parse_args(argv)
    target = _from_root(args.target)
    if args.check_dist:
        try:
            problems = check_dist(_from_root(args.check_dist), target)
        except NothingBuilt as e:
            print(str(e), file=sys.stderr)
            return 1
        for line in problems:
            print(line, file=sys.stderr)
        if problems:
            print(f"The dist does not carry the web interface as staged: {_REBUILD_HINT}.",
                  file=sys.stderr)
            return 1
        print(f"The wheel and the sdist carry the {len(staged_files(target))} staged files.")
        return 0
    try:
        files, packages = stage(_from_root(args.source), target, _from_root(args.web))
    except (StageError, OSError, ValueError) as e:
        print(f"Not staged: {e}", file=sys.stderr)
        return 1
    print(f"Staged {_count(files, 'file', 'files')} into {target.resolve()}; the notices list "
          f"{_count(packages, 'package', 'packages')}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
