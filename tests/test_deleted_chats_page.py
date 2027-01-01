# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The page's half of the deleted chats: its reading of the setting is the server's, and what its
dialogs say leads to the place that exists."""
import json
from pathlib import Path

import pytest

from test_live_view_web import _run
from vaf.core import deleted_chats
from vaf.core.config import Config

ROOT = Path(__file__).resolve().parents[1]
MESSAGES = sorted((ROOT / "web" / "messages").glob("*.json"))
VALUES = [30, 0, 1, 365, 366, 99999, "7", " 7 ", 30.0, -1, 0.5, True, False, None, "", "soon", "-3", "1.0", [], {}]


def test_the_page_reads_the_setting_like_the_server(tmp_path, monkeypatch):
    """What it shows and when it asks. MUTATION: let it read a negative value as 0, or ask for a
    longer time as well."""
    pairs = "[[30,7],[7,30],[30,30],[30,0],[0,30],['x',365],[30,'x'],[undefined,7]]"
    said = _run(ROOT / "web" / "lib" / "deletedChats.ts",
                f"{{read: {json.dumps(VALUES)}.map(v => m.readKeepDays(v)),"
                f" shorter: {pairs}.map(([a, b]) => m.isShorter(a, b))}}")
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    server = []
    for value in VALUES:
        Config.CONFIG_FILE.write_text(json.dumps({deleted_chats.SETTING: value}), encoding="utf-8")
        server.append(deleted_chats.keep_days())
    assert said["read"] == server
    assert said["shorter"] == [True, False, False, True, False, True, False, True]


@pytest.mark.parametrize("path", MESSAGES, ids=lambda p: p.stem)
def test_the_dialog_names_the_way_to_the_archive(path):
    """In the words of the tab and the button, in every language. MUTATION: rename the tab alone."""
    texts = json.loads(path.read_text(encoding="utf-8"))
    settings, said = texts["settings"], texts["deletedChats"]
    way = " > ".join((settings["title"], settings["tabs"]["persona"], settings["persona"]["archive"]))
    for key in ("bodyArchive", "bodyDays"):
        assert way in said[key], key
    assert said["view"] in said["archiveBodyDays"]
    assert "{title}" in said["bodyGone"] and "{until}" in said["row"]


def test_every_deletion_of_the_page_says_what_was_chosen():
    """The chosen `for_good` reaches the message and the route, and the setting is saved only through
    the question. MUTATION: drop one of the three."""
    page = (ROOT / "web" / "app" / "page.tsx").read_text(encoding="utf-8")
    modal = (ROOT / "web" / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    assert "...(target.forGood ? { for_good: true } : {})" in page
    assert "performChatDelete({ ...chatToDelete, ...deleteChoice, confirmed: true })" in page
    assert "archiveChoice.forGood ? '?for_good=true' : ''" in modal
    assert "onClick={handleSave}" not in modal and modal.count("localConfig[KEEP_DAYS_KEY], handleSave)") == 1
