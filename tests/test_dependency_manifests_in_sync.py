# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The hand-maintained mirrors of the dependency manifests stay in sync.

Two files restate what requirements.txt, pyproject.toml and the two package.json
files declare, and both are edited by hand:

- The DEPENDENCIES map in ``bootstrap()`` (vaf/main.py) probes each import name on
  every process start and, on a miss, offers ``pip install -r requirements.txt``.
  A pip name in the map that requirements.txt does not carry is therefore an
  endless prompt: pip installs the file, the probe still misses, the next start
  asks again (the rumps incident; the same shape a dropped manifest line takes
  when its map entry is forgotten).
- docs/legal/THIRD_PARTY.md states that it inventories every DIRECT dependency
  with its licence. A row for a package no manifest names, or a manifest entry
  with no row, is a false licence statement in a public repository. Measured
  before this guard existed: seven Python and four web dependencies had no row,
  and one web row named a package that is not a dependency.

Neither drift was caught by anything, so both are pinned here.

A third mirror is an UPPER BOUND. requirements.txt is what the installers, `vaf
update` and the scheduled newest-versions CI run install (push CI and the release
gate install requirements.lock, resolved from it), pyproject.toml is what a pip
install of the package resolves, and the THIRD_PARTY row states the range. A cap in
one and not the other hands one of the three a major release nobody tested: CI once
installed mcp 2.x from an uncapped requirements.txt while the lock held 1.x, and the
remote MCP tests failed on a renamed class.

