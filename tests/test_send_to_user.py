# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Guards for the channel-agnostic send_to_user delivery tool.

The tool wraps the one canonical deliver_to_main_messenger router: the platform is
resolved at RUN time from main_messenger, never chosen by the model (live
incident f9efc6d6: a generated automation hardwired send_telegram and dumped
raw tool output). These tests pin the tool contract, every registry copy the
tool must join (thinking-mode strip set, agent/engine scope injection, router
pin, engine path map), the front-office default-deny, and the automation-lane
double-delivery dedup.
"""
import io
import os
import threading
import pytest
from pathlib import Path
from types import SimpleNamespace

from test_checked_file_is_opened import ALICE, _pair, accounts  # noqa: F401
from test_sent_file_is_the_checked_file import CALLER, LANES, _main, world  # noqa: F401

import vaf.core.agent as agent_mod
import vaf.workflows.engine as engine_mod
from vaf.core.automation import _SEND_STEP_TOOLS, _delivered_via_send_step
from vaf.core.front_office_tools import FRONT_OFFICE_ALLOWED_TOOLS
from vaf.core.thinking_mode import _SENT_TOOLS
from vaf.tools.send_to_user import SendToUserTool
from vaf.workflows.engine import _WORKFLOW_REL_PATH_ARGS


# ── tool contract ────────────────────────────────────────────────────────────

def test_tool_contract():
    t = SendToUserTool()
    assert t.name == "send_to_user"
    assert t.permission_level == "write"
    assert t.side_effect_class == "irreversible"  # Whare Wananga: never probe-send
    assert t.admin_only is False  # non-admin users deliver to their own messenger
    assert t.parameters["required"] == ["message"]
    assert "file_path" in t.parameters["properties"]


# ── registry copies the tool must join (Rule 2) ──────────────────────────────

def test_thinking_mode_strips_send_to_user():
    # The strip filter is a NAME SET, not a prefix match: a new send tool that
    # is not listed becomes an untracked outbound channel in background runs.
    assert "send_to_user" in _SENT_TOOLS


def test_agent_dispatch_injects_user_scope():
    # Without the injection branch, deliver_to_main_messenger falls back to
    # username="admin" - a non-admin automation would deliver to the admin's
    # messenger (cross-user leak).
    src = Path(agent_mod.__file__).read_text(encoding="utf-8")
    assert 'if name in ALL_SEND_TOOLS or name == "send_to_user":' in src, (
        "agent.py send-tool arg-injection lost send_to_user or the channel send tools"
    )


def test_agent_router_pins_send_to_user_when_messenger_available():
    src = Path(agent_mod.__file__).read_text(encoding="utf-8")
    assert 'tools_set.add("send_to_user")' in src, (
        "router exposure block no longer pins send_to_user for connected users"
    )


def test_engine_injects_user_scope():
    src = Path(engine_mod.__file__).read_text(encoding="utf-8")
    assert 'elif tool_name in ALL_SEND_TOOLS or tool_name == "send_to_user":' in src, (
        "workflow engine scope-injection lost send_to_user or the channel send tools"
    )


def test_engine_resolves_relative_file_path_into_project_dir():
    # A bare filename written by an earlier write_file step resolves into the
    # shared project dir; send_to_user's file_path must resolve the same way or
    # the attachment silently never arrives (router ignores missing files).
    assert _WORKFLOW_REL_PATH_ARGS.get("send_to_user") == ("file_path",)


def test_front_office_default_deny():
    # Contacts must not gain a second owner back-channel: front office is a
    # strict allow-list and send_to_user deliberately stays out of it.
    assert "send_to_user" not in FRONT_OFFICE_ALLOWED_TOOLS


# ── run() behavior ───────────────────────────────────────────────────────────

def _run(monkeypatch, router_result, notifications, **kwargs):
    calls = {}

    def fake_send(user_scope_id, username, text, file_path=None):
        calls["args"] = (user_scope_id, username, text, file_path)
        return mc.Delivery(*router_result)

    import vaf.core.messaging_connections as mc
    monkeypatch.setattr(mc, "deliver_to_main_messenger", fake_send)
    import vaf.core.user_notifications as un
    monkeypatch.setattr(un, "append_notification",
                        lambda *a, **k: notifications.append((a, k)) or {})
    result = SendToUserTool().run(**kwargs)
    return result, calls


def test_success_reports_actual_channel(monkeypatch):
    notifications = []
    result, calls = _run(
        monkeypatch, (True, "discord"), notifications,
        message="Report ready.", username="alice", user_scope_id="scope1",
    )
    assert "sent to the user via Discord" in result
    assert calls["args"][0] == "scope1" and calls["args"][1] == "alice"
    assert notifications == []


def test_no_messenger_falls_back_honestly(monkeypatch):
    # (False, None) = no main_messenger / channel down / send failed. The tool
    # must NOT claim messenger success and must leave a Web UI notification
    # preview instead of dropping the content silently.
    notifications = []
    result, _ = _run(
        monkeypatch, (False, None), notifications,
        message="Hello", username="alice", user_scope_id="scope1",
    )
    assert "sent to the user via" not in result.lower()
    assert "Could not deliver via messenger" in result
    assert len(notifications) == 1
    assert notifications[0][0][0] == "scope1"  # scoped at the emit site


def test_think_blocks_are_stripped(monkeypatch):
    notifications = []
    _, calls = _run(
        monkeypatch, (True, "telegram"), notifications,
        message="<think>secret reasoning</think>Hi Alice", username="alice", user_scope_id=None,
    )
    assert "secret reasoning" not in calls["args"][2]
    assert "Hi Alice" in calls["args"][2]


def test_missing_attachment_still_sends_text(monkeypatch):
    # Attachment is best-effort by router contract: a bad file path must not
    # kill the text delivery, but the result must say the file was skipped.
    notifications = []
    result, calls = _run(
        monkeypatch, (True, "telegram"), notifications,
        message="Summary", file_path="/nonexistent/nowhere_42.html",
        username="alice", user_scope_id=None,
    )
    assert calls["args"][3] is None
    assert "sent to the user via Telegram" in result
    assert "attachment skipped" in result


# ── automation-lane double-delivery dedup ────────────────────────────────────

def test_send_step_tools_cover_all_send_tools():
    assert _SENT_TOOLS <= _SEND_STEP_TOOLS


def test_dedup_detects_confirmed_delivery():
    assert _delivered_via_send_step([
        {"tool": "web_search", "status": "success", "result": "..."},
        {"tool": "send_to_user", "status": "success",
         "result": "Message sent to the user via Telegram."},
    ]) is True


def test_dedup_keeps_push_on_failed_or_unclear_send():
    # Fail-safe direction: a duplicate message beats a lost one.
    assert _delivered_via_send_step([
        {"tool": "send_telegram", "status": "success",
         "result": "No Telegram contact found for this user."},
    ]) is False
    assert _delivered_via_send_step([
        {"tool": "send_to_user", "status": "failed",
         "result": "Message sent to the user via Telegram."},
    ]) is False
    assert _delivered_via_send_step([]) is False
    assert _delivered_via_send_step(None) is False


# ── prompt-lane double-delivery dedup (live 2026-07-14: calendar check) ──────

def test_agent_history_dedup_detects_confirmed_send():
    from vaf.core.automation import _delivered_via_agent_history
    assert _delivered_via_agent_history([
        {"role": "user", "content": "run"},
        {"role": "tool", "tool_call_id": "1", "name": "send_telegram",
         "content": "Message sent to the user via Telegram."},
    ]) is True


def test_agent_history_dedup_requires_send_tool_and_success():
    from vaf.core.automation import _delivered_via_agent_history
    # phrase quoted inside a NON-send tool result must not suppress the push
    assert _delivered_via_agent_history([
        {"role": "tool", "tool_call_id": "1", "name": "web_search",
         "content": "docs say: Message sent to the user via Telegram."},
    ]) is False
    # send tool that FAILED must not suppress the push
    assert _delivered_via_agent_history([
        {"role": "tool", "tool_call_id": "1", "name": "send_telegram",
         "content": "No Telegram contact found for this user."},
    ]) is False
    assert _delivered_via_agent_history([]) is False
    assert _delivered_via_agent_history(None) is False


# ── router outbound recording (live 2026-07-14: 'aktive timer?' context gap) ─

@pytest.fixture
def _session_store(tmp_path, monkeypatch):
    import vaf.core.session as session_mod
    monkeypatch.setattr(session_mod, "default_sessions_dir", lambda: tmp_path / "sessions")
    return tmp_path / "sessions"


def test_router_records_outbound_into_channel_session(monkeypatch, _session_store):
    import vaf.core.messaging_connections as mc
    from vaf.core.session import SessionManager, take_transcript_changed
    store_calls = []
    import vaf.core.channel_message_store as store_mod
    monkeypatch.setattr(store_mod, "append_message",
                        lambda **kw: store_calls.append(kw))

    mc._record_outbound("telegram", "12345", "Hello", "alice", "scope1")
    saved = SessionManager().load("telegram_12345", restore_state=False, repoint=False)
    assert [(m.role, m.content) for m in saved.messages] == [("assistant", "Hello")]
    # An outbound-FIRST session is stamped with its owner scope (ownership gates).
    assert saved.metadata.get("user_scope_id") == "scope1"
    assert len(store_calls) == 1 and store_calls[0]["channel"] == "telegram"
    # The append went through the background primitive: the live agent on this
    # session is told its file grew.
    assert take_transcript_changed("telegram_12345") is True


def test_router_recording_persists_the_message_kind(monkeypatch, _session_store):
    """MUTATION: drop `kind=kind` from any `_record_outbound` call in
    send_to_main_messenger. A thinking question mirrored into the Telegram session
    carries kind="thinking", the same tag the Web UI path persists, so the chat
    renders it as the proactive bubble it was."""
    import vaf.core.messaging_connections as mc
    from vaf.core.session import SessionManager
    import vaf.core.channel_message_store as store_mod
    monkeypatch.setattr(store_mod, "append_message", lambda **kw: None)
    monkeypatch.setattr(mc, "get_messaging_connections",
                        lambda username, user_scope_id: {"main_messenger": "telegram", "available": []})
    monkeypatch.setattr(mc, "get_telegram_chat_id", lambda scope, uname: "12345")
    monkeypatch.setattr("vaf.core.telegram_reply.send_telegram_reply", lambda chat_id, text: True)

    assert mc.send_to_main_messenger("scope1", "alice", "Soll ich?", kind="thinking") == (True, "telegram")

    saved = SessionManager().load("telegram_12345", restore_state=False, repoint=False)
    assert [(m.role, m.content, m.kind) for m in saved.messages] == [("assistant", "Soll ich?", "thinking")]


def test_router_recording_respects_whatsapp_bridge_ownership(monkeypatch, _session_store):
    # WhatsApp: session id follows the bridge convention (username inside) and
    # the STORE append is skipped - the bridge sender loop records it itself.
    import vaf.core.messaging_connections as mc
    from vaf.core.session import SessionManager
    store_calls = []
    import vaf.core.channel_message_store as store_mod
    monkeypatch.setattr(store_mod, "append_message",
                        lambda **kw: store_calls.append(kw))

    mc._record_outbound("whatsapp", "4917012345@s.whatsapp.net", "Hi", "alice", None)
    saved = SessionManager().load("whatsapp_alice_4917012345", restore_state=False, repoint=False)
    assert [m.content for m in saved.messages] == ["Hi"]
    assert store_calls == []


def test_thinking_callers_record_their_sends():
    # The waiting latch is one scope-keyed slot that any turn on the scope can
    # consume; the transcript is the record. Neither thinking-mode call site may
    # opt out of recording again (live 2026-09-02: a room wake took the latch,
    # and the user's real answer on Telegram met an agent with no trace of its
    # own question). The kinds are pinned in test_background_reply_needs_a_person.
    from pathlib import Path
    import re
    import vaf.core.thinking_mode as tm
    src = Path(tm.__file__).read_text(encoding="utf-8")
    calls = re.findall(r"send_to_main_messenger\([^)]*\)", src)
    assert calls, "thinking-mode no longer calls send_to_main_messenger?"
    opted_out = [c for c in calls if "record=False" in c]
    assert not opted_out, (
        f"thinking-mode send_to_main_messenger call(s) opt out of recording: {opted_out}"
    )


# ── dedup must survive the end-of-turn history squash (live 2026-07-13 15:52) ─

def _squash(entries):
    # Build the squashed note with the REAL runtime function so this test can
    # never drift from the actual squash format (agent.py turn finalize
    # consolidates tool entries into one '[Context: ...]' system note - the
    # dedup reads history AFTER that happened).
    from vaf.core.context import summarize_tool_turn
    note = summarize_tool_turn(entries)
    assert note, "squash produced nothing - fixture broken"
    return [{"role": "system", "content": note}]


def test_agent_history_dedup_detects_send_in_squashed_note():
    from vaf.core.automation import _delivered_via_agent_history
    squashed = _squash([{
        "role": "tool", "tool_call_id": "1", "name": "send_to_user",
        "content": "Message and document tagesbericht_1552.html sent to the user via Telegram.",
    }])
    assert _delivered_via_agent_history(squashed) is True


def test_squashed_failed_or_foreign_lines_keep_the_push():
    from vaf.core.automation import _delivered_via_agent_history
    # failed send in the squash -> push stays on
    failed = _squash([{
        "role": "tool", "tool_call_id": "1", "name": "send_to_user",
        "content": "Could not deliver via messenger: no main_messenger configured.",
    }])
    assert _delivered_via_agent_history(failed) is False
    # success phrase inside a NON-send tool's snippet -> push stays on
    foreign = _squash([{
        "role": "tool", "tool_call_id": "1", "name": "web_search",
        "content": "docs say: Message sent to the user via Telegram.",
    }])
    assert _delivered_via_agent_history(foreign) is False


# ── file-level dedup: did an in-run send already carry a document? ───────────

def test_file_dedup_detects_document_send_in_steps_and_history():
    from vaf.core.automation import (
        _file_delivered_via_agent_history,
        _file_delivered_via_send_step,
    )
    doc = "Message and document report.html sent to the user via Telegram."
    text_only = "Message sent to the user via Telegram."
    assert _file_delivered_via_send_step(
        [{"tool": "send_to_user", "status": "success", "result": doc}]) is True
    assert _file_delivered_via_send_step(
        [{"tool": "send_to_user", "status": "success", "result": text_only}]) is False
    assert _file_delivered_via_send_step(None) is False
    assert _file_delivered_via_agent_history(
        [{"role": "tool", "tool_call_id": "1", "name": "send_telegram", "content": doc}]) is True
    assert _file_delivered_via_agent_history(
        [{"role": "tool", "tool_call_id": "1", "name": "send_telegram", "content": text_only}]) is False


def test_file_dedup_survives_squash_and_ignores_warning_paths():
    from vaf.core.automation import _file_delivered_via_agent_history
    squashed = _squash([{
        "role": "tool", "tool_call_id": "1", "name": "send_to_user",
        "content": "Message and document tagesbericht_1552.html sent to the user via Telegram.",
    }])
    assert _file_delivered_via_agent_history(squashed) is True
    # a text-only success whose WARNING tail mentions a path containing "document"
    # must NOT count as a delivered file (the detection keys on the success PREFIX)
    warn = _squash([{
        "role": "tool", "tool_call_id": "1", "name": "send_to_user",
        "content": ("Message sent to the user via Telegram."
                    " WARNING: attachment skipped - file not found: /home/user/documents/x.pdf"),
    }])
    assert _file_delivered_via_agent_history(warn) is False


# ── a file that did not arrive is said, to the agent and to the person ───────

APP = "the Veyllo App"
LABELS = {"telegram": "Telegram", "discord": "Discord", "whatsapp": "WhatsApp",
          "veyllo_app": "Veyllo App"}


@pytest.fixture
def said(world, monkeypatch):  # noqa: F811
    """Everything a person reads on the channel, and what the channel's session keeps, while no
    file gets through (``world.outcome``; the app has no answer of its own, so it refuses)."""
    import vaf.core.messaging_connections as mc
    from vaf.core import telegram_send
    from vaf.core.app_link import bridge
    out = SimpleNamespace(read=[], kept=[], world=world)
    post, deliver, me = telegram_send.requests.post, bridge.deliver, threading.current_thread()

    def posting(url, json=None, **kw):
        if json and "recipient_id" not in json and threading.current_thread() is me:
            out.read.append(json.get("text") or json.get("content"))
        return post(url, json=json, **kw)

    def delivering(scope, username, text, file_path=None):
        if file_path is not None and world.outcome != "ok":
            return False
        if text:
            out.read.append(text)
        return deliver(scope, username, text, file_path)

    monkeypatch.setattr(telegram_send.requests, "post", posting)
    monkeypatch.setattr(bridge, "deliver", delivering)
    from vaf.core import whatsapp_send
    confirmed = whatsapp_send.send_with_confirmation

    def whatsapp(username, jid, text, **kw):
        if kw.get("document_path") is None:
            out.read.append(text)
            return whatsapp_send.SENT_TEXTS[0]
        return confirmed(username, jid, text, **kw)

    monkeypatch.setattr(whatsapp_send, "send_with_confirmation", whatsapp)
    monkeypatch.setattr("vaf.core.session.SessionManager.append_background_message",
                        lambda _s, sid, text, **_k: out.kept.append((sid, text)))
    out.push = lambda channel, text, path: _main_lane(world, channel, lambda: (
        mc.deliver_to_main_messenger(ALICE, "alice", text, file_path=str(path))))
    return out


def test_only_this_tests_own_posts_are_read(said):  # noqa: F811
    """A heartbeat another test left behind posts too. MUTATION: note every thread's post in
    ``said`` - red."""
    from vaf.core import telegram_send
    post = lambda: telegram_send.requests.post("http://x", json={"client_id": "1", "text": "beat"})  # noqa: E731
    thread = threading.Thread(target=post, daemon=True)
    thread.start()
    thread.join(10)
    assert said.read == []
    post()
    assert said.read == ["beat"]


def _main_lane(w, channel, call):
    """``call`` with ``channel`` as the main messenger and its bridge running."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SendToUserTool, "run", lambda _self, **_k: call())
        return _main(channel)(w, "")


