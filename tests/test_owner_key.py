# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The machine owner is one person to every store kept by account, however a caller names them:
no scope, "default", or their own scope (`thinking_mode.scope_storage_key`, `scope_data_id`)."""
import json
import time

import pytest

from vaf.core import (config, cost, last_interaction, thinking_suggestions, thinking_workspace,
                      trust, user_notifications)
from vaf.core.platform import Platform

OWNER = "11111111-2222-4333-8444-555555555555"
ALICE = "aaaaaaaa-2222-4333-8444-555555555555"
OWNERS = [None, "default", OWNER, f" {OWNER} "]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for name in ("vaf_dir", "data_dir", "config_dir"):
        monkeypatch.setattr(Platform, name, staticmethod(lambda: tmp_path))
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: OWNER)
    return tmp_path


# The function, what it answers for the owner, for a blank scope and for another account.
KEYS = {
    "workspace": (thinking_workspace._scope_key, "default", "", ALICE),
    "cost": (cost._scope_key, "default", "default", ALICE),
    "trust": (trust._scope_key, "default", "default", ALICE),
    "notifications": (user_notifications._safe_scope_key, "default", "default", ALICE),
    "last interaction": (last_interaction._key, "default", "", ALICE),
    "suggestions": (lambda s: thinking_suggestions._suggestions_dir(s).name, OWNER, OWNER, ALICE),
}


@pytest.mark.parametrize("store", KEYS)
def test_one_key_per_person(store):
    """A blank scope stays where each store has always put it. MUTATIONS: the key of
    `last_interaction` without the owner test; `_default` for the owner's suggestions - red."""
    fn, owner, blank, alice = KEYS[store]
    assert [fn(s) for s in OWNERS] == [owner] * len(OWNERS)
    assert fn("  ") == blank
    assert fn(ALICE) == alice


@pytest.mark.parametrize("newer", ["default", OWNER])
def test_the_newer_of_two_old_records_counts(home, newer):
    """MUTATION: read the `default` record alone - red."""
    now = time.time()
    store = {k: {"ts": now - (10 if k == newer else 500), "preview": k} for k in ("default", OWNER)}
    (home / "last_interaction.json").write_text(json.dumps(store), encoding="utf-8")
    for scope in OWNERS:
        assert last_interaction.get_last_interaction(scope)["preview"] == newer
    assert last_interaction.get_last_interaction(ALICE) is None
    last_interaction.update_last_interaction(OWNER, preview="now")
    assert json.loads((home / "last_interaction.json").read_text("utf-8"))["default"][
        "preview"] == "now"
    for scope in OWNERS:
        assert last_interaction.get_last_interaction(scope)["preview"] == "now"


def _old_suggestion(home, name, sid):
    path = home / "thinking_suggestions" / name / "suggestions.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"id": sid, "suggestion": sid, "status": "pending",
                                 "timestamp": "2026-01-01"}]), encoding="utf-8")
    return path


def test_the_owners_old_suggestions(home):
    """Both places are read, each entry is changed where it lies, and a new one goes to the
    owner's folder. MUTATION: do not read `_default` - red."""
    without = _old_suggestion(home, "_default", "old-none")
    with_scope = _old_suggestion(home, OWNER, "old-scope")
    _old_suggestion(home, ALICE, "hers")
    for scope in OWNERS + [""]:
        assert {s["id"] for s in thinking_suggestions.list_suggestions(scope)} == {
            "old-none", "old-scope"}
    assert thinking_suggestions.update_status(OWNER, "old-none", "approved")
    assert thinking_suggestions.mark_action_taken(None, "old-scope")
    assert json.loads(without.read_text("utf-8"))[0]["status"] == "approved"
    assert json.loads(with_scope.read_text("utf-8"))[0]["action_taken"] is True
    new = thinking_suggestions.add_suggestion(None, "proactive_help", "a new one")
    assert new["id"] in {s["id"] for s in json.loads(with_scope.read_text("utf-8"))}
    assert [s["id"] for s in thinking_suggestions.list_suggestions(ALICE)] == ["hers"]
    for entry in ("old-none", "old-scope", new["id"]):
        assert not thinking_suggestions.update_status(ALICE, entry, "rejected")


@pytest.mark.parametrize("ts", ["soon", "nan", [], None, 10 ** 400])
def test_a_record_without_a_time_hides_no_other(home, ts):
    """MUTATION: one conversion for all records - red."""
    from vaf.core import last_interaction
    path = last_interaction._store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"default": {"ts": 5.0, "source": "web"}, OWNER: {"ts": ts}}), encoding="utf-8")
    assert last_interaction.get_last_interaction(OWNER)["ts"] == 5.0
    path.write_text(json.dumps({OWNER: {"ts": ts}}), encoding="utf-8")
    assert last_interaction.get_last_interaction(None) is None


def test_suggestions_under_the_word_default_are_the_owners(home):
    """And nobody else's. MUTATION: leave that folder out - red."""
    from vaf.core import thinking_suggestions
    base = thinking_suggestions._suggestions_dir(OWNER).parent
    (base / "default").mkdir(parents=True)
    (base / "default" / "suggestions.json").write_text(json.dumps(
        [{"id": "old", "category": "x", "suggestion": "y", "status": "pending"}]), encoding="utf-8")
    assert thinking_suggestions._change(OWNER, "old", "status", "done")
    assert json.loads((base / "default" / "suggestions.json").read_text(encoding="utf-8"))[0]["status"] == "done"
    assert not thinking_suggestions._change(ALICE, "old", "status", "pending")
