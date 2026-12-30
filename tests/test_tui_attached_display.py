# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What the terminal attached to the running service shows (vaf/cli/tui_app/service_bridge.py): the
gauge of the chat on screen and of no other, the notices of the service's own jobs, the ring after a
turn that worked, an export that says what it lacks, and a reply that already ran when its chat was
opened.

`attach_harness.FakeService` plays the service; the last test asks VAF's own `/ws` handler and its
live record. Each test names the mutation it catches.
"""
import random
import threading

import pytest

from attach_harness import FakeService, Recorder
from test_tui_local_commands import stored_chat  # noqa: F401
from test_tui_reconnect import OTHER, _said, link, real  # noqa: F401
from test_tui_service_bridge import (  # noqa: F401
    CHAT, _run, _settle, _start, _until, attached_app, boot)
from vaf.cli.tui_app import service_bridge as sb

CLAUSE = " · The reply being written is not in it yet."


def _figures(service, sid, used, total=10000):
    service.push({"type": "context_status", "sessionId": sid,
                  "stats": {"tokens": used, "max_tokens": total}})


def _last_frame(bridge, service):
    """One more frame behind those pushed so far; set once it was handled, and so were they."""
    request = {"done": threading.Event()}
    with bridge._save_lock:
        bridge._saves.append(request)
    service.push({"type": "config_saved", "status": "success"})
    return request["done"]


def _read_all(bridge, service):
    """Every frame pushed so far was handled. Not on the app's thread, which draws them."""
    assert _last_frame(bridge, service).wait(30)


def _tool(sub, call="c1", at="2026-12-01T10:00:00", turn="t-run", **fields):
    return {"type": "tool_update", "sessionId": CHAT, "subType": sub, "toolId": call,
            "name": "web_search", "timestamp": at, "turnId": turn,
            "data": '{"query": "vaf"}' if sub == "start" else "3 results", **fields}


def _text(content, number=1, turn="t-run", **fields):
    return {"type": "agent_message_update", "sessionId": CHAT, "role": "assistant",
            "round": number, "content": content, "turnId": turn, **fields}


def _end(content, turn="t-run"):
    return {"type": "message_complete", "sessionId": CHAT, "content": content, "turnId": turn}


# ── the gauge ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("how", ["clear", "new", "another"])
def test_the_gauge_has_no_figure_for_another_chat(attached_app, how):  # noqa: F811
    """MEASURED BEFORE: the old chat's 50 % stayed. A chat just opened has no figure, a late one of
    the chat left changes nothing, and its own fills the gauge again without cutting a key hint.
    MUTATION: drop the reset; draw 0 % for a chat without figures; do not fit the strip again - red."""
    from vaf.cli.tui_app.widgets import ContextBar, KeyHints
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service
    service.chats[OTHER] = [{"role": "user", "content": "another question"}]

    async def drive(pilot):
        bar, hints = app.query_one(ContextBar), app.query_one(KeyHints)
        assert "%" not in str(bar.render()) and "▱" in str(bar.render())
        _figures(service, CHAT, 5000)
        assert await _settle(pilot, lambda: "50%" in str(bar.render()))
        bridge.load_session(CHAT)               # the same chat once more: its figures still hold
        assert await _settle(pilot, lambda: bridge._active_switch() is None)
        assert await _settle(pilot, _last_frame(bridge, service).is_set)
        assert "50%" in str(bar.render())
        {"clear": bridge.clear_conversation, "new": bridge.new_session,
         "another": lambda: bridge.load_session(OTHER)}[how]()
        assert await _settle(pilot, lambda: bridge._shown_id not in ("", CHAT))
        _figures(service, CHAT, 6000)
        assert await _settle(pilot, _last_frame(bridge, service).is_set)
        await pilot.pause()
        text = str(bar.render())
        assert "%" not in text and "Tok" not in text and "▰" not in text and "▱" in text
        _figures(service, bridge.session.id, 123456, 200000)
        assert await _settle(pilot, lambda: "61%" in str(bar.render()))
        await pilot.pause()
        assert hints.region.width >= KeyHints.width_for(hints.shown) + 2, "whole, and with a gap"
        assert hints.region.right <= bar.region.x
    _run(app, drive)


def test_the_hints_never_touch_the_gauge(attached_app):  # noqa: F811
    """At the narrowest row each detail of the gauge fits in, and one cell below it. MEASURED
    BEFORE: the row's padding counted as room, so the last hint ran into the gauge. MUTATION: count
    it again - red."""
    from vaf.cli.tui_app.widgets import ContextBar, KeyHints, StatusStrip
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        bar, hints = app.query_one(ContextBar), app.query_one(KeyHints)
        strip = app.query_one(StatusStrip)
        _figures(service, CHAT, 123456, 200000)
        assert await _settle(pilot, lambda: "61%" in str(bar.render()))
        padding = app.size.width - strip.size.width
        full = KeyHints.width_for(len(KeyHints.PAIRS)) + 2 + padding
        for level in ContextBar.LEVELS:
            for width in (full + bar.width_for(level), full + bar.width_for(level) - 1):
                await pilot.resize_terminal(width, 32)
                await pilot.pause()
                assert strip.size.width == width - padding
                gap = strip.size.width - bar.width_for(bar._level) - KeyHints.width_for(hints.shown)
                assert gap >= 2, (width, bar._level, hints.shown)
    _run(app, drive)


def test_a_new_chat_after_a_reconnect_has_no_figure(link):  # noqa: F811
    """The chat was deleted while the service was away, so another one is opened. MUTATION: keep
    the figures - red."""
    bridge, events = link.opened()
    _figures(link.service, CHAT, 5000)
    assert _until(lambda: events.of("context")[-1:] == [(5000, 10000)])
    after = link.lose(back=False)
    after.chats.pop(CHAT)
    link.back()
    assert link.again()
    assert bridge.session.id != CHAT and events.of("context")[-1] == (0, 0)


# ── a chat list that is none ────────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", ["x", {}, None, 7])
def test_a_chat_list_that_is_none_changes_nothing(boot, bad):  # noqa: F811
    """A reply runs in the chat left, so `undo` waits. MEASURED BEFORE: a bad list counted as an
    empty one, so that chat was taken for deleted and `undo` was free. MUTATION: drop the look at the
    type - red."""
    boot.service.chats[OTHER] = [{"role": "user", "content": "another question"}]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("a long task")
    bridge.load_session(OTHER)
    assert _until(lambda: bridge._shown_id == OTHER)
    rows, said, listed = bridge.list_sessions(), bridge.command_refusal("undo"), set(bridge._listed)
    assert rows and said
    lists = len(events.of("session_list"))
    bridge._list_wanted = True
    boot.service.push({"type": "session_list", "sessions": bad})
    _read_all(bridge, boot.service)
    assert bridge.list_sessions() == rows and bridge.command_refusal("undo") == said
    assert bridge._listed == listed and len(events.of("session_list")) == lists
    boot.service.push({"type": "session_list", "sessions": boot.service.rows()})
    assert _until(lambda: len(events.of("session_list")) == lists + 1), "the next one is shown"


# ── export ──────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("then, clause", [
    ("another chat", CLAUSE), ("ended", ""), ("another chat, ended", ""),
    ("the connection ended", CLAUSE), ("ended while away", ""), ("another chat, unnamed", CLAUSE),
    ("another chat, unnamed, ended", "")])
