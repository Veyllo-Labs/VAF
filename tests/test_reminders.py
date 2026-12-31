# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One-shot reminder lane (calendar-check design decision, option b).

A reminder is stored DATA delivered verbatim by the scheduler - no agent run,
no tools - which is why the calendar check may schedule reminders although
create_automation stays stripped from automation runs (runaway guard intact).
Replaces the set_timer fallback that was in-memory only and session-anchored
(live 2026-07-13: reminders from a background run were non-persistent and
routed via the process-global session fallback).
"""
from datetime import datetime, timedelta
from pathlib import Path

import vaf.core.reminders as rem
from vaf.core.platform import Platform
from vaf.tools.schedule_reminder import ScheduleReminderTool

SCOPE = "ab12cd34-0000-4000-8000-000000000001"


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path))


def _in(minutes):
    return (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M")


# ── store: create/caps/horizon ────────────────────────────────────────────────

def test_create_and_list(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    res = rem.create_reminder(SCOPE, "alice", "Meeting in 30 Minuten", _in(30))
    assert res["ok"], res
    items = rem.list_reminders(SCOPE)
    assert len(items) == 1 and items[0]["message"] == "Meeting in 30 Minuten"
    # cross-scope isolation
    assert rem.list_reminders("other-scope") == []


def test_past_horizon_and_cap_are_refused(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    assert not rem.create_reminder(SCOPE, "alice", "x", _in(-10))["ok"]
    far = (datetime.now() + timedelta(days=rem.MAX_HORIZON_DAYS + 1)).strftime("%Y-%m-%d %H:%M")
    assert not rem.create_reminder(SCOPE, "alice", "x", far)["ok"]
    for i in range(rem.MAX_PENDING_PER_USER):
        assert rem.create_reminder(SCOPE, "alice", f"r{i}", _in(30 + i))["ok"]
    capped = rem.create_reminder(SCOPE, "alice", "one too many", _in(200))
    assert not capped["ok"] and "cap" in capped["error"]


def test_cancel(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    r = rem.create_reminder(SCOPE, "alice", "x", _in(30))["reminder"]
    assert rem.cancel_reminder(SCOPE, r["id"]) is True
    assert rem.list_reminders(SCOPE) == []
    assert rem.cancel_reminder(SCOPE, "nope") is False


# ── firing: verbatim delivery, grace, missed ──────────────────────────────────

def _capture_router(monkeypatch, result=(True, "telegram")):
    sent = []
    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "send_to_main_messenger",
                        lambda scope, user, text, file_path=None, record=True:
                        sent.append((scope, user, text)) or result)
    notes = []
    import vaf.core.user_notifications as un
    monkeypatch.setattr(un, "append_notification", lambda *a, **k: notes.append((a, k)) or {})
    return sent, notes


def test_due_reminder_is_delivered_verbatim(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    sent, notes = _capture_router(monkeypatch)
    r = rem.create_reminder(SCOPE, "alice", "Dein Meeting startet gleich.", _in(30))["reminder"]
    # not due yet
    assert rem.fire_due_reminders() == 0 and sent == []
    # force due (within grace)
    items = rem._load(SCOPE)
    items[0]["fire_at"] = (datetime.now() - timedelta(minutes=5)).isoformat()
    rem._save(SCOPE, items)
    assert rem.fire_due_reminders() == 1
    assert sent == [(SCOPE, "alice", "Dein Meeting startet gleich.")]  # verbatim, owner-scoped
    assert rem.list_reminders(SCOPE) == []  # no longer pending
    assert notes == []


def test_overdue_beyond_grace_is_marked_missed_honestly(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    sent, notes = _capture_router(monkeypatch)
    rem.create_reminder(SCOPE, "alice", "zu spaet", _in(30))
    items = rem._load(SCOPE)
    items[0]["fire_at"] = (datetime.now() - timedelta(hours=rem.GRACE_HOURS + 1)).isoformat()
    rem._save(SCOPE, items)
    assert rem.fire_due_reminders() == 1
    assert sent == []  # never delivered late beyond grace
    assert notes and "missed" in notes[0][1].get("title", "").lower()


def test_no_messenger_falls_back_to_notification(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    sent, notes = _capture_router(monkeypatch, result=(False, None))
    rem.create_reminder(SCOPE, "alice", "hallo", _in(30))
    items = rem._load(SCOPE)
    items[0]["fire_at"] = (datetime.now() - timedelta(minutes=1)).isoformat()
    rem._save(SCOPE, items)
    rem.fire_due_reminders()
    assert notes, "reminder without messenger must surface as a Web UI notification"


def _due(scope, name, *texts):
    for text in texts:
        assert rem.create_reminder(scope, name, text, _in(30))["ok"]
    items = rem._load(scope)
    for r in items:
        r["fire_at"] = (datetime.now() - timedelta(minutes=1)).isoformat()
    rem._save(scope, items)
    return [r["id"] for r in items]


BOB = "ab12cd34-0000-4000-8000-000000000002"


def test_a_send_that_waits_does_not_hold_up_another_account(monkeypatch, tmp_path):
    """While Alice's first reminder waits for her messenger, Bob creates and cancels his, Alice
    cancels her second, and nothing is sent twice. MUTATION: send under the store's lock -> Bob waits -> red. MUTATION: send
    before the mark is stored -> she can still cancel what is on its way -> red."""
    import threading
    _isolate(monkeypatch, tmp_path)
    first, second = _due(SCOPE, "alice", "a1", "a2")
    _due(BOB, "bob", "b1")
    sending, go_on, sent = threading.Event(), threading.Event(), []

    def slow(scope, user, text, **k):
        sent.append(text)
        if text == "a1":
            sending.set()
            assert go_on.wait(20)
        return True, "whatsapp"
    monkeypatch.setattr("vaf.core.messaging_connections.send_to_main_messenger", slow)
    tick = threading.Thread(target=rem.fire_due_reminders, daemon=True)
    tick.start()
    assert sending.wait(20)

    def bob():
        made = rem.create_reminder(BOB, "bob", "later", _in(60))["reminder"]
        done.append(rem.cancel_reminder(BOB, made["id"]) and rem.cancel_reminder(SCOPE, second)
                    and not rem.cancel_reminder(SCOPE, first))
    done = []
    other = threading.Thread(target=bob, daemon=True)
    other.start()
    other.join(10)
    waited = other.is_alive()
    go_on.set()
    tick.join(20)
    assert not waited, "another account waited for the send"
    assert done == [True] and not tick.is_alive()
    assert sorted(sent) == ["a1", "b1"]


def test_accounts_take_turns(monkeypatch, tmp_path):
    """MUTATION: send all of one account's before the next one's -> red, whichever comes first."""
    _isolate(monkeypatch, tmp_path)
    sent, _ = _capture_router(monkeypatch)
    _due(SCOPE, "alice", "a1", "a2")
    _due(BOB, "bob", "b1", "b2")
    assert rem.fire_due_reminders() == 4
    assert {text for _, _, text in sent[:2]} == {"a1", "b1"} and {text for _, _, text in sent[2:]} == {"a2", "b2"}


def test_a_reminder_whose_send_was_cut_off_is_shown_not_sent_again(monkeypatch, tmp_path):
    """VAF ended between the mark and the record: it may have arrived. MUTATION: treat "sending"
    as pending -> it is sent twice -> red. MUTATION: leave it at "sending" for good -> nobody
    ever hears of it -> red."""
    from datetime import timezone
    _isolate(monkeypatch, tmp_path)
    sent, notes = _capture_router(monkeypatch)
    _due(SCOPE, "alice", "dentist")
    assert rem._claim_due(SCOPE, datetime.now(timezone.utc))[0]["message"] == "dentist"
    assert rem.fire_due_reminders() == 0 and sent == [] and notes == []
    items = rem._load(SCOPE)
    items[0]["sending_at"] = (datetime.now(timezone.utc) - timedelta(minutes=rem.SENDING_MINUTES + 1)).isoformat()
    rem._save(SCOPE, items)
    assert rem.fire_due_reminders() == 1 and sent == []
    assert [k["summary"] for _, k in notes] == ["dentist"]
    assert rem.fire_due_reminders() == 0 and len(notes) == 1


def test_the_clean_up_keeps_a_reminder_that_is_being_sent(monkeypatch, tmp_path):
    """Planned more than 7 days ahead and cut off in the middle: the next write of the store drops
    old finished entries, not this one. MUTATION: count "sending" as finished in `_kept` -> red."""
    from datetime import timezone
    _isolate(monkeypatch, tmp_path)
    _capture_router(monkeypatch)
    _due(SCOPE, "alice", "dentist")
    (entry,) = rem._load(SCOPE)
    entry["created_at"] = (datetime.now() - timedelta(days=10)).isoformat()
    rem._save(SCOPE, [entry])
    assert rem._claim_due(SCOPE, datetime.now(timezone.utc))[0]["message"] == "dentist"
    assert [r["status"] for r in rem._load(SCOPE)] == ["sending"]


def test_a_late_outcome_does_not_replace_a_settled_one(monkeypatch, tmp_path):
    """A send that outlasted SENDING_MINUTES: the person was already told that it may not have
    arrived, and the entry stays so. MUTATION: record whatever the status is -> red."""
    from datetime import timezone
    _isolate(monkeypatch, tmp_path)
    _capture_router(monkeypatch)
    (first,) = _due(SCOPE, "alice", "dentist")
    rem._claim_due(SCOPE, datetime.now(timezone.utc))
    items = rem._load(SCOPE)
    items[0]["status"] = "missed"
    rem._save(SCOPE, items)
    rem._record_outcome(SCOPE, first, "delivered")
    assert rem._load(SCOPE) == items


def test_a_tick_ends_although_reminders_come_due_while_it_sends(monkeypatch, tmp_path):
    """Each send takes long enough for another reminder to come due. The tick sends what was due
    at its start; the next one sends the rest. MUTATION: ask the clock again for each reminder ->
    the tick goes on -> red."""
    _isolate(monkeypatch, tmp_path)
    sent = []

    def send(scope, user, text, **k):
        sent.append(text)
        if len(sent) < 5:
            assert rem.create_reminder(SCOPE, "alice", f"r{len(sent)}", _in(30))["ok"]
            items = rem._load(SCOPE)
            items[-1]["fire_at"] = datetime.now().isoformat()
            rem._save(SCOPE, items)
        return True, "whatsapp"
    monkeypatch.setattr("vaf.core.messaging_connections.send_to_main_messenger", send)
    _due(SCOPE, "alice", "r0")
    assert rem.fire_due_reminders() == 1 and sent == ["r0"]
    assert rem.fire_due_reminders() == 1 and sent == ["r0", "r1"]


def test_a_reminder_that_cannot_be_marked_is_not_sent(monkeypatch, tmp_path):
    """MUTATION: send although the mark could not be written -> it goes out on every tick -> red."""
    _isolate(monkeypatch, tmp_path)
    sent, _ = _capture_router(monkeypatch)
    _due(SCOPE, "alice", "dentist")
    save, tries = rem._save, []

    def full_disk(*a):
        tries.append(1)
        if len(tries) > 5:
            raise SystemExit("the same reminder again and again")
        raise OSError("disk full")
    monkeypatch.setattr(rem, "_save", full_disk)
    assert rem.fire_due_reminders() == 0 and sent == []
    monkeypatch.setattr(rem, "_save", save)
    assert rem.fire_due_reminders() == 1 and len(sent) == 1


# ── tool + wiring ─────────────────────────────────────────────────────────────

def test_tool_roundtrip(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    t = ScheduleReminderTool()
    out = t.run(message="Test", fire_at=_in(45), username="alice", user_scope_id=SCOPE)
    assert "Reminder scheduled" in out and "verbatim" in out
    listing = t.run(action="list", user_scope_id=SCOPE)
    assert "Test" in listing
    rid = rem.list_reminders(SCOPE)[0]["id"]
    assert "cancelled" in t.run(action="cancel", reminder_id=rid, user_scope_id=SCOPE)
    assert t.run(action="list", user_scope_id=SCOPE) == "No pending reminders."


def test_wiring_thinking_exclusion_injection_scheduler_hook():
    import vaf.core.agent as agent_mod
    import vaf.core.automation as auto_mod
    import vaf.workflows.engine as engine_mod
    a = Path(agent_mod.__file__).read_text(encoding="utf-8")
    assert '"set_timer", "schedule_reminder",' in a, (
        "thinking runs must not schedule reminders (propose-only lane)"
    )
    # The owner scope no longer arrives via a named dispatch branch: the tool DECLARES it
    # (BaseTool.identity_kwargs) and execute_tool obeys the declaration. Same guarantee,
    # one mechanism - see tests/test_identity_kwargs_declaration.py.
    from vaf.tools.schedule_reminder import ScheduleReminderTool
    assert "user_scope_id" in (ScheduleReminderTool.identity_kwargs or ()), (
        "schedule_reminder lost the owner-scope declaration"
    )
    assert "fire_due_reminders()" in Path(auto_mod.__file__).read_text(encoding="utf-8"), (
        "scheduler loop lost the reminder tick"
    )
    assert '"schedule_reminder"' in Path(engine_mod.__file__).read_text(encoding="utf-8")


def test_calendar_prompt_teaches_reminders_not_automations():
    from vaf.api.calendar_routes import DEFAULT_CALENDAR_CHECK_PROMPT as p
    assert "schedule_reminder" in p
    assert "delivered VERBATIM" in p
    assert "create one-off automation" not in p
    assert "call create_automation for each" not in p


def test_front_office_does_not_get_reminders():
    from vaf.core.front_office_tools import FRONT_OFFICE_ALLOWED_TOOLS
    assert "schedule_reminder" not in FRONT_OFFICE_ALLOWED_TOOLS