@pytest.mark.parametrize("channel", LABELS)
def test_a_failed_file_is_reported_and_the_person_told(accounts, said, channel):  # noqa: F811
    """MUTATION, one per channel: `return ""` from its ``send_file`` whatever happened - red.
    MUTATION: leave out the note in `_tell_file_error` - red; send it for an arrived file - red."""
    path = _pair(accounts, "f.txt")
    said.world.outcome = "fail"
    answer = _main(channel)(said.world, path)
    assert answer.startswith(f"Message sent to the user via {LABELS[channel]}. WARNING: f.txt was not sent. ")
    assert "Message and document" not in answer
    text, note = said.read
    assert text == CALLER["message"]
    assert note.startswith("f.txt could not be sent: ") and note.endswith(". Ask me for a link to it.")
    assert [kept for _sid, kept in said.kept] == [text, note]
    assert len({sid for sid, _kept in said.kept}) == 1
    said.read.clear(), said.kept.clear()
    said.world.outcome = "ok"
    answer = _main(channel)(said.world, path)
    assert answer == f"Message and document f.txt sent to the user via {LABELS[channel]}."
    assert said.read == [CALLER["message"]] and len(said.kept) == 1


@pytest.mark.parametrize("channel", LABELS)
def test_a_file_over_the_channels_limit_goes_the_same_way(accounts, said, monkeypatch, channel):  # noqa: F811
    """The text arrives, on the Veyllo App too, and the person is told their own next step, not the
    sender's. MUTATION: leave out `limit_reason` in the router - red (nothing goes to the app but
    the text, and no reason names the limit); ask `refusal_for` there instead - red."""
    from vaf.core import channels
    monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, channel, 1024 * 1024)
    path = _pair(accounts, "big.bin")
    path.write_bytes(b"x" * (1024 * 1024 + 1))
    done = said.push(channel, "here it is", path)
    why = ("The document is larger than 1 MiB, the most VAF sends over "
           f"{APP if channel == 'veyllo_app' else LABELS[channel]}.")
    assert (done.sent, done.channel, done.file_error) == (True, channel, why)
    assert said.read == ["here it is", f"big.bin could not be sent: {why} Ask me for a link to it."]
    assert said.world.sent == []
    assert _main(channel)(said.world, path).endswith(
        f" WARNING: big.bin was not sent. {why} Send a smaller file or a link to it.")