def test_an_export_names_a_browsers_reply_it_lacks(link, stored_chat, tmp_path, then,  # noqa: F811
                                                   clause):
    """An export that waited behind another command while a reply of a browser's ran. MEASURED
    BEFORE: with another chat on screen by then the clause was missing. MUTATION: look only when
    the file is written; only when the command is given; count one whose end was not told as
    running although its chat, on screen, is idle; count one of VAF's own words, which name no
    turn, as running after its end - red."""
    bridge, events = link.opened()
    service, target = link.service, tmp_path / "chat.md"
    turn = None if "unnamed" in then else "t-run"
    service.push(_text("Writing", turn=turn))
    assert _until(lambda: bridge.turn_running)
    with bridge._local_lock:
        bridge.export_session(str(target))
        assert _until(lambda: (sb.LOCAL_WAIT_NOTE,) in events.of("system_note"))
        if then.startswith("another chat"):
            bridge.new_session()
            assert _until(lambda: bridge._shown_id not in ("", CHAT))
        if then.endswith(", ended") or then == "ended":
            service.push(_end("Writing", turn=turn))
        if then == "the connection ended":
            link.lose(back=False)
            assert _until(lambda: bridge._closed)
        elif then == "ended while away":        # its end was never told, the chat says it rests
            service = link.lose()
            assert link.again() and _until(lambda: not bridge.turn_running)
            _read_all(bridge, service)
        else:
            _read_all(bridge, service)
    assert _until(lambda: any("Exported to" in n for n in link.notes()))
    assert [n for n in link.notes() if "Exported to" in n] == [f"Exported to: {target}{clause}"]


# ── the palette ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("width, wide", [(110, 60), (40, 40), (30, 30)])
def test_the_palette_fits_the_screen(attached_app, width, wide):  # noqa: F811
    """MEASURED BEFORE: 60 cells on every screen, cut off at 40 columns. MUTATION: remove
    `max-width` - red."""
    app = attached_app.app

    async def drive(pilot):
        app.action_palette()
        await pilot.pause()
        box = app.screen.query_one("#palette-box").region
        assert box.width == wide and box.x >= 0 and box.right <= width
    _run(app, drive, size=(width, 32))


# ── the ring of a turn that worked ──────────────────────────────────────────────────

@pytest.mark.parametrize("how, ring", [
    ("tools", True), ("no tool", False), ("stopped here", False), ("stopped elsewhere", False),
    ("failed", False), ("left without an end", False), ("another message waits", False)])
def test_the_ring_after_a_turn_that_worked(boot, monkeypatch, how, ring):  # noqa: F811
    """As in process: a turn that ran tools and was neither stopped nor failed; then the bar rests.
    MEASURED BEFORE: never. MUTATION: drop any one condition; go to rest at once - red."""
    monkeypatch.setattr(sb, "SUCCESS_RING_S", 0.01)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    service, turn = boot.service, "turn-1"
    bridge.submit_turn("look it up")
    if how == "another message waits":
        bridge.submit_turn("and this")
    if how != "no tool":
        service.push(_tool("start", turn=turn))
        service.push(_tool("end", at="2026-12-01T10:00:01", turn=turn,
                           **({"aborted": "stopped"} if how == "stopped elsewhere" else {})))
    service.push(_text("Found.", turn=turn))
    if how == "stopped here":
        _read_all(bridge, service)
        bridge.stop_turn()
    if how == "left without an end":
        service.left(CHAT, turn)
    else:
        service.push(_end("" if how == "failed" else "Found.", turn=turn))
        service.left(CHAT, turn)
    _read_all(bridge, service)
    if ring:
        assert _until(lambda: events.of("presence")[-1] == ("idle", ""))
        assert events.of("presence")[-2:] == [("success", ""), ("idle", "")]
    else:
        assert ("success", "") not in events.of("presence")
        assert events.of("presence")[-1] == (("thinking", "") if "waits" in how else ("idle", ""))


def test_the_ring_is_seen_to_its_end_and_never_covers_a_new_state(boot):  # noqa: F811
    """The queue's word behind the end leaves the ring alone; a new message ends it, and its timer
    does not come back. MUTATION: draw `idle` over the ring; keep the timer - red."""
    bridge, events = boot.run(CHAT)
    _start(bridge)
    bridge.submit_turn("look it up")
    boot.service.push(_tool("start", turn="turn-1"))
    boot.service.push(_end("Found.", turn="turn-1"))
    boot.service.left(CHAT, "turn-1")
    boot.service.push({"type": "status_update", "sessionId": CHAT, "status": "idle"})
    _read_all(bridge, boot.service)
    assert events.of("presence")[-1] == ("success", "")
    ring = bridge._ring
    bridge.submit_turn("and this")
    assert events.of("presence")[-1] == ("thinking", "")
    assert bridge._ring is None and ring.finished.is_set()


# ── the service's own jobs ──────────────────────────────────────────────────────────

def _job(active, done=0, kind="vllm_engine", error=""):
    return {"type": "maintenance_progress", "kind": kind, "active": active, "done": done,
            "total": 7, "pct": 0.0, "phase": "install_vllm", "error": error}


def test_a_turn_that_begins_as_the_ring_ends_is_shown(boot, monkeypatch):  # noqa: F811
    """The ring ends on its own timer, a frame arrives on another thread. MUTATION: do not look
    again after the resting state - red."""
    monkeypatch.setattr(sb, "SUCCESS_RING_S", 600)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for frame in (_tool("start"), _tool("end"), _end("Found it.")):
        boot.service.push(frame)
    assert _until(lambda: events.of("presence")[-1:] == [("success", "")])
    presence = events.presence

    def at_rest(state, detail=""):
        if state == "idle" and not bridge.turn_running:
            bridge._on_frame(_text("Next", turn="t-next"))
        presence(state, detail)
    monkeypatch.setattr(events, "presence", at_rest, raising=False)
    bridge._ring_over()
    assert bridge.turn_running and events.of("presence")[-1] == ("thinking", "")


def _jobs(events):
    from vaf.cli.tui_app.app import maintenance_notice
    return [maintenance_notice(snap, started=started) for snap, started in events.of("maintenance")]


@pytest.mark.parametrize("joins", ["before", "during"])
def test_a_job_of_the_service_is_told_once(boot, joins):  # noqa: F811
    """One notice at the start, one at the end, also for a job that ran when the terminal
    connected. MEASURED BEFORE: none. MUTATION: one per frame; do not ask at the start - red."""
    if joins == "during":
        boot.service.job = _job(True, 2)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    if joins == "during":
        assert _until(lambda: len(_jobs(events)) == 1), "no frame came by itself yet"
    for done in (2, 3, 4):
        boot.service.push(_job(True, done))
    boot.service.push(_job(False, 4, error="no room left [/disk]"))
    boot.service.push(_job(False, 4))
    _read_all(bridge, boot.service)
    assert _jobs(events) == [
        "vLLM setup running in the background (2/7)",
        "vLLM setup stopped: no room left [/disk] - see Settings > AI & Model or `vaf engine`"]
    assert boot.service.sent_types().count("get_maintenance_status") == 1


