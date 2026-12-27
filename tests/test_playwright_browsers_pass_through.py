# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Playwright's installed browsers reach the suite through its own isolation, read-only.

tests/conftest.py moves XDG_CACHE_HOME and LOCALAPPDATA into an empty directory at import,
and Playwright looks for its browsers under exactly that cache. Without the pass-through
every local run, the CI gate included, skipped the tests that drive a real Chromium
(`_launch_chromium` in tests/test_live_view_web.py), and the gate printed only a count.
These tests pin the path rule, its place before the redirect, the home it falls back to,
and that the gate and the hostile run list their skips with the reason.

Each child-run test states its expected path literally; none calls the helper under test
(the rule of tests/test_suite_writes_nowhere_real.py: a proof that derives its own
expectation is not a proof).
"""
import re
import sys
from pathlib import Path

import pytest

from conftest import _playwright_browsers_dirs
from test_hostile_env import _module as _hostile_module, _no_caseless, _no_launcher
from test_suite_writes_nowhere_real import _files_under, _witness_run, needs_pwd

REPO = Path(__file__).resolve().parents[1]

_A, _B = Path("/home/alice"), Path("/home/bob")
_PW = "ms-playwright"


@pytest.mark.parametrize("platform, environ, homes, expected", [
    # Linux: XDG_CACHE_HOME wins for every home, so the second home adds nothing.
    ("linux", {"XDG_CACHE_HOME": "/cache/x"}, [_A, _B], [Path("/cache/x") / _PW]),
    # Linux without XDG: each home's .cache, in the order given.
    ("linux", {}, [_A, _B], [_A / ".cache" / _PW, _B / ".cache" / _PW]),
    ("linux", {}, [_B, _A], [_B / ".cache" / _PW, _A / ".cache" / _PW]),
    # An empty variable is unset, as in JavaScript.
    ("linux", {"XDG_CACHE_HOME": ""}, [_A], [_A / ".cache" / _PW]),
    # The same home twice is named once.
    ("linux", {}, [_A, _A], [_A / ".cache" / _PW]),
    # macOS ignores XDG.
    ("darwin", {"XDG_CACHE_HOME": "/cache/x"}, [_A, _B],
     [_A / "Library" / "Caches" / _PW, _B / "Library" / "Caches" / _PW]),
    # Windows: LOCALAPPDATA first, never APPDATA; empty is unset.
    ("win32", {"LOCALAPPDATA": "/local/x", "APPDATA": "/roam/x"}, [_A], [Path("/local/x") / _PW]),
    ("win32", {"APPDATA": "/roam/x"}, [_A, _B],
     [_A / "AppData" / "Local" / _PW, _B / "AppData" / "Local" / _PW]),
    ("win32", {"LOCALAPPDATA": ""}, [_A], [_A / "AppData" / "Local" / _PW]),
    # A platform Playwright does not support has no directory at all.
    ("freebsd14", {"XDG_CACHE_HOME": "/cache/x"}, [_A], []),
])
def test_the_browsers_dir_follows_playwrights_rule(platform, environ, homes, expected):
    """Playwright 1.60's `defaultCacheDirectory`, per platform, for each home in order.
    MUTATION: `.cache` on darwin - red; drop the XDG branch - red; take "" as a path - red;
    read APPDATA on win32 - red; reverse the homes - red; keep duplicates - red."""
    assert _playwright_browsers_dirs(environ, platform, homes) == expected


# ── the pass-through in a child pytest (tests/_home_witness.py) ─────────────────
# The caller's own Playwright variables (this very run may carry them, set by the
# conftest) are removed from the child, or every case below would be the caller case.
_NO_CALLER_VALUE = {"PLAYWRIGHT_BROWSERS_PATH": None,
                    "PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS": None,
                    "PLAYWRIGHT_SKIP_BROWSER_GC": None}


def _assert_passed(report, browsers):
    """The run was handed `browsers`, with host validation (which writes a file into the
    browser's directory) and the installer's clean-up switched off."""
    assert report["browsers"] == str(browsers)
    assert report["skip_validate"] == "1" and report["skip_gc"] == "1", report
    assert report["browsers_passed"] is True, report


def _assert_isolated(report, proc, tmp_path, browsers_dir):
    """The store isolation is as strong with the pass-through as without it: the cache
    the run used is the session's own, the given XDG dirs and the account home received
    nothing, and the browsers directory was only read."""
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-3000:]
    assert "vaf-test-" in report["cache_home"] and "stores" in Path(report["cache_home"]).parts
    for given in tmp_path.glob("given-*"):
        assert [f for f in _files_under(given) if not f.startswith(_PW)] == [], given
    if browsers_dir is not None:
        assert _files_under(browsers_dir) == [], "the run wrote into the browsers directory"


@needs_pwd
@pytest.mark.skipif(sys.platform != "linux", reason="XDG_CACHE_HOME is Playwright's rule on Linux only")
def test_the_callers_xdg_cache_is_read_before_the_redirect(tmp_path):
    """With XDG_CACHE_HOME holding `ms-playwright`, the run sees that directory, not the
    empty one the redirect put under the session's stores.
    MUTATION: move the pass-through below the ISOLATED_ENV_AXES loop - red (None); drop
    the PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS line - red; drop the
    PLAYWRIGHT_SKIP_BROWSER_GC line - red; report PLAYWRIGHT_BROWSERS_PASSED as always
    False - red."""
    scratch = tmp_path / "scratch-home"
    scratch.mkdir()
    browsers = tmp_path / "given-xdg_cache_home" / "ms-playwright"
    proc, report, _xdg = _witness_run(tmp_path, scratch, env_override=_NO_CALLER_VALUE,
                                      make_dirs=[browsers])
    _assert_isolated(report, proc, tmp_path, browsers)
    _assert_passed(report, browsers)
    assert Path(report["home"]) == scratch


_ACCOUNT_CACHE = {"linux": (".cache", "ms-playwright"),
                  "darwin": ("Library", "Caches", "ms-playwright")}


@needs_pwd
@pytest.mark.skipif(sys.platform not in _ACCOUNT_CACHE, reason="Linux and macOS rows only")
def test_a_scratch_home_reaches_the_account_homes_browsers(tmp_path):
    """A scratch HOME (the gate, the hostile run, `HOME=$(mktemp -d) pytest`) with no
    XDG_CACHE_HOME still finds the browsers in the account's own home from the passwd
    entry; a plain run in the account's home finds them there too, while its HOME is
    still moved away.
    MUTATION: drop the passwd home, keep only Path.home() - red (None for the scratch home)."""
    account = tmp_path / "acct"
    browsers = account.joinpath(*_ACCOUNT_CACHE[sys.platform])
    scratch = tmp_path / "scratch-home"
    scratch.mkdir()
    override = dict(_NO_CALLER_VALUE, XDG_CACHE_HOME=None)
    proc, report, _xdg = _witness_run(tmp_path, scratch, env_override=override,
                                      make_dirs=[browsers])
    _assert_isolated(report, proc, tmp_path, browsers)
    _assert_passed(report, browsers)
    assert Path(report["home"]) == scratch

    proc, report, _xdg = _witness_run(tmp_path, account, env_override=override)
    _assert_isolated(report, proc, tmp_path, browsers)
    _assert_passed(report, browsers)
    home = Path(report["home"])
    assert home != account and any(part.startswith("vaf-test-") for part in home.parts), home
    # The account home holds nothing but the browsers directory the test made.
    parts = _ACCOUNT_CACHE[sys.platform]
    assert _files_under(account) == ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]


@needs_pwd
@pytest.mark.skipif(sys.platform not in _ACCOUNT_CACHE, reason="Linux and macOS rows only")
def test_the_home_as_found_wins_over_the_account_home(tmp_path):
    """With browsers in both the scratch HOME and the account's home, the scratch HOME's
    are used: a home the caller chose comes first, the passwd entry is only the fallback.
    MUTATION: put the passwd home first (`homes.insert(0, ...)`) - red."""
    scratch = tmp_path / "scratch-home"
    mine = scratch.joinpath(*_ACCOUNT_CACHE[sys.platform])
    theirs = (tmp_path / "acct").joinpath(*_ACCOUNT_CACHE[sys.platform])
    override = dict(_NO_CALLER_VALUE, XDG_CACHE_HOME=None)
    proc, report, _xdg = _witness_run(tmp_path, scratch, env_override=override,
                                      make_dirs=[mine, theirs])
    _assert_isolated(report, proc, tmp_path, theirs)
    _assert_passed(report, mine)


@needs_pwd
def test_nothing_is_set_without_an_installed_browser(tmp_path):
    """No candidate directory exists: the variable stays unset and the browser tests skip
    as before, now with their reason in `-rs`.
    MUTATION: drop the is_dir() check - red (the first candidate is set)."""
    scratch = tmp_path / "scratch-home"
    scratch.mkdir()
    proc, report, _xdg = _witness_run(tmp_path, scratch, env_override=_NO_CALLER_VALUE)
    _assert_isolated(report, proc, tmp_path, None)
    assert report["browsers"] is None
    assert report["skip_validate"] is None and report["skip_gc"] is None, report
    assert report["browsers_passed"] is False, report


@needs_pwd
def test_a_value_the_caller_set_is_kept(tmp_path):
    """A caller's PLAYWRIGHT_BROWSERS_PATH, a path or Playwright's "0" (the package-local
    browsers), reaches the tests unchanged even where a candidate directory exists.
    MUTATION: overwrite the variable unconditionally - red."""
    scratch = tmp_path / "scratch-home"
    scratch.mkdir()
    candidates = [tmp_path / "given-xdg_cache_home" / "ms-playwright",
                  tmp_path / "acct" / ".cache" / "ms-playwright",
                  tmp_path / "acct" / "Library" / "Caches" / "ms-playwright"]
    chosen = str(tmp_path / "chosen-browsers")
    for value in ("0", chosen):
        proc, report, _xdg = _witness_run(
            tmp_path, scratch, env_override=dict(_NO_CALLER_VALUE, PLAYWRIGHT_BROWSERS_PATH=value),
            make_dirs=candidates)
        _assert_isolated(report, proc, tmp_path, None)
        assert report["browsers"] == value
        # The caller chose the directory, so the skips are the caller's business too.
        assert report["skip_validate"] is None and report["skip_gc"] is None, report
        assert report["browsers_passed"] is False, report


# ── a real launch leaves the browsers directory as it was ───────────────────────

def _wanted_headless_shell():
    """The `chromium_headless_shell-<revision>` directory this Playwright launches by default,
    read from the browsers.json it ships."""
    import json

    import playwright

    listing = Path(playwright.__file__).parent / "driver" / "package" / "browsers.json"
    for browser in json.loads(listing.read_text(encoding="utf-8"))["browsers"]:
        if browser["name"] == "chromium-headless-shell":
            return f"chromium_headless_shell-{browser['revision']}"
    pytest.skip("this Playwright names no chromium-headless-shell")


def test_a_default_launch_writes_nothing_into_the_browsers_dir(tmp_path, monkeypatch):
    """A launch through Playwright's own executable, with the variables the pass-through set,
    writes no `DEPENDENCIES_VALIDATED` into the browser's directory (host validation writes
    it when it is missing or older than 30 days). The launch runs against a stand-in for the
    installed directory: every entry linked, the validation file left out, so nothing of
    the real one can change. Runs only where the pass-through found this Playwright's own
    headless shell and that shell starts: it is started by its path first (a launch by path
    never validates, so the probe writes nothing either), and a host that lacks Chromium's
    native libraries skips here, as `_launch_chromium` does, instead of failing below.
    MUTATION: drop the PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS line in the conftest - red
    (the file appears)."""
    import os

    import conftest
    from test_live_view_web import _headless_shells, _playwright_api, _skip_without_chromium

    sync_api = _playwright_api()
    if not conftest.PLAYWRIGHT_BROWSERS_PASSED:
        pytest.skip("the conftest passed no Playwright browsers through in this run")
    name = _wanted_headless_shell()
    installed = Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]) / name
    shells = [shell for shell in _headless_shells(installed.parent) if installed in shell.parents]
    if not (installed / "INSTALLATION_COMPLETE").is_file() or not shells:
        pytest.skip(f"{name} is not installed for this Playwright")
    with sync_api.sync_playwright() as pw:
        try:
            pw.chromium.launch(headless=True, executable_path=str(shells[0])).close()
        except Exception as exc:    # downloaded, but it cannot start on this host
            _skip_without_chromium(exc)
    stand_in = tmp_path / "ms-playwright" / name
    stand_in.mkdir(parents=True)
    try:
        for entry in installed.iterdir():
            if entry.name != "DEPENDENCIES_VALIDATED":
                (stand_in / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    except OSError as exc:      # Windows without the symlink privilege
        pytest.skip(f"cannot link the installed browser: {exc}")
    before = sorted(p.name for p in stand_in.iterdir())
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "ms-playwright"))
    with sync_api.sync_playwright() as pw:
        pw.chromium.launch(headless=True).close()
    assert sorted(p.name for p in stand_in.iterdir()) == before
    assert not (stand_in / "DEPENDENCIES_VALIDATED").exists()


def test_a_browser_that_cannot_start_skips_the_launch_test(tmp_path, monkeypatch):
    """A headless shell that is downloaded but cannot start (a host without Chromium's native
    libraries) makes the launch test skip with the one-line reason, not fail. Simulated: a
    stand-in install and a launcher that fails the way Playwright does; no browser runs.
    MUTATION: launch the probe without its skip - red (the launch error escapes)."""
    import conftest
    from test_live_view_web import REQUIRE_CHROMIUM, _playwright_api

    monkeypatch.delenv(REQUIRE_CHROMIUM, raising=False)
    sync_api = _playwright_api()
    installed = tmp_path / "browsers" / _wanted_headless_shell()
    shell = installed / "chrome-headless-shell-linux64" / "chrome-headless-shell"
    shell.parent.mkdir(parents=True)
    shell.write_bytes(b"")
    (installed / "INSTALLATION_COMPLETE").write_bytes(b"")
    monkeypatch.setattr(conftest, "PLAYWRIGHT_BROWSERS_PASSED", True)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(installed.parent))

    class _Chromium:
        def launch(self, **_kwargs):
            raise RuntimeError("BrowserType.launch: Host system is missing dependencies\n"
                               "  libnss3.so")

    class _Playwright:
        def __enter__(self):
            return type("PW", (), {"chromium": _Chromium()})()

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(sync_api, "sync_playwright", _Playwright)
    with pytest.raises(pytest.skip.Exception) as skipped:
        test_a_default_launch_writes_nothing_into_the_browsers_dir(tmp_path / "run", monkeypatch)
    assert str(skipped.value).startswith(
        "Playwright Chromium is not available: BrowserType.launch: Host system is missing "
        "dependencies; run "), skipped.value


# ── nothing in the tree runs Playwright's installer ─────────────────────────────
# With the pass-through, an install or uninstall from a test would download into, or delete
# from, the developer's real browsers directory. Hint strings that TELL a person to install
# are allowed, each by its exact text. Every literal below that would match is built from
# pieces ("play" "wright"), so this file is scanned like any other.
_PLAY = "play" "wright"
_INSTALL_RUN = re.compile(
    "|".join([_PLAY + r"[\s\"',]+(?:un)?install\b",  # shell line, or a list over any lines
              r"\bregistry\.(?:un)?install\(",        # the driver's own registry
              r"\bcompute_driver" r"_executable\b"]),  # the driver binary, run by hand
    re.IGNORECASE)
_INSTALL_HINTS = {
    ("vaf/tools/browser_agent.py", f"{_PLAY} install --with-deps chromium"),
    ("vaf/tools/browser_agent.py", f'"  {_PLAY} install --with-deps chromium\\n"'),
    ("tests/test_live_view_web.py",
     f'_INSTALL_HINT = ("run `python -m {_PLAY} install chromium` in the venv "'),
}


def _install_runs(files):
    """`path:line: text` for each run of the installer in `files` under vaf/, tests/ or
    scripts/. The whole text is matched, so a list split over lines is found too; a hit is
    reported, and allowed, by the line it starts on.
    Named limit: a call assembled at run time (a concatenated name, `shutil.which` of the
    binary), a comment between the items of a list and `runpy.run_module` of the package are
    not found; the guard catches the shapes code is usually written in."""
    hits = []
    for rel, path in files:
        if not rel.startswith(("vaf/", "tests/", "scripts/")):
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore")
        lines = text.split("\n")
        for match in _INSTALL_RUN.finditer(text):
            number = text.count("\n", 0, match.start()) + 1
            line = lines[number - 1].strip()
            if (rel, line) not in _INSTALL_HINTS:
                hits.append(f"{rel}:{number}: {line}")
    return hits


def test_no_tracked_file_runs_playwrights_installer():
    """No tracked file under vaf/, tests/ or scripts/, this one included, runs Playwright's
    installer or uninstaller; the person-facing hints are allowed by their exact text.
    MUTATION: add a list `["-m", "play" "wright", "install"]` written as one literal to a
    tracked test - red; drop a hint from the allowlist - red."""
    from test_public_repo_hygiene import _tracked_text_files

    files = list(_tracked_text_files())
    assert any(rel == "vaf/tools/browser_agent.py" for rel, _ in files)
    assert any(rel == "tests/test_playwright_browsers_pass_through.py" for rel, _ in files)
    hits = _install_runs(files)
    assert hits == [], ("a tracked file runs Playwright's installer, which now reaches the "
                        f"developer's real browsers directory: {hits}")


def test_the_installer_detector_detects(tmp_path):
    """The detector itself: each shape of a run is found, at the line it starts on, a hint
    outside the allowlist too; a file outside the scanned directories is not read.
    MUTATION: drop the list form from the pattern - red; scan line by line - red (the
    split list); drop `registry.install` - red; drop the driver lookup - red; misspell the
    word the pattern, the allowlist and the samples are built from - red (the pin below)."""
    assert _PLAY == "playwright"
    sample = tmp_path / "sample.py"
    shapes = [f'subprocess.run([sys.executable, "-m", "{_PLAY}", "install", "chromium"])',
              f"os.system('{_PLAY} uninstall --all')",
              "await registry." "install(executables)",
              f"{_PLAY.capitalize()} Install chromium",
              f'cmd = [sys.executable, "-m", "{_PLAY}",',
              '       "install"]',
              "subprocess.run([str(compute_driver" "_executable()[0]), 'install'])"]
    sample.write_text("\n".join(shapes) + f"\nprint('{_PLAY} is fine')\n", encoding="utf-8")
    found = [f"tests/sample.py:{n}: {shapes[n - 1].strip()}" for n in (1, 2, 3, 4, 5, 7)]
    assert _install_runs([("tests/sample.py", sample)]) == found
    assert _install_runs([("docs/sample.py", sample)]) == []


# ── the gates list their skips ───────────────────────────────────────────────────

def _code_lines(path):
    return [line for line in path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")]


def test_the_gate_pytest_lists_skips_and_keeps_its_scratch_home():
    """Stage 6 of scripts/ci_check.sh runs pytest with `-rs` (the skips grouped by location
    and reason with a count, so a gate that silently stops running a group of tests shows
    it), still under the scratch HOME and USERPROFILE, and the script never sets
    PLAYWRIGHT_BROWSERS_PATH itself (the conftest is the one copy of Playwright's rule).
    MUTATION: drop `-rs` - red; drop the scratch HOME - red; add an export of the
    variable - red; drop the VAF_REQUIRE_CHROMIUM line - red."""
    gate = REPO / "scripts" / "ci_check.sh"
    lines = _code_lines(gate)
    # Anchored on the stage name, not its number (see tests/test_web_build_gates.py).
    start = next(i for i, line in enumerate(lines) if "Pytest ===" in line)
    end = next(i for i in range(start + 1, len(lines)) if "===" in lines[i])
    stage = lines[start:end]
    run = next(i for i, line in enumerate(stage) if line.strip().startswith("pytest tests/"))
    assert "-rs" in stage[run].split(), stage[run]
    prefix = stage[run - 1]
    assert prefix.rstrip().endswith("\\"), prefix
    assert 'HOME="$VAF_CI_HOME"' in prefix.split() and 'USERPROFILE="$VAF_CI_HOME"' in prefix.split()
    assert not any(re.search(r"\bPLAYWRIGHT_BROWSERS_PATH=", line) for line in lines)
    # A machine without a Chromium hears of it: the tests fail with the install command, unless
    # the caller said 0, and then the gate warns.
    assert stage[run - 2].strip() == 'VAF_REQUIRE_CHROMIUM="${VAF_REQUIRE_CHROMIUM:-1}" \\', stage[run - 2]
    assert any("WARNING: VAF_REQUIRE_CHROMIUM=" in line for line in stage)


def test_the_hostile_run_lists_skips_and_still_hides_playwright(monkeypatch):
    """`python scripts/hostile_env.py` with no argument (stage 7 of the gate) runs pytest
    over tests/ with the GPU file left out, `-q` and `-rs`; playwright stays hidden, so its
    browsers do not matter there and the browser tests skip by design.
    A caller that asks for a Chromium does not reach that run, where the tests could only fail.
    MUTATION: drop `-rs` from the defaults - red; take playwright out of OPTIONAL_PACKAGES - red;
    drop VAF_REQUIRE_CHROMIUM from its environment - red."""
    from types import SimpleNamespace

    module = _hostile_module()
    monkeypatch.setattr(module, "_crlf_checkout_files", lambda: [])
    monkeypatch.setattr(module, "_venv_launcher", _no_launcher)
    monkeypatch.setattr(module, "_caseless_temp", _no_caseless)
    monkeypatch.setattr(sys, "argv", ["hostile_env.py"])
    seen = []

    def fake_run(command, cwd, env):
        seen.append(list(command))
        assert env["VAF_REQUIRE_CHROMIUM"] == "0"
        return SimpleNamespace(returncode=0)
    monkeypatch.setenv("VAF_REQUIRE_CHROMIUM", "1")
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module.main() == 0
    command = seen[-1]
    for arg in ("tests/", "--ignore=tests/test_gpu_inference.py", "-q", "-rs"):
        assert arg in command, (arg, command)
    assert "playwright" in module.OPTIONAL_PACKAGES


# ── the one job on GitHub that has a browser ─────────────────────────────────────

def _browser_job():
    import yaml

    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    return workflow["jobs"]["own-interface"]


def test_every_browser_test_runs_in_the_job_on_github():
    """Everywhere else on GitHub these tests skip, so a module that launches a browser and is not
    in the job's list never runs there. The modules without a browser that keep VAF usable for an
    interface of somebody else (the wire, its description, the test server for builders, the
    framework alone) are in it too, and the two that need the web packages this job installs
    (what a letter costs, what a hook names). A Python below 3.11 has no Playwright in the lock.
    MUTATION: take a file out of the job; `continue-on-error: true` or an `if:` on the job or a
    step; the switch out of the step's environment; the browser after the tests; the job's
    `permissions` - red."""
    job = _browser_job()
    text = str(job)
    assert "continue-on-error" not in text and "|| true" not in text
    assert job["permissions"] == {"contents": "read"}
    assert "if" not in job and not any("if" in step for step in job["steps"])
    runs = [step.get("run", "") for step in job["steps"]]
    (tests,) = [i for i, run in enumerate(runs) if run.startswith("pytest ")]
    (browser,) = [i for i, run in enumerate(runs) if f"{_PLAY} " "install" in run]
    (packages,) = [i for i, run in enumerate(runs) if run.startswith("npm ci")]
    assert max(browser, packages) < tests
    assert job["steps"][tests]["env"] == {"VAF_REQUIRE_CHROMIUM": "1"}
    listed = {word for word in runs[tests].split() if word.startswith("tests/")}
    launching = {f"tests/{path.name}" for path in (REPO / "tests").glob("*.py")
                 if re.search(r"\b_launch_chromium\b|\bsync_playwright\(|\bdef test_\w+\([^)]*\bchromium\b",
                              "\n".join(_code_lines(path)))}
    assert {"tests/test_older_web_ui.py", "tests/test_own_web_ui.py"} <= launching
    assert listed == launching | {
        "tests/test_wire_contract_snapshot.py", "tests/test_build_your_own_ui_doc.py",
        "tests/test_ui_try.py", "tests/test_http_routes_promised.py",
        "tests/test_slim_base_import.py", "tests/test_engine_upward_calls_ratchet.py",
        "tests/test_hook_dependencies_web.py", "tests/test_typing_render_cost_web.py"}
    versions = [step["with"]["python-version"] for step in job["steps"] if "setup-python" in step.get("uses", "")]
    assert [tuple(int(n) for n in version.split(".")) >= (3, 11) for version in versions] == [True]


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs on Linux")
@pytest.mark.parametrize("body, code", [
    ("def test_a(): pass", 0),
    ("import pytest\ndef test_a(): pass\ndef test_b(): pytest.skip('no reason')", 1),
])
def test_the_job_fails_on_a_skipped_test(tmp_path, body, code):
    """The job's last step, run as it is written on a real report: green when every test ran, red
    when one skipped. MUTATION: search for `skipped=` alone; leave out the `exit 1` - red."""
    import os
    import subprocess

    (step,) = [s["run"] for s in _browser_job()["steps"] if "skipped=" in s.get("run", "")]
    sample = tmp_path / "test_sample.py"
    sample.write_text(body, encoding="utf-8")
    report = tmp_path / "interface-tests.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path),
                    f"--junitxml={report}", str(sample)], cwd=tmp_path, check=True, capture_output=True, timeout=120,
                   env={key: value for key, value in os.environ.items() if key != "PYTEST_ADDOPTS"})
    done = subprocess.run(["bash", "-e", "-c", step], env=dict(os.environ, RUNNER_TEMP=str(tmp_path)),
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == code, done.stdout + done.stderr
