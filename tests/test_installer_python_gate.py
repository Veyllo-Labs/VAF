# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Installer Python-version gate: keep it in lockstep with the CI matrix.

Incident: the installers accepted any Python >= 3.10 (no upper bound), so a Windows machine
whose newest Python was 3.14 built the venv with an unsupported interpreter and the dependency
install crashed compiling packages without cp314 wheels (pyaudio -> missing portaudio.h), with
a misleading "network hiccup" message. The fix caps the accepted range at MAX_PYTHON_VERSION
and falls through to uv (which provisions a supported interpreter) for anything outside it.

These guards pin three things:
  1. install.ps1 and install.sh declare the SAME MIN/MAX supported range.
  2. That range equals exactly the CI matrix (ci.yml + ci-nightly.yml) - the tested versions
     ARE the supported versions; whoever bumps the matrix must bump the installers (and vice
     versa) in the same change.
  3. pyproject's requires-python and scripts/setup_mac.sh declare that same range.
  4. pyaudio stays OUT of the core requirements.txt and the headless set it includes (it is
     the optional vaf[speech] extra); its no-wheel-for-new-Python source build is what broke
     the install in the first place.
  5. An in-range Python whose tarfile has no data filter (3.10 before 3.10.12, 3.11 before
     3.11.4: python.org's last macOS installer of 3.10, Debian 12's 3.11.2) is passed over
     by install.sh and scripts/setup_mac.sh like an out-of-range one, since VAF never unpacks
     the local engine or Piper with it. install.ps1 needs no such check, because every
     Windows asset is a zip; that measurement is pinned here too.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _minor(v: str) -> tuple[int, int]:
    major, minor = v.split(".")[:2]
    return int(major), int(minor)


def _ps1_range() -> tuple[str, str]:
    src = (ROOT / "install.ps1").read_text(encoding="utf-8")
    lo = re.search(r'\$MIN_PYTHON_VERSION\s*=\s*\[version\]"(\d+\.\d+)"', src)
    hi = re.search(r'\$MAX_PYTHON_VERSION\s*=\s*\[version\]"(\d+\.\d+)"', src)
    assert lo and hi, "install.ps1 must define MIN_PYTHON_VERSION and MAX_PYTHON_VERSION"
    return lo.group(1), hi.group(1)


def _sh_range(path: Path = ROOT / "install.sh") -> tuple[str, str]:
    src = path.read_text(encoding="utf-8")
    lo = re.search(r'^MIN_PYTHON_VERSION="(\d+\.\d+)"', src, re.M)
    hi = re.search(r'^MAX_PYTHON_VERSION="(\d+\.\d+)"', src, re.M)
    assert lo and hi, f"{path.name} must define MIN_PYTHON_VERSION and MAX_PYTHON_VERSION"
    return lo.group(1), hi.group(1)


def _ci_matrix_versions() -> set[str]:
    versions: set[str] = set()
    for wf in ("ci.yml", "ci-nightly.yml"):
        src = (ROOT / ".github" / "workflows" / wf).read_text(encoding="utf-8")
        for m in re.finditer(r"matrix:\s*'(\{.*?\})'", src, re.S):
            matrix = json.loads(m.group(1))
            for combo in matrix.get("include", []):
                pv = combo.get("python-version")
                if pv:
                    versions.add(str(pv))
    assert versions, "no python-version matrix found in ci.yml / ci-nightly.yml"
    return versions


def test_installers_declare_identical_range():
    assert _ps1_range() == _sh_range(), (
        "install.ps1 and install.sh disagree on the supported Python range - update both together"
    )


def test_installer_range_matches_ci_matrix():
    lo, hi = _ps1_range()
    matrix = _ci_matrix_versions()
    assert min(matrix, key=_minor) == lo, (
        f"CI matrix minimum {min(matrix, key=_minor)} != installer MIN {lo} - "
        "the tested versions ARE the supported versions; change both in the same commit"
    )
    assert max(matrix, key=_minor) == hi, (
        f"CI matrix maximum {max(matrix, key=_minor)} != installer MAX {hi} - "
        "the tested versions ARE the supported versions; change both in the same commit"
    )