@pytest.mark.parametrize("still", [True, False])
def test_a_job_over_a_lost_connection(link, still):  # noqa: F811
    """A job that still runs is not told again; one that ended meanwhile is said to be over, not
    how it went, which nobody knows. MUTATION: do not ask after a reconnect; call it finished -
    red."""
    bridge, events = link.opened()
    link.service.push(_job(True, 1))
    assert _until(lambda: len(_jobs(events)) == 1)
    link.lose(job=_job(True, 5) if still else {})
    assert link.again()
    assert _until(lambda: "get_maintenance_status" in link.service.sent_types())
    _read_all(bridge, link.service)
    assert _jobs(events)[1:] == ([] if still else [
        "vLLM setup is no longer running - see Settings > AI & Model or `vaf engine`"])


def test_a_job_is_a_notice_on_the_screen(attached_app):  # noqa: F811
    """The text of the service is shown as it is, square brackets included. MUTATION: do not hand
    the notice to the app - red."""
    app, service = attached_app.app, attached_app.service

    async def drive(pilot):
        service.push(_job(True, 1, kind="memory_reembed"))
        service.push(_job(False, 1, error="no [/disk] left"))
        # Two jobs: the first one's end was never sent.
        def said():
            return [n.message for n in app._notifications]
        assert await _settle(pilot, lambda: len(said()) == 2)
        assert said() == ["database migration running in the background (1/7)",
                          "database migration is no longer running - see logs/memory.log"]
        service.push(_job(True, 1))
        service.push(_job(False, 1, error="no [/disk] left"))
        assert await _settle(pilot, lambda: len(said()) == 4)
        assert "no [/disk] left" in said()[-1]
        await pilot.pause()
    _run(app, drive)


# ── a reply that already runs ───────────────────────────────────────────────────────

RAN = [_text("<think>plan</think>I look"), _tool("start"),
       _tool("end", at="2026-12-01T10:00:01"), _text("Found", 2)]
REST = [_text("Found it.", 2), _end("I look\n\nFound it.")]
WHOLE = ["I look", "Found", " it."]


def _drawn(events):
    return [c for c in events.calls if c[0] in ("agent_think", "agent_chunk", "tool_start",
                                                "tool_end", "agent_message_done")]


WHOLE_DRAWN = [("agent_think", "plan"), ("agent_chunk", "I look"),
               ("tool_start", "web_search", "query=vaf"),
               ("tool_end", "web_search", True, "1.0s", "3 results"),
               ("agent_chunk", "Found"), ("agent_chunk", " it."), ("agent_message_done",)]


def _runs_elsewhere(service, events, turn="t-run"):
    """A browser's turn runs in the chat, and this is what it did so far."""
    service.turns[CHAT], service.running[CHAT] = [turn], turn
    service.texts[turn] = "asked in the browser"
    service.live[CHAT] = events


@pytest.mark.parametrize("opened", ["at the start", "later"])
def test_a_running_reply_is_drawn_when_its_chat_opens(boot, opened):  # noqa: F811
    """Its text and steps so far, once, below the question it answers; what comes live goes on in the
    same bubble, a step that comes twice is one, and esc stops it. MEASURED BEFORE: nothing until the
    next frame, and no step at all. MUTATION: drop the handler; drop the look at the step's key - red."""
    _runs_elsewhere(boot.service, RAN)
    boot.service.chats[OTHER] = []
    bridge, events = boot.run(CHAT if opened == "at the start" else OTHER)
    bridge.request_transcript_replay()
    if opened == "later":
        bridge.load_session(CHAT)
    assert _until(lambda: "Found" in _said(events))
    assert events.of("transcript_replay")[-1][0][0][:2] == ("user", "asked in the browser")
    assert events.of("system_note") == []
    assert bridge.turn_running and events.of("presence")[-1][0] != "idle"
    for frame in [RAN[1], RAN[2], *REST]:
        boot.service.push(frame)
    _read_all(bridge, boot.service)
    assert _drawn(events) == WHOLE_DRAWN
    assert not bridge.turn_running and events.of("turn_finished") == [(True,)]


def test_a_replay_brings_back_only_what_is_missing(link):  # noqa: F811
    """The connection ended in the middle of a reply: the step and the text of the time in between
    are drawn, the rest is on the screen already. MUTATION: draw the replayed text anew; forget the
    steps at the end of a connection - red."""
    bridge, events = link.opened()
    _runs_elsewhere(link.service, [])
    for frame in RAN[:2]:
        link.service.push(frame)
    assert _until(lambda: events.of("tool_start"))
    link.service.live[CHAT] = RAN
    after = link.lose(running=True)
    assert link.again()
    for frame in REST:
        after.push(frame)
    _read_all(bridge, after)
    assert _drawn(events) == WHOLE_DRAWN


@pytest.mark.parametrize("known", ["stored", "on screen"])
def test_a_turn_that_is_there_already_is_not_drawn_again(boot, known):  # noqa: F811
    """Its answer is in the transcript, or its end was drawn live while the service had this
    connection on another chat. MUTATION: drop either look - red."""
    service = boot.service
    if known == "stored":
        service.chats[CHAT] = [*service.chats[CHAT], *(
            {"role": role, "content": text, "turnId": "t-run", "timestamp": "2026-12-01T10:00:00"}
            for role, text in (("user", "asked"), ("assistant", "I look\n\nFound it.")))]
        service.live[CHAT] = [*RAN, *REST]
        bridge, events = boot.run(CHAT)
        _start(bridge)
        _read_all(bridge, service)
        assert _drawn(events) == []
        return
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for frame in [*RAN, *REST]:
        service.push(frame)
    _read_all(bridge, service)
    service.live[CHAT] = [*RAN, *REST]
    bridge._away = True                     # another chat's history came behind the one on screen
    bridge._keep_shown()
    _read_all(bridge, service)
    assert service.sent_types().count("load_session") == 2
    assert _drawn(events) == WHOLE_DRAWN


def test_an_end_that_comes_with_the_replay_and_live(boot):  # noqa: F811
    """The service sends a turn's end live even when the replay had it. A turn whose end is missing
    in the record is closed before the next one's text. No ring for what is over already. MUTATION:
    draw the second end; drop `_close_open_turn`; show the ring - red."""
    service = boot.service
    _runs_elsewhere(service, [_text("First", turn="t-old"), *RAN, *REST])
    bridge, events = boot.run(CHAT)
    _start(bridge)
    service.push(REST[-1])
    _read_all(bridge, service)
    assert _drawn(events) == [("agent_chunk", "First"), ("agent_message_done",), *WHOLE_DRAWN]
    assert ("success", "") not in events.of("presence")
    assert events.of("presence")[-1] == ("idle", "") and not bridge.turn_running


def test_a_text_cut_in_the_record_goes_on_live(boot):  # noqa: F811
    """The live record cuts a long text and marks it. MUTATION: draw the mark - red: the rest of the
    round would no longer extend what was shown."""
    _runs_elsewhere(boot.service, [_text("A long text" + sb.CUT_MARK)])
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.push(_text("A long text that goes on."))
    _read_all(bridge, boot.service)
    assert _said(events) == ["A long text", " that goes on."]


def test_the_cut_mark_is_the_services():
    from vaf.harness.live_view import TRUNCATED
    assert sb.CUT_MARK == TRUNCATED