A fourth is a FLOOR, for the packages whose floor a VAF behaviour needs. An update
(``pip install -r`` of the installation's requirements file) keeps an installed version
that satisfies the floor, so a floor below the version a behaviour needs leaves old
installs without it: uvicorn's sans-I/O WebSocket protocol, the one the door names, makes
a sender wait from 0.52.1 (the manifests floor uvicorn at 0.53, the first release the
door's tests ran on), and ``websockets.connect`` is the asyncio client the proxy's relay
calls from websockets 14.0; its ``proxy`` argument, which the Veyllo relay connection
passes, exists from 15.0. Only these floors are compared.

A fifth is a mirror no manifest carries: library copies vendored as files inside another
web package (monaco-editor's DOMPurify and marked, html2pdf.js's DOMPurify and jsPDF). The
lock, the overrides and the advisory tooling see only the npm packages of the same name,
so the table _BUNDLED_COPIES pins each copy's version together with its host's, and a
host update fails until the copies, their advisories and the docs that state them are
checked again.

requirements.txt is two files since a server install leaves out what only a desktop
session uses: it includes requirements-headless.txt (`-r`), the set a server installs,
and adds the desktop-only packages. Every reader here follows the include the way pip
does, so the rules above hold for the whole installed set.
"""
import ast
import json
import os
import random
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
_INCLUDE_RE = re.compile(r"^(?:-r|--requirement)(?:\s+|=)(\S+)$")

HEADLESS_REQUIREMENTS = "requirements-headless.txt"

# requirements.txt's own requirements: what only a desktop session uses (the tray icon,
# the desktop window, the terminal microphone). Normalised names.
DESKTOP_ONLY = (
    "pystray", "pyobjc-framework-cocoa", "pywebview", "pyside6", "qtpy", "speechrecognition",
)


def _norm(name: str) -> str:
    """One spelling per package: no extras, no markdown, no platform note."""
    name = name.strip().strip("`").strip("*")
    name = re.sub(r"\[.*?\]", "", name)
    name = re.sub(r"\(.*?\)", "", name)
    return name.strip().lower().replace("_", "-")


def _requirement_lines(rel: str = "requirements.txt"):
    """(file, name, range as written) for every requirement `rel` installs.

    A `-r` include is followed relative to the including file, as pip resolves it.
    """
    for line in (ROOT / rel).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        inc = _INCLUDE_RE.match(line)
        if inc:
            yield from _requirement_lines((Path(rel).parent / inc.group(1)).as_posix())
            continue
        m = _NAME_RE.match(line)
        if m:
            yield rel, _norm(m.group(1)), line[m.end():]


def _includes(rel: str) -> list:
    """The `-r` targets written in `rel` itself."""
    out = []
    for line in (ROOT / rel).read_text(encoding="utf-8").splitlines():
        inc = _INCLUDE_RE.match(line.split("#", 1)[0].strip())
        if inc:
            out.append(inc.group(1))
    return out


def _requirements_txt_names() -> set:
    return {name for _, name, _ in _requirement_lines()}


def _headless_names() -> set:
    return {name for _, name, _ in _requirement_lines(HEADLESS_REQUIREMENTS)}


def _pyproject_names() -> set:
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    specs = list(data["project"]["dependencies"])
    for extra_specs in data["project"]["optional-dependencies"].values():
        specs.extend(extra_specs)
    names = set()
    for spec in specs:
        m = _NAME_RE.match(spec.strip())
        if m and m.group(1).lower() != "vaf":  # the self-referential `all` extra
            names.add(_norm(m.group(1)))
    return names


def _package_json_ranges(rel: str) -> dict:
    """Package name -> version range as written, over every dependency field."""
    data = json.loads((ROOT / rel).read_text(encoding="utf-8-sig"))
    ranges = {}
    for field in ("dependencies", "devDependencies", "optionalDependencies"):
        ranges.update({_norm(k): v for k, v in data.get(field, {}).items()})
    return ranges


def _package_json_overrides(rel: str) -> dict:
    """Package name -> range as written in the ``overrides`` map (a ``$name`` value is a
    reference to that dependency's own range)."""
    data = json.loads((ROOT / rel).read_text(encoding="utf-8-sig"))
    return dict(data.get("overrides", {}))


def _package_json_names(rel: str) -> set:
    return set(_package_json_ranges(rel))


def _lock_packages(rel: str) -> dict:
    """The ``packages`` map of an npm package-lock.json: install path -> entry."""
    data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
    return data["packages"]


def _web_lock_packages() -> dict:
    """The ``packages`` map of web/package-lock.json: install path -> entry."""
    return _lock_packages("web/package-lock.json")


def _bootstrap_dependency_map_keys() -> list:
    tree = ast.parse((ROOT / "vaf/main.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.FunctionDef) and node.name == "bootstrap"):
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "DEPENDENCIES" for t in sub.targets
            ):
                assert isinstance(sub.value, ast.Dict)
                return [k.value for k in sub.value.keys]
    raise AssertionError("bootstrap() DEPENDENCIES map not found in vaf/main.py")


def _third_party_table() -> dict:
    """Section title -> {package name: Range cell} of the table rows under it."""
    sections: dict = {}
    current = None
    for line in (ROOT / "docs/legal/THIRD_PARTY.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections.setdefault(current, {})
            continue
        if current is None or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[0] == "Package" or set(cells[0]) <= set("-: "):
            continue
        sections[current][_norm(cells[0])] = cells[1]
    return sections


def _third_party_rows() -> dict:
    """Section title -> package names of the table rows under it."""
    return {title: set(rows) for title, rows in _third_party_table().items()}


def _ranges_for(prefix: str) -> dict:
    """Package name -> Range cell of the rows under every section starting with `prefix`."""
    ranges = {}
    for title, rows in _third_party_table().items():
        if title.startswith(prefix):
            ranges.update(rows)
    return ranges


def _rows_for(prefix: str) -> set:
    rows = set()
    for title, names in _third_party_rows().items():
        if title.startswith(prefix):
            rows |= names
    return rows


def test_bootstrap_dependency_map_names_only_requirements_entries():
    """Every probed package is one the SMALLER set installs: a server installs only
    requirements-headless.txt, so a desktop-only package in the map prompts on every
    command there. MUTATION: put `"pystray": "pystray"` back into the map - red."""
    missing = [k for k in _bootstrap_dependency_map_keys() if _norm(k) not in _headless_names()]
    assert not missing, (
        "vaf/main.py bootstrap() DEPENDENCIES names packages that requirements-headless.txt "
        f"does not install: {missing}. Every server install would prompt for them "
        "on every start (pip installs the file, the probe still misses)."
    )


def test_requirements_txt_is_the_headless_set_plus_the_desktop_only_packages():
    """requirements.txt includes the headless set once and adds exactly the desktop-only
    packages; nothing is named in both. MUTATION: add pystray to requirements-headless.txt,
    or move fastapi into requirements.txt's own lines - red."""
    assert _includes("requirements.txt") == [HEADLESS_REQUIREMENTS]
    assert _includes(HEADLESS_REQUIREMENTS) == []
    own = [name for src, name, _ in _requirement_lines() if src == "requirements.txt"]
    assert sorted(own) == sorted(DESKTOP_ONLY)
    headless = _headless_names()
    assert not headless & set(own), f"named in both files: {sorted(headless & set(own))}"
    # Images are not a desktop matter: vision input, PDF OCR, QR codes for 2FA.
    assert "pillow" in headless
    # The reader really followed the include: the full set is both files together.
    assert _requirements_txt_names() == headless | set(own)


@pytest.mark.parametrize("server_mode, expected", [(True, "headless"), (False, "desktop")])
def test_the_bootstrap_installs_the_locked_set_of_this_installation(
        monkeypatch, server_mode, expected):
    """A server's dependency prompt installs the headless lock, not the full one that would
    bring the desktop packages back. MUTATION: hardcode the desktop set in the auto-install -
    the server case goes red."""
    import builtins
    import importlib.util

    import vaf.main as vaf_main
    from vaf.core.config import Config

    monkeypatch.delenv("VAF_SKIP_DEP_CHECK", raising=False)
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec",
        lambda name, *a, **k: None if name == "fastapi" else real_find_spec(name, *a, **k),
    )
    # speech_language set: the speech onboarding after the install stays quiet.
    settings = {"server_mode": server_mode, "speech_language": "en-US"}
    monkeypatch.setattr(Config, "get", lambda key, default=None: settings.get(key, default))

    class _Terminal:
        def isatty(self):
            return True

    monkeypatch.setattr(vaf_main.sys, "stdin", _Terminal())
    monkeypatch.setattr(builtins, "input", lambda prompt="": "y")
    calls = []
    monkeypatch.setattr(vaf_main.subprocess, "check_call", lambda cmd, **kw: calls.append(cmd))

    vaf_main.bootstrap()

    assert len(calls) == 1, calls
    python, isolated, script, *options = calls[0]
    assert (python, isolated) == (sys.executable, "-I")
    # bootstrap() builds the path with os.path.abspath, ROOT is resolve()d: compare the files.
    assert Path(script).resolve() == (ROOT / "scripts" / "install_lock.py").resolve(), script
    assert options == ["--set", expected, "--no-project"]


def test_the_command_to_type_is_one_the_shell_runs(monkeypatch, capsys):
    """PowerShell takes a line that starts with a quoted path for a text, and a note behind a command
    is part of what is copied. The tray's hint names the same command. MUTATION: drop the call
    operator, or put it before a plain path; leave a quote or a typographic one single; quote only
    where there is a space; tie the note to the operator - red."""
    import shlex

    import vaf.main as vaf_main
    from vaf.core import python_start

    command = vaf_main._install_command("/a folder/VAF", "desktop")
    monkeypatch.setattr(python_start, "os", type("posix", (), {"name": "posix"}))
    assert shlex.split(python_start.command_to_type(command)) == command
    vaf_main._print_by_hand("  By hand:", command)
    assert capsys.readouterr().out.splitlines() == ["  By hand:", "    " + python_start.command_to_type(command)]
    monkeypatch.setattr(python_start, "os", type("nt", (), {"name": "nt"}))
    typed = python_start.command_to_type
    assert typed([r"C:\VAF\python.exe", "-I", "x"]) == r"C:\VAF\python.exe -I x"
    for folder, written in ((r"C:\Program Files", r"C:\Program Files"), (r"C:\Tom&Jerry", r"C:\Tom&Jerry"),
                            (r"C:\my $x", r"C:\my $x"), (r"C:\O'Brien", r"C:\O''Brien"),
                            ("C:\\O\u2019Brien", "C:\\O\u2019\u2019Brien"), ("C:\\J\u00fcrgen", "C:\\J\u00fcrgen")):
        assert typed([folder + r"\python.exe", "-I", folder]) == f"& '{written}\\python.exe' -I '{written}'"
    vaf_main._print_by_hand("  By hand:", [r"C:\Program Files\python.exe", "-I", "x"])
    label, line, note = capsys.readouterr().out.splitlines()
    assert line.strip() == r"& 'C:\Program Files\python.exe' -I x" and note.strip() == python_start.POWERSHELL_NOTE
    # Only an argument is quoted: no call operator, and still nothing for cmd.exe.
    vaf_main._print_by_hand("  By hand:", [r"C:\VAF\python.exe", r"C:\a b"])
    assert capsys.readouterr().out.splitlines()[1:] == [r"    C:\VAF\python.exe 'C:\a b'", "    " + python_start.POWERSHELL_NOTE]
    vaf_main._print_by_hand("  By hand:", [r"C:\VAF\python.exe", "-I", "x"])
    assert len(capsys.readouterr().out.splitlines()) == 2
    # The one line with quotes that both shells run (update_check._typed_git).
    assert not python_start.powershell_only(["powershell -c \"& 'C:\\a b\\git.exe' init\""])
    source = (ROOT / "vaf" / "main.py").read_text(encoding="utf-8")
    assert '_print_by_hand("  source checkout:"' in source and "pip install -r requirements" not in source


def test_the_recommended_extra_comes_with_both_locks_everywhere():
    """bootstrap() recommends hf_xet where it is missing, so installing has to bring it. MUTATION:
    a marker on the hf-xet entry of a lock - red."""
    assert 'optional_extras.append("huggingface_hub[hf_xet]")' in (ROOT / "vaf" / "main.py").read_text("utf-8")
    for name in ("requirements.lock", "requirements-headless.lock"):
        lock = (ROOT / name).read_text(encoding="utf-8")
        assert re.search(r"^hf-xet==[^\s;]+ \\$", lock, re.M), name


def test_the_lock_check_regenerates_from_both_requirement_files():
    """uv reads the include and its settings file, and the server's lock is made from the main one,
    so the local lock check must copy them
    and count a change to either. MUTATION: drop requirements-headless.txt from REQ_FILES,
    copy only requirements.txt again, or leave requirements-lock.toml out of the copy - red."""
    sh = (ROOT / "scripts" / "ci_check.sh").read_text(encoding="utf-8")
    stage = sh[sh.index("=== 5/9"):sh.index("=== 6/9")]
    assert f'REQ_FILES="requirements.txt {HEADLESS_REQUIREMENTS}"' in stage
    assert 'LOCK_CONFIG="requirements-lock.toml"' in stage
    assert "git diff --name-only origin/main...HEAD -- $REQ_FILES $LOCK_CONFIG $TOOL_LOCKS" in stage
    assert "git diff --name-only HEAD -- $REQ_FILES $LOCK_CONFIG $TOOL_LOCKS)" in stage
    assert 'PACKAGE_LOCKS="requirements.lock requirements-headless.lock"' in stage
    assert 'cp $REQ_FILES $LOCK_CONFIG $PACKAGE_LOCKS "$LOCK_TMP/"' in stage
    assert "cp requirements.txt requirements.lock" not in stage


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_third_party_inventory_matches_python_manifests():
    manifests = _requirements_txt_names() | _pyproject_names()
    rows = _rows_for("Python")
    assert rows - manifests == set(), (
        "docs/legal/THIRD_PARTY.md lists Python packages that no manifest declares "
        f"(stale rows): {sorted(rows - manifests)}"
    )
    assert manifests - rows == set(), (
        "requirements.txt / pyproject.toml declare Python packages that "
        f"docs/legal/THIRD_PARTY.md has no licence row for: {sorted(manifests - rows)}"
    )


def test_third_party_inventory_matches_web_manifest():
    deps = _package_json_names("web/package.json")
    rows = _rows_for("Web UI")
    assert rows - deps == set(), (
        f"docs/legal/THIRD_PARTY.md lists web packages that web/package.json does not declare: {sorted(rows - deps)}"
    )
    assert deps - rows == set(), (
        f"web/package.json declares packages without a licence row in docs/legal/THIRD_PARTY.md: {sorted(deps - rows)}"
    )


def test_third_party_ranges_match_the_web_manifest():
    """The Range column restates web/package.json and every dependency bump edits both by
    hand. MUTATION: the THIRD_PARTY.md `next` row back to ^16.4.2 - red."""
    manifest = _package_json_ranges("web/package.json")
    rows = _ranges_for("Web UI")
    assert rows, "no web rows found: the parser no longer reads docs/legal/THIRD_PARTY.md"
    drift = {n: (rows[n], manifest[n]) for n in sorted(rows.keys() & manifest.keys())
             if rows[n] != manifest[n]}
    assert not drift, (
        "docs/legal/THIRD_PARTY.md states another range than web/package.json "
        f"(row, manifest): {drift}"
    )


def test_third_party_inventory_matches_whatsapp_bridge_manifest():
    deps = _package_json_names("vaf/whatsapp_node/package.json")
    rows = _rows_for("WhatsApp bridge")
    assert rows == deps, (
        "docs/legal/THIRD_PARTY.md and vaf/whatsapp_node/package.json disagree: "
        f"stale rows {sorted(rows - deps)}, missing rows {sorted(deps - rows)}"
    )
    ranges = _ranges_for("WhatsApp bridge")
    manifest = _package_json_ranges("vaf/whatsapp_node/package.json")
    assert ranges == manifest, (
        "docs/legal/THIRD_PARTY.md states another range than vaf/whatsapp_node/package.json: "
        f"rows {ranges}, manifest {manifest}"
    )


def _npm_version(version: str) -> tuple:
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    assert m, f"not a version: {version!r}"
    return tuple(int(part) for part in m.groups())


# A declared range the floor checks read: an optional ^, ~, >= or =, then MAJOR[.MINOR[.PATCH]]
# where MINOR and PATCH may be a wildcard (x, X, *) and nothing numeric follows a wildcard.
# Anchored at both ends, so a prerelease, a `||` alternative, a hyphen range or a second
# comparator fails instead of being read by its prefix: each of those can admit a version below
# the first one written (`7.1.0 || 7.0.6` admits 7.0.6). Linear in the input: the whitespace
# after the operator sits inside the operator's group, so two adjacent whitespace runs never
# compete for one stretch of blanks (`\s*(?:op)?\s*` splits a run of n blanks n ways before it
# fails, quadratic); the rest is fixed tokens and digit runs separated by literal dots.
_NPM_NUM = r"(?:0|[1-9][0-9]*)"
_NPM_WILD = r"[xX*]"
_NPM_RANGE_RE = re.compile(
    rf"\s*(?:(?:\^|~|>=|=)\s*)?({_NPM_NUM})"
    rf"(?:\.(?:({_NPM_NUM})(?:\.(?:({_NPM_NUM})|{_NPM_WILD}))?|{_NPM_WILD}(?:\.{_NPM_WILD})?))?\s*",
    re.ASCII,
)


def _npm_range_floor(rng: str) -> tuple:
    """The lowest version a declared npm range admits, as (major, minor, patch): a missing or
    wildcard part reads as 0, so ``^17`` is 17.0.0, ``16.x`` 16.0.0 and ``>=16.4.5`` 16.4.5.
    Any other shape fails closed."""
    m = _NPM_RANGE_RE.fullmatch(rng)
    assert m, (
        f"not an npm range the floor check reads: {rng!r} (accepted: an optional ^, ~, >= or =, "
        "then MAJOR[.MINOR[.PATCH]], a missing or x part read as 0)"
    )
    return tuple(int(part or 0) for part in m.groups())


def test_next_companions_follow_next():
    """eslint-config-next and the @next/* packages are released together with next, and
    the SWC binaries and @next/env are loaded by the next that sits beside them. A bump of
    next alone left eslint-config-next and @next/eslint-plugin-next a patch behind, unseen
    by any check. MUTATION: the lock's eslint-config-next entry back to 16.4.0, or its
    package.json range back to ^16.3.8 - red."""
    packages = _web_lock_packages()
    expected = packages["node_modules/next"]["version"]
    companions = {
        path: entry["version"] for path, entry in packages.items()
        if path == "node_modules/eslint-config-next"
        or (path.startswith("node_modules/@next/") and path.count("node_modules/") == 1)
    }
    # @next/env, @next/eslint-plugin-next, eight @next/swc-* and eslint-config-next.
    assert len(companions) >= 11, f"companions not found in the lock: {sorted(companions)}"
    drift = {path: v for path, v in companions.items() if v != expected}
    assert not drift, f"web/package-lock.json holds next {expected} beside: {drift}"
    ranges = _package_json_ranges("web/package.json")
    assert ranges["eslint-config-next"] == ranges["next"], (
        "web/package.json: eslint-config-next must carry the range of next, "
        f"{ranges['eslint-config-next']} != {ranges['next']}"
    )


def test_next_is_at_or_past_the_november_advisory_floor():
    """Next.js 16.4.5 fixes GHSA-7qx7-33qx-rqx2, GHSA-f3mh-rxg3-f5g2, GHSA-pc58-hwjq-p385,
    GHSA-rhh4-g77r-r9qj, GHSA-vvgp-ww4w-46vf, GHSA-vc7v-qv4w-wrv8 and GHSA-mfr8-8qww-v76h.
    Both the lock and the range a fresh resolve starts from must stay at or above it.
    The range is read with its short forms (``^17`` is 17.0.0).
    MUTATION: the lock's next back to 16.4.2, or the package.json range back to ^16.4.2 -
    red; the range read with the lock's exact-version parse again - red on ``^17``
    (test_the_next_floor_reads_a_short_range)."""
    floor = (16, 4, 5)
    locked = _web_lock_packages()["node_modules/next"]["version"]
    assert _npm_version(locked) >= floor, f"web/package-lock.json locks next {locked}"
    declared = _package_json_ranges("web/package.json")["next"]
    assert _npm_range_floor(declared) >= floor, (
        f"web/package.json declares next {declared}")


_CROSS_SPAWN_FLOOR = (7, 1, 0)


def _copies_of(packages: dict, name: str) -> dict:
    """Install path -> entry of every copy of ``name`` in a lock's ``packages`` map, nested
    copies under another package included; a package whose name only ends in ``name`` is
    not a copy."""
    return {
        path: entry for path, entry in packages.items()
        if path == f"node_modules/{name}" or path.endswith(f"/node_modules/{name}")
    }


def _copies_below_floor(packages: dict, name: str, floor: tuple) -> dict:
    """Install path -> version of every copy of ``name`` in a lock's ``packages`` map that
    sits below ``floor``."""
    return {
        path: entry.get("version", "")
        for path, entry in _copies_of(packages, name).items()
        if _npm_version(entry.get("version", "")) < floor
    }


def _cross_spawn_below_floor(packages: dict) -> dict:
    """Install path -> version of every cross-spawn copy below the advisory floor."""
    return _copies_below_floor(packages, "cross-spawn", _CROSS_SPAWN_FLOOR)


def test_cross_spawn_is_at_or_past_the_windows_batch_advisory_floor():
    """cross-spawn 7.1.0 fixes GHSA-ghv9-86vm-4v8m: on Windows it starts a .bat/.cmd file
    through cmd.exe and escaped arguments only for the npm shims in node_modules/.bin, so a
    crafted argument to any other batch file broke out of its quotes. It is transitive
    (ESLint's own range ^7.0.6 still admits 7.0.6), so the floor lives in the overrides of
    web/package.json, and npm ci refuses a lock below it. Removing the override AND
    restoring an old lock passes npm ci again, which only this pin sees. Every copy in the
    lock is checked; a lock with none left keeps only the override check.
    The override is read with its short forms (``>=7.1.0``, ``^7.1``).
    MUTATION: the override deleted or set to ^7.0.6, or the lock's cross-spawn back to
    7.0.6 - red; the override read with the lock's exact-version parse again - red on
    ``>=7.1.0`` (test_the_cross_spawn_override_floor_reads_a_short_range)."""
    declared = _package_json_overrides("web/package.json").get("cross-spawn")
    assert declared, "web/package.json overrides no longer pin cross-spawn"
    assert _npm_range_floor(declared) >= _CROSS_SPAWN_FLOOR, (
        f"web/package.json overrides cross-spawn to {declared}")
    stale = _cross_spawn_below_floor(_web_lock_packages())
    assert not stale, f"web/package-lock.json holds cross-spawn below 7.1.0: {stale}"


def test_cross_spawn_floor_sees_a_nested_copy():
    """A second cross-spawn nested under one package (npm does that when two ranges
    disagree) is the copy a top-level-only check misses.
    MUTATION: drop the endswith branch in _copies_of - red."""
    packages = {
        "node_modules/cross-spawn": {"version": "7.1.2"},
        "node_modules/eslint/node_modules/cross-spawn": {"version": "7.0.6"},
        "node_modules/not-cross-spawn": {"version": "1.0.0"},
    }
    assert _cross_spawn_below_floor(packages) == {
        "node_modules/eslint/node_modules/cross-spawn": "7.0.6"}


_DOMPURIFY_FLOOR = (3, 5, 0)


def test_dompurify_is_at_or_past_the_december_advisory_floor():
    """DOMPurify 3.5.0 fixes GHSA-hrxw-jjj6-2g2j (a nested <form> slips markup past
    SAFE_FOR_TEMPLATES) and 3.4.18 GHSA-qm7q-q8h9-jg8q (orphaned end tags, same mode). The
    web lock and the range a fresh resolve starts from must stay at or above 3.5.0, so a
    lock conflict resolved towards the older side, or a revert, cannot bring a vulnerable
    copy back unseen. The ``$dompurify`` override is what forces monaco-editor's exact
    requirement (the version of the copy it bundles) and the ranges of html2pdf.js and
    jspdf onto that one root copy; without it npm nests monaco's exact version beside it.
    Every copy in the lock is checked.
    Named boundaries, two copies no lock entry or override reaches, so this floor holds for
    the copy VAF's own sanitizer (web/lib/sanitize.ts) calls, not for every DOMPurify the
    built app carries: monaco-editor vendors a DOMPurify inside its bundle, and its one
    caller (domSanitize.js) never sets SAFE_FOR_TEMPLATES; html2pdf.js ships a webpack
    bundle with its own DOMPurify, which sanitizes only an HTML string handed to
    ``.from()`` or to the bundled jsPDF's ``.html()`` (both parse that string through the
    same worker). The PDF export hands ``.from()`` an element whose content
    sanitizeDocumentCopy already cleaned, never a string, and calls no ``.html()``;
    tests/test_web_untrusted_html_frames.py pins that call. The versions of both copies,
    and why none of their advisories is reachable, are in _BUNDLED_COPIES below.
    MUTATION: the package.json range back to ^3.4.17; the lock's dompurify back to 3.4.17;
    the override deleted - red. The endswith branch of _copies_of dropped - red in
    test_the_floor_sees_a_nested_dompurify_copy."""
    declared = _package_json_ranges("web/package.json")["dompurify"]
    assert _npm_range_floor(declared) >= _DOMPURIFY_FLOOR, (
        f"web/package.json declares dompurify {declared}")
    assert _package_json_overrides("web/package.json").get("dompurify") == "$dompurify", (
        "web/package.json overrides must keep \"dompurify\": \"$dompurify\": monaco-editor "
        "pins dompurify 3.4.8 exactly, and without the override npm nests that copy")
    packages = _web_lock_packages()
    assert "node_modules/dompurify" in packages, "web/package-lock.json holds no dompurify"
    stale = _copies_below_floor(packages, "dompurify", _DOMPURIFY_FLOOR)
    assert not stale, f"web/package-lock.json holds dompurify below 3.5.0: {stale}"


def test_the_floor_sees_a_nested_dompurify_copy():
    """A copy nested under one package (monaco-editor's exact pin, if the override ever
    goes) is the one a top-level-only check misses; a package whose name only ends in
    dompurify is not a copy. MUTATION: drop the endswith branch in _copies_of - red."""
    packages = {
        "node_modules/dompurify": {"version": "3.5.1"},
        "node_modules/monaco-editor/node_modules/dompurify": {"version": "3.4.8"},
        "node_modules/isomorphic-dompurify": {"version": "1.0.0"},
        "node_modules/@types/dompurify": {"version": "3.0.5"},
    }
    assert _copies_below_floor(packages, "dompurify", _DOMPURIFY_FLOOR) == {
        "node_modules/monaco-editor/node_modules/dompurify": "3.4.8"}


# Library copies that live as FILES inside another package, so no manifest carries them:
# the lock, the overrides in web/package.json, npm audit and Dependabot see only the npm
# entries of the same name (the root dompurify the floor above checks, a nested marked
# under monaco-editor that no monaco file imports, and the jspdf html2pdf.js declares but
# does not load), while the built app runs these copies. Each copy changes only with its
# host, so the host's locked version is pinned next to it.
#
# Rows: (host, host version, file inside the host or None for the host's package.json
# "main", library, version). Advisories counted against the GitHub advisory database
# (reviewed, withdrawn ones dropped), and why none of them is reachable from VAF, each
# verdict read from the code, not measured in a browser:
#
# - monaco-editor DOMPurify, 10 advisories. Each needs an option or call monaco's one
#   importer (vs/base/browser/domSanitize.js) does not make: SAFE_FOR_TEMPLATES, IN_PLACE,
#   PARSER_MEDIA_TYPE, CUSTOM_ELEMENT_HANDLING, setConfig() with a hook that writes
#   data.allowedAttributes, or TRUSTED_TYPES_POLICY with clearConfig(). The importer passes
#   only the five options in _PURIFY_OPTIONS and calls only the three members in
#   _PURIFY_MEMBERS. The setConfig advisory is excluded because setConfig is not among
#   them; besides, the importer's attribute hook writes only e.keepAttr and e.attrValue, its
#   element hook only reads data.allowedTags, and no allowedAttributes entry is assigned.
#   The instance is private to that module, and no VAF web module names monaco's copy,
#   its importer or its markdown renderer in an import, so nothing in VAF configures it.
#   test_monacos_dompurify_gets_only_the_checked_options and
#   test_no_vaf_module_imports_monacos_bundled_copies pin these facts as far as the scan
#   reads (see _monaco_purify_surface). The scan reads the esm/ build, the one Next bundles
#   through monaco's exports map ("import"). min/ and dev/ carry further copies of the
#   same DOMPurify, reached only through the map's "require" (min/) or an AMD loader path:
#   test_no_vaf_module_imports_monacos_bundled_copies refuses a require of monaco-editor,
#   and tests/test_monaco_served_locally.py a loader.config with paths.
# - monaco-editor marked, 0 advisories (the published ranges are <4.0.10 and
#   18.0.0-18.0.1), and its HTML goes through the DOMPurify copy above in any case.
# - html2pdf.js DOMPurify, 23 advisories, mutation XSS among them. The copy is called only
#   by html2pdf's createElement for an HTML string, reached through .from(string) or the
#   bundled jsPDF's .html(); the PDF export hands .from() an element and calls no .html()
#   (tests/test_web_untrusted_html_frames.py).
# - html2pdf.js jsPDF, 9 advisories: output('...newwindow') (the export calls .save(), see
#   test_the_pdf_export_saves_and_opens_no_window), createAnnotation with a colour (the
#   link plugin passes only a url), AcroForm, addJS and addMetadata (never called), and
#   GIF and BMP decoding in addImage or .html() (html2pdf hands jsPDF only the page
#   canvases as JPEG data URLs the browser encoded; .html() is pinned absent).
#
# Named boundary: the advisory database is checked by hand, not here. A red below means a
# host moved: read the copy in the new host again, check its advisories and what the caller
# passes, then update the row and every statement in _BUNDLED_COPY_STATEMENTS. A copy in a
# package not listed here is found in the built app only, by hand, over
# web/out/_next/static/chunks: DOMPurify as `.version="X",<id>.removed=[]`, jsPDF as
# `.API={events:[]},<id>.version="X"` (that scan found the html2pdf.js rows). The suite
# cannot read web/out, which is not built when pytest runs and may belong to another
# branch.
_BUNDLED_COPIES = (
    ("monaco-editor", "0.56.0", "esm/vs/base/browser/dompurify/dompurify.js", "dompurify", "3.4.8"),
    ("monaco-editor", "0.56.0", "esm/vs/base/common/marked/marked.js", "marked", "14.0.0"),
    ("html2pdf.js", "0.14.0", None, "dompurify", "3.3.1"),
    ("html2pdf.js", "0.14.0", None, "jspdf", "4.0.0"),
)

# One signature per library, read from bytes so no console code page is involved. A
# limit reads only the file's head, where the licence banner sits.
_BUNDLED_SIGNATURES = {
    "dompurify": (re.compile(rb"""DOMPurify\.version\s*=\s*['"](\d+\.\d+\.\d+)['"]"""), None),
    "marked": (re.compile(rb"\bmarked v(\d+\.\d+\.\d+)\b"), 400),
    "jspdf": (re.compile(
        rb'\.API=\{events:\[\]\},[A-Za-z_$][\w$]*\.version="(\d+\.\d+\.\d+)"'), None),
}

# Where each row is stated in prose: (file, phrase), the phrase formatted with the row's
# version and host_version. A statement holds when one paragraph of the file names the host
# and carries the phrase, whitespace folded, so a version elsewhere in the file cannot
# stand in for it.
_BUNDLED_COPY_STATEMENTS = {
    ("monaco-editor", "dompurify"): (
        ("docs/legal/THIRD_PARTY.md", "DOMPurify ({version} in monaco-editor {host_version})"),
    ),
    ("monaco-editor", "marked"): (
        ("docs/legal/THIRD_PARTY.md", "marked ({version})"),
    ),
    ("html2pdf.js", "dompurify"): (
        ("docs/legal/THIRD_PARTY.md", "`html2pdf.js` {host_version}"),
        ("docs/legal/THIRD_PARTY.md", "DOMPurify {version}"),
        ("docs/web-ui/WEB_UI.md", "DOMPurify {version}"),
        ("tests/test_web_untrusted_html_frames.py", "DOMPurify ({version})"),
    ),
    ("html2pdf.js", "jspdf"): (
        ("docs/legal/THIRD_PARTY.md", "jsPDF {version}"),
        ("docs/web-ui/WEB_UI.md", "jsPDF {version}"),
    ),
}

DOCUMENT_EDITOR = ROOT / "web" / "components" / "DocumentEditor.tsx"


def _bundled_hosts() -> dict:
    """Host -> the host version its rows were read from."""
    hosts: dict = {}
    for host, host_version, _file, _library, _version in _BUNDLED_COPIES:
        assert hosts.setdefault(host, host_version) == host_version, (
            f"_BUNDLED_COPIES names two versions of {host}")
    return hosts


def _moved_hosts(packages: dict) -> dict:
    """Host -> (pinned, locked) for every host whose locked version is not the one its rows
    were read from; a host missing from the lock reads as locked None."""
    moved = {}
    for host, pinned in _bundled_hosts().items():
        locked = packages.get(f"node_modules/{host}", {}).get("version")
        if locked != pinned:
            moved[host] = (pinned, locked)
    return moved


def _bundled_version(data: bytes, library: str) -> str:
    """The version of ``library`` bundled in ``data``, read by its signature. Exactly one
    match or AssertionError: none means the copy moved or was renamed, two mean the file
    carries more than the row describes."""
    pattern, head = _BUNDLED_SIGNATURES[library]
    found = pattern.findall(data if head is None else data[:head])
    assert len(found) == 1, (
        f"{len(found)} matches of the {library} signature {pattern.pattern!r}, expected one")
    return found[0].decode("ascii")


def test_the_version_reader_refuses_no_copy_and_two_copies():
    """One match reads its version; none, two, or a marked banner past the file's head
    raise. MUTATION: the exactly-one check replaced by re.search - red on two copies."""
    one = b"x;DOMPurify.version = '3.4.8';y"
    assert _bundled_version(one, "dompurify") == "3.4.8"
    assert _bundled_version(b'E.API={events:[]},E.version="4.0.0";', "jspdf") == "4.0.0"
    assert _bundled_version(b"/**\n * marked v14.0.0 - a markdown parser\n", "marked") == "14.0.0"
    for data, library in (
        (b"n.version=\"3.3.1\",n.removed=[]", "dompurify"),
        (one + b"\n" + one.replace(b"3.4.8", b"3.3.1"), "dompurify"),
        (b" " * 400 + b"marked v14.0.0", "marked"),
    ):
        with pytest.raises(AssertionError):
            _bundled_version(data, library)


def _moved_host_message(moved: dict) -> str:
    """What to do about each moved host, for the red of the host pin."""
    lines = []
    for host, (pinned, locked) in moved.items():
        files = ", ".join(
            f"{file or 'package.json main'} ({library})"
            for h, _hv, file, library, _v in _BUNDLED_COPIES if h == host)
        if locked is None:
            lines.append(
                f"web/package-lock.json holds no {host}, the bundled copies were read from "
                f"{host} {pinned} ({files}). If {host} is gone, remove its rows from "
                "_BUNDLED_COPIES and its statements from _BUNDLED_COPY_STATEMENTS; if it was "
                "moved or renamed, point the rows at the package that carries the copies now.")
            continue
        lines.append(
            f"web/package-lock.json holds {host} {locked}, the bundled copies were read from "
            f"{host} {pinned}. Read these files in the new {host} again: {files}. Run "
            "`npm ci` in web/ so the installed tree matches the lock, run this file again to "
            "see the copies' real versions, check their advisories and what VAF passes them "
            "(the comment above _BUNDLED_COPIES), then set the rows' host version (and the "
            "copy versions, if they moved) and update _BUNDLED_COPY_STATEMENTS.")
    return "\n".join(lines)


def test_a_host_update_rechecks_its_bundled_copies():
    """A Dependabot pull request moves the host in the lock, and the GitHub test jobs run
    without web/node_modules, so the lock is where a moved host must show.
    MUTATION: the monaco-editor rows' host_version 0.55.1 - red."""
    moved = _moved_hosts(_web_lock_packages())
    assert not moved, _moved_host_message(moved)


def test_the_host_pin_sees_a_moved_host():
    """A host at another version, and a host gone from the lock, both count as moved; one
    at its pinned version does not; the message says how to get the new host onto disk.
    MUTATION: _moved_hosts checks only that the host is in the lock - red."""
    packages = {
        "node_modules/monaco-editor": {"version": "0.58.0"},
        "node_modules/html2pdf.js": {"version": "0.14.0"},
    }
    assert _moved_hosts(packages) == {"monaco-editor": ("0.56.0", "0.58.0")}
    del packages["node_modules/html2pdf.js"]
    assert _moved_hosts(packages)["html2pdf.js"] == ("0.14.0", None)
    message = _moved_host_message({"monaco-editor": ("0.56.0", "0.58.0")})
    assert "monaco-editor 0.58.0" in message and "Run `npm ci` in web/" in message
    gone = _moved_host_message({"html2pdf.js": ("0.14.0", None)})
    assert "holds no html2pdf.js" in gone and "remove its rows" in gone
    assert "None" not in gone and "in the new" not in gone


def _installed_host(host: str) -> Path:
    """web/node_modules/<host> when it is installed at the locked version, else a skip: a
    tree that is absent or stale is not what the rows describe, and the lock pin above
    already judges the lock."""
    package = ROOT / "web" / "node_modules" / host
    manifest = package / "package.json"
    if not manifest.is_file():
        pytest.skip(f"web/node_modules/{host} is not installed (run npm ci in web/); "
                    "the lock pin checks the host")
    installed = json.loads(manifest.read_bytes().decode("utf-8")).get("version")
    locked = _web_lock_packages().get(f"node_modules/{host}", {}).get("version")
    if installed != locked:
        pytest.skip(f"web/node_modules holds {host} {installed}, the lock {locked}: "
                    "stale install, run npm ci in web/")
    return package


@pytest.mark.parametrize(
    "host,host_version,file,library,version", _BUNDLED_COPIES,
    ids=[f"{row[0]}-{row[3]}" for row in _BUNDLED_COPIES])
def test_the_bundled_copies_are_the_pinned_versions(host, host_version, file, library, version):
    """The installed host carries the copy at the row's version. MUTATION: a row's version
    3.4.8 -> 3.4.17 - red; None resolved to dist/html2pdf.min.js instead of main - red on
    the html2pdf dompurify row (the minified file spells the copy without DOMPurify.)."""
    package = _installed_host(host)
    if file is None:
        file = json.loads((package / "package.json").read_bytes().decode("utf-8"))["main"]
    found = _bundled_version((package / file).read_bytes(), library)
    assert found == version, (
        f"{host} {host_version} carries {library} {found} in {file}, the row says {version}")


# Monaco's one importer of its DOMPurify copy, and the options and members it may use: the
# ones the advisory check above was made against. Allowlists over what the scan reads (see
# _monaco_purify_surface), so a later monaco that adds an option or a method in one of
# those spellings fails here before any advisory names it. Code that reaches the copy in a
# way the scan does not read (an option key built at run time, the instance handed to
# another module) passes it: the gate for that is the host pin, which makes every monaco
# update a re-read of this module by hand.
_PURIFY_IMPORTERS = frozenset({"vs/base/browser/domSanitize.js"})
_PURIFY_OPTIONS = frozenset({
    "ALLOWED_TAGS", "ALLOWED_ATTR", "ALLOW_UNKNOWN_PROTOCOLS", "RETURN_DOM_FRAGMENT",
    "RETURN_TRUSTED_TYPE",
})
_PURIFY_MEMBERS = frozenset({"addHook", "sanitize", "removeAllHooks"})

_PURIFY_PATH = b"dompurify/dompurify.js"
_PURIFY_SPECIFIER_RE = re.compile(
    rb"""(?:\bfrom|\bimport|\brequire)\s*\(?\s*['"][^'"\n]*dompurify/dompurify\.js['"]""")
_PURIFY_DEFAULT_IMPORT_RE = re.compile(
    rb"""\bimport\s+([A-Za-z_$][\w$]*)\s+from\s*['"][^'"\n]*dompurify/dompurify\.js['"]""")
# An UPPER_CASE option key in any of three spellings: an object key, quoted or not
# (``KEY:``, ``'KEY':``), a property assignment (``.KEY =``, not a comparison) and a
# bracket access (``['KEY']``). Measured on monaco 0.56.0's importer: exactly the five.
_UPPER_KEY_RE = re.compile(
    rb"""['"]?\b([A-Z][A-Z_]{2,})\b['"]?\s*:"""
    rb"""|\.\s*([A-Z][A-Z_]{2,})\s*=(?!=)"""
    rb"""|\[\s*['"]([A-Z][A-Z_]{2,})['"]\s*\]""")
# A member access on the binding, ``x.m``, ``x?.m`` and ``x . m`` alike.
_PURIFY_MEMBER_RE = re.compile(rb"\s*\??\.\s*([A-Za-z_$][\w$]*)")
# A write into an allowedAttributes map, what GHSA-cmwh-pvxp-8882's hook does: an entry
# assigned by bracket or by dot (not a comparison), or the map as Object.assign's target.
_ALLOWED_ATTRIBUTES_WRITE_RE = re.compile(
    rb"\ballowedAttributes\s*(?:\[[^\]\n]*\]|\.\s*[\w$]+)\s*=(?!=)"
    rb"|\bObject\s*\.\s*assign\s*\(\s*(?:[\w$]+\s*\??\.\s*)*allowedAttributes\b")


def _monaco_purify_surface(esm_root: Path) -> tuple:
    """(importers, option keys, members, unread uses): the posix paths under ``esm_root``
    that import the vendored dompurify/dompurify.js; the UPPER_CASE keys in them, in the
    spellings _UPPER_KEY_RE reads; the members used on the name the copy is imported as;
    and every other use of that name (bracket access, destructuring, an alias, the name
    handed on) or a write into an allowedAttributes map, none of which the member
    allowlist can judge. Only files carrying the path's bytes are parsed. The members are
    read on one binding, so an importer that references the copy more than once (a second
    import, a re-export) or binds it without a default import is an unread use too."""
    importers, keys, members, unread = set(), set(), set(), []
    for path in esm_root.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        if _PURIFY_PATH not in data or not _PURIFY_SPECIFIER_RE.search(data):
            continue
        rel = path.relative_to(esm_root).as_posix()
        importers.add(rel)
        keys.update(
            next(g for g in m.groups() if g).decode("ascii") for m in _UPPER_KEY_RE.finditer(data))
        references = len(_PURIFY_SPECIFIER_RE.findall(data))
        if references != 1:
            unread.append(f"{rel}: {references} references to the copy, one binding is read")
        bound = _PURIFY_DEFAULT_IMPORT_RE.search(data)
        if not bound:
            unread.append(f"{rel}: the copy is not bound by a default import")
            continue
        name = re.compile(rb"(?<![\w$.])" + re.escape(bound.group(1)) + rb"(?![\w$])")
        for use in name.finditer(data):
            if bound.start() <= use.start() < bound.end():
                continue
            member = _PURIFY_MEMBER_RE.match(data, use.end())
            if member:
                members.add(member.group(1).decode("ascii"))
            else:
                snippet = data[use.start():use.end() + 24].split(b"\n")[0]
                unread.append(f"{rel}: {snippet.decode('utf-8', 'replace')!r}")
        unread.extend(
            f"{rel}: {m.group(0).decode('utf-8', 'replace')!r}"
            for m in _ALLOWED_ATTRIBUTES_WRITE_RE.finditer(data))
    return importers, keys, members, unread


def _purify_surface_drift(esm_root: Path) -> list:
    """What monaco's use of its DOMPurify copy does beyond the checked surface."""
    importers, keys, members, unread = _monaco_purify_surface(esm_root)
    drift = []
    if importers != _PURIFY_IMPORTERS:
        drift.append(f"importers {sorted(importers)}, checked {sorted(_PURIFY_IMPORTERS)}")
    if keys - _PURIFY_OPTIONS:
        drift.append(f"options not checked: {sorted(keys - _PURIFY_OPTIONS)}")
    if members - _PURIFY_MEMBERS:
        drift.append(f"members not checked: {sorted(members - _PURIFY_MEMBERS)}")
    if unread:
        drift.append(f"uses the scan cannot judge: {unread}")
    if "sanitize" not in members:
        drift.append("no sanitize call found, so the scan no longer reads the importer")
    return drift


def test_monacos_dompurify_gets_only_the_checked_options():
    """The installed monaco calls its DOMPurify copy from one module, with the five checked
    options and three members and no use of the copy the scan cannot judge.
    MUTATION: RETURN_TRUSTED_TYPE dropped from _PURIFY_OPTIONS - red."""
    drift = _purify_surface_drift(_installed_host("monaco-editor") / "esm")
    assert not drift, (
        "monaco-editor uses its DOMPurify copy beyond what its advisories were checked "
        f"against: {drift}. Check the advisories against the new use (the comment above "
        "_BUNDLED_COPIES), then widen _PURIFY_IMPORTERS, _PURIFY_OPTIONS or _PURIFY_MEMBERS.")


def test_the_purify_surface_sees_a_new_option_or_caller(tmp_path):
    """A second importer, an option outside the five and a member outside the three each
    show, in every spelling the scan reads, and a use of the binding it cannot judge shows
    as such; a file that only names the path in a comment is no importer. MUTATION: the
    scan reads only domSanitize.js - red on the second importer; _UPPER_KEY_RE back to bare
    ``KEY:`` keys - red on the quoted key; the unread-use branch dropped - red on the
    alias; the reference count dropped - red on the second import and the re-export."""
    browser = tmp_path / "vs" / "base" / "browser"
    browser.mkdir(parents=True)
    sanitize = browser / "domSanitize.js"
    base = (
        b"import purify from './dompurify/dompurify.js';\n"
        b"purify.addHook('afterSanitizeAttributes', (node) => {});\n"
        b"export function s(x) { return purify.sanitize(x, { ALLOWED_TAGS: [],"
        b" RETURN_DOM_FRAGMENT: true }); }\n"
        b"if (c.SAFE_FOR_TEMPLATES === undefined && config.allowedAttributes) {}\n"
        b"if (config.allowedAttributes.override === undefined) {}\n")
    sanitize.write_bytes(base)
    (tmp_path / "vs" / "notes.js").write_bytes(b"// see dompurify/dompurify.js\n")
    assert _purify_surface_drift(tmp_path) == []

    editor = tmp_path / "vs" / "editor"
    editor.mkdir()
    (editor / "hover.js").write_bytes(
        b"import dp from '../base/browser/dompurify/dompurify.js';\ndp.sanitize(x);\n")
    assert any("vs/editor/hover.js" in d for d in _purify_surface_drift(tmp_path))
    (editor / "hover.js").write_bytes(
        b"export { default as P } from '../base/browser/dompurify/dompurify.js';\n")
    assert any("not bound by a default import" in d for d in _purify_surface_drift(tmp_path))
    (editor / "hover.js").unlink()

    for option in (
        b"SAFE_FOR_TEMPLATES: true", b"'SAFE_FOR_TEMPLATES': true", b'"SAFE_FOR_TEMPLATES" : 1',
    ):
        sanitize.write_bytes(base.replace(b"ALLOWED_TAGS: []", option))
        assert _purify_surface_drift(tmp_path) == [
            "options not checked: ['SAFE_FOR_TEMPLATES']"], option
    for line in (b"c.IN_PLACE = true;", b"c['IN_PLACE'] = true;", b'c[ "IN_PLACE" ];'):
        sanitize.write_bytes(base + line + b"\n")
        assert _purify_surface_drift(tmp_path) == ["options not checked: ['IN_PLACE']"], line

    for line in (b"purify.setConfig({});", b"purify?.setConfig({});", b"purify .setConfig({});"):
        sanitize.write_bytes(base + line + b"\n")
        assert _purify_surface_drift(tmp_path) == ["members not checked: ['setConfig']"], line
    for line in (
        b"purify['setConfig']({});", b"const { setConfig } = purify;",
        b"const p = purify; p.setConfig({});", b"handOn(purify);",
        b"data.allowedAttributes[name] = true;", b"data.allowedAttributes.onerror = true;",
        b"Object.assign(data.allowedAttributes, { onerror: true });",
        b"import p2 from './dompurify/dompurify.js';",
        b"export { default as P } from './dompurify/dompurify.js';",
    ):
        sanitize.write_bytes(base + line + b"\n")
        drift = _purify_surface_drift(tmp_path)
        assert len(drift) == 1 and drift[0].startswith("uses the scan cannot judge"), line


_MONACO_COPY_SPECIFIER_RE = re.compile(
    rb"""['"`][^'"`\n]*monaco-editor/[^'"`\n]*"""
    rb"""(?:dompurify|marked|domSanitize|markdownRenderer)[^'"`\n]*['"`]""")
_MONACO_REQUIRE_RE = re.compile(rb"""\brequire\s*\(\s*['"`]monaco-editor['"`/]""")


def _web_modules_reaching_monacos_copies(web: Path) -> list:
    """Web scripts that name a module path inside monaco-editor leading to its DOMPurify or
    marked copy (the copies, the sanitizer module, the markdown renderer), or that require
    monaco-editor, which resolves to min/, a build with copies of its own. Named boundary:
    each pattern reads one string literal, so a specifier built from more than one literal
    (a concatenation, a template with a literal inside, createRequire(...)('monaco-editor'))
    is not read."""
    offenders = []
    for root, dirs, files in os.walk(web):
        dirs[:] = sorted(d for d in dirs if d not in {"node_modules", ".next", "out"})
        for name in sorted(files):
            path = Path(root) / name
            if path.suffix not in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
                continue
            data = path.read_bytes()
            if b"monaco-editor" not in data:
                continue
            rel = path.relative_to(web).as_posix()
            offenders.extend(
                f"{rel}: {m.group(0).decode('utf-8', 'replace')}"
                for pattern in (_MONACO_COPY_SPECIFIER_RE, _MONACO_REQUIRE_RE)
                for m in pattern.finditer(data))
    return offenders


def test_no_vaf_module_imports_monacos_bundled_copies(tmp_path):
    """No VAF web script reaches monaco's DOMPurify or marked copy by a subpath, which would
    let VAF configure the instance the advisory check assumed private, nor requires
    monaco-editor into the min/ build. The worker URLs the editor loads are other
    subpaths and stay allowed. MUTATION: an import of
    'monaco-editor/esm/vs/base/browser/domSanitize.js' in MonacoEditorRuntime.tsx - red
    (the synthetic tree pins the same)."""
    offenders = _web_modules_reaching_monacos_copies(ROOT / "web")
    assert not offenders, f"web scripts that reach monaco's bundled copies: {offenders}"
    (tmp_path / "components").mkdir()
    runtime = tmp_path / "components" / "Runtime.tsx"
    runtime.write_bytes(
        b"import * as monaco from 'monaco-editor';\n"
        b"new URL('monaco-editor/editor/editor.worker.js', import.meta.url);\n")
    assert _web_modules_reaching_monacos_copies(tmp_path) == []
    for line in (
        b"import purify from 'monaco-editor/esm/vs/base/browser/dompurify/dompurify.js';",
        b"import { sanitizeHtml } from 'monaco-editor/base/browser/domSanitize.js';",
        b"const m = require('monaco-editor');",
    ):
        runtime.write_bytes(runtime.read_bytes() + line + b"\n")
        assert len(_web_modules_reaching_monacos_copies(tmp_path)) >= 1, line
        runtime.write_bytes(runtime.read_bytes().replace(line + b"\n", b""))


def _pdf_export_problems(source: str) -> list:
    """What in DocumentEditor.tsx would open the jsPDF output path (GHSA-wfv2-pwc8-crg5
    needs output('...newwindow')). Raw source, comments included, deliberately strict."""
    problems = []
    if re.search(r"newwindow", source, re.IGNORECASE):
        problems.append("a newwindow literal")
    if re.search(r"\.\s*output\s*\(", source):
        problems.append("an .output( call")
    if not re.search(r"\.from\(\s*wrapper\s*\)\s*\.save\(\s*\)", source):
        problems.append("no .from(wrapper).save() chain")
    return problems


def test_the_pdf_export_saves_and_opens_no_window():
    """The PDF export ends in .save(), the one output the jsPDF row's reachability rests on.
    MUTATION: .output('dataurlnewwindow') appended to the html2pdf chain - red."""
    problems = _pdf_export_problems(DOCUMENT_EDITOR.read_bytes().decode("utf-8"))
    assert not problems, (
        f"web/components/DocumentEditor.tsx: {problems}. The bundled jsPDF's output paths "
        "carry advisories (the comment above _BUNDLED_COPIES); check them before changing "
        "the export.")


def _stated_in(text: str, host: str, phrase: str) -> bool:
    """One blank-line paragraph of ``text`` names ``host`` and carries ``phrase``, with
    whitespace folded so a line break inside the phrase does not hide it."""
    paragraphs = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
    return any(host in p and phrase in p for p in (" ".join(p.split()) for p in paragraphs))


def _stated(rel: str, host: str, phrase: str) -> bool:
    return _stated_in((ROOT / rel).read_bytes().decode("utf-8"), host, phrase)


def test_a_statement_must_sit_beside_its_host():
    """A version in another paragraph does not state the copy; a line break inside the
    phrase, or a CRLF file, does not hide it. MUTATION: the host check dropped - red."""
    text = "monaco-editor carries DOMPurify\r\n3.4.8.\r\n\r\nhtml2pdf.js carries DOMPurify 3.3.1."
    assert _stated_in(text, "monaco-editor", "DOMPurify 3.4.8")
    assert _stated_in(text, "html2pdf.js", "DOMPurify 3.3.1")
    assert not _stated_in(text, "monaco-editor", "DOMPurify 3.3.1")


def test_the_docs_state_the_pinned_bundled_versions():
    """Every place that states a bundled copy's version states the row's, in the paragraph
    that names its host. THIRD_PARTY.md also names this guard, and the lock's jspdf as the
    copy that does not run, at the version the lock holds.
    MUTATION: 3.3.1 deleted from WEB_UI.md's html2pdf.js sentence - red; the jsPDF sentence
    deleted from THIRD_PARTY.md - red."""
    assert set(_BUNDLED_COPY_STATEMENTS) == {(row[0], row[3]) for row in _BUNDLED_COPIES}
    missing = []
    for host, host_version, _file, library, version in _BUNDLED_COPIES:
        for rel, template in _BUNDLED_COPY_STATEMENTS[(host, library)]:
            phrase = template.format(version=version, host_version=host_version)
            if not _stated(rel, host, phrase):
                missing.append(f"{rel}: {phrase!r} beside {host}")
    for host in _bundled_hosts():
        if not _stated(
                "docs/legal/THIRD_PARTY.md", host, "tests/test_dependency_manifests_in_sync.py"):
            missing.append(f"docs/legal/THIRD_PARTY.md: the guard's name beside {host}")
    locked_jspdf = _web_lock_packages()["node_modules/jspdf"]["version"]
    if not _stated("docs/legal/THIRD_PARTY.md", "html2pdf.js", f"`jspdf` {locked_jspdf}"):
        missing.append(f"docs/legal/THIRD_PARTY.md: the lock's `jspdf` {locked_jspdf}")
    assert not missing, f"statements that no longer match _BUNDLED_COPIES: {missing}"


def test_the_floor_docstring_names_the_table_not_the_versions():
    """The DOMPurify floor's docstring points at _BUNDLED_COPIES instead of repeating its
    versions, which would be one more copy nobody pins. Read from the source, so it holds
    under python -OO too. MUTATION: 3.4.8 put back into the docstring - red."""
    tree = ast.parse(Path(__file__).read_bytes().decode("utf-8"))
    doc = next(
        ast.get_docstring(node) for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "test_dompurify_is_at_or_past_the_december_advisory_floor")
    assert "_BUNDLED_COPIES" in doc
    stale = [row[4] for row in _BUNDLED_COPIES if row[4] in doc]
    assert not stale, f"the floor's docstring repeats bundled versions: {stale}"


_BRIDGE_LOCK = "vaf/whatsapp_node/package-lock.json"
_BRIDGE_FLOORS = {
    "@whiskeysockets/baileys": (7, 3, 1),
    "ws": (8, 23, 0),  # GHSA-37g9-w4hg-h9qr
    "protobufjs": (7, 6, 6),  # GHSA-vr58-973w-rrxh, GHSA-85hq-9rm8-3w8q
}


def test_whatsapp_bridge_packages_are_at_or_past_the_advisory_floor():
    """Baileys 7.3.1 is the first release past every advisory its vendor has published, and `npm
    audit` does not know most of them, so a clean audit is no reason to go below it. ws 8.23.0
    fixes GHSA-37g9-w4hg-h9qr (memory exhaustion through unbounded automatic pong replies);
    protobufjs 7.6.6 fixes GHSA-vr58-973w-rrxh (unbounded recursion in
    Any.fromObject) and GHSA-85hq-9rm8-3w8q (malformed input decoded across field and message
    boundaries). The last two are transitive under Baileys, whose ranges still admit the old
    releases. The CI job that installs this lock would install an older one as well, so this is
    the only check that sees a lock conflict resolved towards the older side.
    Each name must have at least one copy: a lock without ws means the path or the parser broke, not that the floor holds.
    Named boundary: minimatch and semver get no floor here. Each sits in several major lines
    in one lock (minimatch 3.1.5, unaffected, beside an 11.x copy; semver 6.x and 7.x), where
    one floor is wrong, and both are lint or build tooling only; the advisory feed stays
    their alarm.
    MUTATION: the bridge lock's Baileys back to 7.3.0, ws back to 8.21.0, or protobufjs back to
    7.6.5 - red;
    _lock_packages pointed at the web lock, where ws is absent - red."""
    packages = _lock_packages(_BRIDGE_LOCK)
    for name, floor in _BRIDGE_FLOORS.items():
        assert _copies_of(packages, name), f"{_BRIDGE_LOCK} holds no {name}"
        stale = _copies_below_floor(packages, name, floor)
        assert not stale, (
            f"{_BRIDGE_LOCK} holds {name} below {'.'.join(map(str, floor))}: {stale}")


@pytest.mark.parametrize("rng, floor", [
    ("^17", (17, 0, 0)),
    ("16.x", (16, 0, 0)), ("16.X", (16, 0, 0)), ("16.*", (16, 0, 0)),
    (">=16.4.5", (16, 4, 5)),
    ("~16.4", (16, 4, 0)), ("16.4.x", (16, 4, 0)),
    ("^16.4.5", (16, 4, 5)), ("=16.4.5", (16, 4, 5)), ("16.4.5", (16, 4, 5)),
    (" >= 16.4.5 ", (16, 4, 5)),
    ("^18", (18, 0, 0)), (">=18", (18, 0, 0)),
    ("^0.x", (0, 0, 0)),
])
def test_the_npm_floor_reads_the_short_ranges(rng, floor):
    """A declared range written short (``^17``, ``16.x``, ``>=16.4.5``) has a floor like the
    long form: react and typescript are already declared that way, and a floor check that
    calls ``^17`` "not a version" stops a plain major bump. The floor is the one npm's own
    ``semver.minVersion`` gives. MUTATION: MINOR and PATCH mandatory again (the three-group
    pattern); ``>=`` dropped from the operators - red."""
    assert _npm_range_floor(rng) == floor


@pytest.mark.parametrize("rng", [
    "*", "x", "latest", "", "npm:foo@^7.1.0", "$dompurify", "v16.4.5", ">16.4.4", "<17",
    "^16.4.5-canary.3", "16.4.5+build", "7.1.0 || 7.0.6", "^7.1.0 || ^6.0.0", "16.4.5 - 17",
    ">=16.4.5 <17", "16.x.5", "^016.4.5",
])
def test_the_npm_floor_refuses_what_it_cannot_read(rng):
    """A shape outside the grammar fails closed rather than being read by its prefix: a
    prerelease sits below its release, an ``||`` alternative or a hyphen range can admit a
    version below the first one written, and a strict ``>`` or a ``<`` has no floor that is
    a written version. MUTATION: ``re.match`` instead of ``re.fullmatch``; a numeric part
    allowed after a wildcard - red."""
    with pytest.raises(AssertionError, match="not an npm range the floor check reads"):
        _npm_range_floor(rng)


def test_the_next_floor_reads_a_short_range(monkeypatch):
    """The next floor check passes ``^17`` over a 17.0.0 lock and fails ``^16`` on the floor,
    not on the parse. MUTATION: the range read with the lock's exact-version parse again
    (``_npm_version`` on the range, its operator stripped) - red with "not a version: '17'"."""
    monkeypatch.setitem(globals(), "_web_lock_packages",
                        lambda: {"node_modules/next": {"version": "17.0.0"}})
    monkeypatch.setitem(globals(), "_package_json_ranges", lambda rel: {"next": "^17"})
    test_next_is_at_or_past_the_november_advisory_floor()
    monkeypatch.setitem(globals(), "_package_json_ranges", lambda rel: {"next": "^16"})
    with pytest.raises(AssertionError, match=r"web/package\.json declares next \^16"):
        test_next_is_at_or_past_the_november_advisory_floor()


def test_the_cross_spawn_override_floor_reads_a_short_range(monkeypatch):
    """The override floor check passes ``>=7.1.0``, ``^7.1`` and ``7.1.x`` and fails ``^7``
    on the floor (7.0.0 is below 7.1.0), not on the parse. MUTATION: the override read with
    the lock's exact-version parse again (``_npm_version`` on the range, its operator
    stripped) - red with "not a version: '>=7.1.0'"."""
    monkeypatch.setitem(globals(), "_web_lock_packages",
                        lambda: {"node_modules/cross-spawn": {"version": "7.1.0"}})
    for declared in (">=7.1.0", "^7.1", "7.1.x"):
        monkeypatch.setitem(globals(), "_package_json_overrides",
                            lambda rel, declared=declared: {"cross-spawn": declared})
        test_cross_spawn_is_at_or_past_the_windows_batch_advisory_floor()
    monkeypatch.setitem(globals(), "_package_json_overrides", lambda rel: {"cross-spawn": "^7"})
    with pytest.raises(AssertionError, match=r"web/package\.json overrides cross-spawn to \^7\n"):
        test_cross_spawn_is_at_or_past_the_windows_batch_advisory_floor()


def test_every_declared_web_range_is_one_the_floor_reads():
    """Every range web/package.json writes, short forms such as ``^18`` included, is one the
    floor reader reads, so a floor added for any of them checks instead of failing on the
    parse. A ``$name`` override is a reference to that dependency's own range, read there.
    MUTATION: the grammar narrowed to three parts again - red on ``^18``."""
    declared = dict(_package_json_ranges("web/package.json"))
    declared.update({f"overrides:{name}": rng
                     for name, rng in _package_json_overrides("web/package.json").items()
                     if not rng.startswith("$")})
    assert declared, "no web ranges found"
    unread = {}
    for name, rng in sorted(declared.items()):
        try:
            _npm_range_floor(rng)
        except AssertionError:
            unread[name] = rng
    assert not unread, f"web/package.json writes ranges the floor reader refuses: {unread}"


def test_the_npm_floor_refuses_a_long_blank_run_in_linear_time():
    """A refused input with a long run of blanks costs one pass over it. Two whitespace runs
    side by side (``\\s*(?:op)?\\s*``) split a run of n blanks n ways before they fail: 16,000
    blanks took 1.9 s that way, 0.6 ms with the operator's whitespace inside its group.

    Pinned by growth, not wall time: blank runs eight times apart (250 and 2,000), both shapes
    refused 200 times per run, in process time, best of three each, the short run floored at
    four steps of the process clock. Linear is 8x (measured 7.2 to 8.7x, also on one core
    shared with three busy loops), quadratic 64x; the bound of 24 lies between them with
    about 2.7 times room on either side. Eight apart rather than four: at four apart the
    measured linear 3.6 to 4.3x leaves less than 2 times room under a bound of 8.
    MUTATION: ``\\s*(?:op)?\\s*`` again - red (measured 60 to 62x)."""
    from command_cost import best_cpu_time, cpu_clock_step

    def shapes(blanks):
        return (" " * blanks + "!", " " * blanks + "^" + " " * blanks + "!")

    def refuse_all(texts):
        def run():
            for _ in range(200):
                for text in texts:
                    try:
                        _npm_range_floor(text)
                    except AssertionError:
                        pass
        return run
    for text in shapes(2000):
        with pytest.raises(AssertionError, match="not an npm range the floor check reads"):
            _npm_range_floor(text)
    short = max(best_cpu_time(refuse_all(shapes(250))), 4 * cpu_clock_step())
    long = best_cpu_time(refuse_all(shapes(2000)), bound=24 * short)
    assert long <= 24 * short, f"2,000 blanks: {long:.4f} s against {short:.4f} s for 250"


def _fuzz_npm_range(rnd):
    """One range from the accepted grammar: (text, the floor from its own parts, operator,
    parts)."""
    count = rnd.randint(1, 3)
    numeric = rnd.randint(1, count)
    nums = [rnd.choice((0, rnd.randint(1, 9), rnd.randint(10, 2_000_000))) for _ in range(numeric)]
    parts = [str(v) for v in nums] + [rnd.choice("xX*") for _ in range(count - numeric)]
    op = rnd.choice(("", "^", "~", ">=", "="))

    def ws():
        return rnd.choice(("", "", " ", "  ", "\t"))
    text = ws() + op + (ws() if op else "") + ".".join(parts) + ws()
    return text, tuple(nums + [0] * (3 - numeric)), op, parts


def _fuzz_npm_corrupt(rnd):
    """One range outside the grammar: an accepted range with one corruption applied."""
    text, _, op, parts = _fuzz_npm_range(rnd)
    kind = rnd.randrange(13)
    if kind < 5:
        return text + ("-pre.1", "+b", " || 1.0.0", " - 2", " <9")[kind]
    if kind < 10:
        # A leading "=" would turn the ">" prefix into the accepted ">=".
        return ("v", ">", "<", "npm:a@", "$")[kind - 5] + text.lstrip("=")
    if kind == 10:
        tail = "." + rnd.choice("xX*") if rnd.random() < 0.5 else ""
        return op + parts[0] + "." + rnd.choice("xX*") + "." + str(rnd.randint(0, 99)) + tail
    if kind == 11:
        numeric = [i for i, part in enumerate(parts) if part.isdigit()]
        i = rnd.choice(numeric)
        parts = parts[:i] + ["0" + parts[i]] + parts[i + 1:]
        return op + ".".join(parts)
    return ""


def test_the_npm_floor_fuzz():
    """Seeded: 2000 ranges from the accepted grammar each read as the floor computed from
    their own parts, and 2000 ranges with one corruption each refused. Outside the suite the
    same generator was compared with npm's ``semver.minVersion``. MUTATION: ``re.match``
    instead of ``re.fullmatch``; a numeric part allowed after a wildcard; a missing or
    wildcard part read as 1 - red."""
    rnd = random.Random(4990)
    misread, admitted = {}, []
    for _ in range(2000):
        text, floor, _, _ = _fuzz_npm_range(rnd)
        try:
            got = _npm_range_floor(text)
        except AssertionError:
            got = None
        if got != floor:
            misread[text] = (got, floor)
    for _ in range(2000):
        text = _fuzz_npm_corrupt(rnd)
        try:
            _npm_range_floor(text)
        except AssertionError:
            continue
        admitted.append(text)
    assert not misread, f"accepted ranges read with another floor (got, want): {dict(list(misread.items())[:10])}"
    assert not admitted, f"ranges outside the grammar read anyway: {admitted[:10]}"


def _upper_bounds(spec: str) -> frozenset:
    """The `<` / `<=` clauses of one requirement's version range, markers dropped."""
    rng = spec.split(";", 1)[0]
    return frozenset(c.replace(" ", "") for c in rng.split(",") if c.strip().startswith("<"))


def _ranges() -> dict:
    """Manifest -> {package: version range as written}."""
    import tomllib

    def split(spec):
        m = _NAME_RE.match(spec.strip())
        return (_norm(m.group(1)), spec.strip()[m.end():]) if m else (None, "")

    out = {"requirements.txt": {}, "pyproject.toml": {}, "THIRD_PARTY.md": {}}
    for _, name, rng in _requirement_lines():
        out["requirements.txt"][name] = rng
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    specs = list(data["project"]["dependencies"])
    for extra_specs in data["project"]["optional-dependencies"].values():
        specs.extend(extra_specs)
    for spec in specs:
        name, rng = split(spec)
        if name and name != "vaf":
            out["pyproject.toml"][name] = rng
    for line in (ROOT / "docs/legal/THIRD_PARTY.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 3 and cells[1][:1] in "<>=~!":
            out["THIRD_PARTY.md"][_norm(cells[0])] = cells[1]
    return out


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_an_upper_bound_is_the_same_in_every_manifest_that_names_the_package():
    """MUTATION: drop `,<2` from the mcp line of pyproject.toml and this goes red; drop it
    from requirements-headless.txt and it goes red too (the include is followed)."""
    ranges = _ranges()
    capped = {n for r in ranges.values() for n, rng in r.items() if _upper_bounds(rng)}
    assert capped, "no capped package found: the parser no longer reads the manifests"
    drift = {}
    for name in sorted(capped):
        seen = {src: sorted(_upper_bounds(r[name])) for src, r in ranges.items() if name in r}
        if len({tuple(v) for v in seen.values()}) > 1:
            drift[name] = seen
    assert not drift, (
        "An upper bound differs between the manifests that name the package "
        f"(requirements.txt is what installers and `vaf update` install, pyproject.toml what pip "
        f"resolves): {drift}"
    )


def _floors(package: str) -> dict:
    """Manifest -> the ``>=`` floor it writes for one package, extras and markers dropped."""
    floors = {}
    for src, ranges in _ranges().items():
        if package not in ranges:
            continue
        rng = re.sub(r"^\[.*?\]", "", ranges[package].split(";", 1)[0].strip())
        found = [c.strip()[2:].strip() for c in rng.split(",") if c.strip().startswith(">=")]
        floors[src] = found[0] if found else None
    return floors


def _assert_floor(package: str, minimum: str, why: str) -> None:
    from packaging.version import Version

    floors = _floors(package)
    assert set(floors) == {"requirements.txt", "pyproject.toml", "THIRD_PARTY.md"}, (
        f"{package} is missing from a manifest: {floors}")
    assert len(set(floors.values())) == 1, (
        f"{package}'s floor differs between the manifests (requirements.txt is what installers "
        f"and `vaf update` install, pyproject.toml what pip resolves): {floors}")
    floor = floors["requirements.txt"]
    assert floor is not None and Version(floor) >= Version(minimum), (
        f"{package}'s floor {floor} is below {minimum}: {why}")


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_the_uvicorn_floor_is_where_a_websocket_makes_its_sender_wait():
    """The door serves uvicorn's sans-I/O WebSocket protocol (vaf/network/door.py
    WS_PROTOCOL), which defines its own pause_writing, and so makes a sender wait while its
    client reads nothing, from uvicorn 0.52.1. The floor is 0.53.0, the first release the
    door's tests ran on and the one the docs name. Installers and `vaf update` install
    requirements.txt and a pip install resolves pyproject.toml, so each of them must hold
    uvicorn at or above it. MUTATION: the pyproject.toml floor back to >=0.27.0, requirements.txt to >=0.52.0, or
    all three at >=0.52.1 - red."""
    _assert_floor("uvicorn", "0.53.0",
                  "the door's WebSocket makes a sender wait only from 0.52.1, and 0.53.0 is the "
                  "first release its tests ran on (vaf/network/door.py WS_PROTOCOL)")


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_the_websockets_floor_has_the_client_the_relay_calls():
    """The proxy's WebSocket relay calls websockets.connect(..., additional_headers=...)
    (vaf/network/https_proxy.py). Up to websockets 13.1 that name is the legacy client, which
    takes extra_headers and hands an unknown keyword on to loop.create_connection, so every
    relayed socket would fail; from 14.0 it is the asyncio client. uvicorn[standard] lets
    13.x in. The Veyllo relay connection hands that client ``proxy`` (vaf/core/app_link/relay.py
    _default_ws_connect), which 14.x also passes on to loop.create_connection: measured, a
    14.2 install fails every relay dial with a TypeError. MUTATION: the THIRD_PARTY.md floor
    back to >=12.0, or all three back to >=14.0 - red."""
    _assert_floor("websockets", "15.0",
                  "websockets.connect would be the legacy client (vaf/network/https_proxy.py), "
                  "or one without the proxy argument (vaf/core/app_link/relay.py)")
