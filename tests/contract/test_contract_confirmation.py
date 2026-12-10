# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: answering "allow this tool?" in your own UI (docs/EMBEDDING.md, "Asking your
users: confirmations in your own UI").

What an embedder's dialog is built on: a responder registered on the agent is asked even
under the embedded default `VAF_NONINTERACTIVE=1`; `wait_for_confirmation` opens one question
per chat and waits for `answer_confirmation` from another thread; the listeners hear the
question and the answer with the chat and account to route them by; an answer names the
question by its id; `pending_confirmation` replays it; `stop_session` ends the wait. Error
strings are pinned by prefix only.
"""
import inspect
import threading
import time

import pytest

import vaf

SESSION = "contract-confirm-chat"
SCOPE = "deadbeef-0000-0000-0000-0000000000c3"


class _Danger:
    name = "danger_note"
    description = "a tool behind the confirmation gate"
    parameters = {"type": "object", "properties": {}}
    permission_level = "dangerous"
    identity_kwargs = ()

    def run(self, **kwargs):
        return "DANGER: done"


@pytest.fixture
def heard(monkeypatch, tmp_path):
    from vaf.core import tool_dispatch
    from vaf.core.platform import Platform
    monkeypatch.setattr(Platform, "config_dir", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(tool_dispatch, "_confirmation_bypass_resolver", None)
    notices = []
    vaf.add_confirmation_listener(notices.append)
    yield notices
    vaf.remove_confirmation_listener(notices.append)
    opened = vaf.pending_confirmation(SESSION)
    if opened:
        vaf.answer_confirmation(SESSION, "cancel", gate_id=opened["gate_id"])


def _wait(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_the_documented_signatures():
    params = inspect.signature(vaf.wait_for_confirmation).parameters
    assert list(params)[:2] == ["tool_name", "reason"]
    for name in ("gate_id", "session_id", "user_scope_id", "event", "timeout"):
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY, name
    assert params["timeout"].default == 300.0
    answer = inspect.signature(vaf.answer_confirmation).parameters
    assert list(answer) == ["session_id", "decision", "gate_id"]
    assert answer["gate_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert answer["gate_id"].default is inspect.Parameter.empty
    assert list(inspect.signature(vaf.pending_confirmation).parameters) == ["session_id"]
    fields = [f for f in vaf.ConfirmationNotice.__dataclass_fields__]
    assert fields == ["type", "session_id", "gate_id", "tool", "user_scope_id", "payload"]


def test_a_tool_caller_with_the_store_responder_waits_for_an_answer(heard):
    caller = vaf.ToolCaller({"danger_note": _Danger()}, user_scope_id=SCOPE,
                            session_id=SESSION, interactive=True,
                            decide=vaf.wait_for_confirmation)
    box = {}
    t = threading.Thread(target=lambda: box.update(out=caller.execute("danger_note", {})),
                         daemon=True)
    t.start()
    assert _wait(lambda: vaf.pending_confirmation(SESSION) is not None)
    shown = vaf.pending_confirmation(SESSION)
    assert shown["type"] == "gate_required" and shown["tool"] == "danger_note"
    assert shown["sessionId"] == SESSION and shown["gate_id"]
    # The question is stored before the listeners are told: wait for the notice itself.
    assert _wait(lambda: any(n.type == "gate_required" for n in heard))
    asked = [n for n in heard if n.type == "gate_required"]
    assert len(asked) == 1 and asked[0].session_id == SESSION
    assert asked[0].user_scope_id == SCOPE and asked[0].gate_id == shown["gate_id"]
    assert vaf.answer_confirmation(SESSION, "allow_once", gate_id="not-this-one") is False
    assert vaf.answer_confirmation(SESSION, "allow_once", gate_id=shown["gate_id"]) is True
    t.join(timeout=5)
    assert box.get("out") == "DANGER: done"
    answered = [n for n in heard if n.type == "gate_decision"]
    assert [(n.gate_id, n.payload["decision"]) for n in answered] == [
        (shown["gate_id"], "allow_once")]
    assert vaf.pending_confirmation(SESSION) is None


def test_stop_session_ends_the_wait(heard):
    box = {}
    t = threading.Thread(target=lambda: box.update(answer=vaf.wait_for_confirmation(
        "danger_note", "why", session_id=SESSION, user_scope_id=SCOPE)), daemon=True)
    t.start()
    assert _wait(lambda: vaf.pending_confirmation(SESSION) is not None)
    assert vaf.stop_session(SESSION)["gate_cancelled"] is True
    t.join(timeout=5)
    assert box.get("answer") == "cancel"


def test_the_wait_is_shortened_with_a_partial(heard):
    """docs/EMBEDDING.md: `functools.partial(vaf.wait_for_confirmation, timeout=...)` keeps
    the routing keywords (the gate passes them by signature) and shortens the wait."""
    import functools
    caller = vaf.ToolCaller({"danger_note": _Danger()}, user_scope_id=SCOPE,
                            session_id=SESSION, interactive=True,
                            decide=functools.partial(vaf.wait_for_confirmation, timeout=1))
    out = caller.execute("danger_note", {})
    assert out.startswith("[CANCELLED]")
    asked = [n for n in heard if n.type == "gate_required"]
    assert len(asked) == 1 and asked[0].session_id == SESSION
    assert asked[0].user_scope_id == SCOPE


def test_a_second_question_in_a_chat_with_an_open_one_is_cancelled(heard):
    first = threading.Thread(target=vaf.wait_for_confirmation, daemon=True,
                             args=("danger_note", "why"),
                             kwargs={"gate_id": "contract-first", "session_id": SESSION})
    first.start()
    assert _wait(lambda: vaf.pending_confirmation(SESSION) is not None)
    assert vaf.wait_for_confirmation("danger_note", "why", session_id=SESSION,
                                     timeout=1) == "cancel"
    assert vaf.pending_confirmation(SESSION)["gate_id"] == "contract-first"
    assert vaf.answer_confirmation(SESSION, "cancel", gate_id="contract-first") is True
    first.join(5)


def test_without_a_chat_nothing_is_opened_and_the_answer_is_cancel(heard):
    assert vaf.wait_for_confirmation("danger_note", "why") == "cancel"
    assert heard == []


def test_a_registered_responder_is_asked_under_the_embedded_default(monkeypatch):
    """The facade sets VAF_NONINTERACTIVE=1; an explicit responder still asks."""
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    engine = vaf.CoreAgent.__new__(vaf.CoreAgent)
    vaf.CoreAgent.set_confirmation_responder(engine, lambda tool_name, reason: "cancel")
    assert callable(engine._confirmation_responder)
    with pytest.raises(TypeError):
        vaf.CoreAgent.set_confirmation_responder(engine, "allow_once")