@pytest.mark.parametrize("opened", ["at the start", "later"])
def test_on_the_screen_a_running_reply_stands_below_its_question(boot, request, opened):  # noqa: F811
    """One bubble per round and one card per step, in the order they happened. MUTATION: draw the
    replay before the transcript - red."""
    from vaf.cli.tui_app.widgets import AgentMessage, ToolCard, UserMessage
    service = boot.service
    if opened == "at the start":
        _runs_elsewhere(service, RAN)
    attached = request.getfixturevalue("attached_app")
    app, bridge = attached.app, attached.bridge

    async def drive(pilot):
        if opened == "later":
            assert await _settle(pilot, lambda: len(app.query(UserMessage)) == 1)
            service.chats[OTHER] = []
            bridge.load_session(OTHER)
            assert await _settle(pilot, lambda: bridge._shown_id == OTHER)
            _runs_elsewhere(service, RAN)
            bridge.load_session(CHAT)
        assert await _settle(pilot, lambda: len(app.query(ToolCard)) == 1
                             and len(app.query(AgentMessage)) == 3)
        for frame in REST:
            service.push(frame)
        assert await _settle(pilot, lambda: not bridge.turn_running)
        await pilot.pause()
        shown = [type(w).__name__ for w in app.transcript.children
                 if isinstance(w, (UserMessage, AgentMessage, ToolCard))]
        assert shown == ["UserMessage", "AgentMessage", "UserMessage", "AgentMessage", "ToolCard",
                         "AgentMessage"]
    _run(app, drive)


@pytest.mark.parametrize("opened", ["at the start", "later", "after a reconnect"])
@pytest.mark.parametrize("over", ["complete", "left", "dropped", "nobody asked"])
def test_a_reply_that_wrote_nothing_yet_is_running(link, monkeypatch, opened, over):  # noqa: F811
    """The bar says so and esc reaches it, until its end, however that is told. `nobody asked`: a
    timer's turn, of which the record has only what the terminal does not draw. MEASURED BEFORE:
    "ready", and esc sent nothing. MUTATION: drop `_mark_running` at the start, at a switch or after
    a reconnect; keep a dropped question's turn running - red."""
    if over == "nobody asked":
        monkeypatch.setattr(FakeService, "history", lambda service, sid: {
            "type": "history_update", "sessionId": sid, "messages": list(service.chats[sid]),
            "isActive": bool(service.turns.get(sid)), "live": bool(service.turns.get(sid))})
    if opened == "at the start":
        _runs_elsewhere(link.service, [])
    link.service.chats[OTHER] = []
    bridge, events = link.opened(OTHER if opened == "later" else CHAT)
    if opened == "later":
        _runs_elsewhere(link.service, [])
        bridge.load_session(CHAT)
        assert _until(lambda: bridge._shown_id == CHAT)
    elif opened == "after a reconnect":
        _runs_elsewhere(link.service, [])
        link.lose(running=True)
        assert link.again()
    service = link.service
    _read_all(bridge, service)
    assert bridge.turn_running and events.of("presence")[-1] == ("thinking", "")
    bridge.stop_turn(from_key=True)
    assert service.sent[-1] == {"type": "stop_generation", "sessionId": CHAT}
    if over == "complete":
        service.push(_end(""))
    service.left(CHAT, "t-run", dropped=over == "dropped")
    _read_all(bridge, service)
    assert not bridge.turn_running and events.of("presence")[-1] == ("idle", "")
    assert link.notes()[-1].startswith("Stopped.")


@pytest.mark.parametrize("fields", [
    {"isActive": True, "live": False}, {"isActive": False, "live": True}, {"live": True},
    {"isActive": True, "live": None}, {"isActive": "yes", "live": 1}])
@pytest.mark.parametrize("asked", [True, False])
def test_a_chat_that_does_not_say_what_runs_is_at_rest(boot, fields, asked):  # noqa: F811
    """Nothing would end a state taken from a stale or missing field. MUTATION: take `isActive`
    alone for a running turn; do not look at `live` - red."""
    service = boot.service
    messages = [{"role": "user", "content": "asked", **({"turnId": "t-1"} if asked else {})}]
    service.history = lambda sid: {"type": "history_update", "sessionId": sid,
                                   "messages": messages, **fields}
    bridge, events = boot.run(CHAT)
    bridge.request_transcript_replay()
    _read_all(bridge, service)
    runs = asked and fields == {"isActive": True, "live": False}        # its turn is known
    assert bridge.turn_running == runs
    assert [text for rows, _f in events.of("transcript_replay") for _r, text, _w in rows] == ["asked"]


def _shown_in_order(events):
    """The questions and what is drawn of the replies, in the order of the screen."""
    out = []
    for name, *args in events.calls:
        if name == "transcript_replay":
            out += [text for role, text, _when in args[0] if role == "user"]
        elif name in ("agent_chunk", "system_note"):
            out.append(args[0])
    return out


_LATER_ONE = "Waiting: this message is answered after the current reply."
_LATER = "Waiting: the last {n} messages are answered after the current reply."


@pytest.mark.parametrize("live, order", [
    ([_text("One", turn="t-1")], ["Q1", "One", "Q2", "Q3", _LATER.format(n=2)]),
    ([], ["Q1", "Q2", "Q3", _LATER.format(n=2)]),
    # Stored a moment later: the next one runs already.
    ([_text("One", turn="t-1"), _end("One", turn="t-1")], ["Q1", "One", "Q2", "Q3", _LATER_ONE]),
    # A timer's turn, which has no question.
    ([_text("Tick", turn="t-0")], ["Tick", "Q1", "Q2", "Q3", _LATER.format(n=3)])])
@pytest.mark.parametrize("opened", ["at the start", "later"])
def test_a_running_reply_stands_below_its_own_question(boot, opened, live, order):  # noqa: F811
    """With more messages waiting. MEASURED BEFORE: below the last of them, as its answer. MUTATION:
    draw every question before the replay; name the running one as waiting; take the first question's
    turn for over when a timer's writes - red."""
    service = boot.service
    service.chats[CHAT], service.chats[OTHER] = [], []
    service.turns[CHAT] = ["t-1", "t-2", "t-3"]
    service.texts.update({f"t-{n}": f"Q{n}" for n in (1, 2, 3)})
    service.live[CHAT] = live
    bridge, events = boot.run(CHAT if opened == "at the start" else OTHER)
    bridge.request_transcript_replay()
    if opened == "later":
        _read_all(bridge, service)
        events.calls.clear()
        bridge.load_session(CHAT)
        assert _until(lambda: bridge._shown_id == CHAT)
    _read_all(bridge, service)
    assert _shown_in_order(events) == order
    assert bridge.turn_running and events.of("presence")[-1] == ("thinking", "")
    service.push(_text("One more", turn="t-1"))
    _read_all(bridge, service)
    assert bridge._running_seen[CHAT] == "t-1"


def _waiting(service, count=2):
    """A browser's reply runs, and `count` of its messages wait."""
    _runs_elsewhere(service, [_text("One", turn="t-1")], turn="t-1")
    service.turns[CHAT] = [f"t-{n}" for n in range(1, count + 2)]


_STOPPED_TOO = "Stopped. Waiting messages were dropped too; send them again if needed."
_ELSEWHERE = "Waiting messages were dropped by a stop elsewhere; send them again if needed."
_GONE = ("The messages waiting in this chat will not be answered any more; send them again if "
         "needed.")


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("stop, said", [
    ("here", [_STOPPED_TOO]), ("elsewhere", [_ELSEWHERE]), ("elsewhere, then here", [_STOPPED_TOO]),
    ("here, with one of its own", [_STOPPED_TOO]),
    ("elsewhere, with one of its own", [_ELSEWHERE]), ("late", [_ELSEWHERE]), ("none", [])])
