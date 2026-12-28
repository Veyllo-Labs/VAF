# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Node.js where the installers put it (vaf/core/node_runtime.py).

Measured on a fresh server install with no system Node: the systemd user unit does not read
the shell file the installer wrote the portable Node into, the service logged "npm not found
in PATH", and every page of the web UI answered 502.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vaf.core import node_runtime

ROOT = Path(__file__).resolve().parents[1]
_TOOL = "npm.cmd" if os.name == "nt" else "npm"


def _portable(tmp_path, monkeypatch):
    folder = tmp_path / "portable"
    folder.mkdir()
    tool = folder / _TOOL
    tool.write_text("", encoding="utf-8")
    tool.chmod(0o755)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(node_runtime, "portable_dirs", lambda: [folder])
    return folder, tool


def test_a_portable_node_is_found_without_it_on_path(tmp_path, monkeypatch):
    """MUTATION: answer from PATH alone - None, red."""
    folder, tool = _portable(tmp_path, monkeypatch)
    found = node_runtime.find("npm")
    assert found and Path(found).resolve() == tool.resolve()


def test_finding_it_leaves_this_process_path_alone(tmp_path, monkeypatch):
    """Everything this process starts afterwards would see the portable Node.
    MUTATION: put the folder on os.environ["PATH"] in find() - red."""
    folder, _ = _portable(tmp_path, monkeypatch)
    before = os.environ["PATH"]
    assert node_runtime.find("npm")
    assert os.environ["PATH"] == before
    assert shutil.which("npm") is None, "a PATH-only lookup still does not see it"


def test_the_child_that_runs_it_gets_the_folder_first(tmp_path, monkeypatch):
    """npm starts node by name, so its child needs the folder; the caller's own environment
    is copied, not changed. MUTATION: return the base without the folder - red."""
    folder, _ = _portable(tmp_path, monkeypatch)
    env = node_runtime.child_env(node_runtime.find("npm"), {"PATH": "/usr/bin", "KEEP": "1"})
    assert env["PATH"].split(os.pathsep) == [str(folder), "/usr/bin"]
    assert env["KEEP"] == "1"
    assert os.environ["PATH"] == str(tmp_path / "empty")


def test_prepending_keeps_the_rest_of_path_byte_for_byte(tmp_path, monkeypatch):
    """An empty PATH entry means the working directory on POSIX: dropping it, or adding one to
    an empty PATH, changes what the child finds. MUTATION: rebuild PATH from its non-empty
    entries - red."""
    folder, _ = _portable(tmp_path, monkeypatch)
    tool = node_runtime.find("npm")
    original = os.pathsep.join(["/usr/bin", "", "/bin"])
    assert node_runtime.child_env(tool, {"PATH": original})["PATH"] == str(folder) + os.pathsep + original
    assert node_runtime.child_env(tool, {"PATH": ""})["PATH"] == str(folder)
    assert node_runtime.child_env(tool, {})["PATH"] == str(folder)


def test_a_tool_found_on_path_leaves_the_child_path_as_it_was(tmp_path):
    """Moving a PATH folder to the front would reorder what the child finds (a venv's python
    behind the system's). MUTATION: always prepend - red."""
    system = str(tmp_path / "system")
    base = {"PATH": os.pathsep.join([str(tmp_path / "venv"), system])}
    assert node_runtime.child_env(os.path.join(system, _TOOL), base)["PATH"] == base["PATH"]


# Every child that runs a found Node tool gets its environment from child_env: the file and
# how many such spawns it has. One without it runs npm whose `env node` finds nothing.
_SPAWNS = {
    "vaf/harness/ui_bundle.py": 1,       # npm ci/install and the build of web/out, one env
    "vaf/api/whatsapp_bridge.py": 2,     # npm ci/install, and the bridge's node
    "vaf/cli/cmd/update.py": 1,          # npm ci/install
}


def test_every_child_of_a_found_tool_gets_its_folder():
    """MUTATION: spawn the bridge's node without child_env - red."""
    for rel, count in _SPAWNS.items():
        assert (ROOT / rel).read_text(encoding="utf-8").count("node_runtime.child_env(") == count, rel
    finders = {path.relative_to(ROOT).as_posix() for path in (ROOT / "vaf").rglob("*.py")
               if "node_runtime.find(" in path.read_text(encoding="utf-8")}
    # The QR login asks the bridge for its node, so it has no lookup of its own.
    assert finders == set(_SPAWNS)