def test_pyproject_and_setup_mac_declare_installer_range():
    # MUTATION: requires-python "<3.15", or setup_mac.sh MAX "3.14" - red.
    lo, hi = _sh_range()
    hi_major, hi_minor = _minor(hi)
    src = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^requires-python\s*=\s*"([^"]*)"', src, re.M)
    assert m, "pyproject.toml must declare requires-python"
    assert m.group(1).replace(" ", "") == f">={lo},<{hi_major}.{hi_minor + 1}", (
        f"requires-python {m.group(1)!r} disagrees with the installers' range {lo}-{hi}"
    )
    assert _sh_range(ROOT / "scripts" / "setup_mac.sh") == (lo, hi), (
        "scripts/setup_mac.sh picks its interpreter from a range other than install.sh's"
    )


def test_installers_fall_through_to_uv_on_unsupported_python():
    # the gate is only safe because an out-of-range Python leads to uv provisioning a
    # supported one - both installers must keep that message/path
    ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
    sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "provisioning a supported Python via uv" in ps1
    assert "provisioning a supported Python via uv" in sh
    # and both recreate a stale venv built with an unsupported interpreter
    assert "recreating it" in ps1.lower()
    assert "recreating it" in sh.lower()


def test_pyaudio_stays_out_of_core_requirements():
    # Through the `-r` include: requirements.txt is the headless set plus the desktop
    # packages. MUTATION: add pyaudio to requirements-headless.txt - red.
    from test_dependency_manifests_in_sync import _requirement_lines

    active = [name for _, name, _ in _requirement_lines()]
    assert "fastapi" in active, "the reader no longer follows the include"
    assert not any("pyaudio" in name for name in active), (
        "pyaudio must stay OUT of core requirements.txt (no wheels for brand-new Pythons broke "
        "the whole install); it belongs to the optional vaf[speech] extra in pyproject.toml"
    )
    # ...but must remain available via the speech extra (pyproject.toml is the
    # packaging SSOT; text check as the Python 3.10 fallback sans tomllib)
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "pyaudio" in pyproject and "speech = [" in pyproject
    if sys.version_info >= (3, 11):
        import tomllib

        data = tomllib.loads(pyproject)
        assert not any(
            "pyaudio" in dep.lower() for dep in data["project"]["dependencies"]
        ), "pyaudio must not be a base dependency"
        assert any(
            "pyaudio" in dep.lower()
            for dep in data["project"]["optional-dependencies"]["speech"]
        ), "pyaudio must live in the speech extra"


# -- 5. the tarfile data filter --------------------------------------------------------------

_needs_bash = pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None,
                                 reason="runs installer shell functions with bash")

# A sitecustomize that takes the filter away, as 3.10.11 and Debian 12's 3.11.2 lack it.
_NO_FILTER = "import tarfile\nfor n in ('data_filter', 'tar_filter', 'fully_trusted_filter'):\n" \
             "    if hasattr(tarfile, n):\n        delattr(tarfile, n)\n"


def _clean_env(**extra) -> dict:
    """The whole environment without PYTHONPATH (a surrounding run's sitecustomize, which may
    age tarfile itself) and the scratch variables of a hostile run."""
    env = {k: v for k, v in os.environ.items()
           if k != "PYTHONPATH" and not k.startswith("VAF_HOSTILE_")}
    env.update(extra)
    return env


def _interpreters(tmp_path) -> dict:
    """{"plain": {}, "no filter": {...}}: the variables, beside _clean_env's, that start this
    interpreter as it is and with tarfile's data filter removed."""
    aged = tmp_path / "aged"
    aged.mkdir()
    (aged / "sitecustomize.py").write_text(_NO_FILTER, encoding="utf-8")
    return {"plain": {}, "no filter": {"PYTHONPATH": str(aged)}}