@pytest.mark.parametrize("again", [False, True])
def test_a_waiting_message_that_a_stop_drops_is_said_once(link, stop, said, count, again):  # noqa: F811
    """The screen said it would be answered. MEASURED BEFORE: "Stopped." or nothing. `late`: the
    reply had ended, so each drop finds a closed bubble. MUTATION: do not look at the announced
    turns; say it for one that starts; say it per message; two notes with a stop from here - red."""
    _waiting(link.service, count)
    bridge, events = link.opened()
    if again:
        link.lose(running=True)
        assert link.again()
    service = link.service
    _read_all(bridge, service)
    assert link.notes()[0].startswith("Waiting: ")
    events.calls.clear()
    if "own" in stop:
        bridge.submit_turn("mine")
        _read_all(bridge, service)
        events.calls.clear()
    if stop == "late":
        service.push(_end("One", turn="t-1"))
        service.left(CHAT, "t-1")
    if stop.startswith("here"):
        bridge.stop_turn(from_key=True)
    elif stop == "none":
        for turn in service.turns[CHAT][1:]:
            service.left(CHAT, turn)
    else:
        service.drop_waiting(CHAT)
    if stop.endswith("then here"):
        _read_all(bridge, service)
        bridge.stop_turn(from_key=True)
    if stop != "late":
        _read_all(bridge, service)
        assert link.notes() == []               # nothing inside the open reply
        service.push(_end("One", turn="t-1"))
        service.left(CHAT, "t-1")
    _read_all(bridge, service)
    assert link.notes() == said
    assert not bridge.turn_running and events.of("presence")[-1] == ("idle", "")


@pytest.mark.parametrize("own_first", [False, True])
def test_one_stop_that_drops_both_kinds_is_said_once(link, own_first):  # noqa: F811
    """Each drop finds a closed bubble. MUTATION: count each kind for itself - red, one of the two
    orders each."""
    _waiting(link.service, 1)
    bridge, events = link.opened()
    bridge.submit_turn("mine")
    link.service.push(_end("One", turn="t-1"))
    link.service.left(CHAT, "t-1")
    _read_all(bridge, link.service)
    events.calls.clear()
    turns = link.service.turns[CHAT][1:]
    for turn in reversed(turns) if own_first else turns:
        link.service.left(CHAT, turn, dropped=True)
    _read_all(bridge, link.service)
    assert link.notes() == [_ELSEWHERE] and not bridge.busy


@pytest.mark.parametrize("while_away, said", [
    ("dropped", [_GONE]), ("restarted", [_GONE]), ("started", []), ("answered", [])])
def test_a_waiting_message_that_is_gone_after_a_reconnect_is_said(link, while_away, said):  # noqa: F811
    """MUTATION: do not look at the announced turns; take a started or an answered one for gone -
    red."""
    _waiting(link.service, 1)
    bridge, events = link.opened()
    _read_all(bridge, link.service)
    events.calls.clear()
    if while_away == "dropped":
        link.service.turns[CHAT] = ["t-1"]
    elif while_away in ("started", "answered"):
        link.service.store(CHAT, "One", turn="t-1", asked="asked in the browser")
        link.service.live[CHAT] = []
    if while_away == "answered":
        link.service.store(CHAT, "Two", turn="t-2", asked="a message")
    after = link.lose(running=while_away != "restarted")
    assert link.again()
    _read_all(bridge, after)
    assert [n for n in link.notes() if "waiting" in n.lower()] == said


def test_a_waiting_message_dropped_while_the_service_showed_another_chat(boot):  # noqa: F811
    """Its end is told to nobody here; the chat asked for again lacks it. MUTATION: do not compare
    the announced turns with that answer - red."""
    _waiting(boot.service)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    _read_all(bridge, boot.service)
    events.calls.clear()
    boot.service.chats[OTHER] = []
    boot.service.subscribed = OTHER
    boot.service.turns[CHAT] = ["t-1"]
    boot.service.push(boot.service.history(OTHER))
    assert _until(lambda: boot.service.sent_types().count("load_session") == 2)
    _read_all(bridge, boot.service)
    boot.service.push(_end("One", turn="t-1"))
    _read_all(bridge, boot.service)
    assert [n for (n,) in events.of("system_note")] == [_ELSEWHERE]


def test_questions_are_not_lost_with_the_replay(link):  # noqa: F811
    """The connection ends between a chat and its replay, or the person writes before it came.
    MUTATION: drop either look - red."""
    bridge, events = link.opened()
    for ended in (False, True):
        bridge._held = [{"role": "user", "content": "Q1", "turnId": "t-1"}]
        events.calls.clear()
        if ended:
            link.lose(back=False)
            assert _until(lambda: bridge._closed)
        else:
            assert bridge.send_refusal() == ""
        assert _shown_in_order(events)[:1] == ["Q1"] and bridge._held == []


_LONG = "A long text"


@pytest.mark.parametrize("then", ["live end", "left", "no turn"])
@pytest.mark.parametrize("streamed", [True, False])
def test_a_cut_reply_that_ended_is_not_taken_for_whole(boot, then, streamed):  # noqa: F811
    """It ended and is not stored yet, and the live record cut its text. The live end brings the
    rest; without one a line says that a part is missing. MEASURED BEFORE: the rest never came.
    MUTATION: close the reply with the cut text; drop the line - red."""
    turn = None if then == "no turn" else "t-run"
    end = dict(_end(_LONG + sb.CUT_MARK, turn=turn))
    _runs_elsewhere(boot.service, [*([_text(_LONG + sb.CUT_MARK, turn=turn)] if streamed else []), end])
    if turn is None:
        boot.service.turns[CHAT] = []
    bridge, events = boot.run(CHAT)
    _start(bridge)
    if then == "live end":
        boot.service.push(_end(_LONG + " that goes on.", turn=turn))
    if turn:
        boot.service.left(CHAT, turn)
    _read_all(bridge, boot.service)
    assert "".join(_said(events)) == _LONG + (" that goes on." if then == "live end" else "")
    assert events.of("system_note") == ([] if then == "live end" else [(
        "This reply was too long to be shown whole here. Open another chat and then this one again "
        "to read all of it.",)])
    assert not bridge.turn_running and len(events.of("agent_message_done")) == 1


def test_a_round_the_live_frames_completed_is_not_called_cut(boot):  # noqa: F811
    """Two rounds, the first one cut in the record; the turn's end sends every round once more.
    MUTATION: keep the round listed as cut - red."""
    _runs_elsewhere(boot.service, [_text(_LONG + sb.CUT_MARK), _tool("start"), _tool("end"),
                                   _text("Two", 2)])
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for frame in (_text(_LONG + " that goes on."), _text("Two", 2), _end("another copy of both")):
        boot.service.push(frame)
    _read_all(bridge, boot.service)
    assert _said(events) == [_LONG, "Two", " that goes on."] and events.of("system_note") == []