def test_path_wins_over_the_portable_node(tmp_path, monkeypatch):
    _portable(tmp_path, monkeypatch)
    system = tmp_path / "system"
    system.mkdir()
    tool = system / _TOOL
    tool.write_text("", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(system))
    assert Path(node_runtime.find("npm")).resolve() == tool.resolve()


def test_no_node_anywhere_is_none(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(node_runtime, "portable_dirs", lambda: [tmp_path / "missing"])
    assert node_runtime.find("node") is None


# -- a Node.js that is new enough ---------------------------------------------------------------

def _fake_node(folder: Path, version: str, *, node: bool = True) -> Path:
    """A folder with an npm and, unless ``node`` is off, a node whose file holds its version."""
    folder.mkdir(parents=True)
    for name, text in (("npm.cmd" if os.name == "nt" else "npm", ""),
                       ("node.exe" if os.name == "nt" else "node", version if node else None)):
        if text is not None:
            (folder / name).write_text(text, encoding="utf-8")
            (folder / name).chmod(0o755)
    return folder


def _system_and_portable(tmp_path, monkeypatch, system: str, portable: str = "") -> tuple:
    """An installation with one Node on PATH and, when ``portable`` is a version, the
    installer's. Asking a node for its version reads its file instead of starting it."""
    ours = tmp_path / "portable"
    if portable:
        _fake_node(ours, portable)
    theirs = _fake_node(tmp_path / "system", system)
    monkeypatch.setenv("PATH", str(theirs))
    monkeypatch.setattr(node_runtime, "portable_dirs", lambda: [ours])

    def run(cmd, **kwargs):
        assert cmd[1:] == ["--version"]
        return subprocess.CompletedProcess(cmd, 0, stdout=f"v{Path(cmd[0]).read_text(encoding='utf-8')}\n", stderr="")

    monkeypatch.setattr(node_runtime.subprocess, "run", run)
    return theirs, ours


def _node_a_child_starts(env: dict) -> Path:
    """npm starts node by name (`#!/usr/bin/env node`), so its child runs the first on PATH."""
    from vaf.core.platform import Platform
    return Path(Platform.which("node", path=env["PATH"])).parent


@pytest.mark.parametrize("tool", ["node", "npm"])
def test_an_old_node_on_path_does_not_hide_the_new_portable_one(tmp_path, monkeypatch, tool):
    """And the child runs the Node that was chosen, also when its folder is on PATH behind the
    old one. MUTATION: answer from PATH first whatever its version - red; drop the
    `_hides_the_node_of` half of child_env - the npm row red."""
    theirs, ours = _system_and_portable(tmp_path, monkeypatch, "18.20.8", "22.24.0")
    monkeypatch.setenv("PATH", os.pathsep.join([os.environ["PATH"], str(ours)]))
    found = node_runtime.find(tool, min_major=20)
    assert found and Path(found).parent == ours
    assert _node_a_child_starts(node_runtime.child_env(found, min_major=20)) == ours
    # Whoever names no version gets what PATH says, as before.
    assert Path(node_runtime.find(tool)).parent == theirs
    assert node_runtime.child_env(str(ours / tool))["PATH"] == os.environ["PATH"]


def test_a_new_enough_node_on_path_is_taken(tmp_path, monkeypatch):
    """MUTATION: prefer the portable one whenever a version is asked for - red."""
    theirs, _ = _system_and_portable(tmp_path, monkeypatch, "20.0.0", "22.24.0")
    found = node_runtime.find("node", min_major=20)
    assert Path(found).parent == theirs
    assert node_runtime.child_env(found, min_major=20)["PATH"] == os.environ["PATH"]


def test_an_npm_without_a_node_beside_it_is_judged_by_the_node_on_path(tmp_path, monkeypatch):
    """An npm below the home folder (`npm install -g npm` with a prefix of one's own) has no node
    in its folder. MUTATION: judge the folder alone - none is found, red."""
    own = _fake_node(tmp_path / "own", "", node=False)
    theirs, _ = _system_and_portable(tmp_path, monkeypatch, "22.24.0")
    monkeypatch.setenv("PATH", os.pathsep.join([str(own), os.environ["PATH"]]))
    found = node_runtime.find("npm", min_major=20)
    assert found and Path(found).parent == own
    assert _node_a_child_starts(node_runtime.child_env(found, min_major=20)) == theirs


@pytest.mark.parametrize("answer", ["cannot start", "hangs", "fails", "something else"])
def test_a_node_that_does_not_say_its_version_is_none(tmp_path, monkeypatch, answer):
    """MUTATION: let the OSError or the timeout out of `node_version` - red."""
    theirs, _ = _system_and_portable(tmp_path, monkeypatch, "22.24.0")

    def run(cmd, **kwargs):
        if answer == "cannot start":
            raise OSError(8, "Exec format error", cmd[0])
        if answer == "hangs":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 1 if answer == "fails" else 0,
                                           stdout="v22.24.0" if answer == "fails" else "hello", stderr="")

    monkeypatch.setattr(node_runtime.subprocess, "run", run)
    assert node_runtime.find("node", min_major=20) is None
    assert node_runtime.node_version(node_runtime.find("node")) == ""


