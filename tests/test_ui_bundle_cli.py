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

from member_save import admin_only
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


def test_show_names_the_sign_in_page_in_use(tmp_path, monkeypatch):
    """Whose sign-in page a visitor meets: the folder's, VAF's beside it, or none because
    VAF's own is not there; nothing for VAF's own interface. MUTATION: one line for all - red."""
    own = tmp_path / "out"
    monkeypatch.setattr(ui_bundle, "own_bundle_dir", lambda: own)
    folder = make_bundle(tmp_path / "mine", login=False)
    assert "Sign-in" not in _ui("show").output
    assert _ui("set", str(folder)).exit_code == 0
    shown = _ui("show").output
    assert "Sign-in: none, your pages are shown without one\n" in shown
    assert "VAF builds it when it starts" in shown and "only its pages need" not in shown
    monkeypatch.setattr(ui_bundle, "is_packaged_install", lambda: True)
    assert "put a login.html into the folder" in _ui("show").output
    monkeypatch.setattr(ui_bundle, "is_packaged_install", lambda: False)
    make_bundle(own)
    assert "Sign-in: VAF's own page" in _ui("show").output
    assert "only its pages need a sign-in" in " ".join(_ui("show").output.split())
    (folder / "login.html").write_text("<html>mine</html>", encoding="utf-8")
    assert "Sign-in: your own page" in _ui("show").output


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
    """MUTATION: drop the protected-roots check - red (the home folder holds ~/.vaf, and has
    an index.html here or not: the protected folders are asked first)."""
    _refused("~", "it is your home folder")


def test_set_refuses_the_checkout():
    """The checkout holds the source and web/out; serving it would publish every file."""
    _refused(ROOT, "it is VAF's checkout")


def test_set_refuses_a_folder_that_contains_the_home_folder(tmp_path, monkeypatch):
    home = tmp_path / "parent" / "user"
    home.mkdir(parents=True)
    make_bundle(tmp_path / "parent")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    _refused(tmp_path / "parent", "it contains your home folder")


@pytest.fixture
def scratch_roots(tmp_path, monkeypatch):
    """VAF's roots in a scratch folder, never the machine's."""
    from vaf.core import data_stores
    state = tmp_path / "state" / ".vaf"
    named = {"app": state, "vaf": state, "data": tmp_path / "state" / "data",
             "config": tmp_path / "state" / "config",
             "projects": tmp_path / "Documents" / "VAF_Projects"}
    for folder in named.values():
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(data_stores, "roots", lambda: dict(named))
    return named


@pytest.mark.parametrize("row", ["ui-test-folder", "skills/x", "workflows/x", "custom_tools/x"])
def test_set_refuses_vafs_own_state(scratch_roots, row):
    """VAF's state folder itself and a built folder in any row inside it, the rows the agent's
    file tools may read included (skills, workflows, custom tools): served, every file there
    would go to every admitted device without a sign-in. MUTATION: ask is_vaf_state with
    mode="read" - red on the readable rows."""
    state = scratch_roots["vaf"]
    _refused(state, "it is VAF's app folder")
    _refused(make_bundle(state / row), "VAF's own state")
    _refused(make_bundle(scratch_roots["data"] / row), "VAF's own state")


def test_set_refuses_the_projects_folder_and_what_it_holds(scratch_roots):
    """Every account's project trees, which each account's agent writes: a page from there
    would run that agent's script with every account's sign-in. MUTATION: leave the projects
    root out of the protected folders - red."""
    projects = scratch_roots["projects"]
    _refused(make_bundle(projects.parent), "it contains the projects folder")
    _refused(make_bundle(projects / "ab12cd34" / "chat" / "site"), "lies inside the projects folder")


def test_set_refuses_an_entry_page_that_leads_out_of_the_folder(tmp_path):
    """The entry page is checked by the rule that serves it: a link to a file outside the
    folder is no index.html. MUTATION: check with is_file() again - red."""
    import os
    folder = make_bundle(tmp_path / "mine")
    (folder / "index.html").unlink()
    outside = tmp_path / "outside.html"
    outside.write_text("<html>outside</html>", encoding="utf-8")
    try:
        os.symlink(outside, folder / "index.html")
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks on this machine")
    _refused(folder, "no index.html")


def test_a_refused_folder_is_served_once_it_is_built(tmp_path, monkeypatch):
    """A folder named before its build produced index.html is checked again after
    REFUSAL_RECHECK_S, so building it is enough. MUTATION: keep a refusal for good - red."""
    folder = tmp_path / "later"
    folder.mkdir()
    Config.set(ui_bundle.CONFIG_KEY, str(folder))
    assert ui_bundle.current_bundle().refused == "it holds no index.html"
    make_bundle(folder)
    monkeypatch.setattr(ui_bundle, "REFUSAL_RECHECK_S", 0.0)
    bundle = ui_bundle.current_bundle()
    assert bundle.source == "custom" and bundle.refused is None


def test_reset_goes_back_to_vafs_own(tmp_path):
    folder = make_bundle(tmp_path / "mine")
    assert _ui("set", str(folder)).exit_code == 0
    result = _ui("reset")
    assert result.exit_code == 0 and "its own web interface again" in result.output
    assert _stored() == ""
    assert ui_bundle.current_bundle().source == "own"
    shown = _ui("show")
    assert "VAF's own" in shown.output


def test_show_says_why_a_configured_folder_is_not_served(tmp_path, caplog):
    """A value a hand edit of config.json left: VAF serves its own and `show` says why, once,
    as a sentence and not as a log line before it. MUTATION: drop quiet in show - red."""
    import logging
    Config.set(ui_bundle.CONFIG_KEY, str(tmp_path / "gone"))
    with caplog.at_level(logging.WARNING, logger=ui_bundle.logger.name):
        shown = _ui("show")
    assert shown.exit_code == 0
    assert "is not served: the folder does not exist" in shown.output.replace("\n", " ")
    assert not [r for r in caplog.records if r.name == ui_bundle.logger.name]
    bundle = ui_bundle.current_bundle()
    assert bundle.source == "own" and bundle.refused == "the folder does not exist"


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
    assert admin_only(ui_bundle.CONFIG_KEY)