def test_a_long_replay_draws_the_newest_steps(boot):  # noqa: F811
    """One line says how many are missing. A tool that still runs is drawn, and what comes again of
    a step left out draws nothing. MEASURED BEFORE: 11 s for 300 calls. MUTATION: draw all; leave
    the running one out; forget what was left out - red."""
    from vaf.cli.tui_app.local_commands import REPLAY_CAP
    steps = [_tool("start", call="slow")]
    for n in range(REPLAY_CAP + 10):
        steps += [_text(f"Round {n}.", n), _tool("start", call=f"c{n}"), _tool("end", call=f"c{n}")]
    _runs_elsewhere(boot.service, steps)
    bridge, events = boot.run(CHAT)
    _start(bridge)
    _read_all(bridge, boot.service)
    cards, rounds = len(events.of("tool_start")), len(_said(events))
    assert (cards - 1) + rounds == REPLAY_CAP
    assert events.names().index("system_note") < events.names().index("agent_chunk")
    assert events.of("system_note") == [
        (sb.OLDER_STEPS_MANY_NOTE.format(n=2 * (REPLAY_CAP + 10) - REPLAY_CAP),)]
    for frame in (*steps[1:], _tool("end", call="slow"), _end("the whole answer")):
        boot.service.push(frame)
    _read_all(bridge, boot.service)
    assert (len(events.of("tool_start")), len(_said(events))) == (cards, rounds)
    assert len(events.of("tool_end")) == cards


def test_a_reply_taken_back_while_away_is_replaced_below(link):  # noqa: F811
    """The live record keeps the newest text of a round and no retraction. MUTATION: feed it as a
    longer text of the same one - red: the replacement would never appear."""
    bridge, events = link.opened()
    link.service.push(_text("Before"))
    assert _until(lambda: _said(events) == ["Before"])
    _runs_elsewhere(link.service, [_text("After")])
    after = link.lose(running=True)
    assert link.again()
    after.push(_text("After all"))
    _read_all(bridge, after)
    assert _said(events) == ["Before", "After", " all"]


@pytest.mark.parametrize("live, said", [
    (["The answer is 4", "The answer is 43"], ["The answer is 42", "The answer is 43"]),
    (["The answer is 42."], ["The answer is 42", "."]),
    (["The answer is "], ["The answer is 42"])])
@pytest.mark.parametrize("record", [["The answer is "], []])
def test_a_shorter_text_in_the_record_may_be_a_new_beginning(link, live, said, record):  # noqa: F811
    """The record has less of a round than the screen, or none, without the mark of a cut: a retry began it
    anew, or its last frame only left something out, which draws nothing here as it does live.
    MEASURED BEFORE: nothing of the retry came. MUTATION: do not remember it; draw it at once - red."""
    bridge, events = link.opened()
    link.service.push(_text("The answer is 42"))
    assert _until(lambda: _said(events) == ["The answer is 42"])
    _runs_elsewhere(link.service, [_text(t) for t in record])
    after = link.lose(running=True)
    assert link.again()
    for text in live:
        after.push(_text(text))
    after.push(_end(live[-1]))
    _read_all(bridge, after)
    assert _said(events) == said and len(events.of("turn_finished")) == 1


def test_an_end_once_more_leaves_the_next_turn_running(boot):  # noqa: F811
    """The replay ended the first turn, and the next question is up. MEASURED BEFORE: "ready", and
    esc sent nothing. MUTATION: let that end clear what runs - red."""
    _waiting(boot.service, 1)
    boot.service.live[CHAT] = [_text("One", turn="t-1"), _end("One", turn="t-1")]
    bridge, events = boot.run(CHAT)
    _start(bridge)
    boot.service.push(_end("One", turn="t-1"))
    _read_all(bridge, boot.service)
    assert bridge.turn_running and events.of("presence")[-1] == ("thinking", "")
    boot.service.push(_end("Two", turn="t-2"))
    _read_all(bridge, boot.service)
    assert not bridge.turn_running and _said(events) == ["One", "Two"]


@pytest.mark.parametrize("then", ["live end", "left"])
@pytest.mark.parametrize("rounds, missing", [(["A"], True), (["A long ", "text and more"], False)])
def test_a_cut_end_below_an_open_reply(boot, then, rounds, missing):  # noqa: F811
    """The end was cut and the rounds before it hold less, or all of it. MUTATION: do not remember
    it; say it although the rounds have all - red."""
    _runs_elsewhere(boot.service, [*(_text(t, n) for n, t in enumerate(rounds)),
                                   _end(_LONG + sb.CUT_MARK)])
    bridge, events = boot.run(CHAT)
    _start(bridge)
    if then == "live end":
        boot.service.push(_end(_LONG + " and more"))
    boot.service.left(CHAT, "t-run")
    _read_all(bridge, boot.service)
    assert events.of("system_note") == ([(sb.CUT_NOTE,)] if missing and then == "left" else [])
    assert "".join(_said(events)) == ("A" if missing and then == "left" else _LONG + " and more")
    assert len(events.of("turn_finished")) == 1


@pytest.mark.parametrize("seen, over", [("nothing", True), ("nothing", False), ("its tool", True),
                                        ("its tool", False), ("all", True)])
@pytest.mark.parametrize("silent", [True, False])
def test_what_a_turn_does_after_its_end_while_away(link, seen, over, silent):  # noqa: F811
    """The runner's correction pass works on under the same turn; its text has no round, and the
    record keeps one end, the last. MEASURED BEFORE: none of it was drawn. MUTATION: leave out all of
    a turn whose end is on the screen; draw all of it again; leave its end out - red."""
    bridge, events = link.opened()
    first = [_text("I look"), _tool("start"), _tool("end"), _text("It runs.", 2)]
    more = [_tool("start", call="c9"), _tool("end", call="c9"),
            *([] if silent else [_text("Now it does.", None)])]
    ended, end = _end("I lookIt runs."), _end("" if silent else "Now it does.")
    for frame in (*first, ended, *{"nothing": [], "its tool": more[:1], "all": [*more, end]}[seen]):
        link.service.push(frame)
    _read_all(bridge, link.service)
    _runs_elsewhere(link.service, [*first, *more, end] if over else [*first, ended, *more])
    after = link.lose(running=True)
    assert link.again()
    if not over:
        _read_all(bridge, after)
        assert bridge.turn_running
    if seen != "all":
        after.push(end)
    after.left(CHAT, "t-run")
    _read_all(bridge, after)
    assert _said(events) == ["I look", "It runs."] + ([] if silent else ["Now it does."])
    assert len(events.of("tool_start")) == len(events.of("tool_end")) == 2
    assert len(events.of("turn_finished")) == 2 and not bridge.turn_running


def test_a_turn_that_goes_on_after_its_replayed_end(boot):  # noqa: F811
    """The runner's correction pass works on after the end and ends the turn again. MUTATION: take
    that end for the first one's - red: its tool would count for the next turn."""
    _runs_elsewhere(boot.service, [*RAN, *REST])
    bridge, events = boot.run(CHAT)
    _start(bridge)
    for frame in (_tool("start", call="c9"), _tool("end", call="c9"), _end("")):
        boot.service.push(frame)
    _read_all(bridge, boot.service)
    assert len(events.of("tool_start")) == 2 and len(events.of("turn_finished")) == 2
    assert not bridge._tools_ran and not bridge.turn_running


def test_an_absurd_context_figure_does_not_end_the_app(attached_app):  # noqa: F811
    """MEASURED BEFORE: OverflowError at the next resize. MUTATION: calculate with floats - red."""
    from vaf.cli.tui_app.widgets import ContextBar
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service

    async def drive(pilot):
        bar, wide = app.query_one(ContextBar), 110
        for used, total in ((1e308, 1), (10 ** 400, 7), (3, 10 ** 400), (float("nan"), 5),
                            (5, float("inf")), (-5, 10), (5, -10)):
            _figures(service, CHAT, used, total)
            assert await _settle(pilot, _last_frame(bridge, service).is_set)
            wide = 111 if wide == 110 else 110
            await pilot.resize_terminal(wide, 32)
            await pilot.pause()
        _figures(service, CHAT, 5000)
        assert await _settle(pilot, lambda: "50%" in str(bar.render()))
    _run(app, drive)