def test_the_node_of_this_machine_says_its_version():
    """The one place the question is really asked."""
    node = node_runtime.find("node")
    if not node:
        pytest.skip("no Node.js on this machine")
    assert re.fullmatch(r"\d+\.\d+\.\d+", node_runtime.node_version(node))


@pytest.mark.parametrize("tool", ["node", "npm"])
def test_too_old_and_missing_are_two_messages(tmp_path, monkeypatch, tool):
    """MUTATION: one text for both - red."""
    from vaf.api import whatsapp_bridge as wa
    _system_and_portable(tmp_path, monkeypatch, "18.20.8")
    assert wa.node_problem(tool) == (
        "WhatsApp needs Node.js 20 or newer; this machine runs 18.20.8. Install a current Node.js, "
        "then start WhatsApp again.")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    missing = wa.node_problem(tool)
    assert missing.startswith("npm not found." if tool == "npm" else "Node.js not found.") and "18.20.8" not in missing


def test_a_too_old_node_starts_no_whatsapp_and_the_reason_is_told(tmp_path, monkeypatch):
    """The start answers with the reason to an admin, and without it to anybody else (the
    installation is the admin's). MUTATION: ask `find("node")` without the version - the start
    goes on, red; answer the general text - red."""
    from fastapi import HTTPException
    from vaf.api import whatsapp_bridge as wa, whatsapp_routes as routes
    _system_and_portable(tmp_path, monkeypatch, "18.20.8")
    monkeypatch.setattr(wa, "_get_users_to_run", lambda: [("s", "alice", tmp_path)])
    monkeypatch.setattr(wa, "_bridge_thread", None)
    monkeypatch.setattr(wa, "_start_refusal", "")
    monkeypatch.setattr(wa, "_account_refusals", {})
    monkeypatch.setattr(wa, "ensure_bridge_deps", lambda *a, **k: pytest.fail("the start went on"))
    monkeypatch.setattr(wa, "anyone_to_run", lambda: True)
    assert wa.start_bridge() is False
    reason = wa.node_problem()
    assert "18.20.8" in reason and wa.start_refusal() == reason
    with pytest.raises(HTTPException) as told:
        routes._nobody_or_failed("general")
    assert told.value.detail == reason
    for admin, detail in ((True, reason), (False, routes.START_FAILED_FOR_ACCOUNT)):
        with pytest.raises(HTTPException) as told:
            routes._account_start_answer(False, wa.START_FAILED, admin=admin)
        assert told.value.detail == detail
    monkeypatch.setattr(wa, "_start_refusal", "")
    assert wa._run_user_process("alice", tmp_path) is None and wa.start_refusal("alice") == reason


