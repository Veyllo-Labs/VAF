# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A pip install serves the web interface the release ships inside the package.

In a pip install the folder above ``vaf/`` is site-packages: it has no ``web/``, no npm build
can run there, and ``site-packages/web/out`` is a folder every installed distribution shares.
So VAF's own interface is ``vaf/web_ui`` (``ui_bundle.PACKAGED_BUNDLE_DIR``) there, decided by
the layout (``update_check.is_source_tree``), and is never built. A source tree keeps serving
and building ``web/out``. The installed wheel itself is probed in
tests/test_wheel_ships_runtime_assets.py; here the layout is faked by ``checkout_root``.
"""
import html
import logging
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from server_app import shared_app
from ui_bundle_fixture import make_bundle

from vaf.cli.cmd import server as server_cmd
from vaf.core.config import Config
from vaf.harness import ui_bundle

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ("127.0.0.1", 50000)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """No folder of one's own, an empty memo, the build idle and the REAL build starter (the
    suite stubs it), whose build thread only records that it ran."""
    Config.set(ui_bundle.CONFIG_KEY, "")
    monkeypatch.setattr(ui_bundle, "_memo", {})
    monkeypatch.setitem(ui_bundle._build, "state", "idle")
    monkeypatch.setattr(ui_bundle, "_packaged_warned", False)
    monkeypatch.setattr(ui_bundle, "start_build_if_missing",
                        ui_bundle._real_start_build_if_missing)
    builds = []
    monkeypatch.setattr(ui_bundle, "_run_build", lambda: builds.append("build"))
    yield builds
    Config.set(ui_bundle.CONFIG_KEY, "")


def _site(tmp_path, monkeypatch, *, built=True) -> Path:
    """A pip install's layout: site-packages holds vaf/ (with version.py) and no
    requirements.txt; vaf/web_ui is the staged interface, or missing."""
    site = tmp_path / "site-packages"
    (site / "vaf").mkdir(parents=True)
    (site / "vaf" / "version.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
    packaged = site / "vaf" / "web_ui"
    if built:
        make_bundle(packaged)
    monkeypatch.setattr(ui_bundle, "checkout_root", lambda: site)
    monkeypatch.setattr(ui_bundle, "PACKAGED_BUNDLE_DIR", packaged)
    return packaged


def _lan(monkeypatch):
    """A client on the local network, with Local Network on so it is admitted."""
    real_get_bool = Config.get_bool.__func__
    monkeypatch.setattr(Config, "get_bool", classmethod(
        lambda cls, key, default=False: True if key == "local_network_enabled"
        else real_get_bool(cls, key, default)))
    return TestClient(shared_app(), client=("192.168.1.50", 40000))


def _show_raw() -> str:
    result = CliRunner().invoke(server_cmd.app, ["ui", "show"])
    assert result.exit_code == 0, result.output
    return result.output


def _show() -> str:
    return " ".join(_show_raw().split())


def test_this_checkout_is_a_source_tree():
    assert ui_bundle.is_packaged_install() is False
    assert ui_bundle.own_bundle_dir() == ROOT / "web" / "out"


def test_a_pip_install_serves_the_packaged_bundle(tmp_path, monkeypatch, _clean):
    """The page, its nonce, its headers and the year-long cache of VAF's own assets come from
    vaf/web_ui. MUTATION: own_bundle_dir back to web/out only - red."""
    packaged = _site(tmp_path, monkeypatch)
    assert ui_bundle.is_packaged_install() is True
    assert ui_bundle.own_bundle_dir() == packaged
    bundle = ui_bundle.current_bundle()
    assert bundle.source == "own" and bundle.root == packaged
    assert ui_bundle.start_build_if_missing() is False
    client = TestClient(shared_app(), client=LOCAL)
    page = client.get("/login")
    assert page.status_code == 200 and ">login<" in page.text
    assert page.text.count("<script nonce=") == 6
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["cache-control"] == "no-store"
    assert "nonce-" in page.headers["content-security-policy-report-only"]
    asset = client.get("/_next/static/chunks/page.js")
    assert asset.status_code == 200 and asset.headers["cache-control"] == ui_bundle.CACHE_IMMUTABLE
    assert ui_bundle.build_state()["state"] == "idle" and _clean == []


def test_a_package_without_the_interface_says_what_to_install(tmp_path, monkeypatch, _clean,
                                                              caplog):
    """A wheel built from a checkout without staging: 503, the PyPI command and `vaf server ui
    set` on this machine, nothing about npm or a build; another device reads that this
    installation carries none (nothing will bring it, so no "yet") and that the log says
    why, and the log says it once per process; no build at the services start or at a page.
    MUTATIONS: drop the packaged branch of _unavailable (the npm advice returns); drop the
    packaged guard of start_build_if_missing (the build starts); drop the warning; warn on
    every call; give another device the generic text - red."""
    packaged = _site(tmp_path, monkeypatch, built=False)
    caplog.set_level(logging.WARNING, logger=ui_bundle.logger.name)
    assert ui_bundle.start_build_if_missing() is False
    here = TestClient(shared_app(), client=LOCAL).get("/settings")
    assert here.status_code == 503
    text = html.unescape(" ".join(here.text.split()))
    assert "This VAF package carries no web interface" in text
    assert str(packaged) in text
    assert 'pip install -U --force-reinstall --pre "vaf[server]"' in text
    assert '"vaf server ui set <folder>"' in text
    assert "npm" not in text and "build it" not in text.lower() and "builds it" not in text
    there = _lan(monkeypatch).get("/")
    assert there.status_code == 503
    remote = " ".join(there.text.split())
    assert "This VAF installation carries no web interface" in remote and "yet" not in remote
    assert "in its log" in remote
    assert str(packaged) not in there.text and "pip install" not in there.text
    warned = [r for r in caplog.records if "carries no web interface" in r.getMessage()]
    assert len(warned) == 1, [r.getMessage() for r in warned]
    message = warned[0].getMessage()
    assert str(packaged) in message and ui_bundle.PACKAGED_REINSTALL in message
    assert "vaf server ui set <folder>" in message
    assert ui_bundle.build_state()["state"] == "idle" and _clean == []


def test_a_folder_of_ones_own_in_a_pip_install_borrows_the_packaged_sign_in(
        tmp_path, monkeypatch, _clean):
    """With the packaged interface its sign-in page is lent; without it the folder is served
    ungated, `/login` says what to do about it, and nothing is ever built. MUTATIONS: build in
    a pip install; keep the 503 page silent about the login.html - red."""
    packaged = _site(tmp_path, monkeypatch)
    custom = make_bundle(tmp_path / "mine", login=False)
    Config.set(ui_bundle.CONFIG_KEY, str(custom))
    client = TestClient(shared_app(), client=LOCAL)
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert ">login<" in client.get("/login").text
    (packaged / "index.html").unlink()
    assert client.get("/", follow_redirects=False).status_code == 200
    page = client.get("/login")
    assert page.status_code == 503
    assert "a login.html in the folder" in html.unescape(" ".join(page.text.split()))
    assert ui_bundle.start_build_if_missing() is False
    assert ui_bundle.build_state()["state"] == "idle" and _clean == []


def test_a_foreign_requirements_file_in_site_packages_keeps_it_a_pip_install(tmp_path,
                                                                            monkeypatch):
    """Another distribution may drop a requirements.txt at the top of site-packages; without
    the web sources that is still no source tree, and site-packages/web/out is never read.
    MUTATION: decide by is_source_tree alone - red."""
    packaged = _site(tmp_path, monkeypatch)
    site = packaged.parents[1]
    (site / "requirements.txt").write_text("requests\n", encoding="utf-8")
    make_bundle(site / "web" / "out")
    assert ui_bundle.is_packaged_install() is True
    assert ui_bundle.own_bundle_dir() == packaged


def test_source_tree_ignores_a_staged_bundle(tmp_path, monkeypatch, _clean):
    """A checkout where the release script staged vaf/web_ui keeps serving web/out, and a
    missing web/out is built as before. MUTATION: prefer vaf/web_ui when it exists - red."""
    tree = tmp_path / "checkout"
    (tree / "vaf").mkdir(parents=True)
    (tree / "vaf" / "version.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
    (tree / "requirements.txt").write_text("", encoding="utf-8")
    (tree / "web").mkdir()
    (tree / "web" / "package.json").write_text('{"name": "vaf-web-ui"}', encoding="utf-8")
    staged = make_bundle(tree / "vaf" / "web_ui")
    monkeypatch.setattr(ui_bundle, "checkout_root", lambda: tree)
    monkeypatch.setattr(ui_bundle, "PACKAGED_BUNDLE_DIR", staged)
    assert ui_bundle.is_packaged_install() is False
    assert ui_bundle.own_bundle_dir() == tree / "web" / "out"
    assert ui_bundle.start_build_if_missing() is True
    assert ui_bundle.build_state()["state"] == "building"
    make_bundle(tree / "web" / "out")
    assert ui_bundle.current_bundle().root == tree / "web" / "out"
    assert "VAF's checkout" in (ui_bundle.custom_dir_refusal(str(tmp_path)) or "")


def test_ui_show_in_a_pip_install(tmp_path, monkeypatch):
    """MUTATION: keep the source tree's State line for a pip install - red."""
    _site(tmp_path, monkeypatch)
    shown = _show()
    assert "State: built (shipped with the package)" in shown
    assert "npm" not in shown and "VAF builds it" not in shown