@pytest.mark.parametrize("width", [70, 84, 100])
def test_the_row_without_figures_is_the_fresh_one(attached_app, width):  # noqa: F811
    """MEASURED BEFORE: the hints and the bar kept the size made for the figures that are gone.
    MUTATION: fit the row only when figures come - red."""
    from vaf.cli.tui_app.widgets import ContextBar, KeyHints
    app, bridge, service = attached_app.app, attached_app.bridge, attached_app.service

    async def drive(pilot):
        bar, hints = app.query_one(ContextBar), app.query_one(KeyHints)
        await pilot.pause()
        fresh = (hints.shown, bar._level)
        _figures(service, CHAT, 123456, 200000)
        assert await _settle(pilot, lambda: "61%" in str(bar.render()))
        assert (hints.shown, bar._level) != fresh
        bridge.new_session()
        assert await _settle(pilot, lambda: "%" not in str(bar.render()))
        await pilot.pause()
        assert (hints.shown, bar._level) == fresh
    _run(app, drive, size=(width, 32))


# ── whatever a frame holds ──────────────────────────────────────────────────────────

_WORDS = ("", "x", "start", "end", "error", "assistant", "user", "stopped", CHAT, OTHER, "t-1", "t-2",
          "c1", "2026-12-01T10:00:00", "2026-13-99", "<think>", "[/b]", "vllm_engine")
_TYPES = ("agent_message_update", "tool_update", "message_complete", "live_replay", "session_list",
          "coder_state", "", 7, None)
_KEYS = ("type", "sessionId", "turnId", "toolId", "subType", "timestamp", "name", "data", "round",
         "content", "role", "aborted", "id", "title", "appRoom", "kind", "messageCount")


def _json(rnd, depth=0):
    pick = rnd.random()
    if depth < 3 and pick < 0.15:
        return [_json(rnd, depth + 1) for _ in range(rnd.randrange(4))]
    if depth < 3 and pick < 0.35:
        return {rnd.choice(_KEYS): _json(rnd, depth + 1) for _ in range(rnd.randrange(5))}
    return rnd.choice((None, True, False, 0, 7, -1, 1.5, float("inf"), *_WORDS))


def _event(rnd):
    if rnd.random() < 0.2:
        return _json(rnd)
    event = {"type": rnd.choice(_TYPES), "sessionId": rnd.choice((CHAT, CHAT, OTHER, None, 7)),
             "turnId": rnd.choice(("t-1", "t-2", None, 7, [])), "content": rnd.choice(_WORDS),
             "round": rnd.choice((1, 2, None, True, "1")), "role": "assistant",
             "toolId": rnd.choice(("c1", "c2", None, {})), "name": "web_search",
             "subType": rnd.choice(("start", "end", "error", None)),
             "timestamp": rnd.choice(("2026-12-01T10:00:00", "2026-13-99", None, 3))}
    for key in rnd.sample(sorted(event), rnd.randrange(3)):
        event[key] = _json(rnd)
    return event


def _fuzz_frame(rnd):
    kind = rnd.choice(("session_list", "maintenance_progress", "live_replay"))
    if kind == "session_list":
        rows = [_json(rnd) if rnd.random() < 0.5 else
                {"id": rnd.choice((CHAT, OTHER, None, 7)), "appRoom": _json(rnd), "title": _json(rnd)}
                for _ in range(rnd.randrange(4))]
        return {"type": kind, "sessions": rows if rnd.random() < 0.7 else _json(rnd)}
    if kind == "live_replay":
        events = [_event(rnd) for _ in range(rnd.randrange(8))]
        return {"type": kind, "sessionId": CHAT,
                "events": events if rnd.random() < 0.8 else _json(rnd)}
    return {"type": kind, **{key: _json(rnd) for key in ("kind", "active", "done", "total", "error")
                             if rnd.random() < 0.9}}


def _fuzz_once(bridge, events, rnd):
    """One random frame. It may not raise, the state stays one the terminal can go on with, and what
    it tells the app is of the types the app draws."""
    frame = _fuzz_frame(rnd)
    rows, before = bridge.list_sessions(), len(events.calls)
    bridge._held = [{"role": "user", "content": "a question", "turnId": turn}
                    for turn in rnd.sample(("t-1", "t-2", "t-3"), rnd.randrange(3))]
    asked = [m["content"] for m in bridge._held]
    bridge._on_frame(frame)
    if frame["type"] == "live_replay":      # each question is drawn, once
        assert bridge._held == [] and asked == [
            text for name, *args in events.calls[before:] if name == "transcript_replay"
            for _role, text, _when in args[0]]
    if frame["type"] == "session_list" and not isinstance(frame["sessions"], list):
        assert bridge.list_sessions() == rows
    assert all(isinstance(row["id"], str) and isinstance(row["app_room"], dict)
               for row in bridge.list_sessions())
    assert bridge._replaying is False and bridge.session.id == CHAT
    for name, *args in events.calls[before:]:
        if name == "maintenance":
            snap, started = args
            assert type(started) is bool and type(snap["done"]) is type(snap["total"]) is int
            assert isinstance(snap["kind"], str) and len(snap["error"]) <= 200
        elif name in ("agent_chunk", "agent_think"):
            assert args[0] and isinstance(args[0], str)
        elif name == "tool_start":
            assert isinstance(args[0], str) and isinstance(args[1], str)
    bridge.command_refusal("undo"), bridge.turn_running


def _record(frames, cut):
    """What the live record has of these frames: the newest text of a round in its first place, none
    of a round taken back, one end, the last, whose text may be cut."""
    kept = {}
    for n, frame in enumerate(frames):
        kind = frame["type"]
        if kind == "clear_last_assistant":
            kept.pop(("text", frame["round"]), None)
        elif kind == "agent_message_update":
            kept[("text", frame["round"])] = frame
        elif kind == "message_complete":
            kept.pop("end", None)
            text = frame["content"]
            kept["end"] = dict(frame, content=text[:cut] + sb.CUT_MARK) if cut and cut < len(text) else frame
        else:
            kept[n] = frame
    return list(kept.values())


