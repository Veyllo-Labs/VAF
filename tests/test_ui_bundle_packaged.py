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


def _show() -> str:
    result = CliRunner().invoke(server_cmd.app, ["ui", "show"])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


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


def test_a_package_without_the_interface_says_what_to_install(tmp_path, monkeypatch, _clean):
    """A wheel built from a checkout without staging: 503, the PyPI command and `vaf server ui
    set` on this machine, nothing about npm or a build, the generic sentence elsewhere, and no
    build at the services start or at a page. MUTATIONS: drop the packaged branch of
    _unavailable (the npm advice returns); drop the packaged guard of start_build_if_missing
    (the build starts) - red."""
    packaged = _site(tmp_path, monkeypatch, built=False)
    assert ui_bundle.start_build_if_missing() is False
    here = TestClient(shared_app(), client=LOCAL).get("/settings")
    assert here.status_code == 503
    text = html.unescape(" ".join(here.text.split()))
    assert "This VAF package carries no web interface" in text
    assert str(packaged) in text
    assert 'pip install -U --pre "vaf[server]"' in text
    assert '"vaf server ui set <folder>"' in text
    assert "npm" not in text and "build it" not in text.lower() and "builds it" not in text
    there = _lan(monkeypatch).get("/")
    assert there.status_code == 503
    assert "not available yet" in there.text and str(packaged) not in there.text
    assert "pip install" not in there.text
    assert ui_bundle.build_state()["state"] == "idle" and _clean == []


def test_source_tree_ignores_a_staged_bundle(tmp_path, monkeypatch, _clean):
    """A checkout where the release script staged vaf/web_ui keeps serving web/out, and a
    missing web/out is built as before. MUTATION: prefer vaf/web_ui when it exists - red."""
    tree = tmp_path / "checkout"
    (tree / "vaf").mkdir(parents=True)
    (tree / "vaf" / "version.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
    (tree / "requirements.txt").write_text("", encoding="utf-8")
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
    _site(tmp_path, monkeypatch, built=False)
    shown = _show()
    assert ("State: not in this package; install a VAF release from PyPI or serve your own "
            "with `vaf server ui set <folder>`") in shown
    assert "npm" not in shown and "VAF builds it" not in shown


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
