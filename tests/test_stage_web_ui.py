# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""scripts/stage_web_ui.py: the release copies the built web interface into the package.

The release runs it on the export it just built (`release-web-build`) and again on the dist it
is about to upload (`publish-pypi`, `--check-dist`), so a bad export stops the tag and a dist
without the interface is never uploaded. Run as the release runs it, a process of its own, but
from a COPY inside a scratch repository: the script removes its target whole, and a test of
its refusals must never be able to point it at this checkout, not even under a mutation that
breaks a refusal. Synthetic folders only.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from ui_bundle_fixture import make_bundle

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "stage_web_ui.py"
VERSION = "9.8.7a6"


@pytest.fixture
def repo(tmp_path) -> Path:
    """A scratch repository holding a copy of the script and a vaf/version.py."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "vaf").mkdir()
    shutil.copy2(SCRIPT, repo / "scripts" / SCRIPT.name)
    (repo / "vaf" / "version.py").write_text(f'__version__ = "{VERSION}"\n', encoding="utf-8")
    return repo


def _run(repo: Path, *args):
    return subprocess.run([sys.executable, str(repo / "scripts" / SCRIPT.name), *map(str, args)],
                          capture_output=True, text=True, timeout=120, cwd=str(repo))


def _web(repo: Path) -> Path:
    """An export in out/ without dot files, and a lockfile whose packages are: two production
    ones installed (one with a licence, a notice and third-party notices, one with a licence
    only), a dev one installed, an optional one of another platform not installed, and a
    nested one without a licence file."""
    web = repo / "web"
    out = make_bundle(web / "out")
    (out / ".env").unlink()
    packages = {
        "": {"name": "vaf-web", "version": "0.0.0"},
        "node_modules/zeta": {"version": "2.0.0", "license": "MIT"},
        "node_modules/@scope/alpha": {"version": "1.0.0", "license": "Apache-2.0"},
        "node_modules/devtool": {"version": "9.9.9", "license": "ISC", "dev": True},
        "node_modules/absent": {"version": "3.0.0", "license": "MIT", "optional": True},
        "node_modules/zeta/node_modules/inner": {"version": "0.1.0", "license": "BSD-3-Clause"},
    }
    (web / "package-lock.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")
    files = {
        "node_modules/zeta/LICENSE": "zeta licence\n",
        "node_modules/zeta/index.js": "module.exports = 1\n",
        "node_modules/@scope/alpha/NOTICE": "alpha notice\n",
        "node_modules/@scope/alpha/LICENSE.txt": "alpha licence\n",
        "node_modules/@scope/alpha/ThirdPartyNotices.txt": "alpha incorporates beta-lib\n",
        "node_modules/@scope/alpha/README.md": "not a licence\n",
        "node_modules/devtool/LICENSE": "DEVTOOL LICENCE\n",
        "node_modules/zeta/node_modules/inner/index.js": "\n",
    }
    for rel, text in files.items():
        (web / rel).parent.mkdir(parents=True, exist_ok=True)
        (web / rel).write_text(text, encoding="utf-8")
    return web


def _stage(repo: Path, target):
    """The script with its defaults (web/out, web), as the release runs it."""
    return _run(repo, "--target", target)


def _files(folder: Path) -> set:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


def test_a_complete_export_is_staged_with_its_notices(repo):
    web = _web(repo)
    r = _run(repo)
    assert r.returncode == 0, r.stderr
    target = repo / "vaf" / "web_ui"
    assert _files(target) == _files(web / "out") | {"THIRD_PARTY_NOTICES.txt"}
    assert "the notices list 3 packages" in r.stdout


def test_the_notices_list_the_installed_production_packages_in_order(repo):
    """Sorted by lock key, each with its licence and notice files (sorted) or the no-file line;
    no dev package and nothing that is not installed. MUTATIONS: include "dev": true packages;
    drop the THIRD prefix (monaco-editor's ThirdPartyNotices.txt) - red."""
    _web(repo)
    target = repo / "vaf" / "web_ui"
    assert _stage(repo, target).returncode == 0
    raw = (target / "THIRD_PARTY_NOTICES.txt").read_bytes()
    assert b"\r" not in raw, "the notices are written with LF on every system"
    text = (target / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    assert f"VAF {VERSION}" in text and f"under the tag v{VERSION}" in text
    assert "AGPL-3.0-or-later" in text and "https://github.com/Veyllo-Labs/VAF" in text
    assert "more than the\nbundle contains" in text
    heads = [line for line in text.splitlines() if line.startswith("==== ")]
    assert heads == ["==== @scope/alpha@1.0.0 (Apache-2.0) ====",
                     "==== zeta@2.0.0 (MIT) ====",
                     "==== inner@0.1.0 (BSD-3-Clause) ===="]
    alpha = text.split("==== @scope/alpha", 1)[1].split("==== zeta", 1)[0]
    assert (alpha.index("alpha licence") < alpha.index("alpha notice")
            < alpha.index("alpha incorporates beta-lib"))
    assert "not a licence" not in alpha
    assert "zeta licence" in text
    assert ("(no licence file in the package; its package.json names: BSD-3-Clause)"
            in text.split("==== inner", 1)[1])
    assert "devtool" not in text and "DEVTOOL" not in text and "absent" not in text
    assert "\\" not in text


@pytest.mark.parametrize("damage", ["no-index", "no-login", "dot-file", "dot-folder", "symlink"])
def test_an_incomplete_or_unsafe_export_is_refused_and_nothing_is_touched(repo, damage):
    """MUTATIONS: allow dot files; allow symlinks - red."""
    web = _web(repo)
    out = web / "out"
    named = {"no-index": out / "index.html", "no-login": out / "login.html",
             "dot-file": out / "_next" / ".DS_Store", "dot-folder": out / ".git" / "config",
             "symlink": out / "linked.txt"}[damage]
    if damage.startswith("no-"):
        named.unlink()
    elif damage == "symlink":
        try:
            os.symlink(web / "package-lock.json", named)
        except (OSError, NotImplementedError):
            pytest.skip("this machine cannot create a symbolic link")
    else:
        named.parent.mkdir(parents=True, exist_ok=True)
        named.write_text("x", encoding="utf-8")
    target = repo / "vaf" / "web_ui"
    target.mkdir()
    (target / "THIRD_PARTY_NOTICES.txt").write_text("old", encoding="utf-8")
    r = _stage(repo, target)
    assert r.returncode == 1
    shown = named if damage != "dot-folder" else named.parent
    assert str(shown) in r.stderr, r.stderr
    assert _files(target) == {"THIRD_PARTY_NOTICES.txt"}


def test_an_earlier_staging_is_replaced_whole(repo):
    """A file of an earlier release's export is gone. MUTATION: copy over the target without
    removing it first - red."""
    _web(repo)
    target = repo / "vaf" / "web_ui"
    (target / "_next" / "static").mkdir(parents=True)
    (target / "_next" / "static" / "stale.js").write_text("old", encoding="utf-8")
    (target / "THIRD_PARTY_NOTICES.txt").write_text("old", encoding="utf-8")
    assert _stage(repo, target).returncode == 0
    assert not (target / "_next" / "static" / "stale.js").exists()
    assert (target / "index.html").is_file()
    assert (target / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8") != "old"


@pytest.mark.parametrize("which", ["source", "inside-source", "web", "repository",
                                   "a-folder-of-files", "a-file"])
def test_a_target_that_is_not_a_staging_is_refused_and_kept(repo, which):
    """The target is removed whole, so every wrong one is refused before that. Both lines of
    defence are mutated one at a time and each case still finds the other one: MUTATIONS: drop
    the overlap and tree checks; drop the earlier-staging check - red where only that one
    stands."""
    web = _web(repo)
    other = repo / "notes"
    other.mkdir()
    (other / "keep.txt").write_text("mine", encoding="utf-8")
    (repo / "plain.txt").write_text("mine", encoding="utf-8")
    target = {"source": web / "out", "inside-source": web / "out" / "staged", "web": web,
              "repository": repo, "a-folder-of-files": other, "a-file": repo / "plain.txt"}[which]
    r = _stage(repo, target)
    assert r.returncode == 1 and "Not staged" in r.stderr, r.stderr
    assert (web / "out" / "index.html").is_file() and (repo / "vaf" / "version.py").is_file()
    assert (other / "keep.txt").is_file() and (repo / "plain.txt").is_file()


NOTICES = "THIRD_PARTY_NOTICES.txt"


def _dist(base: Path, target: Path, *, drop_wheel=(), drop_sdist=(), extra_wheel=(),
          wheel_notices=None, sdist_notices=None):
    """A wheel and an sdist carrying the staged folder, less or more what is named, each with
    the staged notices or the bytes given for it."""
    dist = base / "dist"
    dist.mkdir()
    staged = sorted(_files(target))
    with zipfile.ZipFile(dist / "vaf-0.0.0-py3-none-any.whl", "w") as wheel:
        wheel.writestr("vaf/__init__.py", "")
        for name in staged:
            if name in drop_wheel:
                continue
            if name == NOTICES and wheel_notices is not None:
                wheel.writestr(f"vaf/web_ui/{name}", wheel_notices)
            else:
                wheel.write(target / name, f"vaf/web_ui/{name}")
        for name in extra_wheel:
            wheel.writestr(f"vaf/web_ui/{name}", "x")
    with tarfile.open(dist / "vaf-0.0.0.tar.gz", "w:gz") as sdist:
        for name in staged:
            if name in drop_sdist:
                continue
            source = target / name
            if name == NOTICES and sdist_notices is not None:
                source = base / "other-notices.txt"
                source.write_bytes(sdist_notices)
            sdist.add(source, f"vaf-0.0.0/vaf/web_ui/{name}")
    return dist


@pytest.fixture
def staged(repo):
    _web(repo)
    target = repo / "vaf" / "web_ui"
    assert _stage(repo, target).returncode == 0
    return target


def test_check_dist_accepts_a_dist_that_carries_the_staged_folder(repo, staged):
    r = _run(repo, "--check-dist", _dist(repo, staged))
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("case", [
    {"drop_wheel": ("index.html",)},
    {"drop_wheel": ("THIRD_PARTY_NOTICES.txt",)},
    {"drop_sdist": ("index.html",)},
    {"drop_sdist": ("THIRD_PARTY_NOTICES.txt",)},
    {"extra_wheel": ("stray.js",)},
], ids=["wheel-index", "wheel-notices", "sdist-index", "sdist-notices", "wheel-extra"])
def test_check_dist_refuses_a_dist_that_differs(repo, staged, case):
    """MUTATION: skip the sdist in the check - the sdist cases red."""
    r = _run(repo, "--check-dist", _dist(repo, staged, **case), "--target", staged)
    assert r.returncode == 1
    (name,) = next(iter(case.values()))
    archive = "wheel" if "wheel" in next(iter(case)) else "sdist"
    assert f"the {archive}" in r.stderr and name in r.stderr, r.stderr


def test_check_dist_wants_exactly_one_wheel_and_one_sdist(repo, staged):
    dist = _dist(repo, staged)
    (dist / "vaf-0.0.0.tar.gz").unlink()
    r = _run(repo, "--check-dist", dist)
    assert r.returncode == 1 and "not one of each" in r.stderr


def test_the_staged_folder_is_never_committed():
    """MUTATION: remove the .gitignore line - red."""
    lines = (ROOT / ".gitignore").read_bytes().decode("utf-8").splitlines()
    assert "/vaf/web_ui/" in [line.strip() for line in lines]


def test_the_licence_inventory_names_the_shipped_notices():
    """The PyPI package distributes a built copy of the npm code, so the inventory may no
    longer say VAF distributes none, and it names where the notices are."""
    inventory = (ROOT / "docs" / "legal" / "THIRD_PARTY.md").read_text(encoding="utf-8")
    assert "vaf/web_ui/THIRD_PARTY_NOTICES.txt" in inventory
    # The sentence this replaced: true for pip, false for the npm code the package carries.
    flat = " ".join(inventory.split())
    assert "VAF distributes none: pip and npm" not in flat
    readme = (ROOT / "licenses" / "README.md").read_text(encoding="utf-8")
    assert "THIRD_PARTY_NOTICES.txt" in readme
    assert "dependencies are not copied by VAF" not in " ".join(readme.split())


@pytest.mark.parametrize("damage", ["no-node-modules", "required-missing", "no-production"])
def test_notices_without_the_installed_packages_are_refused(repo, damage):
    """The notices are read from web/node_modules: without it, or with a production package
    the lockfile does not mark optional missing, they would leave out code the bundle holds.
    An optional package of another platform is not installed and is fine (the fixture has
    one). MUTATIONS: drop the dependency check; treat optional packages as required - red."""
    web = _web(repo)
    if damage == "no-node-modules":
        shutil.rmtree(web / "node_modules")
    elif damage == "required-missing":
        shutil.rmtree(web / "node_modules" / "@scope" / "alpha")
    else:
        (web / "package-lock.json").write_text(
            json.dumps({"packages": {"": {"name": "vaf-web"}}}), encoding="utf-8")
    r = _run(repo)
    assert r.returncode == 1, r.stdout
    assert "npm ci" in r.stderr, r.stderr
    if damage == "required-missing":
        assert "node_modules/@scope/alpha" in r.stderr and "absent" not in r.stderr
        assert "1 production package of the lockfile is not installed" in r.stderr
    assert not (repo / "vaf" / "web_ui").exists()


def test_the_refusals_say_what_to_do_next(repo):
    web = _web(repo)
    (web / "out" / "login.html").unlink()
    r = _run(repo)
    assert "npm run build" in r.stderr, r.stderr
    (web / "out" / "login.html").write_text("x", encoding="utf-8")
    (web / "out" / ".DS_Store").write_text("x", encoding="utf-8")
    assert "remove it from the export" in _run(repo).stderr
    missing = _run(repo, "--check-dist", repo / "dist", "--target", repo / "none")
    assert missing.returncode == 1 and "run scripts/stage_web_ui.py first" in missing.stderr


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "getuid") or os.getuid() == 0,
                    reason="needs a file its owner cannot read (POSIX, not root)")
def test_a_failed_copy_leaves_the_earlier_staging_as_it_was(repo):
    """The copy goes into a new folder that is renamed into place only when complete, so a
    copy that fails half way leaves the earlier staging (which the next run replaces) and no
    stray folder. MUTATION: remove the target and copy straight into it - red."""
    web = _web(repo)
    target = repo / "vaf" / "web_ui"
    assert _run(repo).returncode == 0
    before = {name: (target / name).read_bytes() for name in _files(target)}
    unreadable = web / "out" / "settings.txt"
    unreadable.chmod(0)
    try:
        r = _run(repo)
    finally:
        unreadable.chmod(0o644)
    assert r.returncode == 1 and "Not staged" in r.stderr, r.stderr
    assert {name: (target / name).read_bytes() for name in _files(target)} == before
    assert sorted(p.name for p in target.parent.iterdir()) == ["version.py", "web_ui"]
    assert _run(repo).returncode == 0


def test_check_dist_says_once_when_the_whole_folder_is_missing(repo, staged):
    """A dist built without the staged folder lists one line per archive, not every file."""
    r = _run(repo, "--check-dist", _dist(repo, staged, drop_wheel=tuple(_files(staged))))
    assert r.returncode == 1
    wheel_lines = [line for line in r.stderr.splitlines() if "the wheel" in line]
    assert wheel_lines == [f"the wheel vaf-0.0.0-py3-none-any.whl carries no vaf/web_ui/ files "
                           f"({len(_files(staged))} expected)"], r.stderr
    assert "web_ui/**/*" in r.stderr


def test_check_dist_refuses_staged_notices_that_list_no_package(repo, staged):
    dist = _dist(repo, staged)
    (staged / NOTICES).write_text("Third-party notices\n", encoding="utf-8")
    r = _run(repo, "--check-dist", dist)
    assert r.returncode == 1 and "lists no package" in r.stderr, r.stderr


@pytest.mark.parametrize("archive", ["wheel", "sdist"])
def test_check_dist_compares_the_notices_of_each_archive(repo, staged, archive):
    """Each archive alone with other notices than the staged ones is named, and only that one.
    MUTATIONS: drop the wheel's comparison; drop the sdist's - that case red."""
    other = {f"{archive}_notices": b"Third-party notices\n\n==== other@1.0.0 (MIT) ====\n"}
    r = _run(repo, "--check-dist", _dist(repo, staged, **other))
    assert r.returncode == 1
    named = [line for line in r.stderr.splitlines() if f"another {NOTICES}" in line]
    assert len(named) == 1 and named[0].startswith(f"the {archive} "), r.stderr


def test_check_dist_says_when_nothing_was_built(repo, staged):
    (repo / "dist").mkdir()
    r = _run(repo, "--check-dist", repo / "dist")
    assert r.returncode == 1 and "nothing was built" in r.stderr, r.stderr
    assert "web_ui/**/*" not in r.stderr


def test_the_staging_folder_of_a_killed_run_is_never_committed():
    """A run killed mid-copy leaves its .web_ui-* folder next to the target. MUTATION: remove
    the .gitignore line - red."""
    lines = (ROOT / ".gitignore").read_bytes().decode("utf-8").splitlines()
    assert "/vaf/.web_ui-*/" in [line.strip() for line in lines]


def test_a_target_through_a_missing_folder_and_back_is_refused(repo):
    """``<folder>/missing/..`` names <folder> only once ``missing`` exists, so the target is
    resolved before every check: a folder that is no staging is refused and left as it was,
    and ``missing`` is not created. MUTATION: drop the resolve line - red (the folder is
    emptied)."""
    _web(repo)
    folder = repo / "notes"
    folder.mkdir()
    (folder / "keep.txt").write_text("mine", encoding="utf-8")
    r = _stage(repo, f"{folder}{os.sep}missing{os.sep}..")
    assert r.returncode == 1 and "no earlier staging" in r.stderr, r.stderr
    assert _files(folder) == {"keep.txt"} and not (folder / "missing").exists()


def test_a_target_that_leaves_and_comes_back_replaces_the_staging(repo):
    _web(repo)
    assert _run(repo).returncode == 0
    target = repo / "vaf" / "web_ui"
    (target / "stale.txt").write_text("old", encoding="utf-8")
    r = _stage(repo, os.path.join("vaf", "web_ui", "..", "web_ui"))
    assert r.returncode == 0, r.stderr
    assert (target / "index.html").is_file() and not (target / "stale.txt").exists()
    assert sorted(p.name for p in (repo / "vaf").iterdir()) == ["version.py", "web_ui"]


def test_a_failed_final_rename_puts_the_earlier_staging_back(repo, monkeypatch):
    """The earlier staging is moved aside, not removed, until the new copy is in place.
    MUTATION: drop the restore - red."""
    web = _web(repo)
    assert _run(repo).returncode == 0
    target = repo / "vaf" / "web_ui"
    before = {name: (target / name).read_bytes() for name in _files(target)}
    spec = importlib.util.spec_from_file_location("stage_web_ui_copy",
                                                  repo / "scripts" / SCRIPT.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def _fail(src, dst):
        raise OSError("the rename failed")

    monkeypatch.setattr(module, "_rename", _fail)
    with pytest.raises(OSError):
        module.stage(web / "out", target, web)
    assert {name: (target / name).read_bytes() for name in _files(target)} == before
    assert sorted(p.name for p in (repo / "vaf").iterdir()) == ["version.py", "web_ui"]
