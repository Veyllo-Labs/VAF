# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Playwright's installed browsers reach the suite through its own isolation, read-only.

tests/conftest.py moves XDG_CACHE_HOME and LOCALAPPDATA into an empty directory at import,
and Playwright looks for its browsers under exactly that cache. Without the pass-through
every local run, the CI gate included, skipped the tests that drive a real Chromium
(`_launch_chromium` in tests/test_live_view_web.py), and the gate printed only a count.
These tests pin the path rule, its place before the redirect, the home it falls back to,
and that the gate and the hostile run name every skip with its reason.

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
# The caller's own PLAYWRIGHT_BROWSERS_PATH (this very run may carry one, set by the
# conftest) is removed from the child, or every case below would be the caller case.
_NO_CALLER_VALUE = {"PLAYWRIGHT_BROWSERS_PATH": None}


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
    MUTATION: move the pass-through below the ISOLATED_ENV_AXES loop - red (None)."""
    scratch = tmp_path / "scratch-home"
    scratch.mkdir()
    browsers = tmp_path / "given-xdg_cache_home" / "ms-playwright"
    proc, report, _xdg = _witness_run(tmp_path, scratch, env_override=_NO_CALLER_VALUE,
                                      make_dirs=[browsers])
    _assert_isolated(report, proc, tmp_path, browsers)
    assert report["browsers"] == str(browsers)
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
    assert report["browsers"] == str(browsers)
    assert Path(report["home"]) == scratch

    proc, report, _xdg = _witness_run(tmp_path, account, env_override=override)
    _assert_isolated(report, proc, tmp_path, browsers)
    assert report["browsers"] == str(browsers)
    home = Path(report["home"])
    assert home != account and any(part.startswith("vaf-test-") for part in home.parts), home
    # The account home holds nothing but the browsers directory the test made.
    parts = _ACCOUNT_CACHE[sys.platform]
    assert _files_under(account) == ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]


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
        proc, report, _xdg = _witness_run(tmp_path, scratch,
                                          env_override={"PLAYWRIGHT_BROWSERS_PATH": value},
                                          make_dirs=candidates)
        _assert_isolated(report, proc, tmp_path, None)
        assert report["browsers"] == value


# ── the gates name every skip ────────────────────────────────────────────────────

def _code_lines(path):
    return [line for line in path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")]


def test_the_gate_pytest_lists_skips_and_keeps_its_scratch_home():
    """Stage 6 of scripts/ci_check.sh runs pytest with `-rs` (each skip with its reason, so a
    gate that silently stops running a group of tests shows it), still under the scratch
    HOME and USERPROFILE, and the script never sets PLAYWRIGHT_BROWSERS_PATH itself (the
    conftest is the one copy of Playwright's rule).
    MUTATION: drop `-rs` - red; drop the scratch HOME - red; add an export of the
    variable - red."""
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


def test_the_hostile_run_lists_skips_and_still_hides_playwright(monkeypatch):
    """`python scripts/hostile_env.py` with no argument (stage 7 of the gate) runs pytest
    over tests/ with the GPU file left out, `-q` and `-rs`; playwright stays hidden, so its
    browsers do not matter there and the browser tests skip by design.
    MUTATION: drop `-rs` from the defaults - red; take playwright out of OPTIONAL_PACKAGES - red."""
    from types import SimpleNamespace

    module = _hostile_module()
    monkeypatch.setattr(module, "_crlf_checkout_files", lambda: [])
    monkeypatch.setattr(module, "_venv_launcher", _no_launcher)
    monkeypatch.setattr(module, "_caseless_temp", _no_caseless)
    monkeypatch.setattr(sys, "argv", ["hostile_env.py"])
    seen = []

    def fake_run(command, cwd, env):
        seen.append(list(command))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module.main() == 0
    command = seen[-1]
    for arg in ("tests/", "--ignore=tests/test_gpu_inference.py", "-q", "-rs"):
        assert arg in command, (arg, command)
    assert "playwright" in module.OPTIONAL_PACKAGES
