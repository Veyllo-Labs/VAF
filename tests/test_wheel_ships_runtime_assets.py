# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An installed VAF must contain the files it reads at runtime.

Several subsystems load data from inside their own package
(`Path(__file__).parent / ...`): the vocabulary book, the coder's project
scaffolds, the seeded tool-knowledge cards, the WhatsApp bridge's node app.
A source checkout always has them, so nothing in the suite noticed that the
built wheel did not: measured on 0.1.0a21, `pip wheel .` produced 423 files
of which exactly 11 were non-Python - `media/` and `py.typed`. Every one of
the assets below was missing, i.e. `pip install vaf` yielded an agent whose
whole vocabulary silently fell back to the built-in patterns.

This guard BUILDS a wheel rather than reading pyproject.toml, because the
question is not what the config says but what setuptools produces
(`include-package-data`, the packages.find include list and the package-data
patterns interact, and only the artifact settles it). It builds the way the
publish jobs do (`python -m build`): the sdist first, then the wheel FROM that
sdist, so a file the sdist drops is missing from the wheel too.

The web interface is a release asset of the same kind: the release stages the
static export into `vaf/web_ui` (scripts/stage_web_ui.py) before it builds, and
an installed VAF serves it from there (vaf/harness/ui_bundle.py). It is
gitignored, so a build without staging carries none.
"""
import functools
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import zipfile

import pytest
from ui_bundle_fixture import make_bundle

# (import path in the package, glob in the repo, minimum count)
RUNTIME_ASSETS = (
    ("core/vocab/data", "vaf/core/vocab/data/*.json", 25),
    ("tools/coder_templates", "vaf/tools/coder_templates/**/*", 10),
    ("whare_wananga/knowledge", "vaf/whare_wananga/knowledge/*.json", 20),
    ("media", "vaf/media/**/*", 5),
    # Skills that ship with the product; discovery reads them from the package.
    ("skills/builtin", "vaf/skills/builtin/**/*", 1),
    # The sandbox environments' Dockerfile, piped to `docker build -`.
    ("assets/sandbox", "vaf/assets/sandbox/*", 1),
    # The common passwords a new password may not be (vaf/auth/user_admin.py): without it
    # every new password would be checked for its length only.
    ("auth/data", "vaf/auth/data/*.txt", 1),
)

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _pristine_copy(dest: pathlib.Path) -> pathlib.Path:
    """The tracked tree AS IT IS ON DISK, copied to a clean directory.

    Building in the repo would reuse its `build/lib*` directory, and setuptools
    keeps previously copied data files there - measured: with the vocab pattern
    deleted from pyproject.toml the wheel still contained the vocabulary, so the
    mutation ran green and the guard proved nothing. It also keeps the test from
    writing build artifacts into someone's working tree.
    """
    import shutil
    files = subprocess.run(["git", "ls-files"], cwd=str(_ROOT),
                           capture_output=True, text=True, timeout=120).stdout.split()
    dest.mkdir(parents=True, exist_ok=True)
    for rel in files:
        src = _ROOT / rel
        if not src.is_file():
            continue
        tgt = dest / rel
        tgt.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, tgt)
    return dest


_STAGE = _ROOT / "scripts" / "stage_web_ui.py"
_WEB_UI = "vaf/web_ui/"


def _fixture_web(base: pathlib.Path) -> pathlib.Path:
    """A web/ folder in the shape the release stages from: the fixture export in out/ (without
    its dot file, which the stage script refuses), a lockfile with one production and one dev
    package, and both installed."""
    web = base / "web"
    out = make_bundle(web / "out")
    (out / ".env").unlink()
    lock = {"name": "vaf-web", "lockfileVersion": 3, "packages": {
        "": {"name": "vaf-web"},
        "node_modules/alpha": {"version": "1.2.3", "license": "MIT"},
        "node_modules/beta": {"version": "4.5.6", "license": "ISC", "dev": True},
    }}
    (web / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    for name in ("alpha", "beta"):
        (web / "node_modules" / name).mkdir(parents=True)
        (web / "node_modules" / name / "LICENSE").write_text(f"{name} licence text\n",
                                                             encoding="utf-8")
    return web


# The build tools, each by the import its first real step makes. Measured under
# scripts/hostile_env.py: the old-tarfile axis breaks setuptools' own import (its vendored
# jaraco.context reads tarfile.data_filter), the foreign-OS axis breaks pip's truststore, which
# `pip wheel` and `pip install` load; the bare `pip --version` imports neither and passes.
_TOOLS = (
    ("setuptools", "import setuptools.build_meta"),
    ("pip", "import importlib.util, pip._internal.cli.main\n"
            "if importlib.util.find_spec('pip._vendor.truststore'):\n"
            "    import pip._vendor.truststore"),
)


@functools.lru_cache(maxsize=None)
def _tools_missing() -> str:
    """Why the build tools cannot run here, or "" when they can."""
    for name, code in _TOOLS:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           timeout=300)
        if r.returncode != 0:
            return f"{name} cannot be imported here: {(r.stderr or r.stdout)[-300:]}"
    return ""


def _require_tools() -> None:
    """Skip only where the tools themselves do not run. Once they do, a failed build or
    install is a defect of what is being built, and the test fails on it."""
    missing = _tools_missing()
    if missing:
        pytest.skip(missing)


def _build_dist(tree: pathlib.Path, dest: pathlib.Path):
    """(wheel, sdist) of ``tree``, built as ``python -m build`` builds them: the sdist, then
    the wheel from the unpacked sdist."""
    _require_tools()
    dest.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        [sys.executable, "-c",
         "import sys, setuptools.build_meta as b; print(b.build_sdist(sys.argv[1]))", str(dest)],
        cwd=str(tree), capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        pytest.fail(f"the sdist build failed: {(r.stderr or r.stdout)[-3000:]}")
    sdist = dest / r.stdout.strip().splitlines()[-1]
    unpacked = dest.parent / "unpacked"
    with tarfile.open(sdist, "r:gz") as archive:
        # The data filter where this Python has it (3.10.12 and later): the archive is our
        # own, but extracting without one is deprecated.
        if hasattr(tarfile, "data_filter"):
            archive.extractall(unpacked, filter="data")
        else:
            archive.extractall(unpacked)
    (source,) = list(unpacked.iterdir())
    r = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", str(source), "--no-deps",
         "--no-build-isolation", "--no-cache-dir", "-w", str(dest)],
        cwd=str(dest.parent), capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        pytest.fail(f"the wheel build from the sdist failed: {(r.stderr or r.stdout)[-3000:]}")
    wheels = list(dest.glob("*.whl"))
    assert len(wheels) == 1, f"the wheel build produced {wheels}"
    return wheels[0], sdist


@pytest.fixture(scope="module")
def staged_dist(tmp_path_factory):
    """The tracked tree with a web interface staged by the release's script, built."""
    base = tmp_path_factory.mktemp("staged")
    tree = _pristine_copy(base / "src")
    web = _fixture_web(base)
    target = tree / "vaf" / "web_ui"
    r = subprocess.run([sys.executable, str(_STAGE), "--source", str(web / "out"),
                        "--web", str(web), "--target", str(target)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    staged = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
    wheel, sdist = _build_dist(tree, base / "dist")
    return {"wheel": wheel, "sdist": sdist, "staged": staged, "target": target}


@pytest.fixture(scope="module")
def plain_dist(tmp_path_factory):
    """The tracked tree as it is, built: what `pip install .` from a checkout gets."""
    base = tmp_path_factory.mktemp("plain")
    tree = _pristine_copy(base / "src")
    wheel, sdist = _build_dist(tree, base / "dist")
    return {"wheel": wheel, "sdist": sdist}


def _wheel_names(wheel: pathlib.Path) -> list:
    with zipfile.ZipFile(wheel) as z:
        return z.namelist()


def _sdist_names(sdist: pathlib.Path) -> list:
    with tarfile.open(sdist, "r:gz") as t:
        return [m.name for m in t.getmembers() if m.isfile()]


@pytest.mark.parametrize("which", ["staged_dist", "plain_dist"])
def test_the_built_wheel_carries_every_runtime_asset(which, request):
    """MUTATION: drop one pattern from [tool.setuptools.package-data] and that
    subsystem's case goes red - which is exactly the state 0.1.0a21 shipped in."""
    names = _wheel_names(request.getfixturevalue(which)["wheel"])

    for pkg_dir, repo_glob, minimum in RUNTIME_ASSETS:
        in_repo = [p for p in _ROOT.glob(repo_glob) if p.is_file()]
        in_wheel = [n for n in names if f"vaf/{pkg_dir}/" in n]
        assert len(in_repo) >= minimum, (
            f"{repo_glob} has shrunk to {len(in_repo)} files; re-check this guard "
            f"rather than lowering it silently")
        assert len(in_wheel) >= minimum, (
            f"an installed VAF would be missing {pkg_dir}: {len(in_wheel)} of "
            f"{len(in_repo)} files made it into the wheel")

    # The two lexicons this guard was written for, by name.
    assert any("vocab/data/confirm_yes.json" in n for n in names)
    assert any("vocab/data/capability_denial.json" in n for n in names)
    # The llama.cpp pin: without it an installed VAF may download nothing (backend.py).
    assert any(n.endswith("vaf/core/llama_server_pin.json") for n in names)
    # The speech pin: without it Piper, every host voice and the speaker and turn-end
    # models refuse to download (speech_pin.py).
    assert any(n.endswith("vaf/core/speech_assets_pin.json") for n in names)
    # The hash-locked vLLM tree: without it the vLLM install refuses (vllm_server.py).
    assert any(n.endswith("vaf/core/vllm_requirements.lock") for n in names)
    assert any(n.endswith("vaf/core/vllm_requirements_rocm.lock") for n in names)
    assert any(n.endswith("vaf/auth/data/common_passwords.txt") for n in names)
    # And the shipped A2A skill: an installed VAF that lost it would route "work
    # with another agent" straight past the feature that exists for it.
    assert any("skills/builtin/a2a_rooms/SKILL.md" in n for n in names)


def test_the_staged_web_interface_is_in_the_sdist_and_the_wheel(staged_dist):
    """Every staged file, the notices included, lands under vaf/web_ui/ in both, and the
    release's own check agrees. MUTATION: drop "web_ui/**/*" from package-data (0 entries,
    measured) - red."""
    staged = staged_dist["staged"]
    assert {"index.html", "login.html", "THIRD_PARTY_NOTICES.txt",
            "_next/static/chunks/main.js"} <= staged
    in_wheel = {n[len(_WEB_UI):] for n in _wheel_names(staged_dist["wheel"])
                if n.startswith(_WEB_UI)}
    assert in_wheel == staged
    prefix = staged_dist["sdist"].name[:-len(".tar.gz")] + "/" + _WEB_UI
    in_sdist = {n[len(prefix):] for n in _sdist_names(staged_dist["sdist"])
                if n.startswith(prefix)}
    assert in_sdist == staged
    r = subprocess.run([sys.executable, str(_STAGE), "--check-dist",
                        str(staged_dist["wheel"].parent), "--target", str(staged_dist["target"])],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def test_a_build_without_staging_carries_no_web_interface(plain_dist):
    """A checkout's own wheel (`pip install .`) has no vaf/web_ui: the folder is gitignored and
    only the release stages it, so no developer build ships a stale interface."""
    assert not [n for n in _wheel_names(plain_dist["wheel"]) if "vaf/web_ui/" in n]
    assert not [n for n in _sdist_names(plain_dist["sdist"]) if "/vaf/web_ui/" in n]


def _scratch_env(base: pathlib.Path) -> dict:
    """The whole environment (Windows needs it) with a scratch home, and without PYTHONPATH,
    so the probe imports the installed copy and nothing else."""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    home = base / "home"
    home.mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_DATA_HOME=str(base / "data"),
               XDG_CONFIG_HOME=str(base / "config"), XDG_CACHE_HOME=str(base / "cache"),
               LOCALAPPDATA=str(base / "data"), APPDATA=str(base / "config"),
               VAF_NO_LOCAL_INFERENCE="1",
               PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    return env


_PROBE = r"""
import json, sys
from pathlib import Path
target = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(target))
import vaf
from vaf.harness import ui_bundle
bundle = ui_bundle.current_bundle()
found = ui_bundle.resolve(bundle.root, "/login")
print(json.dumps({
    "vaf": str(Path(vaf.__file__).resolve()),
    "own": str(ui_bundle.own_bundle_dir()),
    "packaged": ui_bundle.is_packaged_install(),
    "built": ui_bundle.is_built(bundle.root),
    "source": bundle.source,
    "started": ui_bundle.start_build_if_missing(),
    "state": ui_bundle.build_state()["state"],
    "login": str(found.path) if found.kind == "file" else found.kind,
}))
# The same package without its interface (a wheel built from a checkout): still no build,
# there is no web/ to build from.
(bundle.root / "index.html").rename(bundle.root / "index.moved")
print(json.dumps({"started": ui_bundle.start_build_if_missing(),
                  "state": ui_bundle.build_state()["state"]}))
"""


def test_installed_wheel_serves_the_packaged_bundle(staged_dist, tmp_path):
    """The staged wheel, installed into a folder of its own, serves its vaf/web_ui and never
    starts a build: a pip install has no web/ and no npm. MUTATIONS: own_bundle_dir back to
    web/out only; start_build_if_missing without its packaged guard - red."""
    target = tmp_path / "site"
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--no-cache-dir",
                        "--target", str(target), str(staged_dist["wheel"])],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, f"pip install --target failed: {(r.stderr or r.stdout)[-3000:]}"
    r = subprocess.run([sys.executable, "-c", _PROBE, str(target)], capture_output=True,
                       text=True, timeout=300, env=_scratch_env(tmp_path), cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    seen, unbuilt = (json.loads(line) for line in r.stdout.strip().splitlines()[-2:])
    root = (target / "vaf" / "web_ui").resolve()
    assert pathlib.Path(seen["vaf"]).is_relative_to(target.resolve()), seen
    assert pathlib.Path(seen["own"]).resolve() == root, seen
    assert seen["packaged"] is True and seen["built"] is True and seen["source"] == "own"
    assert seen["started"] is False and seen["state"] == "idle", seen
    assert pathlib.Path(seen["login"]).resolve() == root / "login.html", seen
    assert unbuilt == {"started": False, "state": "idle"}, unbuilt


def test_the_wheels_package_folder_starts_vaf(plain_dist, tmp_path):
    """VAF starts itself through its package folder (vaf/core/python_start.py), also when it
    came as a wheel, with nothing else saying where `vaf` is and a stand-in module beside it.
    MUTATION: leave vaf/__main__.py out of the wheel - red."""
    target, folder = tmp_path / "site", tmp_path / "a project"
    with zipfile.ZipFile(plain_dist["wheel"]) as wheel:
        wheel.extractall(target)
    folder.mkdir()
    (folder / "typer.py").write_text("raise SystemExit('ran from the folder')\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(target / "vaf"), "--version"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=300,
                       env=_scratch_env(tmp_path), cwd=str(folder))
    assert r.returncode == 0 and "Version: " in r.stdout, (r.stdout + r.stderr)[-2000:]