def _fuzz_turn(bridge, events, rnd):
    """A random turn, of which the terminal saw a part live, then a replay, then the rest live: every
    text and tool is drawn, once, and the bar and the notes are true at its end."""
    bridge._forget_turn()
    bridge._drawn.clear(), bridge._over.clear(), bridge._running_seen.clear()
    bridge._ended = (None, set(), {})
    bridge.session.messages.clear()
    frames, texts, tools, rounds = [], [], 0, rnd.randrange(1, 4)
    retry, corrected = rnd.random() < 0.3, rnd.random() < 0.4
    short = not corrected and not retry and rnd.random() < 0.4      # the last text comes whole with the end
    for number in range(1, rounds + 1):
        text = "".join(rnd.choice("abc") for _ in range(rnd.randrange(3, 12)))
        if retry and number == rounds:
            frames += [_text(text, number),
                       {"type": "clear_last_assistant", "sessionId": CHAT, "round": number}]
            again = text[:rnd.randrange(1, len(text))]
            old, text = text, again + "".join(rnd.choice("abc") for _ in range(rnd.randrange(0, 9)))
            frames.append(_text(again, number))
        else:
            frames.append(_text(text[:rnd.randrange(1, len(text))], number))
        if not (short and number == rounds):
            frames.append(_text(text, number))
        texts.append(text)
        if rnd.random() < 0.5 and number < rounds:
            tools += 1
            frames += [_tool("start", call=f"c{tools}"), _tool("end", call=f"c{tools}")]
    frames.append(_end("".join(texts)))
    first_end = len(frames)
    if corrected:
        tools += 1
        frames += [_tool("start", call=f"c{tools}"), _tool("end", call=f"c{tools}")]
        said = rnd.choice(("", "xyz", "zz"))
        frames += [_text(said[:1], None), _text(said, None)] if said else []
        frames.append(_end(said))
        texts.append(said)
    seen = rnd.randrange(len(frames) + 1)
    there = rnd.randrange(min(seen, len(frames) - 1), len(frames)) + 1
    cut = rnd.choice((0, 0, 2, 5))
    waits = rnd.random() < 0.5
    record, before = _record(frames[:there], cut), len(events.calls)
    for frame in frames[:seen]:
        bridge._on_frame(frame)
    bridge._held = [{"role": "user", "content": "next", "turnId": "t-next"}] if waits else []
    bridge._on_frame({"type": "live_replay", "sessionId": CHAT, "events": record})
    ended = frames[there - 1]["type"] == "message_complete"
    lost_end = ended and there == len(frames) and rnd.random() < 0.3
    if ended and not lost_end and seen < there:
        bridge._on_frame(frames[there - 1])                 # the end, once more
    # A cut end is live the first one, after which the next turn's own frames show it.
    if there == len(frames) and not lost_end and not record[-1]["content"].endswith(sb.CUT_MARK):
        assert bridge.turn_running == waits
    for frame in frames[there:]:
        bridge._on_frame(frame)
    bridge._on_frame({"type": "turn_left_queue", "sessionId": CHAT, "turnId": "t-run"})
    calls = events.calls[before:]
    drawn = "".join(c[1] for c in calls if c[0] == "agent_chunk")
    missing = lost_end and cut and drawn != "".join(texts)
    if retry:
        assert old.startswith(texts[rounds - 1]) or texts[rounds - 1] in drawn
        assert corrected is False or drawn.endswith(texts[-1])
    elif missing:
        assert short and "".join(texts).startswith(drawn)
    else:
        assert drawn == "".join(texts), (drawn, texts)
    # Known to be missing only when the cut end still has more than the screen.
    assert (("system_note", sb.CUT_NOTE) in calls) == bool(missing and not retry and cut >= len(drawn))
    for kind in ("tool_start", "tool_end"):
        assert sum(c[0] == kind for c in calls) == tools
    # The record keeps the last end only, and a cut one closes nothing: the turn went on below it.
    one = there == len(frames) or (there > first_end and any(
        str(e.get("content")).endswith(sb.CUT_MARK) for e in record))
    ends = 1 if not corrected or (seen < first_end and one) else 2
    assert sum(c[0] == "turn_finished" for c in calls) == ends
    bridge._running_seen.clear()


def test_random_frames(boot):  # noqa: F811
    """300 seeded frames and 300 seeded turns through one bridge. MUTATION: take `appRoom` for a
    dict; the turn of an event for a string; `done` for a number; any of the four looks above (a
    shorter text, an end once more, a cut end, a turn that goes on) - red."""
    bridge, events = boot.run(CHAT)
    rnd = random.Random(7900)
    for _ in range(300):
        _fuzz_once(bridge, events, rnd)
        _fuzz_turn(bridge, events, rnd)
        bridge._stops.clear()
    boot.service.push({"type": "agent_message_append", "sessionId": CHAT, "content": "still here"})
    _start(bridge)
    assert _until(lambda: "still here" in _said(events))


# ── VAF's own handler and live record ───────────────────────────────────────────────

def test_a_reply_without_a_word_over_the_real_handler(real):  # noqa: F811
    """Another terminal opens the chat while the model still reads: it is running there, can be
    stopped, and ends with the queue's word. MUTATION: mark no turn, neither with
    the chat nor behind its replay - red."""
    from vaf.core.task_queue import TaskQueue
    with real.serve():
        token = real.mint()
        asking, _events = real.terminal(token)
        chat = asking.session.id
        assert asking.submit_turn("look it up")
        assert _until(lambda: list(asking._unfinished[chat].values()) != [None], 10)
        queue = TaskQueue()
        task = queue.get(timeout=0.0, worker_id="w1")
        while task.session_id != chat:          # what the runner is told about a new chat
            task = queue.get(timeout=0.0, worker_id="w1")
        looking, events = real.terminal(token)
        looking.load_session(chat)
        assert _until(lambda: looking._shown_id == chat, 10)
        assert _until(lambda: "look it up" in _shown_in_order(events), 10)
        assert looking.turn_running and events.of("presence")[-1] == ("thinking", "")
        looking.stop_turn(from_key=True)
        assert _until(lambda: queue.should_stop(chat), 10)
        queue.task_done(task, worker_id="w1")
        assert _until(lambda: not looking.turn_running, 10)
        assert _until(lambda: events.of("presence")[-1] == ("idle", ""), 10)


def test_a_running_reply_over_the_real_handler(real):  # noqa: F811
    """The person writes, looks at another chat while the agent works, and comes back: what it did
    meanwhile is there, once, and the rest follows. MUTATION: drop the handler - red."""
    from vaf.core.subagent_ipc import set_current_turn_id
    from vaf.core.task_queue import TaskQueue
    with real.serve():
        bridge, events = real.terminal(real.mint())
        chat, web = bridge.session.id, real.manager
        assert bridge.submit_turn("look it up")
        assert _until(lambda: list(bridge._unfinished[chat].values()) != [None], 10)
        task = TaskQueue().get(timeout=0.0, worker_id="w1")
        while task.session_id != chat:          # what the runner is told about a new chat
            task = TaskQueue().get(timeout=0.0, worker_id="w1")
        set_current_turn_id(task.turn_id)
        try:
            web.emit_agent_message("assistant", "I look", session_id=chat, round=1)
            web.emit_tool_update("start", "web_search", "c1", '{"query": "vaf"}', session_id=chat)
            assert _until(lambda: events.of("tool_start"), 10)
            bridge.new_session()
            assert _until(lambda: bridge._shown_id not in ("", chat), 10)
            web.emit_tool_update("end", "web_search", "c1", "3 results", session_id=chat)
            web.emit_agent_message("assistant", "Found", session_id=chat, round=2)
            events.calls.clear()
            bridge.load_session(chat)
            assert _until(lambda: "Found" in _said(events), 10)
            assert events.of("transcript_replay")[-1][0][-1][:2] == ("user", "look it up")
            web.emit_agent_message("assistant", "Found it.", session_id=chat, round=2)
            web.emit_message_complete("I look\n\nFound it.", session_id=chat)
            assert _until(lambda: not bridge.busy, 10)
        finally:
            set_current_turn_id(None)
    drawn = _drawn(events)
    assert [c[0] for c in drawn] == ["agent_chunk", "tool_start", "tool_end", "agent_chunk",
                                     "agent_chunk", "agent_message_done"]
    assert _said(events) == WHOLE and events.of("tool_end")[0][0] == "web_search"