@pytest.mark.parametrize("channel", LABELS)
def test_a_file_that_was_the_whole_message_fails_with_it(accounts, said, channel):  # noqa: F811
    """The person reads the note in its place. MUTATION: return the note's result as the
    delivery's - red."""
    import vaf.core.messaging_connections as mc
    path = _pair(accounts, "f.txt")
    said.world.outcome = "fail"
    done = said.push(channel, "", path)
    assert (done.sent, done.channel) == (False, None) and done.file_error
    assert [text.split(":")[0] for text in said.read] == ["f.txt could not be sent"]
    assert [text for _sid, text in said.kept] == said.read
    said.world.outcome = "ok"
    assert said.push(channel, "", path) == mc.Delivery(True, channel)
    assert len(said.read) == 1


def _no_answer(monkeypatch):
    """Every channel takes the whole document and none of them answers."""
    from vaf.core import telegram_send, whatsapp_send
    post = telegram_send.requests.post

    def silent(url, files=None, **kw):
        if files:
            raise telegram_send.requests.ReadTimeout("HTTPSConnectionPool(host='x'): Read timed out.")
        return post(url, **kw)
    monkeypatch.setattr(telegram_send.requests, "post", silent)
    monkeypatch.setattr(whatsapp_send, "_in_process_sender",
                        lambda *_a, **_k: whatsapp_send.SEND_UNCONFIRMED)