def test_ui_show_in_a_pip_install_without_the_interface(tmp_path, monkeypatch):
    """The 503 page's two ways out, each on an indented line of its own that fits 80 columns.
    MUTATION: one long State line (it wraps to column 0) - red."""
    _site(tmp_path, monkeypatch, built=False)
    raw = _show_raw()
    lines = raw.splitlines()
    state = next(i for i, line in enumerate(lines) if "State:" in line)
    assert lines[state] == "  State:   not in this package (it was built without the web interface)"
    assert lines[state + 1].strip() == 'From PyPI: pip install -U --force-reinstall --pre "vaf[server]"'
    assert lines[state + 2].strip() == "Your own:  vaf server ui set <folder>"
    assert all(line.startswith("  ") for line in lines[state:state + 4]), lines
    assert "npm" not in raw and "VAF builds it" not in raw


def test_ui_show_in_a_source_tree_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_bundle, "own_bundle_dir", lambda: tmp_path / "missing" / "out")
    shown = _show()
    assert ("State: not built; VAF builds it when it starts (or run `cd web && npm run build`)"
            in shown)
    make_bundle(tmp_path / "missing" / "out")
    assert "State: built Address:" in _show()


def test_a_folder_holding_the_installation_is_refused_by_its_name(tmp_path, monkeypatch):
    """In a pip install the folder above vaf/ is the installation, not a checkout."""
    _site(tmp_path, monkeypatch)
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    why = ui_bundle.custom_dir_refusal(str(tmp_path)) or ""
    assert "VAF's installation folder" in why and "checkout" not in why