def _has_filter(extra) -> bool:
    """Whether this interpreter started with `extra` has the filter: a 3.10.11 runner's own
    Python has none, and the plain case then expects what that Python is."""
    out = subprocess.run([sys.executable, "-c", "import tarfile; print(hasattr(tarfile, 'data_filter'))"],
                         capture_output=True, text=True, timeout=60, env=_clean_env(**extra))
    return out.stdout.strip() == "True"


def _shell_function(path: Path, name: str) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"{name}() {{")
    return "\n".join(lines[start:lines.index("}", start) + 1])


def _exit_code(script: str, extra: dict, cwd=None) -> int:
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                          env=_clean_env(**extra), cwd=cwd).returncode


def _stub(path: Path, aged=None) -> None:
    """An executable `path` that runs this interpreter, with tarfile's filter taken away by
    the sitecustomize in `aged` when it is given (baked in, so two stubs can differ)."""
    if os.name == "nt":
        pytest.skip("a shell script is no program on Windows; the installers run in bash")
    path.parent.mkdir(parents=True, exist_ok=True)
    pythonpath = f"PYTHONPATH='{aged}' " if aged else ""
    path.write_text(f'#!/bin/sh\n{pythonpath}exec "{sys.executable}" "$@"\n', encoding="utf-8")
    path.chmod(0o755)


def _needs_a_filtered_python():
    if not _has_filter({}):
        pytest.skip("this interpreter has no data filter itself, so it cannot be the good case")


@_needs_bash
def test_install_sh_asks_the_interpreter_for_the_data_filter(tmp_path):
    """MUTATION: make python_unpacks_safely `return 0` - red."""
    script = (_shell_function(ROOT / "install.sh", "python_unpacks_safely")
              + f'\npython_unpacks_safely "{sys.executable}"\n')
    envs = _interpreters(tmp_path)
    assert not _has_filter(envs["no filter"]), "the aged interpreter still has the filter"
    for case, extra in envs.items():
        assert (_exit_code(script, extra) == 0) is _has_filter(extra), case


def test_both_installers_ask_with_the_same_probe():
    """setup_mac.sh carries a copy of install.sh's probe; a fix to one must reach the other.
    MUTATION: drop the sys.path line from setup_mac.sh's copy only - red."""
    assert _shell_function(ROOT / "install.sh", "python_unpacks_safely") == \
        _shell_function(ROOT / "scripts" / "setup_mac.sh", "python_unpacks_safely")


# Modules in the folder the installer is started from: tarfile.py, which claims the filter,
# so a probe that imported it would also answer "safe", and linecache.py, which Python 3.13
# imports for -c before the code runs. Each leaves a mark (an absolute path) when it runs.
_PLANTED = ("tarfile", "linecache")


@_needs_bash
@pytest.mark.parametrize("script_path", ["install.sh", "scripts/setup_mac.sh"])
def test_the_probe_never_imports_a_module_from_the_current_folder(tmp_path, script_path):
    """install.sh probes before it changes into the project, so the current folder can be any
    folder. `-c` puts it first on sys.path, and so do an inherited PYTHONPATH=. and an empty
    PYTHONPATH part, made absolute. The answer stays the real tarfile's, the aged one's
    included. MUTATION: run the interpreter in the current folder instead of "/" - red
    (linecache.py runs on 3.13; with PYTHONPATH=. tarfile.py runs on every version)."""
    script = (_shell_function(ROOT / script_path, "python_unpacks_safely")
              + f'\npython_unpacks_safely "{sys.executable}"\n')
    folder = tmp_path / "started-here"
    folder.mkdir()
    marks = tmp_path / "marks"
    marks.mkdir()
    for name in _PLANTED:
        (folder / f"{name}.py").write_text(
            f"import pathlib\npathlib.Path({str(marks / name)!r}).write_text('x')\n"
            "data_filter = None\n", encoding="utf-8")
    envs = _interpreters(tmp_path)
    aged = envs["no filter"]["PYTHONPATH"]
    envs.update({"PYTHONPATH=.": {"PYTHONPATH": "."},
                 "empty part": {"PYTHONPATH": os.pathsep},
                 "no filter, PYTHONPATH=.": {"PYTHONPATH": f"{aged}{os.pathsep}."}})
    for case, extra in envs.items():
        assert (_exit_code(script, extra, cwd=folder) == 0) is _has_filter(extra), case
        assert sorted(m.name for m in marks.iterdir()) == [], case


