# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's own file link shows as the path it opens wherever text leaves the terminal.

The coder and the workflow engine name their folder and files with `file_link(path)`, Rich
markup (`[link=file:///abs]/abs[/link]`) that the terminal shows as a clickable path. A model
that repeats the coder's result carries that markup into its reply. MEASURED BEFORE THE FIX:
the live web bubble, the stored web chat and drain copies, the messenger and Veyllo App text
and the main-messenger lane all held the raw markup, and the chat's Markdown renderer shows it
as literal text. Every copy now shows the path, as the terminal's own web copy already did
(`own_links_as_labels`); any other link, and every other bracket, stays as written.

Every input is a Python literal or `file_link` of a literal path; nothing is opened, sent or
executed. The `WebInterface` is a singleton, so its push is patched on the instance.
"""
import inspect
import os
import re

import pytest

import vaf
from vaf.core import headless_runner as hr
from vaf.harness import web_interface as wi_mod
from vaf.core.session import TurnRound, TurnStatus
from vaf.core.terminal_text import file_link


def _round_start(number):
    """The agent's `round_start` as the chat stream hears it: an event of its turn's agent."""
    from vaf.core.agent_events import AgentEvent
    return AgentEvent("round_start", {"round": number}, None, None, None, None, None, None, False)


def _own(path):
    """A sentence holding VAF's own link to `path`, and the same sentence with its path. The
    label is the absolute path `file_link` writes on this host (a drive path on Windows)."""
    shown = os.path.abspath(path)
    return f"Created {file_link(path)} for you.", f"Created {shown} for you."


OWN_CASES = {
    "posix": _own("/home/user/p"),
    "route": _own("/home/user/p/app/[id]/page.tsx"),
    "space": _own("/home/user/My Project"),
}

#: Text that is not VAF's own link and must reach every reader byte for byte.
KEPT_CASES = {
    "foreign": "See [link=https://evil.example]click[/link] now.",
    "mismatched": "Open [link=file:///etc/passwd]https://bank.example[/link] now.",
    "host": "Open [link=file://evil.example/share/x]/share/x[/link] now.",
    "brackets": "arr[i], [the docs](https://e.org)\n- [x] done",
}

CASES = ([(name, *pair) for name, pair in OWN_CASES.items()]
         + [(name, text, text) for name, text in KEPT_CASES.items()])
CASE_IDS = [c[0] for c in CASES]


@pytest.fixture
def pushes(monkeypatch):
    """Every payload the browser bridge pushes, captured on the singleton instance."""
    wi = wi_mod.get_web_interface()
    sent = []
    monkeypatch.setattr(wi, "_push_session_update", lambda sid, payload: sent.append(payload))
    return wi, sent


@pytest.mark.parametrize("name,text,shown", CASES, ids=CASE_IDS)
def test_the_browser_bridge_shows_vafs_own_link_as_its_path(pushes, name, text, shown):
    """AC 1, 2. The three payloads that carry an assistant's text show the own link as its
    path, and nothing else changes. MUTATION: drop the conversion in each of the three
    methods - red for the own cases. MUTATION: replace it with a strip of every `[...]` group
    - red for the foreign, mismatched, host and bracket cases."""
    wi, sent = pushes
    wi.emit_agent_message("assistant", text, session_id="s")
    wi.emit_agent_message("assistant", text, session_id="s", round=2, answer=True)
    wi.emit_agent_message_append(text, session_id="s", role="assistant", kind="automation")
    wi.emit_message_complete(text, session_id="s")
    assert [(p["type"], p["content"]) for p in sent] == [
        ("agent_message_update", shown), ("agent_message_update", shown),
        ("agent_message_append", shown), ("message_complete", shown)]
    assert sent[1]["round"] == 2 and sent[1]["answer"] is True


def test_a_wake_keeps_its_text_and_no_content_stays_none(pushes):
    """AC 2. A timer or process wake is the person's side of the chat (`role="user"`) and keeps
    its text; content that is not a string passes unchanged, never coerced to text.
    MUTATION: apply the conversion for every role - red."""
    wi, sent = pushes
    text, _ = OWN_CASES["posix"]
    wi.emit_agent_message_append(text, session_id="s", role="user", kind="timer")
    wi.emit_agent_message("assistant", None, session_id="s")
    wi.emit_agent_message_append(None, session_id="s")
    wi.emit_message_complete(None, session_id="s")
    assert [p["content"] for p in sent] == [text, None, None, None]


def test_the_web_chat_stream_mirrors_the_path(pushes):
    """AC 3. The chat lane's stream with its default emit, fed the reply in 7-character chunks
    and closed the way the runner closes it (`emit_rounds`), leaves the bubble with the path.
    MUTATION: drop the conversion in `emit_agent_message` - red."""
    _, sent = pushes
    text, shown = OWN_CASES["route"]
    stream = hr._ChatTurnStream("s", clock=lambda: 0.0)
    for i in range(0, len(text), 7):
        stream(text[i:i + 7])
    assert stream.emit_rounds([TurnRound(1, (), True)], clean=hr._strip_tool_calls_json) == 1
    updates = [p for p in sent if p["type"] == "agent_message_update"]
    assert updates[-1]["content"] == shown and updates[-1]["round"] == 1
    assert "".join(stream.parts) == text      # the stream itself keeps what the model wrote


@pytest.mark.parametrize("name,text,shown", CASES, ids=CASE_IDS)
def test_the_stored_web_chat_copies_hold_the_path(name, text, shown):
    """AC 4. The chat turn's stored copy (streamed and return value), the per-round texts and
    the drain's stored copy hold the path. MUTATION: drop the conversion from
    `_clean_for_session` - red; from `_clean_drain_text` - red."""
    copy, meta = hr._chat_turn_copy([text[:9], text[9:]], "unused", ends_at_draft=False,
                                    turn=TurnStatus())
    assert (copy, meta) == (shown, None)
    assert hr._chat_turn_copy([], text, ends_at_draft=False, turn=TurnStatus()) == (shown, None)
    assert hr._drain_turn_copy([text], turn=TurnStatus()) == (shown, None)

    stream = hr._ChatTurnStream("s", emit=lambda *a: None)
    stream("Looking.")
    stream.on_event(_round_start(2))
    stream(text)
    rounds = hr._turn_rounds_meta([TurnRound(1, ("c1",), False), TurnRound(2, (), True)], stream)
    assert [r["text"] for r in rounds] == ["Looking.", shown]


def test_an_answered_then_failed_turn_keeps_its_answer_with_the_path():
    """AC 4. The `stored_turn_copy` contract holds with the new step: the answer comes back
    with the path and without the failure that followed it."""
    text, shown = OWN_CASES["posix"]
    failure = "[Error] API backend failure: locked"
    copy, meta = hr._chat_turn_copy([text, "\n", failure], "unused", ends_at_draft=False,
                                    turn=TurnStatus(failure=failure))
    assert meta and copy.endswith(meta["turn_failure"])
    assert vaf.model_text({"role": "assistant", "content": copy, "metadata": meta}) == shown
    copy, meta = hr._drain_turn_copy([text, "\n", failure], turn=TurnStatus(failure=failure))
    assert vaf.model_text({"role": "assistant", "content": copy, "metadata": meta}) == shown


@pytest.mark.parametrize("name,text,shown", CASES, ids=CASE_IDS)
def test_messengers_and_the_app_get_the_path(name, text, shown):
    """AC 5. The one outbound chain of the messenger replies, the drain's messenger summary
    and the Veyllo App (`bridge._clean`). MUTATION: drop the conversion from
    `_prepare_channel_outbound` - red for the messenger and the App alike."""
    from vaf.core.app_link import bridge

    assert hr._prepare_channel_outbound(text) == shown
    assert bridge._clean(text) == shown


def test_the_main_messenger_lane_sends_the_path(monkeypatch):
    """AC 5. `send_to_main_messenger` (automation results, background questions,
    `send_to_user`) sends the path and records the same text it sent. MUTATION: drop the
    conversion from `send_to_main_messenger` - red."""
    import vaf.core.messaging_connections as mc
    import vaf.core.telegram_reply as tr

    text, shown = OWN_CASES["space"]
    monkeypatch.setattr(mc, "get_messaging_connections", lambda **k: {"main_messenger": "telegram"})
    monkeypatch.setattr(mc, "get_telegram_chat_id", lambda *a, **k: "12345")
    sent, recorded = [], []
    monkeypatch.setattr(tr, "send_telegram_reply",
                        lambda chat_id, body, **kw: (sent.append(body), True)[1])
    monkeypatch.setattr(mc, "_record_outbound", lambda *a, **k: recorded.append(a[2]))
    assert mc.send_to_main_messenger("scope", "user", f"  {text}\n") == (True, "telegram")
    assert sent == [shown] and recorded == [shown]


def test_the_drain_fallback_names_the_path():
    """AC 6. The drain's deterministic message when the model produced no usable summary:
    the head, then the result with the path, cut at 2000 characters AFTER the conversion, so
    a link that starts at offset 1990 leaves no half of its markup. MUTATION: convert after
    the cut - red (straddle case)."""
    text, shown = OWN_CASES["posix"]
    assert hr._drain_fallback_message(text, "en") == \
        f"The sub-agent finished. Result:\n\n{shown}"
    assert hr._drain_fallback_message(text, "de") == \
        f"Der Sub-Agent ist fertig. Ergebnis:\n\n{shown}"
    assert hr._drain_fallback_message("  ", "en") == \
        "The sub-agent finished. Result:\n\n(no textual result payload)"
    assert hr._drain_fallback_message(None, "de").endswith("(kein Text-Ergebnis)")

    path = os.path.abspath("/home/user/project")
    straddle = "x" * 1990 + file_link(path) + " and more"
    message = hr._drain_fallback_message(straddle, "en")
    assert "[link=" not in message
    assert message == "The sub-agent finished. Result:\n\n" + ("x" * 1990 + path)[:2000]


def test_a_persons_text_leaves_out_only_what_vaf_wrote_for_the_model():
    """MUTATIONS: match the notes over two results; match the tag in the middle of a line;
    return the empty rest."""
    from vaf.core.terminal_text import for_model, person_text
    note = for_model("Call `coding_agent(...)`.")
    two = f"[VAF_CODING_AGENT_STATUS: COMPLETE]\n\none\n\n{note}\n\n---\n\ntwo\n{note}\nend"
    assert person_text(two) == "one\n\n---\n\ntwo\nend"
    for kept in ("write `<for_model>` like </for_model> this", "<for_model>\nnever closed",
                 "see [VAF_CODING_AGENT_STATUS: FAILED] there", "a\n\n\n\nb  ", note, ""):
        assert person_text(kept) == kept
    assert person_text(None) == ""
    # A failed workflow step names its reason, not what the model should do next.
    from vaf.workflows.engine import _step_failure_reason
    assert _step_failure_reason(f"[LIBRARIAN_ERROR type=x]\nPath: a\n{note}") == \
        "Tool returned error message: Path: a"


def test_every_drain_fallback_site_shares_the_one_message():
    """AC 6. The chat fallback, the messenger's and the result behind a stopped summary build
    their text from one helper; no hand
    copy of the `[:2000]` cut of the raw result is left in the drain. MUTATION: restore one
    inline copy of the messenger body - red."""
    source = inspect.getsource(hr.run_headless_agent)
    assert source.count("_drain_fallback_message(person_results, user_lang)") == 3
    assert not re.search(r"(?:combined|person)_results[^\n]*\[:2000\]", source)
    assert "person_text(r)[:_per_limit]" in source, "the limit cuts a note for the model open"
    assert "_drain_fallback_head(user_lang)" in source    # the head alone stays the last resort


def _app_deltas(monkeypatch, replies):
    """The deltas the Veyllo App receives for one reply whose round grows through `replies`
    (each the round's full text so far), and the reply's state afterwards."""
    from vaf.core.app_link import bridge

    sent = []
    monkeypatch.setattr(bridge, "_to_reply", lambda reply, obj: sent.append(obj) or [])
    reply = bridge.Reply(id="r1", scope="scope-a", username="alice", chat_key="k")
    monkeypatch.setitem(bridge._replies, bridge._rkey("scope-a", "r1"), reply)
    for text in replies:
        bridge.stream_round("r1", text, 1, scope="scope-a")
    return [d["text"] for d in sent if d["t"] == "delta"], reply


@pytest.mark.parametrize("step", [1, 3, 7])
@pytest.mark.parametrize("name,text,shown", CASES, ids=CASE_IDS)
def test_the_app_streams_on_past_vafs_own_link(monkeypatch, name, text, shown, step):
    """The Veyllo App's deltas, fed every growing prefix of a reply, never carry an own
    link's raw markup and keep streaming past it: their joined text is the reply as the
    chain shows it. MEASURED BEFORE: the raw `[link=file:...` went out as deltas and the
    stream stopped at the first `[/link]`, so only `done` carried the rest. MUTATION: send
    the cleaned text without holding back an open link - red. MUTATION: drop the hold-back
    of a trailing `[li` - red for steps 1 and 3."""
    text = text + " More text."
    shown = shown + " More text."
    prefixes = [text[:i] for i in range(step, len(text), step)] + [text]
    deltas, reply = _app_deltas(monkeypatch, prefixes)
    assert reply.streaming
    assert "".join(deltas) == shown
    if name in OWN_CASES:
        assert not any("[link=" in d or "[/link" in d for d in deltas)


def test_an_unclosed_link_on_an_earlier_line_is_not_held(monkeypatch):
    """A link cannot span a line break, so an opener left open on an earlier line is text
    and streams on; only the last line's open link is held."""
    text = "See [link=file:///x without an end\nThen [link=file:///home/user/p]/home"
    deltas, reply = _app_deltas(monkeypatch, [text])
    assert "".join(deltas) == "See [link=file:///x without an end\nThen "


def test_a_stored_automation_result_holds_the_path(monkeypatch):
    """An automation result (a workflow names its folder and report with VAF's own link) is
    stored, shown, sent and kept as a notification with the path, converted before any cut.
    MUTATION: drop the conversion in `_push_result_to_web_ui` - red."""
    import types

    import vaf.core.automation as auto
    import vaf.core.session as session_mod
    import vaf.harness.web_interface as wifc

    text, shown = OWN_CASES["route"]
    stored, shown_live, messenger, notes = [], [], [], []

    class _SM:
        def append_background_message(self, sid, content, **kw):
            stored.append(content)

    wi = types.SimpleNamespace(
        connection_sessions={"ws": "chat-1"}, connection_users={"ws": "scope-a"},
        _session_owner_scope=lambda sid: "scope-a",
        emit_agent_message_append=lambda content, **kw: shown_live.append(content))
    monkeypatch.setattr(session_mod, "SessionManager", _SM)
    monkeypatch.setattr(wifc, "get_web_interface", lambda: wi)
    from vaf.core.messaging_connections import Delivery
    monkeypatch.setattr("vaf.core.messaging_connections.deliver_to_main_messenger",
                        lambda scope, username, body, file_path=None:
                        messenger.append(body) or Delivery(True, "telegram"))
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda *a, **k: notes.append(k["summary"]))
    task = types.SimpleNamespace(name="Report", user_scope_id="scope-a")
    assert auto._push_result_to_web_ui(task, "success", text) is True
    assert stored and stored[0].endswith(shown) and "[link=" not in stored[0]
    assert shown_live == stored and messenger[0].endswith(shown) and notes == [shown]


def test_a_stored_background_question_holds_the_path(monkeypatch):
    """A question the agent asks in the web chat (`ask_user`) is stored with the path, as the
    browser shows it. MUTATION: drop the conversion in `emit_message_to_web_ui` - red."""
    import types

    import vaf.core.session as session_mod
    import vaf.core.thinking_mode as tm
    import vaf.harness.web_interface as wifc

    text, shown = OWN_CASES["posix"]
    stored = []

    class _SM:
        def append_background_message(self, sid, content, **kw):
            stored.append(content)
            return object()

    wi = types.SimpleNamespace(emit_agent_message_append=lambda **kw: None)
    monkeypatch.setattr(session_mod, "SessionManager", _SM)
    monkeypatch.setattr(wifc, "get_web_interface", lambda: wi)
    assert tm.emit_message_to_web_ui("scope-a", text, session_id="chat-1") == "chat-1"
    assert stored == [shown]