@pytest.mark.parametrize("channel", ["telegram", "discord", "whatsapp"])
def test_a_document_that_may_have_arrived_is_told_to_the_caller_alone(accounts, said, monkeypatch, channel):  # noqa: F811
    """No note says "could not be sent", and the agent is told not to send it again unasked.
    MUTATION: answer a read timeout like any other error in `post_document`, or in
    `send_discord_message` - red; treat `SEND_UNCONFIRMED` as a failure in `_via_whatsapp` - red;
    write the note for it too in `_tell_file_error` - red."""
    _no_answer(monkeypatch)
    path = _pair(accounts, "f.txt")
    assert _main(channel)(said.world, path) == (
        f"Message sent to the user via {LABELS[channel]}, but its document may not have arrived: f.txt. "
        "Nobody confirmed it. Send it again only if the user says it did not arrive.")
    assert said.read == [CALLER["message"]]
    done = said.push(channel, "here it is", path)
    assert done.sent and done.file_unconfirmed


@pytest.mark.parametrize("answer, unclear", [("SEND_UNCONFIRMED", True), ("NOT_TAKEN", False)])
@pytest.mark.parametrize("with_file", [False, True], ids=["text", "text-and-file"])
def test_a_whatsapp_text_nobody_confirmed(accounts, said, monkeypatch, answer, unclear, with_file):  # noqa: F811
    """The agent hears that the text may be there and not to send it again; one that surely did
    not go out is a failure as before. The notification does not claim that no messenger is
    connected, and a file whose text did not get through is named to whoever pushes a result.
    MUTATION: count the unconfirmed text as refused in `_via_whatsapp` -> red. MUTATION: drop the
    file's reason -> the file rows go red."""
    from vaf.core import messaging_connections as mc
    from vaf.core import whatsapp_send
    path = _pair(accounts, "f.txt") if with_file else ""
    word = whatsapp_send.SEND_UNCONFIRMED if unclear else whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN)
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation", lambda *_a, **_k: word)
    notes = []
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda scope, **k: notes.append((scope, k["title"], k["summary"])))
    heard = _main("whatsapp")(said.world, path)
    assert ("Send it again only if the user says it did not arrive." in heard) is unclear
    assert heard.startswith("The message may have reached" if unclear else "Could not deliver")
    assert "sent to the user via" not in heard, "an automation would drop its own report"
    assert notes == [(ALICE, "Message for you", CALLER["message"])]
    if with_file:
        done = said.push("whatsapp", "here it is", path)
        assert (done.sent, done.channel, done.text_unclear) == (False, None, unclear)
        assert done.file_error == (mc.TEXT_UNCONFIRMED if unclear else mc.TEXT_REFUSED)


def test_a_refused_text_leaves_the_files_own_reason(accounts, said, monkeypatch):  # noqa: F811
    """A file that could not go anyway keeps the reason that helps. MUTATION: write the text's
    refusal over it -> red."""
    from vaf.core import channels, whatsapp_send
    monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, "whatsapp", 1)
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation",
                        lambda *_a, **_k: whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN))
    done = said.push("whatsapp", "here it is", _pair(accounts, "f.txt"))
    assert not done.sent and "The document is larger than" in done.file_error


@pytest.mark.parametrize("answer, notice", [
    ("Message sent via WhatsApp.", ("Message sent via WhatsApp", "success")),
    ("SEND_UNCONFIRMED", ("WhatsApp did not confirm this message", "skipped")),
    ("NOT_TAKEN", None),
])
def test_send_whatsapp_posts_what_happened(accounts, said, monkeypatch, answer, notice):  # noqa: F811
    """MUTATION: post "Message sent" whatever the answer -> the last two rows go red. MUTATION:
    warn about a second send only for a document -> the unconfirmed row goes red."""
    from vaf.core import whatsapp_send
    word = {"SEND_UNCONFIRMED": whatsapp_send.SEND_UNCONFIRMED,
            "NOT_TAKEN": whatsapp_send.failure_text(whatsapp_send.NOT_TAKEN)}.get(answer, answer)
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation", lambda *_a, **_k: word)
    notes = []
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda scope, **k: notes.append((k["title"], k["status"])))
    heard = LANES["send_whatsapp"](said.world, "")
    assert notes == ([notice] if notice else [])
    assert heard == (f"{word} Send it again only if it did not arrive." if answer == "SEND_UNCONFIRMED" else word)


@pytest.mark.parametrize("tool", ["send_telegram", "send_discord", "send_whatsapp"])
def test_the_channels_own_tool_says_so_as_well(accounts, said, monkeypatch, tool):  # noqa: F811
    """MUTATION: let `ArrivalUnknown` through, or answer it as a failure, in `SendTelegramTool` or
    `SendDiscordTool` - red; leave the last sentence out in `SendWhatsAppTool` - red."""
    from vaf.core import whatsapp_send
    _no_answer(monkeypatch)
    answer = LANES[tool](said.world, _pair(accounts, "f.txt"))
    if tool == "send_whatsapp":
        assert answer == f"{whatsapp_send.SEND_UNCONFIRMED} Send it again only if it did not arrive."
    else:
        assert answer.startswith(f"Message and document sent to the user via {LABELS[tool[5:]]}, but "
                                 "they may not have arrived: f.txt. ")
        assert answer.endswith("Send it again only if the user says it did not arrive.")


def test_an_application_that_does_not_ask_gets_the_answers_it_knows(accounts, said, monkeypatch, tmp_path):  # noqa: F811
    """A document without an answer is a plain failure for a caller of the documented senders, and
    raises only with ``raise_unclear``. So does a text that broke off. MUTATION: raise without the
    keyword in either sender - red; leave the keyword out on the way in `send_discord_dm` - red."""
    from vaf.core import discord_send, telegram_send
    from vaf.core.outgoing_file import ArrivalUnknown, PartlySent
    _no_answer(monkeypatch)
    path = str(_pair(accounts, "f.txt"))
    telegram = lambda **k: telegram_send.send_telegram_message("77", "hi", file_path=path, **k)  # noqa: E731
    dm = lambda **k: discord_send.send_discord_dm("t", "78", "hi", file_path=path, **k)  # noqa: E731
    message = lambda **k: discord_send.send_discord_message("t", "7", "hi", file_path=path, **k)  # noqa: E731
    ok, reason = telegram()
    assert ok is False and reason.startswith("Telegram sendDocument failed: Nobody confirmed it.")
    assert dm() is False and message() is False
    for send in (telegram, dm, message):
        with pytest.raises(ArrivalUnknown):
            send(raise_unclear=True)

    monkeypatch.setattr(telegram_send, "post_text", _broken_off)
    ok, reason = telegram_send.send_telegram_message("77", "hi")
    assert ok is False and reason.startswith("Telegram sendMessage failed after the first parts had arrived: 500")
    with pytest.raises(PartlySent):
        telegram_send.send_telegram_message("77", "hi", raise_unclear=True)