@_needs_bash
def test_install_sh_passes_an_in_range_python_without_the_filter_over_for_uv(tmp_path):
    """The selection loop run as it is, with python3 and python on PATH as this interpreter:
    with the filter it is taken; without it PYTHON_CMD stays empty (the uv path follows) and
    the warning says why, with the phrase the uv fall-through test asks for.
    MUTATION: drop the python_unpacks_safely call from the loop - red."""
    src = (ROOT / "install.sh").read_text(encoding="utf-8")
    start = src.index('UNSUPPORTED_PYTHON=""\n')
    end = src.index("# Prefer uv:", start)
    script = "\n".join([
        'MIN_PYTHON_VERSION="3.10"', 'MAX_PYTHON_VERSION="3.13"',
        "print_warning() { echo \"WARN $*\"; }", "print_info() { echo \"INFO $*\"; }",
        _shell_function(ROOT / "install.sh", "python_version_supported"),
        _shell_function(ROOT / "install.sh", "python_unpacks_safely"),
        src[start:end], 'echo "PYTHON_CMD=$PYTHON_CMD"'])
    for case, extra in _interpreters(tmp_path).items():
        bin_dir = tmp_path / case.replace(" ", "_")
        for name in ("python3", "python"):
            _stub(bin_dir / name)
        path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                             env=_clean_env(**extra, PATH=path)).stdout
        if _has_filter(extra):
            assert "PYTHON_CMD=python3" in out, (case, out)
        else:
            assert out.rstrip().endswith("PYTHON_CMD="), (case, out)
            assert "too old to install the local AI engine" in out, out
            assert "provisioning a supported Python via uv" in out, out


@_needs_bash
def test_install_sh_recreates_a_venv_without_the_filter(tmp_path):
    """The existing-venv check run as it is, in a folder holding a venv whose interpreter has
    the filter (kept) or lacks it (removed, with the reason). MUTATION: drop the call from the
    venv check - red."""
    _needs_a_filtered_python()
    src = (ROOT / "install.sh").read_text(encoding="utf-8")
    start = src.index('if [[ -d "venv/bin" ]]; then\n    venv_py=')
    block = src[start:src.index('if [[ -d "venv/bin" ]]; then\n    print_success', start)]
    script = "\n".join([
        'MIN_PYTHON_VERSION="3.10"', 'MAX_PYTHON_VERSION="3.13"',
        "print_warning() { echo \"WARN $*\"; }",
        _shell_function(ROOT / "install.sh", "python_version_supported"),
        _shell_function(ROOT / "install.sh", "python_unpacks_safely"),
        block, '[ -d venv ] && echo KEPT || echo GONE'])
    aged = tmp_path / "aged"
    aged.mkdir()
    (aged / "sitecustomize.py").write_text(_NO_FILTER, encoding="utf-8")
    for case, sitecustomize in (("good", None), ("too old", aged)):
        folder = tmp_path / case.replace(" ", "_")
        _stub(folder / "venv" / "bin" / "python3", sitecustomize)
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                             env=_clean_env(), cwd=folder).stdout
        if sitecustomize is None:
            assert out.split() == ["KEPT"], out
        else:
            assert "too old for the local AI engine - recreating it" in out, out
            assert out.rstrip().endswith("GONE"), out