def test_the_packages_are_not_installed_with_a_too_old_node(tmp_path, monkeypatch):
    """npm 10 on Node 18 refuses the lockfile's packages after a minute of downloading; the
    message names the version at once. MUTATION: ask `find("npm")` without the version - red."""
    from vaf.api import whatsapp_bridge as wa
    _system_and_portable(tmp_path, monkeypatch, "18.20.8")
    project = tmp_path / "bridge"
    project.mkdir()
    (project / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(wa, "_wa_bridge_path", lambda: project / "wa-bridge.js")
    monkeypatch.setattr(wa.subprocess, "Popen", lambda *a, **k: pytest.fail("npm was started"))
    ok, msg = wa.ensure_bridge_deps()
    assert not ok and msg == wa.node_problem("npm") and "18.20.8" in msg


def test_every_child_of_the_bridge_runs_the_node_that_was_chosen():
    """MUTATION: one of the two `child_env` calls without the version - red."""
    text = (ROOT / "vaf" / "api" / "whatsapp_bridge.py").read_text(encoding="utf-8")
    assert len(re.findall(r"node_runtime\.child_env\(\w+, min_major=BRIDGE_NODE_MAJOR\)", text)) == \
        _SPAWNS["vaf/api/whatsapp_bridge.py"]


def test_the_installers_and_the_bridge_ask_for_the_same_node():
    """MUTATION: one of the four back to 18 - red."""
    from vaf.api.whatsapp_bridge import BRIDGE_NODE_MAJOR
    engines = json.loads((ROOT / "vaf" / "whatsapp_node" / "package.json").read_text(encoding="utf-8"))["engines"]
    assert engines == {"node": f">={BRIDGE_NODE_MAJOR}"}
    assert f'MIN_NODE_VERSION="{BRIDGE_NODE_MAJOR}"' in (ROOT / "install.sh").read_text(encoding="utf-8")
    ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert f"$majorVersion -ge {BRIDGE_NODE_MAJOR}" in ps1
    assert not re.findall(r"(?i)node\.js 18\+|v18\+", ps1)


def test_the_folders_are_the_ones_the_installers_write():
    """The installers and this module name the same folders; one moved without the other is
    a web UI that does not start. MUTATION: change either path - red."""
    install_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    install_ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
    module = (ROOT / "vaf" / "core" / "node_runtime.py").read_text(encoding="utf-8")
    assert 'NODE_DIR="$HOME/.vaf/node"' in install_sh
    assert 'Platform.vaf_dir() / "node" / "bin"' in module
    assert 'Join-Path $env:LOCALAPPDATA "Veyllo\\node"' in install_ps1
    assert 'env_folder("LOCALAPPDATA")' in module and '/ "Veyllo" / "node"' in module


_BARE_LOOKUP = re.compile(r"""(?:shutil|Platform)\.which\(\s*["'](?:node|npm|npx)["']""")

def test_no_lookup_of_node_skips_the_portable_install():
    """Five lookups in four files looked Node up on PATH alone (the web UI, the WhatsApp
    bridge and its QR login, `vaf update`); one knew the portable install, on Windows only.
    MUTATION: put `Platform.which("npm")` into the frontend manager - red."""
    hits = []
    for path in (ROOT / "vaf").rglob("*.py"):
        if path.name == "node_runtime.py":
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _BARE_LOOKUP.search(line):
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{no}")
    assert hits == [], "use vaf.core.node_runtime.find: " + ", ".join(hits)


@pytest.mark.skipif(os.name == "nt", reason="the POSIX folder of install.sh")
def test_the_posix_folder_is_under_the_vaf_directory(monkeypatch, tmp_path):
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    assert node_runtime.portable_dirs() == [tmp_path / "node" / "bin"]


def test_on_windows_the_newest_portable_node_is_tried_first(tmp_path, monkeypatch):
    """Version order, not the order of the names: "v22.9.0" sorts after "v22.11.0" as text.
    MUTATION: sort the folder names - red."""
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "is_windows", staticmethod(lambda: True))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "Veyllo" / "node"
    for name in ("node-v20.18.0-win-x64", "node-v22.9.0-win-x64", "node-v22.11.0-win-x64", "notes"):
        (root / name).mkdir(parents=True)
    assert [p.name for p in node_runtime.portable_dirs()] == [
        "node-v22.11.0-win-x64", "node-v22.9.0-win-x64", "node-v20.18.0-win-x64", "notes"]


# ── lock_drift: the tree on disk against its package-lock.json ───────────────

