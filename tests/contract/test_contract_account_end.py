# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: the end of an account (docs/EMBEDDING.md, "When an account is deleted").

What an embedder's own "delete account" is built on: the record comes first and touches
nothing, `withdraw` takes it back, `finish` answers with its documented keys and leaves the
account an entry, kept data can be deleted later, a step of the application's own hears the
scope, the name and the choice, and a crash in between is finished by the next start.
"""
import pytest

import vaf

SCOPE = "deadbeef-0000-0000-0000-0000000000e1"
STANDING = "deadbeef-0000-0000-0000-0000000000e2"
NAME = "contract-erin"
LEFT = "a login of the application"


@pytest.fixture
def accounts(monkeypatch, tmp_path):
    """The application's accounts, as its registered directory names them, over folders of the
    test's own: an end looks through everything VAF stores, and what another test of the process
    left there is not this contract's. No facade name redirects them inside a process."""
    from vaf.core import tool_dispatch  # what is registered is put back; no facade getter
    from vaf.core.config import Config
    from vaf.core.platform import Platform

    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "vaf")
    (tmp_path / "vaf").mkdir()
    (tmp_path / "data").mkdir()
    rows = [{"username": n, "user_scope_id": s, "active": True, "role": "user"}
            for n, s in ((NAME, SCOPE), ("contract-frank", STANDING))]
    previous = tool_dispatch._account_directory_resolver
    vaf.set_account_directory_resolver(lambda: list(rows))
    yield rows
    vaf.add_account_end_step(LEFT, lambda scope, name, delete_data: None)
    vaf.restore_account(SCOPE)
    tool_dispatch._account_directory_resolver = previous


def _entries():
    return [e for e in vaf.ended_accounts() if e["user_scope_id"] == SCOPE]


def test_the_record_comes_first_and_can_be_withdrawn(accounts):
    end = vaf.begin_account_end(SCOPE, NAME)
    (entry,) = _entries()
    assert entry["state"] == "ending" and entry["name"] == NAME
    end.withdraw()
    assert _entries() == []


def test_an_account_that_still_stands_is_not_ended(accounts):
    end = vaf.begin_account_end(SCOPE, NAME)
    with pytest.raises(vaf.AccountEndError):
        end.finish()
    end.withdraw()


def test_an_ended_account_leaves_an_entry_with_the_documented_keys(accounts):
    end = vaf.begin_account_end(SCOPE, NAME)
    del accounts[0]
    assert end.finish() == {"data": "kept", "left": []}
    (entry,) = _entries()
    assert {"id", "name", "user_scope_id", "at", "state", "folders", "left",
            "can_be_deleted"} <= set(entry)
    assert entry["state"] == "kept" and entry["can_be_deleted"] is True


def test_the_applications_step_hears_the_choice_and_can_say_what_is_left(accounts):
    heard = []

    def step(user_scope_id, username, delete_data):
        heard.append((user_scope_id, username, delete_data))
        return "still signed in"
    vaf.add_account_end_step(LEFT, step)
    end = vaf.begin_account_end(SCOPE, NAME)
    del accounts[0]
    report = end.finish(accounts=[("contract-frank", STANDING)])
    assert heard == [(SCOPE, NAME, False)]
    assert [(row["what"], row["why"]) for row in report["left"]] == [(LEFT, "still signed in")]
    assert vaf.resume_account_ends() == 1, "what is left counts as unfinished"
    vaf.add_account_end_step(LEFT, lambda *_a: heard.append("done"))
    assert vaf.resume_account_ends() == 0
    assert heard[-1] == "done" and _entries()[0]["left"] == []


def test_kept_data_is_deleted_later_by_its_entry(accounts):
    heard = []
    end = vaf.begin_account_end(SCOPE, NAME)
    del accounts[0]
    end.finish()
    vaf.add_account_end_step(LEFT, lambda scope, name, delete_data: heard.append(delete_data))
    (entry,) = _entries()
    report = vaf.delete_kept_data(entry["id"])
    # "partly_deleted" while the memory database of the machine does not answer.
    assert report["data"] == ("partly_deleted" if report["left"] else "deleted")
    assert heard == [True]
    with pytest.raises(vaf.AccountEndError):
        vaf.delete_kept_data("no-such-entry")


def test_the_machine_owner_is_never_ended(accounts):
    for scope in ("", "default"):
        with pytest.raises(vaf.AccountEndError):
            vaf.begin_account_end(scope, NAME)


def test_a_record_nobody_finished_is_withdrawn_or_finished_by_the_directory(accounts):
    end = vaf.begin_account_end(SCOPE, NAME)
    del accounts[0]
    end.leave()
    vaf.resume_account_ends()
    (entry,) = _entries()
    assert entry["state"] == "kept"
