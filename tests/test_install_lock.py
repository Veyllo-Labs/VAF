# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""scripts/install_lock.py, the one place that installs VAF's Python packages, and its callers.

The runs here are real ones of pip, in a throwaway venv and against a package index in a folder
that the tests write themselves (tiny wheels, and the venv's own pip packed as one). Nothing
reaches the network: the only index pip is told about is that folder. install.sh, install.ps1 and
the setup scripts are never run; their blocks are, or their commands are read."""
import ast
import base64
import hashlib
import importlib.util
import io
import os
import random
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import pytest
from command_cost import best_cpu_time
from packaging.utils import canonicalize_name
from test_python_ci_lock import _checker, _install_args, _shell_commands

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install_lock.py"
SH = (ROOT / "install.sh").read_text(encoding="utf-8")
PS1 = (ROOT / "install.ps1").read_text(encoding="utf-8")


def _module():
    spec = importlib.util.spec_from_file_location("install_lock", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------------------------
# A package index in a folder


def _write_wheel(folder: Path, name: str, version: str, files: dict, metadata: str | None = None,
                 tag: str = "py3-none-any") -> Path:
    info = f"{name.replace('-', '_')}-{version}.dist-info"
    files = {**files,
             f"{info}/METADATA": metadata or f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
             f"{info}/WHEEL": f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: {tag}\n"}
    record = []
    path = folder / f"{name.replace('-', '_')}-{version}-{tag}.whl"
    with zipfile.ZipFile(path, "w") as zf:
        for rel, data in files.items():
            data = data.encode("utf-8") if isinstance(data, str) else data
            zf.writestr(rel, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            record.append(f"{rel},sha256={digest},{len(data)}")
        zf.writestr(f"{info}/RECORD", "\n".join([*record, f"{info}/RECORD,,"]) + "\n")
    return path


class World:
    """A venv, an index folder and a VAF folder with locks, all below one temporary folder."""

    def __init__(self, base: Path):
        self.base = base
        self.index = base / "simple"
        self.root = base / "vaf root"  # a space, as in "Program Files"
        self.hashes: dict = {}
        subprocess.run([sys.executable, "-m", "venv", str(base / "venv")], check=True,
                       capture_output=True, timeout=300)
        scripts = base / "venv" / ("Scripts" if os.name == "nt" else "bin")
        self.python = scripts / ("python.exe" if os.name == "nt" else "python")
        self.site = Path(self.run_python("import sysconfig; print(sysconfig.get_path('purelib'))"))
        self.pip_version = self.run_python("import pip; print(pip.__version__)")
        self.pip_files = {p.relative_to(self.site).as_posix(): p.read_bytes()
                          for p in (self.site / "pip").rglob("*") if p.is_file() and p.suffix != ".pyc"}
        self.publish("pip", self.pip_version, self.pip_files)
        self.publish("setuptools", "99.0", {"setuptools/__init__.py": "MARK = 'locked'\n"})
        for version in ("0.9", "1.0"):
            self.publish("alpha-pkg", version, {"alpha_pkg.py": f"VERSION = '{version}'\n"})
        self.publish("qt-window", "0.9", {"qt_window.py": ""})
        # Only another system has a file of this one.
        self.publish("foreign-window", "1.0", {"foreign_window.py": ""}, tag="py3-none-solaris_5_11_sparc")
        self.publish("added-by-hand", "1.0", {}, metadata="Metadata-Version: 2.1\nName: added-by-hand\n"
                                                          "Version: 1.0\nRequires-Dist: alpha-pkg<1.0\n")
        # The tray icon's: a build tool started by name, and two releases without a wheel.
        self.publish("tray-tool", "1.0", {"tray_tool.py": "def main(): pass\n", "tray_tool-1.0.dist-info/entry_points.txt":
                                          "[console_scripts]\ntray-tool = tray_tool:main\n"})
        self.publish_source("pycairo", "cairo_demo", "assert shutil.which('tray-tool'), 'no tray-tool'")
        self.publish_source("pygobject", "gi_demo", "import cairo_demo")
        self.root.mkdir()
        (self.root / ".github" / "requirements").mkdir(parents=True)
        self.lock(".github/requirements/pip.lock", ("pip", self.pip_version))
        # A build backend of its own, so that the editable step needs no real setuptools.
        (self.root / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "backend"\nbackend-path = ["."]\n'
            '[project]\nname = "vaf-demo"\nversion = "1.0"\n', encoding="utf-8")
        (self.root / "backend.py").write_text(
            "import pathlib, zipfile, setuptools\n"
            "def get_requires_for_build_editable(config_settings=None): return []\n"
            "def build_editable(folder, config_settings=None, metadata_directory=None):\n"
            "    info = 'vaf_demo-1.0.dist-info'\n"
            "    name = 'vaf_demo-1.0-py3-none-any.whl'\n"
            "    with zipfile.ZipFile(pathlib.Path(folder) / name, 'w') as z:\n"
            "        z.writestr('vaf_demo_backend.py', 'BUILT_WITH = ' + repr(setuptools.MARK))\n"
            "        z.writestr(info + '/METADATA', 'Metadata-Version: 2.1\\nName: vaf-demo\\nVersion: 1.0\\n'\n"
            "                   'Requires-Dist: not-in-the-lock\\n')\n"
            "        z.writestr(info + '/WHEEL', 'Wheel-Version: 1.0\\nGenerator: t\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n')\n"
            "        z.writestr(info + '/RECORD', '')\n"
            "    return name\n", encoding="utf-8")

    def run_python(self, code: str) -> str:
        return subprocess.run([str(self.python), "-I", "-c", code], check=True, capture_output=True,
                              text=True, timeout=120).stdout.strip()

    def publish(self, name: str, version: str, files: dict, **how) -> None:
        folder = self.index / name
        folder.mkdir(parents=True, exist_ok=True)
        wheel = _write_wheel(folder, name, version, files, **how)
        self.hashes[name, version] = hashlib.sha256(wheel.read_bytes()).hexdigest()
        links = "".join(f'<a href="{p.name}">{p.name}</a>\n' for p in sorted(folder.glob("*-*")))
        (folder / "index.html").write_text(f"<!DOCTYPE html><html><body>{links}</body></html>", encoding="utf-8")

    def publish_source(self, name: str, module: str, needs: str) -> None:
        """A release with only an sdist, whose build runs ``needs`` first."""
        base, info = f"{name}-1.0", f"{name}-1.0.dist-info"
        files = {
            "PKG-INFO": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n",
            "pyproject.toml": '[build-system]\nrequires = ["not-in-the-lock"]\nbuild-backend = "backend"\n'
                              'backend-path = ["."]\n',
            "backend.py": f"import pathlib, shutil, zipfile\n{needs}\n"
                          "def build_wheel(folder, config_settings=None, metadata_directory=None):\n"
                          f"    with zipfile.ZipFile(pathlib.Path(folder) / '{name}-1.0-py3-none-any.whl', 'w') as z:\n"
                          f"        z.writestr('{module}.py', '')\n"
                          f"        z.writestr('{info}/METADATA', 'Metadata-Version: 2.1\\nName: {name}\\nVersion: 1.0\\n')\n"
                          f"        z.writestr('{info}/WHEEL', 'Wheel-Version: 1.0\\nGenerator: t\\n'\n"
                          "                   'Root-Is-Purelib: true\\nTag: py3-none-any\\n')\n"
                          f"        z.writestr('{info}/RECORD', '')\n"
                          f"    return '{name}-1.0-py3-none-any.whl'\n"}
        folder = self.index / name
        folder.mkdir(parents=True)
        with tarfile.open(folder / f"{base}.tar.gz", "w:gz") as tar:
            for rel, text in files.items():
                member = tarfile.TarInfo(f"{base}/{rel}")
                member.size = len(text.encode())
                tar.addfile(member, io.BytesIO(text.encode()))
        self.hashes[name, "1.0"] = hashlib.sha256((folder / f"{base}.tar.gz").read_bytes()).hexdigest()
        (folder / "index.html").write_text(f'<!DOCTYPE html><html><body><a href="{base}.tar.gz">{base}.tar.gz</a>'
                                           "</body></html>", encoding="utf-8")

    def lock(self, name: str, *pins, wrong=()) -> None:
        """Write a lock of (package, version) pins; a package in ``wrong`` gets a foreign hash."""
        lines = ["# a lock"]
        for package, version in pins:
            digest = self.hashes.get((package, version), "a" * 64)
            lines += [f"{package}=={version} \\", f"    --hash=sha256:{'0' * 64 if package in wrong else digest}"]
        (self.root / name).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def locks(self, *desktop_only, wrong=(), shared=(("alpha-pkg", "1.0"),)) -> None:
        shared = [*shared, ("setuptools", "99.0")]
        self.lock("requirements-headless.lock", *shared, wrong=wrong)
        self.lock("requirements.lock", *desktop_only, *shared, wrong=wrong)

    def install(self, *options, index=None, cwd=None, **settings) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIP_") and k != "PYTHONPATH"}
        env.update({"PIP_CONFIG_FILE": os.devnull, "PIP_INDEX_URL": index or self.index.as_uri(), **settings})
        return subprocess.run([str(self.python), "-I", str(SCRIPT), "--root", str(self.root), *options],
                              capture_output=True, text=True, timeout=600, env=env, cwd=cwd or self.base,
                              stdin=subprocess.DEVNULL)

    def installed(self) -> dict:
        return ast.literal_eval(self.run_python(
            "import importlib.metadata as m; print({d.metadata['Name']: d.version for d in m.distributions()})"))


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return World(tmp_path_factory.mktemp("install-lock"))


@pytest.fixture
def clean(world):
    """The venv as it was made, with pip and nothing the tests install."""
    gone = [n for n in ("alpha-pkg", "qt-window", "vaf-demo", "added-by-hand", "tray-tool", "pycairo",
                        "pygobject") if n in world.installed()]
    if gone:
        subprocess.run([str(world.python), "-I", "-m", "pip", "uninstall", "-y", *gone], check=True,
                       capture_output=True, timeout=120)
    return world


def _last(done) -> str:
    return done.stdout.strip().splitlines()[-1]


# ---------------------------------------------------------------------------------------------
# What a run does


def test_the_locked_packages_and_the_project_are_installed(clean):
    """The project's metadata asks for a package no lock names: --no-deps never looks for it, and
    its backend finds the locked setuptools. MUTATION: drop --no-deps or --no-build-isolation from
    the project step - red."""
    clean.locks()
    done = clean.install()
    assert done.returncode == 0, done.stdout + done.stderr
    have = clean.installed()
    assert (have["alpha-pkg"], have["vaf-demo"], have["setuptools"]) == ("1.0", "1.0", "99.0")
    assert clean.run_python("import vaf_demo_backend as b; print(b.BUILT_WITH)") == "locked"
    assert _last(done) == "The packages of this VAF version are installed."


def test_no_project_leaves_vaf_itself_out(clean):
    clean.locks()
    assert clean.install("--no-project").returncode == 0
    assert "vaf-demo" not in clean.installed() and "alpha-pkg" in clean.installed()


@pytest.mark.parametrize("options", [(), ("--check",)])
def test_a_file_with_another_checksum_is_never_installed(clean, options):
    """Exit 3 with the sentence as the last line, once: no second try without hashes. MUTATION:
    drop --require-hashes; map a failed pip to exit 0; answer 1 for the mismatch - red."""
    clean.locks(wrong=("alpha-pkg",))
    done = clean.install(*options)
    assert done.returncode == 3, done.stdout + done.stderr
    assert "alpha-pkg" not in clean.installed() and "vaf-demo" not in clean.installed()
    assert _last(done) == _module().SENTENCES[3]
    # Of pip's own words the package and both sums, once: nobody is told of tampering or to
    # update a hash. MUTATION: show the heading - red.
    assert "alpha-pkg==1.0" in done.stdout, done.stdout
    assert done.stdout.count("Expected sha256 " + "0" * 64) == 1
    assert clean.hashes["alpha-pkg", "1.0"] in done.stdout
    assert not re.search("tamper|update the hashes|DO NOT MATCH", done.stdout), done.stdout


@pytest.mark.parametrize("pin", [("alpha-pkg", "3.0"), ("foreign-window", "1.0")])
def test_a_package_without_a_file_for_this_system(clean, pin):
    """The index has other versions of it, or files for another system only (pip then knows no
    version at all): exit 4, by name, with what to try. MUTATION: answer 5 whenever pip finds no
    distribution, or no version - red."""
    clean.locks(shared=(pin,))
    done = clean.install("--set", "headless")
    assert done.returncode == 4, done.stdout + done.stderr
    assert _last(done).startswith(f"{pin[0]} was not found in the version VAF needs")
    assert "without a package mirror" in _last(done) and _module().REPORT_URL in _last(done)
    assert not {"alpha-pkg", "vaf-demo"} & set(clean.installed())


def test_an_index_that_does_not_answer(clean):
    """A port of this machine that nobody listens on. MUTATION: answer 4 whenever pip finds no
    distribution - red."""
    clean.locks()
    with socket.socket() as taken:  # bound and not listening: every connection is refused
        taken.bind(("127.0.0.1", 0))
        done = clean.install(index=f"http://127.0.0.1:{taken.getsockname()[1]}/simple", PIP_RETRIES="1",
                             PIP_TIMEOUT="5")
    assert done.returncode == 5, done.stdout + done.stderr
    assert _last(done) == _module().SENTENCES[5]


def test_an_installed_locked_version_is_kept_and_force_replaces_it(clean):
    """MUTATION: swap the default, or drop --force-reinstall - red."""
    clean.locks()
    assert clean.install().returncode == 0
    module = clean.site / "alpha_pkg.py"
    module.write_text("VERSION = 'by hand'\n", encoding="utf-8")
    assert clean.install().returncode == 0
    assert "by hand" in module.read_text(encoding="utf-8")
    assert clean.install("--force").returncode == 0
    assert "1.0" in module.read_text(encoding="utf-8")


def test_another_version_is_replaced_by_the_locked_one(clean):
    clean.locks(shared=(("alpha-pkg", "0.9"),))
    assert clean.install().returncode == 0 and clean.installed()["alpha-pkg"] == "0.9"
    clean.locks()
    assert clean.install().returncode == 0 and clean.installed()["alpha-pkg"] == "1.0"


def test_check_changes_nothing(clean):
    """Every file in the venv and in the VAF folder stays as it is. MUTATION: drop --dry-run, or
    install the tools without --target - red."""
    clean.locks()

    def state():
        return {p: (p.stat().st_mtime_ns, p.stat().st_size) for base in (clean.site, clean.root)
                for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts}

    before = state()
    done = clean.install("--check", "--cache-dir", str(clean.base / "cache"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert state() == before
    assert _last(done).startswith("Every package that is not installed yet is available and matches")
    assert _last(done).endswith("Nothing was changed.")


def test_check_says_what_it_did_not_look_at(clean):
    """An installed package at its locked version is not loaded again, so its checksum is not
    compared, and the last line says that; --force compares every one. MUTATION: one sentence for
    both; drop --force-reinstall from the check - red."""
    clean.locks()
    assert clean.install().returncode == 0
    clean.locks(wrong=("alpha-pkg",))
    done = clean.install("--check")
    assert done.returncode == 0 and "Installed ones were not checked again." in _last(done), done.stdout
    assert clean.install("--check", "--force").returncode == 3
    clean.locks()
    done = clean.install("--check", "--force")
    assert _last(done) == "Every package is available and matches its checksum. Nothing was changed."
    # An update loads what changed, not the half gigabyte of a new installation.
    assert "only what changed" in done.stdout and "new installation" not in done.stdout


@pytest.mark.parametrize("missing", [("qt-window", "2.0"), ("foreign-window", "1.0")])
@pytest.mark.parametrize("options", [(), ("--check",)])
def test_a_system_without_the_desktop_packages_gets_the_server_set(clean, options, missing):
    """The package is only in the desktop lock and has no file here: another version has one, or
    only another system. The last line says what is missing and which package decided that.
    MUTATION: drop the second run; drop its sentence; take "no versions" for a missing
    connection - red."""
    clean.locks(missing)
    done = clean.install(*options)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "VAF opens in the browser" in _last(done) and missing[0] in _last(done)
    assert ("alpha-pkg" in clean.installed()) is (not options)
    assert missing[0] not in clean.installed()


@pytest.mark.parametrize("modules, says", [
    (("webview", "qtpy", "PySide6"), "keep the versions that are installed"),
    (("webview", "qtpy"), "VAF opens in the browser")])
@pytest.mark.parametrize("options", [(), ("--check",)])
def test_an_older_window_that_stays_is_not_called_missing(clean, options, modules, says):
    """The server's set removes nothing: a window an earlier version installed still opens. With a
    part of it missing there is none. MUTATION: say it by the set alone; ask for one of the three
    modules only - red."""
    clean.locks(("qt-window", "2.0"))
    stay = [clean.site / f"{name}.py" for name in modules]
    try:
        for path in stay:
            path.write_text("", encoding="utf-8")
        done = clean.install(*options)
    finally:
        for path in stay:
            path.unlink(missing_ok=True)
    assert done.returncode == 0 and says in _last(done) and "qt-window" in _last(done), done.stdout


_TRAY = (("pycairo", "1.0"), ("pygobject", "1.0"), ("tray-tool", "1.0"))


def test_the_tray_icons_packages_are_built_in_their_order_from_the_lock(clean):
    """The tools, then pycairo, then PyGObject: the first build starts a tool by name, the second
    imports the package before it, and the build tools their sources ask for are not looked up.
    MUTATION: one step for all; swap the two; leave PATH as it is; drop --no-build-isolation - red."""
    clean.lock("requirements-tray.lock", *_TRAY)
    done = clean.install("--set", "tray")
    assert done.returncode == 0, done.stdout + done.stderr
    assert {"pycairo", "pygobject", "tray-tool"} <= set(clean.installed()) and "vaf-demo" not in clean.installed()
    assert _last(done) == "The packages for the tray icon are installed."
    assert clean.install("--set", "tray").returncode == 0


@pytest.mark.parametrize("wrong", ["tray-tool", "pycairo", "pygobject"])
def test_a_tray_package_with_another_checksum_is_not_built(clean, wrong):
    """MUTATION: give the failed build's code for it - red."""
    clean.lock("requirements-tray.lock", *_TRAY, wrong=(wrong,))
    done = clean.install("--set", "tray")
    assert done.returncode == 3 and "did not match the checksum" in _last(done), done.stdout
    assert wrong not in clean.installed()


def test_a_tray_package_without_a_checksum_is_refused(clean):
    """pip checks hashes by itself once a file names one, and each step has a file of its own.
    MUTATION: drop --require-hashes - red."""
    clean.lock("requirements-tray.lock", *_TRAY)
    lock = clean.root / "requirements-tray.lock"
    text = lock.read_text(encoding="utf-8")
    lock.write_text(re.sub(r"(pygobject==1.0) \\\n +--hash=\S+", r"\1", text), encoding="utf-8")
    assert lock.read_text(encoding="utf-8") != text
    assert clean.install("--set", "tray").returncode == 1
    assert "pygobject" not in clean.installed()


def test_a_tray_package_that_does_not_build_says_so(clean):
    """A missing header ends the build. MUTATION: the sentence for all of VAF's packages - red."""
    clean.lock("requirements-tray.lock", *_TRAY[:2])
    done = clean.install("--set", "tray")
    assert done.returncode == 1 and "no tray-tool" in done.stdout, done.stdout
    assert _last(done) == "The packages for the tray icon could not be installed. The lines above say why."
    refused = clean.install("--set", "tray", "--check")
    assert refused.returncode == 2 and "--check does not work" in refused.stderr


@pytest.mark.parametrize("setting", ["dry-run", "target", "prefix", "root"])
@pytest.mark.parametrize("where", ["variable", "file"])
def test_a_pip_setting_that_keeps_the_packages_out_is_no_success(clean, tmp_path, setting, where):
    """pip ends without an error and the packages are elsewhere, or nowhere. Said before the large
    download. MUTATION: drop the look at what is installed after setuptools - red."""
    clean.locks()
    subprocess.run([str(clean.python), "-I", "-m", "pip", "uninstall", "-y", "setuptools"], check=True,
                   capture_output=True, timeout=120)
    value = "1" if setting == "dry-run" else str(tmp_path / "elsewhere")
    if where == "variable":
        settings = {"PIP_" + setting.upper().replace("-", "_"): value}
    else:
        (tmp_path / "pip.conf").write_text(f"[install]\n{setting} = {value}\n", encoding="utf-8")
        settings = {"PIP_CONFIG_FILE": str(tmp_path / "pip.conf")}
    done = clean.install(**settings)
    assert done.returncode == 1 and "is not in this Python" in _last(done), done.stdout + done.stderr
    assert not {"alpha-pkg", "vaf-demo"} & set(clean.installed())
    assert "Downloading, checking" not in done.stdout


def test_a_check_whose_tools_do_not_arrive_says_why(clean):
    """MUTATION: start the locked pip without looking whether it is there - red."""
    clean.locks()
    done = clean.install("--check", PIP_DRY_RUN="1")
    assert done.returncode == 1 and "is not in this Python" in _last(done), done.stdout + done.stderr


def test_the_whole_lock_has_to_be_there_at_the_end(clean, tmp_path):
    """setuptools is in place already, the packages go elsewhere. MUTATION: look at setuptools
    only - red."""
    clean.locks()
    assert clean.install().returncode == 0
    clean.locks(shared=(("alpha-pkg", "0.9"),))
    done = clean.install(PIP_TARGET=str(tmp_path / "elsewhere"))
    assert done.returncode == 1 and "version of alpha-pkg is not in this Python" in _last(done), done.stdout


def test_packages_added_by_hand_that_do_not_fit_are_named(clean):
    """The locked version is installed all the same, and pip's line about it is shown. MUTATION:
    show pip's lines on a failure only - red."""
    clean.locks(shared=(("alpha-pkg", "0.9"),))
    assert clean.install().returncode == 0
    subprocess.run([str(clean.python), "-I", "-m", "pip", "install", "--no-index", "--no-deps",
                    str(next((clean.index / "added-by-hand").glob("*.whl")))], check=True,
                   capture_output=True, timeout=120)
    clean.locks()
    done = clean.install()
    assert done.returncode == 0 and clean.installed()["alpha-pkg"] == "1.0", done.stdout
    assert "added-by-hand 1.0 requires alpha-pkg<1.0, but you have alpha-pkg 1.0" in done.stdout
    assert _last(done) == "The packages of this VAF version are installed."


def test_a_pip_in_the_current_folder_is_not_started(clean, tmp_path):
    """MUTATION: start pip without -I - red."""
    (tmp_path / "pip").mkdir()
    (tmp_path / "pip" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pip" / "__main__.py").write_text("raise SystemExit('the planted pip ran')\n", encoding="utf-8")
    clean.locks()
    done = clean.install(cwd=tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_missing_shared_package_is_not_excused_as_a_desktop_one(clean):
    """MUTATION: fall back whenever a file is missing - red (the sentence names the package the
    second run stopped at, after a line about the desktop)."""
    clean.locks(("qt-window", "0.9"), shared=(("alpha-pkg", "3.0"),))
    done = clean.install()
    assert done.returncode == 4 and "without the desktop window" not in done.stdout, done.stdout


def test_a_mismatch_in_a_desktop_package_is_no_reason_for_the_server_set(clean):
    clean.locks(("qt-window", "0.9"), wrong=("qt-window",))
    done = clean.install()
    assert done.returncode == 3 and "alpha-pkg" not in clean.installed(), done.stdout


def test_a_folder_without_locks_says_so(clean, tmp_path):
    done = clean.install("--root", str(tmp_path))
    assert done.returncode == 1 and "pip.lock is missing" in _last(done), done.stdout


# ---------------------------------------------------------------------------------------------
# The steps, with pip replaced


def _steps(monkeypatch, tmp_path, *options, codes=(), checks=None):
    module = _module()
    monkeypatch.setattr(module, "not_installed", lambda lock: None)
    calls = []
    checks = [] if checks is None else checks
    codes = iter(codes)

    def run_pip(args, pip, env=None, check=False):
        calls.append((pip, args, env))
        checks.append(check)
        if "--target" in args:
            (Path(args[args.index("--target") + 1]) / "pip").mkdir(parents=True)
        out = module.PipOutput()
        out.status = next(codes, 0)
        return out

    monkeypatch.setattr(module, "run_pip", run_pip)
    monkeypatch.setattr(module.importlib.util, "find_spec", lambda name: object())
    code = module.main([*options, "--root", str(ROOT)])
    return code, calls


def test_the_steps_their_order_and_their_flags(monkeypatch, tmp_path):
    """pip by hash, the locked setuptools by hash, the lock by hash without build isolation and
    without pip's cache, then the project. MUTATION: drop --no-build-isolation, --no-cache-dir or
    --require-hashes; swap two steps - red."""
    code, calls = _steps(monkeypatch, tmp_path)
    assert code == 0
    files = [args[args.index("-r") + 1] if "-r" in args else args[args.index("-e") + 1] for _, args, _ in calls]
    assert [Path(f).name for f in files] == ["pip.lock", "setuptools.txt", "requirements.lock", ROOT.name]
    for _, args, _ in calls[:3]:
        assert "--require-hashes" in args and "--no-cache-dir" in args and "--force-reinstall" not in args
    assert "--no-deps" in calls[1][1] and "--no-build-isolation" in calls[2][1] and "--no-deps" not in calls[2][1]
    assert {"--no-deps", "--no-build-isolation"} <= set(calls[3][1])
    assert all(pip == ["-m", "pip"] and env is None for pip, _, env in calls)

    _, forced = _steps(monkeypatch, tmp_path, "--force", "--no-project", "--set", "headless")
    assert len(forced) == 3 and all("--force-reinstall" in args for _, args, _ in forced)
    assert forced[2][1][-1].endswith("requirements-headless.lock")


def test_the_project_can_lie_beside_the_locks(monkeypatch, tmp_path):
    """`vaf update` keeps the checked locks in a folder of its own and installs the checkout.
    MUTATION: install --root - red."""
    code, calls = _steps(monkeypatch, tmp_path, "--project", str(tmp_path))
    assert code == 0 and calls[2][1][-1] == str(ROOT / "requirements.lock")
    assert calls[3][1][-2:] == ["-e", str(tmp_path.resolve())]


def test_check_uses_the_locked_tools_and_the_given_cache(monkeypatch, tmp_path):
    """MUTATION: check with the venv's own pip; keep --no-cache-dir beside --cache-dir; leave the
    word that it is a check out of one of the two steps - red."""
    checks = []
    code, calls = _steps(monkeypatch, tmp_path, "--check", "--cache-dir", str(tmp_path / "c"), checks=checks)
    assert code == 0 and len(calls) == 2 and checks == [True, True]
    (_, tools, _), (pip, lock, env) = calls
    target = tools[tools.index("--target") + 1]
    assert pip == [str(Path(target) / "pip")] and env["PYTHONPATH"] == target
    assert "--dry-run" in lock and "--dry-run" not in tools
    for args in (tools, lock):
        assert args[args.index("--cache-dir") + 1] == str((tmp_path / "c").resolve())
        assert "--no-cache-dir" not in args and "--require-hashes" in args


@pytest.mark.parametrize("failing", [0, 1, 2, 3])
def test_a_failed_step_ends_the_run(monkeypatch, tmp_path, failing):
    """MUTATION: go on after a failed pip or setuptools step - red."""
    code, calls = _steps(monkeypatch, tmp_path, codes=[0] * failing + [3])
    assert code == 3 and len(calls) == failing + 1


def test_a_python_without_pip_is_named(monkeypatch, capsys):
    module = _module()
    monkeypatch.setattr(module.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(module, "run_pip", lambda *a, **k: pytest.fail("pip was started"))
    assert module.main(["--root", str(ROOT)]) == 1
    assert "has no pip" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------
# Reading pip's output and the lock

_NOT_FOUND = ["ERROR: Could not find a version that satisfies the requirement pyside6==6.11.1 (from versions: {})",
              "ERROR: No matching distribution found for pyside6==6.11.1"]


def _code(lines, returncode=1):
    out = _module().PipOutput()
    for line in lines:
        out.feed(line)
    return out.code(returncode), out


def test_what_a_failure_means():
    """MUTATION: look at the network lines before the mismatch, or before the disk - red."""
    heading = "ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE."
    retry = "WARNING: Retrying (Retry(total=4, connect=None)) after connection broken by 'NewConnectionError'"
    tls = "Could not fetch URL https://x/simple/pyside6/: There was a problem confirming the ssl certificate"
    known, unknown = ([line.format(v) for line in _NOT_FOUND] for v in ("6.7.0, 6.8.0", "none"))
    disk = "ERROR: Could not install packages due to an OSError: [Errno 28] No space left on device"
    for lines, code in (([heading], 3), ([retry, heading], 3), ([*known, heading], 3), (known, 4),
                        ([retry, *known], 4), (unknown, 4), ([retry, *unknown], 5), ([tls, *unknown], 5), ([retry], 5),
                        ([retry, disk], 1), ([disk], 1), (["error: subprocess-exited-with-error"], 1), ([], 1)):
        assert _code(lines)[0] == code, lines
        assert _code(lines, 0)[0] == 0
    assert _code(known)[1].package == "pyside6"
    assert _code(["ERROR: No matching distribution found for ruamel.yaml>=1"])[1].package == "ruamel.yaml"


def test_a_long_download_shows_what_is_loaded(monkeypatch, capsys):
    """pip's own lines about files of a megabyte and more, and one line for the writing at the
    end, each while pip is still running. A check writes nothing into the environment and does not
    say so. MUTATION: print them after pip has ended; print every small file; print the writing in
    a check - red."""
    module = _module()
    told = []
    monkeypatch.setattr(module, "say", lambda text: told.append((text, time.monotonic())))
    program = ("import time\n"
               "print('  Downloading big-1.0-py3-none-any.whl (170.1 MB)', flush=True)\n"
               "print('  Downloading small-1.0-py3-none-any.whl (25 kB)', flush=True)\n"
               "time.sleep(1)\n"
               "print('Installing collected packages: big, small', flush=True)\n")
    out = module.run_pip([], ["-c", program])
    assert out.status == 0
    assert [text for text, _ in told] == ["    Downloading big-1.0-py3-none-any.whl (170.1 MB)",
                                          "    Writing the packages..."]
    assert told[1][1] - told[0][1] > 0.5
    told.clear()
    assert module.run_pip([], ["-c", program], check=True).status == 0
    assert [text for text, _ in told] == ["    Downloading big-1.0-py3-none-any.whl (170.1 MB)"]


def test_a_locked_version_counts_as_installed_only_when_it_is(monkeypatch):
    """Names in any spelling, extras, both line endings; an entry with a marker is not read, since
    it may belong to another system, and an old version left beside the new one is no error.
    MUTATION: compare the names as written; read the entries with a marker - red."""
    module = _module()

    class Found:
        def __init__(self, name, version):
            self.metadata, self.version = {"Name": name}, version

    found = [Found("Proxy_Tools", "0.1.0"), Found("uvicorn", "0.9"), Found("uvicorn", "1.0"), Found(None, "1")]
    monkeypatch.setattr(module.importlib.metadata, "distributions", lambda: found)
    pin = " \\\n    --hash=sha256:" + "a" * 64 + "\n"
    good = "proxy-tools==0.1.0" + pin + "uvicorn[standard]==1.0" + pin + "pyobjc==1 ; sys_platform == 'darwin'" + pin
    for ending in ("\n", "\r\n"):
        assert module.not_installed(good.replace("\n", ending)) is None
        assert module.not_installed((good + "uvicorn==2.0" + pin).replace("\n", ending)) == "uvicorn"
        assert module.not_installed((good + "absent==1.0" + pin).replace("\n", ending)) == "absent"


@pytest.mark.parametrize("installed, locked, same", [
    ("2.0.0-beta", "2.0.0b0", True), ("1.0.0", "1.0", True), ("v1.2", "1.2", True), ("1.0+cpu", "1.0", True),
    ("1.0+cpu", "1.0+cpu", True), ("1.0", "1.0+cpu", False), ("1.0+cu1", "1.0+cpu", False),
    ("1.0.1", "1.0", False), ("1.0.post1", "1.0", False), ("1.0.dev1", "1.0", False), ("1.0b1", "1.0b2", False),
    ("1!1.0", "1.0", False), ("not a version", "1.0", False), (None, "1.0", False)])
def test_another_spelling_of_the_locked_version_is_that_version(monkeypatch, installed, locked, same):
    """A package may write its own version another way than the index, and a local build adds a label;
    another release is still reported. MUTATION: compare the texts; drop the label of the locked
    version as well; compare only the first numbers - red."""
    module = _module()
    found = type("Found", (), {"metadata": {"Name": "one"}, "version": installed})
    monkeypatch.setattr(module.importlib.metadata, "distributions", lambda: [found])
    lock = f"one=={locked} \\\n    --hash=sha256:{'a' * 64}\n"
    assert module.not_installed(lock) == (None if same else "one")


def test_any_output_is_classified_and_only_success_is_success():
    """Seeded: lines of real pip output mixed, cut and lengthened. 0 only when pip returned 0,
    3 whenever pip's mismatch heading is in it, and never more than the last lines kept."""
    draws = int(os.environ.get("VAF_FUZZ_DRAWS", "500"))
    rng = random.Random(953)
    module = _module()
    corpus = [*(line.format(v) for line in _NOT_FOUND for v in ("none", "1.0, 2.0")),
              "ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE. If you have updated",
              "    unknown package:", "        Expected sha256 " + "0" * 64, "WARNING: Retrying (Retry(total=0",
              "[Errno 13] Permission denied", "x 1.0 requires y<2, but you have y 2.0 which is incompatible.", "No matching distribution found for", "\x1b[31mERROR\x1b[0m \ufffd", ""]
    for _ in range(draws):
        lines = []
        for _ in range(rng.randrange(60)):
            line = rng.choice(corpus)
            if rng.random() < 0.3:
                line = line[rng.randrange(len(line) + 1):][:rng.randrange(1, 90)]
            if rng.random() < 0.05:
                line += rng.choice("x \t(") * rng.randrange(5000)
            lines.append(line + rng.choice(("", "\n", "\r\n")))
        returncode = rng.choice((0, 0, 1, 2, -9))
        out = module.PipOutput()
        for line in lines:
            out.feed(line)
        code = out.code(returncode)
        assert (code == 0) is (returncode == 0) and code in (0, 1, 3, 4, 5)
        if returncode and any("DO NOT MATCH THE HASHES" in line for line in lines):
            assert code == 3
        for kept in (out.tail, out.conflicts):
            assert len(kept) <= 40 and all(len(line) <= 2000 for line in kept)
        assert not any("DO NOT MATCH THE HASHES" in line for line in out.tail)
        if code == 4:
            assert module.SENTENCES[4].format(package=out.package).isascii()


def test_a_long_output_is_read_in_linear_time():
    """10 MB, once as many lines and once as one. MUTATION: join the lines read so far for every
    new line - red."""
    module = _module()

    def read(lines):
        out = module.PipOutput()
        for line in lines:
            out.feed(line)

    for lines in (["No matching distribution (from versions: 1.0) " + "x" * 54] * 100_000,
                  ["No matching distribution found for " + "a-" * 5_000_000]):
        assert best_cpu_time(lambda lines=lines: read(lines)) < 1.0


@pytest.mark.parametrize("name", ["requirements.lock", "requirements-headless.lock"])
def test_the_setuptools_block_is_the_locks_own(name):
    """Compared with the checker's parser, with both line endings (a Windows checkout may carry
    CRLF). MUTATION: end the block at the first hash line - red."""
    module, check = _module(), _checker()
    text = (ROOT / name).read_bytes().decode("utf-8").replace("\r\n", "\n")
    wanted = [e for e in check.parse_lock(text) if e.name == "setuptools"]
    assert len(wanted) == 1
    for variant in (text, text.replace("\n", "\r\n")):
        got = check.parse_lock(module.setuptools_block(variant))
        assert [(e.name, e.version, e.hashes) for e in got] == [
            (e.name, e.version, e.hashes) for e in wanted]
        assert module.locked_names(variant) == {canonicalize_name(e.name) for e in check.parse_lock(text)}
    with pytest.raises(ValueError):
        module.setuptools_block("alpha==1.0 \\\n    --hash=sha256:00\n")


def test_the_script_is_ascii_and_needs_only_the_standard_library():
    """It runs before anything is installed, on a Windows console too, and is started with -I. pip
    is there by then, and its rules for comparing versions with it."""
    text = SCRIPT.read_bytes().decode("ascii")
    names = {n.name.split(".")[0] for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Import)
             for n in node.names}
    names |= {node.module.split(".")[0] for node in ast.walk(ast.parse(text)) if isinstance(node, ast.ImportFrom)}
    assert names <= {*sys.stdlib_module_names, "pip"}, names


# ---------------------------------------------------------------------------------------------
# The callers

_SETUP_SCRIPTS = ("install.sh", "scripts/setup_mac.sh", "vaf.sh", "run_vaf.sh", "packaging/install/bootstrap.sh")
_POWERSHELL = ("install.ps1", "scripts/setup_win.ps1", "packaging/install/bootstrap.ps1")
# Lists of arguments in VAF's Python code that install packages, by file, with the reason each is
# not scripts/install_lock.py. An entry without a match fails, so the list cannot outlive its code.
_OTHER_LANES = {
    "vaf/cli/cmd/info.py": "llama-cpp-python for the graphics card, on the person's own command",
    "vaf/core/agent.py": "llama-cpp-python for the graphics card, when the pinned engine failed",
    "vaf/core/vllm_server.py": "the vLLM environment, from its own locks",
    "vaf/tools/sandbox_test_runner.py": "pytest inside the sandbox container",
    "scripts/install_lock.py": "the script itself",
}


def _npm_install(words: list) -> bool:
    return any(re.search(r"(^|[/\\])npm(\.cmd)?$", word) and after in ("install", "i")
               for word, after in zip(words, words[1:]))


def _shell_problems(text: str) -> list:
    problems = []
    for command in _shell_commands(text):
        words = command or []
        if words and words[0] in ("echo", "printf") or words[:1] and words[0].startswith("print_"):
            continue
        if words[:1] in (["if"], ["!"]):
            words = [w for w in words if w not in ("if", "!")]
        args = _install_args(words)
        if args is not None and not ("--require-hashes" in args and "-r" in args):
            problems.append(" ".join(words))
        if _npm_install(words) or "--seed" in words:
            problems.append(" ".join(words))
    return problems


def _powershell_problems(text: str) -> list:
    problems = []
    for line in text.splitlines():
        code = line.strip()
        if code.startswith(("#", "Write-")):
            continue
        if re.search(r"\bpip(\.exe)?\s+install\b", code) and "--require-hashes" not in code:
            problems.append(code)
        if re.search(r"\bnpm(\.cmd)?\s+(install|i)\b", code) or "--seed" in code:
            problems.append(code)
    return problems


def test_every_installer_command_goes_through_the_lock():
    """No installer or setup script resolves a range, fetches the newest pip or lets npm resolve
    again. MUTATION: `pip install -r requirements.txt`, `pip install -e .`, `pip install --upgrade
    pip`, `npm install` or `uv venv --seed` back into any of them - red."""
    problems = {}
    for name in _SETUP_SCRIPTS:
        problems[name] = _shell_problems((ROOT / name).read_text(encoding="utf-8"))
    for name in _POWERSHELL:
        problems[name] = _powershell_problems((ROOT / name).read_text(encoding="utf-8"))
    assert not any(problems.values()), problems
    for name in ("install.sh", "scripts/setup_mac.sh", "install.ps1", "scripts/setup_win.ps1"):
        calls = re.findall(r"python3?(?:\.exe)?\"?\s+-I\s+\S*scripts[/\\]install_lock\.py",
                           "\n".join(line for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
                                     if not line.strip().startswith(("#", "Write-"))))
        # install.sh has a second one, for the tray icon.
        assert len(calls) == (2 if name == "install.sh" else 1), (name, calls)


@pytest.mark.parametrize("command", [
    "pip install -r requirements.txt", "python3 -m pip install -e . --quiet", "npm install --silent",
    "python -m pip install --upgrade pip", "uv venv venv --python 3.12 --seed",
    "if ! pip install -r requirements.txt; then"])
def test_the_scan_sees_each_way_past_the_lock(command):
    assert _shell_problems(command + "\n") and (command.startswith("if") or _powershell_problems("& " + command))


# Images built on a person's machine, with the reason a package in one is not from a lock.
_IMAGES = {"vaf/assets/sandbox/Dockerfile": ["pytest==9.1.1"]}  # an isolated environment for the agent's commands


def test_images_install_packages_from_a_lock():
    """MUTATION: a package by name back into the speech container; drop --require-hashes or
    --no-build-isolation there (langdetect has no wheel, so pip would fetch a build tool); drop the
    step that installs the locked setuptools, or put it last; take setuptools out of the lock - red."""
    found = {}
    for path in [*(ROOT / "docker").rglob("*Dockerfile*"), *(ROOT / "vaf").rglob("*Dockerfile*")]:
        name = path.relative_to(ROOT).as_posix()
        for line in re.sub(r"\\\r?\n", " ", path.read_text(encoding="utf-8")).splitlines():
            if line.startswith("#") or not re.search(r"\b(pip3?|npm|uv)\s+(install|i)\b", line):
                continue
            words = line.split()
            args = words[words.index("install") + 1:]
            if name == "docker/tts-multilang/Dockerfile":
                assert {"--require-hashes", "--no-cache-dir"} <= set(args)
                assert "--no-build-isolation" in args or args[-1] == "/tmp/setuptools.lock"
            packages = [a for a in args if not a.startswith("-") and not re.fullmatch(r"/tmp/\w+\.lock", a)]
            if packages or "--require-hashes" not in args:
                found[name] = packages
    assert found == _IMAGES
    speech = (ROOT / "docker" / "tts-multilang" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY requirements.lock /tmp/requirements.lock\n" in speech and "FROM python:3.11-" in speech
    # The setuptools that builds langdetect is the lock's, in place before the rest.
    runs = [line.split() for line in re.sub(r"\\\r?\n", " ", speech).splitlines() if line.startswith("RUN ")]
    files = [words[-1] for words in runs if words[1:3] == ["pip", "install"]]
    assert files == ["/tmp/setuptools.lock", "/tmp/requirements.lock"]
    script = next(line for line in speech.splitlines() if line.startswith("RUN awk '"))
    assert script.endswith(" /tmp/requirements.lock > /tmp/setuptools.lock")
    assert speech.index(script) < speech.index("-r /tmp/setuptools.lock")
    if shutil.which("awk"):
        lock = ROOT / "docker" / "tts-multilang" / "requirements.lock"
        taken = subprocess.run(["awk", script.split("'")[1], str(lock)], capture_output=True, check=True).stdout
        assert taken.decode("utf-8").splitlines() == _module().setuptools_block(lock.read_text(encoding="utf-8")).splitlines()


def test_python_code_installs_packages_only_in_named_places():
    """MUTATION: a pip call back into bootstrap() or scripts/fix_venv.py - red."""
    found = set()
    for path in [*(ROOT / "vaf").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        if "node_modules" in path.parts:
            continue
        source = path.read_bytes()
        if b"install" not in source or not (b"pip" in source or b"npm" in source):
            continue
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, (ast.List, ast.Tuple)):
                continue
            words = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            system_package = words[:1] and words[0] in ("winget", "choco", "brew", "sudo")
            if "install" in words and not system_package:
                found.add(path.relative_to(ROOT).as_posix())
    assert found == set(_OTHER_LANES)


def test_one_sentence_for_a_checksum_everywhere():
    """MUTATION: change a word of it in one installer - red."""
    sentence = _module().SENTENCES[3]
    assert f'CHECKSUM_MESSAGE="{sentence}"' in SH
    assert f'Write-Err "{sentence}"' in PS1


_needs_bash = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="runs the installer's bash")
_SAY = 'print_step() { :; }; print_info() { :; }; print_success() { :; }; print_error() { echo "ERROR $1"; }'


def _bash(script: str, cwd: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "TMPDIR": str(cwd)}
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, cwd=cwd, env=env)


@_needs_bash
@pytest.mark.parametrize("output, code, says", [
    ("", 0, ""),
    ("npm error code EINTEGRITY\nnpm error sha512-x integrity checksum failed", 1, "did not match the checksum"),
    ("npm error code ENOTFOUND", 1, "Web UI packages could not be installed"),
])
def test_install_sh_takes_the_web_packages_from_the_lockfile(tmp_path, output, code, says):
    """The installer's own block with npm replaced. MUTATION: `npm install` as a second try; the
    checksum sentence for every failure; go on after a failure - red."""
    start = SH.index('if [[ "$NODE_INSTALLED" == "true" ]]; then\n    print_step "Setting up Web UI')
    block = SH[start:SH.index("\nfi\n", start) + 4]
    message = re.search(r"^CHECKSUM_MESSAGE=.*$", SH, re.M).group(0)
    (tmp_path / "web").mkdir()
    done = _bash("\n".join(["set -e", "NODE_INSTALLED=true", 'PROJECT_ROOT="$PWD"', _SAY, message,
                            f"npm() {{ echo \"$*\" >> \"$PROJECT_ROOT/calls\"; echo {shlex.quote(output)}; return {code}; }}",
                            block, "echo DONE"]), tmp_path)
    assert done.returncode == code, done.stderr
    assert (tmp_path / "calls").read_text(encoding="utf-8").split("\n")[:-1] == ["ci --no-fund --no-audit"]
    assert says in done.stdout and ("DONE" in done.stdout) is (code == 0), done.stdout
    assert ("VAF is not completely installed yet" in done.stdout) is (code != 0), done.stdout
    assert not list(tmp_path.glob("vaf-npm.*"))


@_needs_bash
@pytest.mark.parametrize("code", [0, 3])
@pytest.mark.parametrize("mode, package_set", [("server", "headless"), ("desktop", "desktop"), ("", "desktop")])
def test_install_sh_stops_when_the_packages_are_not_installed(tmp_path, mode, package_set, code):
    """The installer's own block, with a venv whose python writes down its arguments. MUTATION:
    a warning instead of the exit; the desktop set on a server - red."""
    start = SH.index("# pip, the packages of this VAF version and VAF itself")
    block = SH[start:SH.index("\nfi\n", start) + 4]
    fn = SH[SH.index("python_package_set() {"):]
    fn = fn[:fn.index("\n}\n") + 3]
    python = tmp_path / "venv" / "bin" / "python3"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/args"\nexit {code}\n', encoding="utf-8")
    python.chmod(0o755)
    done = _bash("\n".join(["set -e", 'PROJECT_ROOT="$PWD"', f'INSTALL_MODE="{mode}"', _SAY, fn, block, "echo DONE"]),
                 tmp_path)
    assert done.returncode == (1 if code else 0), done.stderr
    assert ("DONE" in done.stdout) is (code == 0)
    assert ("VAF is not completely installed yet" in done.stdout) is (code != 0), done.stdout
    assert (tmp_path / "args").read_text(encoding="utf-8").splitlines() == [
        "-I", f"{tmp_path}/scripts/install_lock.py", "--set", package_set]


@_needs_bash
@pytest.mark.parametrize("system, mode, code, runs, ends, warns", [
    ("linux", "desktop", 0, True, 0, False), ("linux", "desktop", 1, True, 0, True),
    ("linux", "desktop", 5, True, 0, True), ("linux", "desktop", 3, True, 1, False),
    ("linux", "server", 1, False, 0, False), ("macos", "desktop", 1, False, 0, False)])
def test_install_sh_builds_the_tray_icon_and_stops_on_a_wrong_checksum(tmp_path, system, mode, code, runs, ends, warns):
    """The installer's own block. The icon is optional, a file that is not the recorded one is not.
    MUTATION: a warning for every failure; stop at every failure; run it on a server - red."""
    start = SH.index("# The tray icon on a Linux desktop")
    python = tmp_path / "venv" / "bin" / "python3"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/args"\nexit {code}\n', encoding="utf-8")
    python.chmod(0o755)
    done = _bash("\n".join(["set -e", f'PROJECT_ROOT="$PWD" OS_TYPE={system} INSTALL_MODE={mode}', _SAY,
                            'print_warning() { echo "WARN $1"; }', SH[start:SH.index("\nfi\n", start) + 4],
                            "echo DONE"]), tmp_path)
    assert done.returncode == ends and ("DONE" in done.stdout) is (ends == 0), done.stdout + done.stderr
    assert ("WARN The tray icon may be missing" in done.stdout) is warns
    assert ("VAF is not completely installed yet" in done.stdout) is (ends != 0)
    args = tmp_path / "args"
    assert args.exists() is runs
    if runs:
        assert args.read_text(encoding="utf-8").splitlines() == [
            "-I", f"{tmp_path}/scripts/install_lock.py", "--set", "tray"]
    assert start > SH.index("# pip, the packages of this VAF version and VAF itself")


@_needs_bash
@pytest.mark.parametrize("code", [0, 1])
def test_install_sh_gives_a_uv_venv_the_locked_pip(tmp_path, code):
    """uv makes the venv without pip and installs it by hash; without it the half-made venv goes.
    MUTATION: --seed; keep the venv after a failure - red."""
    start = SH.index("    uv venv venv --python 3.12\n")
    block = SH[start:SH.index("\n    fi\n", start) + 8]
    done = _bash("\n".join(["set -e", _SAY,
                            f'uv() {{ echo "$*" >> calls; if [ "$1" = venv ]; then mkdir venv; else return {code}; fi; }}',
                            block]), tmp_path)
    assert done.returncode == code, done.stderr
    assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == [
        "venv venv --python 3.12",
        "pip install --python venv/bin/python --require-hashes -r .github/requirements/pip.lock"]
    assert (tmp_path / "venv").exists() is (code == 0)


@_needs_bash
@pytest.mark.parametrize("system, mode, code, says", [
    ("linux", "desktop", 1, True), ("linux", "desktop", 0, False), ("linux", "server", 1, False),
    ("macos", "desktop", 1, False)])
def test_install_sh_repeats_at_the_end_that_the_window_is_missing(tmp_path, system, mode, code, says):
    """The summary's own block, with a Python that has or has not the window's package. MUTATION:
    drop the block, or say it to a server - red."""
    start = SH.index("# install_lock.py leaves the desktop packages out")
    done = _bash("\n".join(["set -e", f'OS_TYPE={system} INSTALL_MODE={mode} CYAN= NC=',
                            f'python3() {{ [ "$2" = "import PySide6" ] && return {code}; }}',
                            SH[start:SH.index("\nfi\n", start) + 4], "echo DONE"]), tmp_path)
    assert done.returncode == 0 and "DONE" in done.stdout, done.stderr
    assert ("VAF opens in the browser, about half a minute after its start" in done.stdout and "vaf stop" in done.stdout) is says
    assert SH.index("INSTALLATION COMPLETE!") < start


def test_install_ps1_stops_on_a_failure_and_says_that_vaf_is_not_installed():
    """MUTATION: drop the exit after the package step or after the checksum sentence, or the line
    before it - red."""
    step = PS1[PS1.index("$pipExit = -1"):PS1.index("Packages installed (")]
    assert "if ($pipExit -ne 0) {" in step and step.rstrip().rsplit("}", 1)[0].rstrip().endswith("exit 1")
    assert "VAF is not completely installed yet" in step
    web = PS1[PS1.index("} elseif ($npmChecksum) {"):]
    web = web[:web.index("} else {")]
    assert web.rstrip().endswith("exit 1") and "VAF is not completely installed yet" in web
    assert "& npm ci --no-fund --no-audit" in PS1


def test_install_ps1_shows_the_packages_that_do_not_fit():
    """install.ps1 shows pip's step only at its end, so it has to find the script's own words.
    MUTATION: reword the sentence in one of the two; show only the last line - red."""
    anchor = re.search(r"-match '\^(Other packages[^']*)'", PS1).group(1)
    assert f'"{anchor}' in SCRIPT.read_text(encoding="utf-8")
    shown = PS1[PS1.index("if ($conflictsAt -ge 0) {"):]
    assert "Select-Object -Skip $conflictsAt" in shown[:shown.index("} else {")]


def test_every_try_again_says_with_the_same_options():
    """A person who chose a profile or the server set gets another installation without the options.
    MUTATION: drop the words from one of the messages - red."""
    said = [line for text in (SH, PS1) for line in text.splitlines()
            if re.search(r"(?i)\b(run|then run) (the installer|\./install\.sh|install\.bat) again", line)
            and re.search(r"print_error|Write-Err", line)]
    assert len(said) == 9, said
    assert [line for line in said if "again with the same options" not in line] == []


@pytest.mark.parametrize("name", ["install.ps1", "scripts/setup_win.ps1"])
def test_the_windows_scripts_are_ascii_and_parse(name):
    """Windows PowerShell 5.1 reads a file without a byte order mark in the legacy code page. The
    parser runs where a PowerShell exists (the GitHub runners have one)."""
    path = ROOT / name
    path.read_bytes().decode("ascii")
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("no PowerShell on this machine")
    script = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
              f"'{path}', [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.ToString() }}; exit $e.Count")
    done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