def _npm_tree(tmp_path, lock: dict, on_disk: dict, *, manifest=None, newline="\n") -> Path:
    """A project with ``lock`` as the packages table of its lockfile and ``on_disk`` as the
    package.json versions under node_modules, keyed the way the lock keys them."""
    project = tmp_path / "project"
    (project / "node_modules").mkdir(parents=True)
    text = json.dumps({"lockfileVersion": 3, "packages": {"": {"name": "x"}, **lock}}, indent=2)
    (project / "package-lock.json").write_bytes(text.replace("\n", newline).encode("utf-8"))
    if manifest is not None:
        (project / "node_modules" / ".package-lock.json").write_text(
            json.dumps({"packages": manifest}), encoding="utf-8")
    for key, version in on_disk.items():
        pkg = project / key
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "package.json").write_text(json.dumps({"name": key.rsplit("/", 1)[-1], "version": version}),
                                          encoding="utf-8")
    return project


def _drift(project, include_dev=False):
    return node_runtime.lock_drift(project, include_dev=include_dev)


def test_lock_drift_a_tree_that_matches_is_empty(tmp_path):
    lock = {"node_modules/a": {"version": "1.0.0"},
            "node_modules/@s/b": {"version": "2.0.0"},
            "node_modules/a/node_modules/c": {"version": "3.0.0"}}
    project = _npm_tree(tmp_path, lock, {k: v["version"] for k, v in lock.items()})
    assert _drift(project) == []


def test_lock_drift_names_a_transitive_package_that_is_behind(tmp_path):
    """MUTATION: compare one named package only (the Baileys check) - this one is missed, red."""
    lock = {"node_modules/@whiskeysockets/baileys": {"version": "6.7.24"},
            "node_modules/follow-redirects": {"version": "1.16.2"}}
    project = _npm_tree(tmp_path, lock, {"node_modules/@whiskeysockets/baileys": "6.7.24",
                                         "node_modules/follow-redirects": "1.16.0"})
    assert _drift(project) == [node_runtime.NpmDrift("node_modules/follow-redirects", "1.16.0", "1.16.2")]


def test_lock_drift_a_wrong_version_counts_even_for_an_optional_entry(tmp_path):
    """MUTATION: let the optional allowance cover a mismatch - a stale optional build passes, red."""
    lock = {"node_modules/@img/sharp-linux-x64": {"version": "0.34.5", "optional": True, "os": ["linux"]}}
    project = _npm_tree(tmp_path, lock, {"node_modules/@img/sharp-linux-x64": "0.34.4"})
    assert _drift(project) == [node_runtime.NpmDrift("node_modules/@img/sharp-linux-x64", "0.34.4", "0.34.5")]


@pytest.mark.parametrize("meta", [{}, {"peer": True}], ids=["plain", "peer-without-optional"])
def test_lock_drift_a_required_package_missing_from_disk_counts(tmp_path, meta):
    """MUTATION: skip `peer` entries - npm 7+ installs a peer that is not optional, red."""
    project = _npm_tree(tmp_path, {"node_modules/semver": {"version": "7.7.3", **meta}}, {})
    assert _drift(project) == [node_runtime.NpmDrift("node_modules/semver", "", "7.7.3")]


@pytest.mark.parametrize("meta", [
    {"optional": True}, {"devOptional": True}, {"os": ["win32"]}, {"cpu": ["arm64"]}, {"libc": ["musl"]},
    {"optional": True, "peer": True},
], ids=["optional", "devOptional", "os", "cpu", "libc", "optional-peer"])
def test_lock_drift_a_platform_gated_package_may_be_absent(tmp_path, meta):
    """MUTATION: drop one flag from the allowance - its case reports a build this platform
    never unpacks, red."""
    project = _npm_tree(tmp_path, {"node_modules/@img/sharp-win32-arm64": {"version": "0.34.5", **meta}}, {})
    assert _drift(project) == []


