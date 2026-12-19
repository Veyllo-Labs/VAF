# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf server ui show|set|reset`: the one writer of `web_ui_dir`, the folder VAF's server
serves as the web interface instead of its own `web/out` (vaf/harness/ui_bundle.py).

Everything in that folder is served to every client the admission lets in, without a sign-in
for its files, so the command refuses a folder that is or contains VAF's state, the home folder
or the checkout, and one that is not a built interface. A settings save cannot write the key
(`Config.ROUTE_OWNED_KEYS`): a stolen session would point every account's pages at a folder of
its choice. Synthetic paths only.
"""
import asyncio
import copy
import types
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


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """No folder configured, an empty memo, and VAF's own folder a missing one."""
    Config.set(ui_bundle.CONFIG_KEY, "")
    monkeypatch.setattr(ui_bundle, "_memo", {})
    yield
    Config.set(ui_bundle.CONFIG_KEY, "")


def _ui(*args):
    return CliRunner().invoke(server_cmd.app, ["ui", *args])


def _stored():
    return Config.get(ui_bundle.CONFIG_KEY, "")


def test_set_accepts_a_built_folder_and_the_server_serves_it_at_once(tmp_path):
    """The resolved absolute path is stored, and the running server serves the folder at the
    next request, without a restart."""
    folder = make_bundle(tmp_path / "mine")
    (folder / "index.html").write_text("<html>my own interface</html>", encoding="utf-8")
    result = _ui("set", str(folder / ".." / "mine"))
    assert result.exit_code == 0, result.output
    assert _stored() == str(folder.resolve())
    assert "next page load" in result.output and "Every file in the folder" in result.output
    client = TestClient(shared_app(), client=("127.0.0.1", 50000))
    page = client.get("/", headers={"Cookie": "vaf_token=a.b.c"}, follow_redirects=False)
    # The folder has a login page, so the gate runs; its own login page is what is served.
    assert page.status_code == 307
    assert ">login<" in client.get("/login").text
    shown = _ui("show")
    assert shown.exit_code == 0
    assert "your own" in shown.output and str(folder.resolve()) in shown.output.replace("\n", "")
    assert "built" in shown.output and "http://localhost:" in shown.output


def test_set_resolves_a_relative_path_against_the_working_folder(tmp_path, monkeypatch):
    make_bundle(tmp_path / "rel")
    monkeypatch.chdir(tmp_path)
    assert _ui("set", "rel").exit_code == 0
    assert _stored() == str((tmp_path / "rel").resolve())


def _refused(folder, why):
    before = _stored()
    result = _ui("set", str(folder))
    assert result.exit_code == 1, result.output
    assert why in result.output.replace("\n", " "), result.output
    assert "Nothing was changed" in result.output
    assert _stored() == before


def test_set_refuses_a_missing_folder(tmp_path):
    _refused(tmp_path / "nope", "does not exist")


def test_set_refuses_a_relative_path_that_does_not_resolve(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _refused("not/here", "does not exist")


def test_set_refuses_a_folder_without_an_index(tmp_path):
    (tmp_path / "empty").mkdir()
    _refused(tmp_path / "empty", "no index.html")


def test_set_refuses_the_file_system_root():
    _refused(Path(ROOT.anchor), "root of the file system")


def test_set_refuses_the_home_folder():
    """MUTATION: drop the "contains a state root" check - red (the home folder holds
    ~/.vaf, and has an index.html here or not: the containment is asked first)."""
    _refused("~", "contains")


def test_set_refuses_the_checkout():
    """The checkout holds the source and web/out; serving it would publish every file."""
    _refused(ROOT, "contains")


def test_set_refuses_vafs_own_state(tmp_path, monkeypatch):
    """VAF's state folder itself (it contains a state root: itself) and a built folder inside
    it (is_vaf_state, read mode). A scratch state root, never the machine's."""
    from vaf.core import data_stores
    state = tmp_path / "state" / ".vaf"
    named = {"app": state, "vaf": state, "data": tmp_path / "state" / "data",
             "config": tmp_path / "state" / "config", "projects": tmp_path / "projects"}
    monkeypatch.setattr(data_stores, "roots", lambda: dict(named))
    inside = make_bundle(state / "ui-test-folder")
    _refused(state, "contains")
    _refused(inside, "VAF's own state")


def test_reset_goes_back_to_vafs_own(tmp_path):
    folder = make_bundle(tmp_path / "mine")
    assert _ui("set", str(folder)).exit_code == 0
    result = _ui("reset")
    assert result.exit_code == 0 and "its own web interface again" in result.output
    assert _stored() == ""
    assert ui_bundle.current_bundle().source == "own"
    shown = _ui("show")
    assert "VAF's own" in shown.output


def test_show_says_why_a_configured_folder_is_not_served(tmp_path):
    """A value a hand edit of config.json left: VAF serves its own and `show` says why."""
    Config.set(ui_bundle.CONFIG_KEY, str(tmp_path / "gone"))
    bundle = ui_bundle.current_bundle()
    assert bundle.source == "own" and bundle.refused == "the folder does not exist"
    shown = _ui("show")
    assert shown.exit_code == 0
    assert "is not served: the folder does not exist" in shown.output.replace("\n", " ")


# ── a settings save cannot write it ───────────────────────────────────────────────

@pytest.fixture
def stored(monkeypatch):
    state = {ui_bundle.CONFIG_KEY: "", "server_mode": False}
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: copy.deepcopy(state)))
    monkeypatch.setattr(Config, "save", classmethod(
        lambda cls, cfg: (state.clear(), state.update(copy.deepcopy(cfg)))[0]))
    return state


@pytest.mark.parametrize("user", [
    {"role": "user", "user_scope_id": "ab12cd34-0000-4000-8000-000000000001", "username": "alice"},
    {"role": "admin", "user_scope_id": "ab12cd34-0000-4000-8000-0000000000aa", "username": "Admin"},
])
def test_web_save_cannot_write_web_ui_dir(stored, user):
    """PATCH /api/config for a non-admin AND an admin leaves it as it was.
    MUTATION: take the key out of Config.ROUTE_OWNED_KEYS - red."""
    from vaf.api import config_routes
    request = types.SimpleNamespace(state=types.SimpleNamespace(user=user))
    asyncio.run(config_routes.patch_config({ui_bundle.CONFIG_KEY: "/srv/planted",
                                            "tts_auto_speak": True}, request, user))
    assert stored[ui_bundle.CONFIG_KEY] == ""
    assert Config.ROUTE_OWNED_KEYS[ui_bundle.CONFIG_KEY] == "vaf server ui"
    assert Config.without_route_owned_keys({ui_bundle.CONFIG_KEY: "/x"}, stored={}) == {}
    assert Config.is_global_config_key(ui_bundle.CONFIG_KEY)
