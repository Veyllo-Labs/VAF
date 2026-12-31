# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the calendar's notes and to-dos answer over `/ws`: each call runs off the event loop, and a
refusal names its cause by a registered code. Through a real connection, with the store replaced.
"""
import asyncio

import pytest

from test_workflow_ws_refusals import _ws
from vaf.core import automation_planner as ap

CALLS = {
    "list_notes": ({"type": "get_automation_notes"}, "automation_notes_list", []),
    "list_todos": ({"type": "get_automation_todos"}, "automation_todos_list", []),
    "add_note": ({"type": "create_automation_note", "content": "x"}, "create_automation_note_result", {"id": "a"}),
    "add_todo": ({"type": "create_automation_todo", "text": "x"}, "create_automation_todo_result", {"id": "a"}),
    "update_todo": ({"type": "update_automation_todo", "id": "a"}, "update_automation_todo_result", {"id": "a"}),
    "delete_note": ({"type": "delete_automation_note", "id": "a"}, "delete_automation_note_result", True),
    "delete_todo": ({"type": "delete_automation_todo", "id": "a"}, "delete_automation_todo_result", True),
}
FRAMES = [(frame, reply) for frame, reply, _ in CALLS.values()]


def test_no_planner_call_runs_on_the_event_loop(monkeypatch):
    """A wait for the store's lock would hold up every connection. MUTATION: call any of the
    seven without `asyncio.to_thread` - red."""
    on_loop = {}

    def store(name, answer):
        def call(*_a, **_kw):
            try:
                asyncio.get_running_loop()
                on_loop[name] = True
            except RuntimeError:
                on_loop[name] = False
            return answer
        return call

    for name, (_, _, answer) in CALLS.items():
        monkeypatch.setattr(ap, name, store(name, answer))
    replies = _ws(monkeypatch, FRAMES)
    assert on_loop == dict.fromkeys(CALLS, False)
    assert not [r for r in replies if r.get("error") or r.get("ok") is False]


@pytest.mark.parametrize("error, code", [
    (ap.PlannerStoreBusy("busy"), "busy"), (ap.PlannerUnreadable("unreadable"), "failed"),
    (ap.PlannerOldCopyLeft("old copy"), "old_copy_left")])
def test_every_refusal_carries_its_code(monkeypatch, error, code):
    """And the connection stays open for the next frame. MUTATION: drop `PlannerStoreBusy` or
    `PlannerOldCopyLeft` from `_answer_code` - red."""
    def refuse(*_a, **_kw):
        raise error

    for name in CALLS:
        monkeypatch.setattr(ap, name, refuse)
    replies = _ws(monkeypatch, FRAMES)
    assert [(r["type"], r["code"]) for r in replies] == [(reply, code) for _, reply in FRAMES]
    assert all(r["error"] for r in replies)


def test_deleting_what_is_gone_is_not_found(monkeypatch):
    """MUTATION: answer `ok: false` alone again - red."""
    monkeypatch.setattr(ap, "delete_note", lambda *_a: False)
    monkeypatch.setattr(ap, "delete_todo", lambda *_a: False)
    replies = _ws(monkeypatch, FRAMES[-2:])
    assert [(r["ok"], r["code"]) for r in replies] == [(False, "not_found")] * 2


@pytest.mark.parametrize("answer", ["saved", "refused", "empty"])
def test_the_answer_to_a_new_entry_names_it(monkeypatch, answer):
    """Whatever the answer is, and "" for what is no UUID. MUTATION: drop `client_id` from any of
    the six answers - red."""
    def store(*_a, **_kw):
        if answer == "refused":
            raise ap.PlannerStoreBusy("busy")
        return {"id": "a"}

    monkeypatch.setattr(ap, "add_note", store)
    monkeypatch.setattr(ap, "add_todo", store)
    text = "" if answer == "empty" else "x"
    ids = ["7d1e0f5a-1111-4222-8333-444455556666", "no uuid", None]
    replies = _ws(monkeypatch, [
        ({"type": f"create_automation_{kind}", "content": text, "text": text, "client_id": cid},
         f"create_automation_{kind}_result") for kind in ("note", "todo") for cid in ids])
    assert [r["client_id"] for r in replies] == [ids[0], "", ""] * 2
    assert {r["ok"] for r in replies} == {answer == "saved"}