def test_lock_drift_an_extraneous_nested_copy_counts(tmp_path):
    """A stale nested copy shadows a bumped hoisted one for the package that holds it.
    MUTATION: drop the walk of the tree on disk - it is missed, red."""
    lock = {"node_modules/a": {"version": "1.0.0"}, "node_modules/follow-redirects": {"version": "1.16.2"}}
    project = _npm_tree(tmp_path, lock, {"node_modules/a": "1.0.0", "node_modules/follow-redirects": "1.16.2",
                                         "node_modules/a/node_modules/follow-redirects": "1.16.0",
                                         "node_modules/@s/stray": "0.1.0"})
    (project / "node_modules" / ".bin").mkdir()
    (project / "node_modules" / ".cache" / "x").mkdir(parents=True)
    (project / "node_modules" / "not-a-package").mkdir()
    assert sorted(_drift(project)) == [
        node_runtime.NpmDrift("node_modules/@s/stray", "0.1.0", ""),
        node_runtime.NpmDrift("node_modules/a/node_modules/follow-redirects", "1.16.0", ""),
    ]


def test_lock_drift_dev_entries_count_only_when_asked(tmp_path):
    """MUTATION: ignore include_dev (either way) - one of the two asserts goes red."""
    lock = {"node_modules/typescript": {"version": "5.9.3", "dev": True}}
    project = _npm_tree(tmp_path, lock, {})
    assert _drift(project, include_dev=False) == []
    assert _drift(project, include_dev=True) == [node_runtime.NpmDrift("node_modules/typescript", "", "5.9.3")]


def test_lock_drift_skips_link_entries(tmp_path):
    """A workspace link's version lives at its target; the link has none to compare."""
    lock = {"node_modules/local": {"resolved": "packages/local", "link": True},
            "packages/local": {"version": "0.0.1"}}
    assert _drift(_npm_tree(tmp_path, lock, {})) == []


@pytest.mark.parametrize("lock_text", [None, "{not json", json.dumps({"lockfileVersion": 1, "dependencies": {}}),
                                       json.dumps(["packages"])],
                         ids=["missing", "invalid", "v1", "not-an-object"])
def test_lock_drift_cannot_tell_without_a_v2_lock(tmp_path, lock_text):
    project = tmp_path / "project"
    (project / "node_modules").mkdir(parents=True)
    if lock_text is not None:
        (project / "package-lock.json").write_text(lock_text, encoding="utf-8")
    assert _drift(project) is None


def test_lock_drift_reads_a_crlf_lock_the_same(tmp_path):
    """A CRLF checkout (Windows, autocrlf) gives the same answer as LF."""
    lock = {"node_modules/a": {"version": "1.0.0"}, "node_modules/b": {"version": "2.0.0"}}
    disk = {"node_modules/a": "1.0.0", "node_modules/b": "1.9.0"}
    lf = _drift(_npm_tree(tmp_path / "lf", lock, disk))
    crlf_project = _npm_tree(tmp_path / "crlf", lock, disk, newline="\r\n")
    assert b"\r\n" in (crlf_project / "package-lock.json").read_bytes()
    assert _drift(crlf_project) == lf == [node_runtime.NpmDrift("node_modules/b", "1.9.0", "2.0.0")]


def test_lock_drift_does_not_believe_npms_manifest(tmp_path):
    """`npm ci --dry-run` rewrites node_modules/.package-lock.json without unpacking anything,
    so the manifest names the locked version while the disk holds the old one.
    MUTATION: read versions from the manifest - the drift disappears, red."""
    lock = {"node_modules/follow-redirects": {"version": "1.16.2"}}
    project = _npm_tree(tmp_path, lock, {"node_modules/follow-redirects": "1.16.0"}, manifest=lock)
    assert _drift(project) == [node_runtime.NpmDrift("node_modules/follow-redirects", "1.16.0", "1.16.2")]


def test_lock_drift_keys_are_spelled_the_way_the_lock_spells_them(tmp_path):
    """The keys are entry names joined with "/", never str(Path), which carries the host
    separator on Windows (that spelling is refused statically by
    tests/test_windows_path_hygiene.py). A nested scoped package comes out exactly as the
    lock names it. MUTATION: treat an @scope folder as a package - its key is lost, red."""
    lock = {"node_modules/a": {"version": "1.0.0"}, "node_modules/a/node_modules/@s/b": {"version": "2.0.0"}}
    project = _npm_tree(tmp_path, lock, {k: v["version"] for k, v in lock.items()})
    keys = set(node_runtime._installed_packages(project))
    assert keys == set(lock)
    assert not any("\\" in k for k in keys)