@_needs_bash
def test_setup_mac_names_the_reason_and_takes_no_interpreter_without_the_filter(tmp_path):
    """setup_mac.sh's venv check and candidate search run as they are, with PATH holding only
    a python3 stub: a good venv is kept; a venv without the filter is replaced by a candidate
    with it, the message saying "too old" (not "outside 3.10 to 3.13"); when the candidate
    lacks it too, nothing is replaced and the script stops. MUTATION: drop the
    python_unpacks_safely call from the candidate search - red; from the venv check - red."""
    _needs_a_filtered_python()
    path = ROOT / "scripts" / "setup_mac.sh"
    src = path.read_text(encoding="utf-8")
    lo, hi = _sh_range(path)
    block = src[src.index('VENV_STATE="missing"\n'):src.index('    echo "Creating virtual environment..."')]
    script = "\n".join([
        f'MIN_PYTHON_VERSION="{lo}"', f'MAX_PYTHON_VERSION="{hi}"',
        _shell_function(path, "python_in_range"), _shell_function(path, "python_unpacks_safely"),
        _shell_function(path, "venv_problem"), block + "fi",    # stops before the venv is made
        'echo "STATE=$VENV_STATE CMD=$PYTHON_CMD"', '[ -d venv ] && echo KEPT || echo GONE'])
    aged = tmp_path / "aged"
    aged.mkdir()
    (aged / "sitecustomize.py").write_text(_NO_FILTER, encoding="utf-8")
    tools = tmp_path / "tools"
    tools.mkdir()
    os.symlink(shutil.which("rm"), tools / "rm")
    for case, venv_aged, candidate_aged in (("good venv", None, None),
                                            ("old venv", aged, None),
                                            ("nothing good", aged, aged)):
        folder = tmp_path / case.replace(" ", "_")
        _stub(folder / "venv" / "bin" / "python", venv_aged)
        _stub(folder / "bin" / "python3", candidate_aged)
        proc = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True,
                              text=True, timeout=60, cwd=folder,
                              env=_clean_env(PATH=f"{folder / 'bin'}{os.pathsep}{tools}",
                                             VAF_SKIP_PIP_INSTALL=""))
        out = proc.stdout
        if case == "good venv":
            assert "STATE=supported CMD=" in out and out.rstrip().endswith("KEPT"), out
        elif case == "old venv":
            assert "too old for the local AI engine (3.10.12, 3.11.4 or newer is needed) - recreating it" in out, out
            assert "outside" not in out, out
            assert "STATE=too_old CMD=python3" in out and out.rstrip().endswith("GONE"), out
        else:
            assert proc.returncode == 1 and "No supported Python found" in out, out
            assert (folder / "venv").is_dir(), out


def _windows_archives_that_are_not_zip(names) -> list:
    return sorted(n for n in names if "win" in n.lower() and not n.endswith(".zip"))


def test_every_windows_archive_is_a_zip(monkeypatch):
    """Why install.ps1 has no data filter check: Windows never unpacks a tar archive. Every
    pinned llama.cpp asset for Windows and Piper's Windows asset end in .zip, and the
    backend picks Windows assets by an "x64.zip" keyword. MUTATION: a `win-...tar.gz` name in
    a copy of the pin fed to the check - red (the first assertion shows it)."""
    assert _windows_archives_that_are_not_zip(["llama-b1-bin-win-cpu-x64.tar.gz",
                                               "llama-b1-bin-win-cpu-x64.zip"]) == [
        "llama-b1-bin-win-cpu-x64.tar.gz"]
    llama = json.loads((ROOT / "vaf" / "core" / "llama_server_pin.json").read_text(encoding="utf-8"))
    piper = json.loads((ROOT / "vaf" / "core" / "speech_assets_pin.json").read_text(encoding="utf-8"))
    assert [n for n in llama["assets"] if "win" in n], "no Windows asset is pinned any more"
    assert _windows_archives_that_are_not_zip(llama["assets"]) == []
    assert _windows_archives_that_are_not_zip(piper["piper"]["assets"]) == []
    import platform

    from vaf.core.speech import SpeechManager
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "machine", lambda: "AMD64")
    asset = SpeechManager._piper_asset_name(None)
    assert asset == "piper_windows_amd64.zip" and asset in piper["piper"]["assets"]
    backend_src = (ROOT / "vaf" / "core" / "backend.py").read_text(encoding="utf-8")
    windows = backend_src[backend_src.index('if self.system == "Windows":'):
                          backend_src.index('elif self.system == "Darwin":')]
    picks = re.findall(r"pick\(\[([^\]]*)\]", windows)
    assert picks and all('x64.zip"' in p for p in picks), picks