def _broken_off(*_a, **_k):
    from vaf.core.outgoing_file import PartlySent
    raise PartlySent("the first part\n\nends here", "500 no")


def _long():
    return "\n".join(f"line {n} " + "x" * 60 for n in range(150))


@pytest.mark.parametrize("outcome", ["ok", "fail"])
def test_a_text_that_breaks_off_is_not_sent_again_from_the_start(accounts, said, monkeypatch, outcome):  # noqa: F811
    """The second of three parts is refused: the file still goes out, the agent reads up to where
    the text arrived, and an automation takes the report as delivered. MUTATION: answer a broken
    off text as a failure in `post_text` or in `_to_main_messenger` - red; leave ``cut`` out of
    any of the answers in `SendToUserTool` - red."""
    import vaf.core.automation as auto
    from vaf.core import telegram_send
    post, texts = telegram_send.requests.post, []

    def refusing(url, json=None, files=None, **kw):
        if not files and "text" in (json or {}):
            texts.append(json["text"])
            if len(texts) == 2:
                return SimpleNamespace(ok=False, status_code=500, text="no")
        return post(url, json=json, files=files, **kw)
    monkeypatch.setattr(telegram_send.requests, "post", refusing)
    said.world.outcome = outcome
    path = _pair(accounts, "f.txt")
    monkeypatch.setitem(CALLER, "message", _long())
    answer = _main("telegram")(said.world, path)
    end = " ".join(texts[0].split())[-60:]
    assert f'Only its beginning arrived, up to "{end}". Send the rest, not all of it again.' in answer
    assert ("Message and document f.txt sent" in answer) is (outcome == "ok")
    assert bool(said.world.sent) and len([t for t in texts if t.startswith("line")]) == 2
    steps = [{"tool": "send_to_user", "status": "success", "result": answer}]
    history = _squash([{"role": "tool", "tool_call_id": "1", "name": "send_to_user", "content": answer}])
    assert auto._delivered_via_send_step(steps) and auto._delivered_via_agent_history(history)


# ── a text that breaks off: what arrived, and who is told ────────────────────

#: Three parts with white space between them that no part carries.
PARTS = ["first " + "a" * 4000, "second " + "b" * 4000, "third " + "c" * 4000]
TEXT = "\n\n\n".join(PARTS)
CUT = 'My long text is incomplete. It arrived up to "{}". If the rest does not follow, ask me for it.'
UNCLEAR = 'My long text may have arrived only up to "{}". Please check where it ends and ask me for the rest.'
REFUSED = SimpleNamespace(ok=False, status_code=500, text="no")


def _answers(monkeypatch, **odd):
    """Telegram's answer to the nth text (``n2=...``): a response, or an exception to raise.
    Every other one arrives. ``rest`` answers all from the first odd one on."""
    from vaf.core import telegram_send
    post, count = telegram_send.requests.post, []

    def posting(url, json=None, files=None, **kw):
        if not files and "text" in (json or {}):
            count.append(json["text"])
            verdict = odd.get(f"n{len(count)}")
            if "rest" in odd and len(count) > min(int(key[1:]) for key in odd if key != "rest"):
                verdict = odd["rest"]
            if isinstance(verdict, Exception):
                raise verdict
            if verdict is not None:
                return verdict
        return post(url, json=json, files=files, **kw)
    monkeypatch.setattr(telegram_send.requests, "post", posting)
    return count


def _timed_out():
    from vaf.core import telegram_send
    return telegram_send.requests.ReadTimeout("HTTPSConnectionPool(host='x'): Read timed out.")


@pytest.fixture
def stored(said, monkeypatch):  # noqa: F811
    """What the channel's message store keeps, and the notifications of the web UI."""
    out = SimpleNamespace(rows=[], notices=[])
    monkeypatch.setattr("vaf.core.channel_message_store.append_message", lambda **row: out.rows.append(row["body"]))
    monkeypatch.setattr("vaf.core.user_notifications.append_notification",
                        lambda scope, **k: out.notices.append((scope, k["title"], k["summary"])))
    return out


@pytest.mark.parametrize("arrived,why", [(1, "refused"), (2, "no connection")])
def test_the_person_reads_up_to_where_a_text_arrived(accounts, said, stored, monkeypatch, arrived, why):  # noqa: F811
    """After the text, once, and the file still follows. The history holds exactly the beginning
    that arrived, then the note. MUTATION: leave out the note in `_to_main_messenger` - red;
    record ``text`` there, or only the last part in `post_text` - red; call every
    exception there unclear - red."""
    from vaf.core import telegram_send
    odd = REFUSED if why == "refused" else telegram_send.requests.ConnectTimeout("no route")
    _answers(monkeypatch, **{f"n{arrived + 1}": odd})
    done = said.push("telegram", TEXT, _pair(accounts, "f.txt"))
    note = CUT.format(PARTS[arrived - 1][-60:])
    assert said.read == PARTS[:arrived] + [note]
    assert said.world.sent
    whole = "\n\n\n".join(PARTS[:arrived])
    assert TEXT.startswith(whole) and [text for _sid, text in said.kept] == stored.rows == [whole, note]
    assert (done.sent, done.text_cut, done.text_unclear) == (True, PARTS[arrived - 1][-60:], False)
    assert stored.notices == []


def test_a_note_of_an_unrecorded_delivery_is_not_recorded(accounts, said, stored, monkeypatch):  # noqa: F811
    """MUTATION: ignore ``record`` in `_tell_person` - red."""
    import vaf.core.messaging_connections as mc
    _answers(monkeypatch, n2=REFUSED)
    path = str(_pair(accounts, "f.txt"))
    _main_lane(said.world, "telegram", lambda: mc.deliver_to_main_messenger(
        ALICE, "alice", TEXT, file_path=path, record=False))
    assert said.read[-1].startswith("My long text") and said.kept == stored.rows == []


def test_a_later_part_without_an_answer_may_have_arrived(accounts, said, stored, monkeypatch):  # noqa: F811
    """The person and the agent read that, and no automation sends the report again. MUTATION: do
    not ask `_may_have_arrived` in `post_text` - red; word both cases alike in `_tell_text_cut` or
    in `SendToUserTool` - red."""
    import vaf.core.automation as auto
    _answers(monkeypatch, n2=_timed_out())
    monkeypatch.setitem(CALLER, "message", TEXT)
    answer = _main("telegram")(said.world, _pair(accounts, "f.txt"))
    end = PARTS[0][-60:]
    assert answer.endswith(f' Its beginning arrived, up to "{end}"; nobody confirmed the part after it. '
                           "Ask the user where the text ends before you send the rest.")
    assert "Send the rest, not all" not in answer
    assert said.read == [PARTS[0], UNCLEAR.format(end)]
    assert [text for _sid, text in said.kept] == [PARTS[0], UNCLEAR.format(end)]
    assert auto._delivered_via_send_step([{"tool": "send_to_user", "status": "success", "result": answer}])


def test_a_first_part_without_an_answer_is_a_failure(accounts, said, stored, monkeypatch):  # noqa: F811
    """As for every short text. MUTATION: raise `PartlySent` when nothing arrived - red."""
    from vaf.core import telegram_send
    _answers(monkeypatch, n1=_timed_out(), n2=_timed_out())
    ok, reason = telegram_send.post_text("token", "77", TEXT)
    assert ok is False and "timed out" in reason
    done = said.push("telegram", TEXT, _pair(accounts, "f.txt"))
    assert (done.sent, done.channel, done.text_cut) == (False, None, "")
    assert said.read == said.kept == stored.rows == []


