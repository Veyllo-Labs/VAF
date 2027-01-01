# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A turn that runs while its chat is deleted does not bring the chat back.

Through the real runner loop, the real `chat_step` and a scripted model: the chat goes while the
answer streams. Before, the save took the missing file for a chat's first message and the chat was
in the list again with the last exchange. MUTATIONS: drop `_refuse_a_deleted_chat` in front of the
save; compare without the time of the message in `deleted_after` (the second test)."""
import pytest

from test_runner_turn_binding import (OWNER_SCOPE, OWNER_SESSION, _Provider, _run_loop, _Web, world)  # noqa: F401
from test_stop_flag_lifetime import _add, tq  # noqa: F401 - a fixture
from test_stream_callback_errors import LANES, serve
from vaf.core.session import SessionManager


def _turn(world, monkeypatch, tq, during):
    agent = world.make()
    serve(agent, monkeypatch, LANES[0], [["The sea ", during, "is wide."]])
    _add(tq, "Tell me about the sea")
    _run_loop(monkeypatch, agent, [], None, _Provider(), web=_Web(), queue=tq)
    return SessionManager()


@pytest.mark.parametrize("how", ["delete", "archive", "for good"])
def test_a_running_turn_does_not_revive_a_deleted_chat(world, monkeypatch, tq, how):  # noqa: F811
    def gone():
        manager = SessionManager()
        assert {"delete": lambda: manager.delete(OWNER_SESSION),
                "archive": lambda: manager.archive(OWNER_SESSION),
                "for good": lambda: manager.delete(OWNER_SESSION, for_good=True)}[how]()
    manager = _turn(world, monkeypatch, tq, gone)
    assert OWNER_SESSION not in [r["id"] for r in manager.list(user_scope_id=OWNER_SCOPE)]
    assert len(manager.list_deleted(OWNER_SCOPE)) == (how == "delete")


def test_a_message_after_the_deletion_starts_a_new_chat(world, monkeypatch, tq):  # noqa: F811
    """And the old one can still be brought back, under a new id."""
    manager = SessionManager()
    assert manager.delete(OWNER_SESSION)
    manager = _turn(world, monkeypatch, tq, lambda: None)
    [answer] = [m.content for m in manager.load(OWNER_SESSION, restore_state=False, repoint=False).messages
                if m.role == "assistant"]
    assert "sea" in answer
    [row] = manager.list_deleted(OWNER_SCOPE)
    assert manager.restore_deleted(row["entry"], OWNER_SCOPE) not in (None, OWNER_SESSION)


def test_a_refused_turn_does_not_revive_it_either(world, monkeypatch, tq):  # noqa: F811
    """The save of a turn that could not run at all. MUTATION: drop the question in
    `refuse_turn_without_backend`."""
    from vaf.core.headless_runner import refuse_turn_without_backend
    manager = SessionManager()
    task = _add(tq, "Tell me about the sea")
    monkeypatch.setattr("vaf.harness.web_interface.get_web_interface", lambda: _Web())
    manager.delete(OWNER_SESSION)
    refuse_turn_without_backend(task, "no model", manager)
    assert OWNER_SESSION not in [r["id"] for r in manager.list(user_scope_id=OWNER_SCOPE)]
    refuse_turn_without_backend(_add(tq, "And now?"), "no model", manager)
    assert OWNER_SESSION in [r["id"] for r in manager.list(user_scope_id=OWNER_SCOPE)]