@pytest.mark.parametrize("silent", [False, True], ids=["refused", "unclear"])
def test_a_note_the_channel_does_not_take_becomes_a_notification(accounts, said, stored, monkeypatch, silent):  # noqa: F811
    """One, for that account, and the history does not claim the note. MUTATION: ignore the answer
    of `_tell_person` - red."""
    _answers(monkeypatch, n2=_timed_out() if silent else REFUSED, rest=_timed_out())
    said.push("telegram", TEXT, _pair(accounts, "f.txt"))
    note = (UNCLEAR if silent else CUT).format(PARTS[0][-60:])
    assert stored.notices == [(ALICE, "Message incomplete", note)]
    assert [text for _sid, text in said.kept] == [PARTS[0]]


def test_a_text_that_arrives_whole_has_no_note(accounts, said, stored, monkeypatch):  # noqa: F811
    """MUTATION: always send the note - red."""
    done = said.push("telegram", TEXT, _pair(accounts, "f.txt"))
    assert said.read == PARTS and [text for _sid, text in said.kept] == stored.rows == [TEXT]
    assert (done.sent, done.text_cut, done.text_unclear, stored.notices) == (True, "", False, [])


@pytest.mark.parametrize("each,sent", [(46.0, 1), (44.0, 2), (20.0, 3)])
def test_no_part_starts_once_the_text_took_too_long(monkeypatch, each, sent):
    """The first one is always tried. MUTATION: remove the deadline in `post_text`, or do not hand
    it on in `send_telegram_message` - red; count it before the first part - red."""
    from vaf.core import telegram_send
    clock, texts = [1000.0], []

    def post(_url, json=None, **_k):
        texts.append(json["text"])
        clock[0] += each
        return SimpleNamespace(ok=True, status_code=200, text="")
    monkeypatch.setattr(telegram_send.requests, "post", post)
    monkeypatch.setattr(telegram_send, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr("vaf.core.channel_secrets.channel_secret", lambda _channel: "token")
    send = lambda: telegram_send.send_telegram_message(  # noqa: E731
        "77", TEXT, raise_unclear=True, stop_after_s=telegram_send.TEXT_BEFORE_FILE_S)
    if sent == 3:
        assert send() == (True, "")
    else:
        with pytest.raises(telegram_send.PartlySent, match="it took too long") as cut:
            send()
        assert cut.value.unclear is False and cut.value.arrived == "\n\n\n".join(PARTS[:sent])
    assert texts == PARTS[:sent]


def test_only_the_text_before_a_file_has_that_limit(accounts, said, stored, monkeypatch):  # noqa: F811
    """MUTATION: leave ``stop_after_s`` out in `_via_telegram` - red."""
    from vaf.core import telegram_send
    limits = []
    real = telegram_send.post_text
    monkeypatch.setattr(telegram_send, "post_text",
                        lambda *a, stop_after_s=None: limits.append(stop_after_s) or real(*a))
    said.push("telegram", TEXT, _pair(accounts, "f.txt"))
    assert limits == [telegram_send.TEXT_BEFORE_FILE_S]


def test_a_queued_reply_of_six_slow_parts_arrives_whole(monkeypatch):
    """Nobody hears of a break in the bridge's queue, so its texts have no deadline. MUTATION: make
    `TEXT_BEFORE_FILE_S` the default of ``stop_after_s`` in `post_text` - red."""
    import queue

    from vaf.api import telegram_bridge
    from vaf.core import telegram_send
    clock, texts, parts = [0.0], [], [f"{n} " + "x" * 4000 for n in range(6)]

    def post(_url, json=None, **_k):
        texts.append(json["text"])
        clock[0] += 9.5
        return SimpleNamespace(ok=True, status_code=200, text="")
    monkeypatch.setattr(telegram_send.requests, "post", post)
    monkeypatch.setattr(telegram_send, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    waiting = queue.Queue()
    monkeypatch.setattr(telegram_bridge, "_outgoing_queue", waiting)
    waiting.put(("77", "\n".join(parts)))
    waiting.put(None)
    telegram_bridge._sender_loop("token")
    assert texts == parts and clock[0] == 57.0


def _telegram_that(monkeypatch, ends):
    """A server on this machine that takes one text, and ends the second as ``ends`` says."""
    import socket
    import threading

    from vaf.core import telegram_send
    server = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(telegram_send, "TELEGRAM_API", f"http://127.0.0.1:{server.getsockname()[1]}")
    monkeypatch.setattr(telegram_send, "_PART_TIMEOUT", 0.5)
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    answer = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\n"
    done = threading.Event()

    def serve():
        for last in (False, True):
            conn, _ = server.accept()
            got = b""
            while b"}" not in got:
                got += conn.recv(65536)
            if not last:
                if ends == "refused":
                    server.close()
                conn.sendall(answer + b"{}")
            elif ends == "answer cut off":
                conn.sendall(answer + b"{")
            elif ends == "no answer":
                done.wait(10)
            conn.close()
            if ends == "refused":
                return
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def close():
        done.set()
        thread.join(10)
        server.close()
    return close


@pytest.mark.parametrize("ends,unclear", [("closed", True), ("answer cut off", True), ("no answer", True),
                                          ("refused", False)])
def test_a_part_that_was_sent_and_not_answered_is_unclear(monkeypatch, ends, unclear):
    """Over a real connection. MUTATION: ask for `ReadTimeout` alone in `_may_have_arrived` - red;
    call every `ConnectionError` unclear there - red; leave out `ChunkedEncodingError` - red."""
    from vaf.core import telegram_send
    close = _telegram_that(monkeypatch, ends)
    try:
        with pytest.raises(telegram_send.PartlySent) as cut:
            telegram_send.post_text("token", "77", TEXT)
    finally:
        close()
    assert (cut.value.arrived, cut.value.unclear) == (PARTS[0], unclear)


def test_a_part_that_found_no_connection_did_not_arrive():
    """Nor one whose certificate was refused; a TLS connection that was cut off may have. MUTATION:
    ask `_may_have_arrived` for no `never_connected`, or for every kind - red."""
    import ssl

    from vaf.core import telegram_send
    errors = telegram_send.requests.exceptions
    assert not telegram_send._may_have_arrived(errors.ConnectTimeout("no route"))
    assert not telegram_send._may_have_arrived(errors.ProxyError("no proxy"))
    assert not telegram_send._may_have_arrived(errors.SSLError(ssl.SSLCertVerificationError(1, "expired")))
    assert telegram_send._may_have_arrived(errors.SSLError(ssl.SSLEOFError(8, "EOF occurred")))
    assert not telegram_send._may_have_arrived(ValueError("no JSON"))


def test_a_call_with_a_file_has_time_for_all_of_it(monkeypatch):
    """MUTATION: return 120 or 240 from `budget_seconds` - red; answer 360 without a file, or over a
    higher configured value - red."""
    from vaf.core import telegram_send
    from vaf.core.bounded_run import tool_budget_seconds
    from vaf.core.config import Config
    from vaf.core.outgoing_file import channels
    seconds = {"value": 120}
    real = Config.get
    monkeypatch.setattr(Config, "get", classmethod(
        lambda _cls, key, *a: seconds["value"] if key == "tool_timeout_seconds" else real(key, *a)))
    tool, with_file = SendToUserTool(), {"message": "x", "file_path": "/home/user/f.txt"}
    assert tool_budget_seconds(tool, with_file) == 360
    assert tool_budget_seconds(tool, {"message": "x"}) == tool_budget_seconds(tool, {"file_path": " "}) == 120
    seconds["value"] = 600
    assert tool_budget_seconds(tool, with_file) == 600

    part = 2 * telegram_send._PART_TIMEOUT
    text = telegram_send.TEXT_BEFORE_FILE_S + part + telegram_send._WAIT_LIMIT + part
    upload = sum(telegram_send._upload_timeout(channels.CHANNEL_FILE_LIMITS["telegram"]))
    notes = 2 * part        # about the text and about the file
    assert 330 < text + 2 * upload + notes <= 360


def _cut_mismatches(draws, seed):
    """Random texts in small parts with a random failing one: the texts whose `arrived` is not
    the beginning of the text, or holds something else than the parts that arrived."""
    import random

    from vaf.core import telegram_send
    from vaf.core.outgoing_file import PartlySent
    rng, wrong, cuts = random.Random(seed), [], 0
    squeeze = lambda value: "".join(value.split())  # noqa: E731
    with pytest.MonkeyPatch.context() as patch:
        for _ in range(draws):
            text = "".join(rng.choices(("a", "b", " ", "\t", "\r", "\n", "\r\n"),
                                       weights=(5, 3, 3, 1, 1, *rng.sample((1, 6), 2)), k=rng.randint(0, 120)))
            patch.setattr(telegram_send, "TEXT_LIMIT", rng.randint(2, 30))
            fails, sent = rng.randint(1, 8), []

            def post(_url, json=None, **_k):
                if len(sent) + 1 == fails:
                    return REFUSED
                sent.append(json["text"])
                return SimpleNamespace(ok=True, status_code=200, text="")
            patch.setattr(telegram_send.requests, "post", post)
            try:
                telegram_send.post_text("token", "77", text)
            except PartlySent as cut:
                cuts += 1
                if not (text.startswith(cut.arrived) and cut.arrived.endswith(sent[-1])
                        and squeeze(cut.arrived) == squeeze("".join(sent))):
                    wrong.append((text, sent, cut.arrived))
    return wrong, cuts


def test_what_arrived_is_the_beginning_of_any_text():
    """MUTATION: search from the start of the text again in `post_text` - red."""
    wrong, cuts = _cut_mismatches(300, seed=967)
    assert wrong == [] and cuts > 100


def test_an_unconfirmed_document_after_a_text_that_broke_off_tells_both(monkeypatch):
    import vaf.core.messaging_connections as mc
    from vaf.core.outgoing_file import OutgoingFile
    from vaf.tools import send_to_user
    monkeypatch.setattr(send_to_user, "outgoing_allowed",
                        lambda p: (OutgoingFile(io.BytesIO(b"x"), "f.txt"), p, ""))
    answer, _ = _run(monkeypatch, (True, "telegram", mc.UNCONFIRMED, "the end"), [], message="x", file_path="f.txt")
    assert "may not have arrived: f.txt" in answer and 'up to "the end"' in answer


@pytest.mark.parametrize("asked,pauses,whole", [(3, [3.0], True), (60, [], False), ("soon", [], False)])
def test_a_part_telegram_puts_off_is_sent_once_more(monkeypatch, asked, pauses, whole):
    """Only that part, after a pause within the bound. MUTATION: start again with the first part -
    red; drop the bound - red; do not wait at all - red."""
    from vaf.core import telegram_send
    from vaf.core.outgoing_file import PartlySent
    sent, waited = [], []

    def post(url, json=None, **_k):
        sent.append(json["text"])
        if len(sent) == 2:
            return SimpleNamespace(ok=False, status_code=429, text="slow down",
                                   json=lambda: {"parameters": {"retry_after": asked}})
        return SimpleNamespace(ok=True, status_code=200, text="")
    monkeypatch.setattr(telegram_send.requests, "post", post)
    monkeypatch.setattr(telegram_send, "_pause", waited.append)
    if whole:
        assert telegram_send.post_text("token", "77", _long()) == (True, "")
        assert sent[1] == sent[2] and "\n".join(sent[:1] + sent[2:]) == _long()
    else:
        with pytest.raises(PartlySent, match="429 slow down"):
            telegram_send.post_text("token", "77", _long())
        assert len(sent) == 2
    assert waited == pauses


def test_the_pauses_of_one_text_have_a_bound_together(monkeypatch):
    """MUTATION: do not take the pause off ``spare`` - red."""
    from vaf.core import telegram_send
    waited = []
    monkeypatch.setattr(telegram_send, "_pause", waited.append)
    replies = iter([429, 200, 429, 200, 200])
    monkeypatch.setattr(telegram_send.requests, "post", lambda *_a, **_k: (lambda code: SimpleNamespace(
        ok=code == 200, status_code=code, text="", json=lambda: {"parameters": {"retry_after": 6}}))(next(replies)))
    with pytest.raises(telegram_send.PartlySent):
        telegram_send.post_text("token", "77", _long())
    assert waited == [6.0]


def test_a_long_text_has_no_blank_part():
    """MUTATION: return the parts as they are in `chunk_whatsapp_text` - red."""
    from vaf.core.whatsapp_send import chunk_whatsapp_text
    parts = chunk_whatsapp_text("a" * 4095 + "\n\n" + "b" * 5000, 4096)
    assert [len(part) for part in parts] == [4095, 4096, 904]


@pytest.mark.parametrize("reason,step", [
    ("Too many documents are still waiting for a confirmation. Try again in an hour.", "You can send a link to it."),
    (None, "Send a smaller file or a link to it.")])
def test_a_smaller_file_is_the_step_for_a_size_refusal_alone(accounts, world, monkeypatch, reason, step):  # noqa: F811
    """MUTATION: say "a smaller file" for every reason in `SendToUserTool` - red."""
    from vaf.core import channels, whatsapp_send
    if reason:
        monkeypatch.setattr(whatsapp_send, "COPIES_LIMIT", 1)
    else:
        monkeypatch.setitem(channels.CHANNEL_FILE_LIMITS, "whatsapp", 1)
        reason = "The document is larger than 0 MB, the most VAF sends over WhatsApp."
    assert _main("whatsapp")(world, _pair(accounts, "f.txt")).endswith(
        f"WARNING: f.txt was not sent. {reason} {step}")


def test_the_person_never_reads_what_is_meant_for_the_sender():
    """MUTATION: drop the "Cannot send" half in `plain_reason` - red."""
    from vaf.core import whatsapp_send as ws
    for text in (ws.REPLY_NOT_ALLOWED, ws.SERVER_WITHOUT_REPLY_RULE, ws.NO_ACCOUNT_FOR_REQUEST):
        assert ws.plain_reason(text) == "WhatsApp did not accept it."
    # Nobody asked WhatsApp. MUTATION: leave `NOT_TAKEN` out in `plain_reason` - red.
    assert ws.plain_reason(ws.failure_text(ws.NOT_TAKEN)) == ws.NOT_TAKEN
    assert ws.plain_reason("WhatsApp bridge is not running.") == "WhatsApp bridge is not running."


RAW = ("HTTPSConnectionPool", "sendDocument", "error_code", "Errno", "whatsapp_bridge_ipc", "{", "\\")


@pytest.mark.parametrize("channel,failure", [
    ("telegram", "refused"), ("telegram", "cut off"), ("discord", "refused"), ("discord", "cut off"),
    ("whatsapp", "refused"), ("whatsapp", "disk full"), ("veyllo_app", "cut off")])
def test_the_person_reads_a_plain_sentence_and_the_log_the_reason(accounts, said, monkeypatch,  # noqa: F811
                                                                  channel, failure):
    """The answer the agent gets is as plain. MUTATION: return the sender's own error from
    `_via_telegram`, `_via_whatsapp` or the router's last ``except`` - red; leave out `_log_file`
    beside it - red (Telegram, WhatsApp and the app)."""
    from vaf.core import log_helper, telegram_send, whatsapp_send
    from vaf.core.app_link import bridge
    post, logged = telegram_send.requests.post, []
    cut = telegram_send.requests.ConnectionError(
        "HTTPSConnectionPool(host='x'): /sendDocument (write operation timed out)")
    folder = str(whatsapp_send.ipc_requests_dir())

    def refusing(url, files=None, **kw):
        if not files:
            return post(url, **kw)
        if failure == "cut off":
            raise cut
        return SimpleNamespace(ok=False, status_code=400, text='{"ok":false,"error_code":400}')

    def full(path, _data):
        raise OSError(28, "No space left on device", str(path))
    monkeypatch.setattr(telegram_send.requests, "post", refusing)
    monkeypatch.setattr(log_helper, "append_domain_log", lambda _domain, line: logged.append(line))
    if channel == "veyllo_app":
        def deliver(_scope, _name, text, file_path=None):
            if file_path is not None:
                raise RuntimeError("HTTPSConnectionPool: timed out")
            return said.read.append(text) or True
        monkeypatch.setattr(bridge, "deliver", deliver)
    elif failure == "disk full":
        monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
        monkeypatch.setattr(whatsapp_send, "read_bridge_state",
                            lambda: {"running": True, "usernames": [], "reply_rule": True})
        monkeypatch.setattr(whatsapp_send, "write_json_atomic", full)
    else:
        monkeypatch.setattr(whatsapp_send, "_in_process_sender", lambda *_a, **_k: whatsapp_send.failure_text(
            f"{{Errno}} {folder}"))
    path = _pair(accounts, "f.txt")
    done = said.push(channel, "here it is", path)
    assert done.sent and done.file_error == f"{LABELS[channel]} did not accept it."
    assert said.read[1:] == [f"f.txt could not be sent: {done.file_error} Ask me for a link to it."]
    for raw in (*RAW, folder):
        assert raw not in done.file_error + said.read[1]
    if channel != "discord":                         # its sender logs its own refusals
        assert any(raw in line for line in logged for raw in ("400", "timed out", "Errno", "enqueue"))


def test_the_bridge_answers_without_a_folder(accounts, said, monkeypatch):  # noqa: F811
    """What the agent reads from `send_whatsapp` when a request cannot be written. MUTATION: put
    ``e`` itself into `_send_on_a_lane`'s answer - red."""
    from vaf.core import whatsapp_send
    monkeypatch.setattr(whatsapp_send, "_in_process_sender", None)
    monkeypatch.setattr(whatsapp_send, "read_bridge_state",
                        lambda: {"running": True, "usernames": [], "reply_rule": True})

    def full(path, _data):
        raise OSError(28, "No space left on device", str(path))
    monkeypatch.setattr(whatsapp_send, "write_json_atomic", full)
    answer = LANES["send_whatsapp"](said.world, _pair(accounts, "f.txt"))
    assert answer == ("WhatsApp could not deliver the message: Failed to enqueue the message: "
                      f"{os.strerror(28)}")


@pytest.mark.parametrize("text", ["here it is", ""])
def test_a_path_without_a_file_is_reported(accounts, said, text):  # noqa: F811
    """MUTATION: drop `NO_FILE` in `deliver_to_main_messenger` - red."""
    path = _pair(accounts, "f.txt").with_name("gone.txt")
    done = said.push("discord", text, path)
    assert (done.sent, done.file_error) == (bool(text), "There is no such file.")
    assert said.read == ([text, "gone.txt could not be sent: There is no such file. "
                          "Ask me what became of it."] if text else [])


@pytest.mark.parametrize("outcome,kept", [("ok", "document"), ("fail", "text")])
def test_the_history_names_a_document_only_when_one_went_out(accounts, said, monkeypatch, outcome, kept):  # noqa: F811
    """MUTATION: hand ``attach`` to `_record_outbound` whatever became of it - red."""
    rows = []
    monkeypatch.setattr("vaf.core.channel_message_store.append_message", lambda **row: rows.append(row))
    said.world.outcome = outcome
    said.push("telegram", "here it is", _pair(accounts, "f.txt"))
    assert (rows[0]["body"], rows[0]["content_type"]) == ("here it is", kept)


@pytest.mark.parametrize("with_file", [True, False], ids=["with a file", "as the bridge's loop posts it"])
def test_a_long_text_arrives_whole_over_telegram(accounts, said, with_file):  # noqa: F811
    """In parts Telegram takes, in order. MUTATION: post only the first part in `post_text` - red."""
    from vaf.core import telegram_send
    text = "\n".join(f"line {n} " + "x" * 60 for n in range(150))
    if with_file:
        said.push("telegram", text, _pair(accounts, "f.txt"))
        assert said.world.sent
    else:
        assert telegram_send.post_text("token", "77", text) == (True, "")
    assert len(said.read) == 3 and all(len(part) <= 4096 for part in said.read)
    assert "\n".join(said.read) == text


@pytest.mark.parametrize("text", ["here it is", ""])
def test_a_file_that_cannot_be_opened_is_named_without_its_path(accounts, said, monkeypatch, text):  # noqa: F811
    """MUTATION: drop the error of `OutgoingFile.of` in `deliver_to_main_messenger` - red; hand on
    ``str(e)`` - red."""
    from vaf.core.outgoing_file import OutgoingFile
    path = _pair(accounts, "f.txt")

    def broken(value):
        if not value:
            return None
        raise PermissionError(13, "Permission denied", str(path))
    monkeypatch.setattr(OutgoingFile, "of", broken)
    done = said.push("discord", text, path)
    assert (done.sent, done.file_error) == (bool(text), "It could not be opened.")
    assert said.read == ([text] if text else []) + [
        "f.txt could not be sent: It could not be opened. Ask me what became of it."]


def test_the_old_entry_still_answers_a_pair(accounts, said, monkeypatch):  # noqa: F811
    """MUTATION: return the `Delivery` from `send_to_main_messenger` - red."""
    import vaf.core.messaging_connections as mc
    said.world.main("discord")
    said.world.outcome = "fail"
    path = str(_pair(accounts, "f.txt"))
    assert mc.send_to_main_messenger(ALICE, "alice", "x", file_path=path) == (True, "discord")
    assert mc.send_to_main_messenger(ALICE, "alice", "", file_path=path) == (False, None)
