# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The browser's half of "an active chat looks the same when you come back to it"
(web/components/chat/liveView.ts, web/lib/sessionCache.ts, web/app/page.tsx).

The helpers are the web's REAL code, transpiled with the app's own TypeScript and run in node
(the pattern of tests/test_turn_rounds_web.py); skipped without node. The wiring in page.tsx
lives inside one React effect, so it is pinned at the source.

What has to hold: the server wins (a kept "generating" flag never outvotes the server outside
the short window after a local send, a kept card or bubble is never re-added); history rows
carry their turn and their stored files; a replayed frame is quiet; a reconnect keeps the open
chat; a dropped socket clears every preview place; a chip of one chat never lands in another;
the composer is per chat and in memory; no chat message is written to browser storage.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "web" / "components" / "chat" / "liveView.ts"
CACHE = ROOT / "web" / "lib" / "sessionCache.ts"
PAGE = ROOT / "web" / "app" / "page.tsx"
_TS = ROOT / "web" / "node_modules" / "typescript"


def _run(module: Path, body: str, setup: str = ""):
    """Run `body` (a JS expression over the module's exports `m`) in node, return its JSON."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    script = (
        "const ts = require(process.argv[1]);"
        "const fs = require('fs');"
        "const src = fs.readFileSync(process.argv[2], 'utf8');"
        "const js = ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,"
        " target: ts.ScriptTarget.ES2019}}).outputText;"
        "const mod = {exports: {}}; new Function('module', 'exports', 'require', js)(mod, mod.exports, require);"
        "const m = mod.exports;"
        + setup +
        "const out = (() => (" + body + "))();"
        "process.stdout.write(JSON.stringify(out === undefined ? null : out));"
    )
    res = subprocess.run(["node", "-e", script, str(_TS), str(module)],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _page():
    return PAGE.read_text(encoding="utf-8")


def _between(src, start, end):
    i = src.index(start)
    return src[i:src.index(end, i + len(start))]


# ── history rows carry their turn and their files ──────────────────────────────────────────

def test_history_message_forwards_turn_and_files():
    """MUTATION: historyMessage without downloadFiles - red."""
    wire = {"role": "assistant", "content": "Here.", "timestamp": "2026-01-01T10:00:00",
            "turnId": "t1", "round": 2, "roundAnswer": True,
            "files": [{"path": "/w/report.md", "name": "report.md"},
                      {"path": "/w/shot.png", "name": "shot.png", "purpose": "check", "toolId": "c1"},
                      "junk", {"name": "no path"}]}
    out = _run(LIVE, f"m.historyMessage({json.dumps(wire)}, 4, 99)")
    assert out["turnId"] == "t1" and out["_order"] == 4
    assert out["round"] == 2 and out["roundAnswer"] is True
    assert out["downloadFiles"] == [{"path": "/w/report.md", "name": "report.md"},
                                    {"path": "/w/shot.png", "name": "shot.png",
                                     "purpose": "check", "toolId": "c1"}]


def test_history_message_without_files_or_turn_is_unchanged():
    wire = {"role": "user", "content": "hi", "images": [{"url": "/api/file?path=a", "name": "a"}]}
    out = _run(LIVE, f"m.historyMessage({json.dumps(wire)}, 0, 99)")
    assert out == {"role": "user", "content": "hi", "timestamp": 99,
                   "images": [{"url": "/api/file?path=a", "name": "a"}], "_order": 0}


def test_the_page_rebuilds_history_through_the_helper():
    """Rule 2: one rebuild, in the helper, for every history_update."""
    src = _page()
    hist = _between(src, "else if (data.type === 'history_update')", "const cachedMsgs")
    assert "historyMessage(m, idx, Date.now())" in hist
    assert "role: m.role," not in hist, "a second hand copy of the rebuild is back"


# ── the server wins ────────────────────────────────────────────────────────────────────────

def test_a_kept_generating_flag_never_outvotes_the_server():
    """MUTATION: let the kept flag win whenever it is set - red."""
    now = 1_000_000
    cases = [
        (False, {"isGenerating": True}, 0, False),             # no local send: server wins
        (False, {"isGenerating": True}, now - 20_000, False),  # send long ago: server wins
        (False, {"isGenerating": True}, now - 1_000, True),    # the enqueue race window
        (False, {"isGenerating": False}, now - 1_000, False),
        (True, None, 0, True),
    ]
    for server, kept, sent, expected in cases:
        out = _run(LIVE, f"m.entryActivity({json.dumps(server)}, {json.dumps(kept)}, {sent}, {now})")
        assert out["active"] is expected, (server, kept, sent)


def test_only_system_lines_are_kept_beside_the_server():
    """MUTATION: re-add kept tool cards (or bubbles, or older prompts) - red."""
    out = _run(LIVE, "['system', 'user', 'tool', 'assistant', 'workflow'].map(r => m.keepCachedOrphan({role: r}))")
    assert out == [True, False, False, False, False]
    merge = _between(_page(), "const orphans = cachedMsgs", ";")
    assert "keepCachedOrphan(m, hydratedServerMsgs, lastUserSendTimeRef.current, cachedMsgs)" in merge


def test_the_prompt_just_sent_survives_an_early_snapshot():
    """The server computed its answer before this tab's chat frame reached it: the person's own
    prompt, sent moments ago, stays until the server's transcript has it.
    MUTATION: drop kept user prompts again - red; keep any older prompt - red."""
    now = 1_000_000
    keep = lambda msg, server: _run(LIVE, f"m.keepCachedOrphan({json.dumps(msg)}, {json.dumps(server)}, {now})")
    just_sent = {"role": "user", "content": "go", "timestamp": now + 5}
    assert keep(just_sent, []) is True
    assert keep(just_sent, [{"role": "user", "content": "go"}]) is False      # the server has it
    # E5: "go" sent twice; the server has the first one only. MUTATION: match by content - red.
    first = {"role": "user", "content": "go", "timestamp": now - 90_000}
    two = _run(LIVE, f"m.keepCachedOrphan({json.dumps(just_sent)}, {json.dumps([first])}, {now}, "
                     f"{json.dumps([first, just_sent])})")
    assert two is True
    assert keep({"role": "user", "content": "old", "timestamp": now - 60_000}, []) is False
    assert _run(LIVE, f"m.keepCachedOrphan({json.dumps(just_sent)}, [], 0)") is False   # no local send


def test_a_replay_plan_replaces_closes_and_keeps_closed():
    """The replay resets the kept worker window when it carries worker events, closes it when
    the worker's last word was idle or error, and keeps a finished workflow's panel closed.
    MUTATION: no reset on worker events - red; a finished window not closed - red;
    workflow_done ignored - red."""
    plan = lambda evs: _run(LIVE, f"m.planReplay({json.dumps(evs)})")
    assert plan([{"type": "agent_message_update"}]) == {
        "workerEvents": False, "finishedWorker": False, "workflowDone": False}
    assert plan([{"type": "coder_state"}])["workerEvents"] is True
    assert plan([{"type": "subagent_output_stream"}])["workerEvents"] is True
    assert plan([{"type": "subagent_update", "presence": "online"},
                 {"type": "browser_frame_update"},
                 {"type": "subagent_update", "presence": "idle"}])["finishedWorker"] is True
    assert plan([{"type": "subagent_update", "presence": "idle"},
                 {"type": "subagent_update", "presence": "online"}])["finishedWorker"] is False
    assert plan([{"type": "workflow_start"}, {"type": "workflow_done"}])["workflowDone"] is True
    # A new specialist that started after the old one said idle is running: its window stays.
    # MUTATION: ignore later starts - red.
    assert plan([{"type": "subagent_update", "presence": "idle"},
                 {"type": "tool_update", "subType": "start", "name": "browser_agent"}])["finishedWorker"] is False
    assert plan([{"type": "subagent_update", "presence": "idle"},
                 {"type": "tool_update", "subType": "start", "name": "read_file"}])["finishedWorker"] is True


def test_the_page_follows_the_plan():
    replay = _between(_page(), "if (data.type === 'live_replay') {", "if (data.type === 'new_log')")
    loop = replay.index("for (const ev of replayed) {")
    reset = replay[replay.index("if (plan.workerEvents) {"):loop]
    # The console's duplicate filters are reset with the window, or every line this page
    # already showed once is refused and the console comes back empty.
    for needle in ("subAgentLogSetRef.current = new Set();", "subAgentOutputSetRef.current = new Set();",
                   "setSubAgentState({ ...IDLE_SUB_AGENT_STATE, isOpen: false });"):
        assert needle in reset, needle
    after = replay[loop:]
    assert "if (plan.finishedWorker) setSubAgentState(prev => ({ ...prev, isOpen: false }));" in after
    # A finished workflow is not replayed at all: the one store must not lose another chat's run.
    loop_block = replay[replay.index("for (const ev of replayed) {"):]
    assert "if (plan.workflowDone && /^workflow_/.test(ev.type)) continue;" in loop_block
    # Nothing the replay drew slides in, and a chat left at its bottom is there again.
    assert "setMessages(prev => { snapshotLenRef.current = prev.length; return prev; });" in after
    assert "pendingScrollRestore.current = 'bottom';" in after
    assert "bottomPinUntilRef.current = performance.now() + BOTTOM_PIN_MS;" in after
    # The scroll keeper follows the moving bottom while the pin lasts, and a touch ends it.
    src = _page()
    keeper = _between(src, "const tick = () => {", "raf = requestAnimationFrame(tick);")
    assert "if (bottomPinUntilRef.current > performance.now() && performance.now() - lastHuman >= 300) {" in keeper
    assert "scrollIntentRef.current = Math.max(0, el.scrollHeight - el.clientHeight);" in keeper
    # The touch ends a return through the one helper that ends it for a prompt jump and a send.
    human = _between(src, "const human = () => {", "};")
    assert "endReturnHold();" in human
    ends = _between(src, "const endReturnHold = () => {", "};")
    assert "bottomPinUntilRef.current = 0;" in ends
    # E2: a touch also drops the bottom a replay still on its way would pull back to.
    assert "stickToBottomRef.current = null;" in ends


def test_the_bottom_is_for_the_chat_switched_to_and_only_once():
    """E1: a later history_update of the same chat (a reconnect, a regenerate, the forget
    repaint) must not jump to the bottom. MUTATION: a boolean stick that only a replay
    clears - red; the replay not ending the stick - red."""
    src = _page()
    switch = _between(src, "const handleSessionSwitch = (id: string) => {", "const switchAfterDelete")
    assert "stickToBottomRef.current = (!savedScroll || savedScroll.wasAtBottom) ? id : null;" in switch
    hist = _between(src, "else if (data.type === 'history_update')", "else if (data.type === 'context_checkpoint')")
    assert hist.count("if (stickToBottomRef.current === data.sessionId) pendingScrollRestore.current = 'bottom';") == 2
    replay = _between(src, "if (data.type === 'live_replay') {", "if (data.type === 'new_log')")
    assert "if (stickToBottomRef.current === data.sessionId) {" in replay
    assert "stickToBottomRef.current = null;" in replay
    assert "stickToBottomRef = useRef<string | null>(null)" in src


def test_the_hold_releases_once_by_replay_or_by_timeout():
    """MUTATION: a hold whose timeout does nothing - red; take for another chat - red."""
    out = _run(LIVE, """(() => {
        const timers = []; const fake = {set: (fn, ms) => { timers.push({fn, ms, on: true}); return timers.length - 1; },
                                         clear: (h) => { timers[h].on = false; }};
        const h = new m.LiveHistoryHold(1500, fake);
        const fired = [];
        h.hold('A', ['a1'], () => fired.push('A'));
        const other = h.take('B');
        const mine = h.take('A');
        const again = h.take('A');
        h.hold('C', ['c1'], () => fired.push(h.take('C')));
        timers.filter(t => t.on).forEach(t => t.fn());
        return {other: other ?? null, mine, again: again ?? null, fired, ms: timers[0].ms, cleared: !timers[0].on};
    })()""")
    assert out == {"other": None, "mine": ["a1"], "again": None, "fired": [["c1"]], "ms": 1500, "cleared": True}


def test_a_running_chats_transcript_is_drawn_with_its_replay():
    src = _page()
    hist = _between(src, "else if (data.type === 'history_update')", "else if (data.type === 'context_checkpoint')")
    assert "if (data.live === true) {\n                        holdLiveHistory(data.sessionId, finalMsgs);" in hist
    # The load spinner waits with it, so a reload never flashes the empty start screen.
    assert "if (data.live !== true) setHistoryLoading(false);" in hist
    assert "setHistoryLoading(false);" in _between(src, "const applyLiveHistory = (", "const holdLiveHistory")
    replay = _between(src, "if (data.type === 'live_replay') {", "if (data.type === 'new_log')")
    assert replay.index("applyLiveHistory(data.sessionId)") < replay.index("handleFrame({ ...ev, replay: true })")
    # The server's worker picture replaces the kept one before it is replayed.
    assert replay.index("setSubAgentState({ ...IDLE_SUB_AGENT_STATE, isOpen: false })") \
        < replay.index("handleFrame({ ...ev, replay: true })")
    assert "!eventBelongsHere(data, activeSessionId, 'chat')" in replay


# ── a replay is quiet ──────────────────────────────────────────────────────────────────────

QUIET_GUARDS = [
    # message_complete of a turn that ended but is not stored yet: no sound, no read-out,
    # no reaction
    "if (completeIsActiveSession && !data.replay && !repeatedEnd) try {",
    "if (completeIsActiveSession && !data.replay && configRef.current.tts_auto_speak",
    "const reacts = !data.replay && !repeatedEnd;",
    "if (reacts && lastCh === '?') fireAgentReaction('permission', 3000);",
    # tool_update: no hold timer, no reaction, no cursor
    "if (data.replay || elapsed >= TOOL_ANIM_MIN_MS) release();",
    "if (!data.replay && (subType === 'end' || subType === 'error')) {",
    "if (!data.replay && toolName === 'learn_attached_knowledge') {",
    "} else if (!data.replay && subType === 'start') {",
    # learn_state: no cursor walk
    "if (!data.replay && _phase === 'learning' && !learnCursorActiveRef.current) {",
    # file_created: no workspace refetch per replayed file
    "if (!data.replay && (viewedWorkspaceSidRef.current == null",
]


@pytest.mark.parametrize("guard", QUIET_GUARDS)
def test_replayed_frames_are_quiet(guard):
    """MUTATION: remove any one guard - red."""
    assert guard in _page()


def test_the_replay_goes_through_the_one_dispatch():
    src = _page()
    assert "const handleFrame = (data: HandledFrame) => {" in src
    assert "handleFrame(data);" in _between(src, "socket.onmessage = (event) => {", "socket.onclose")
    # Never a replay inside a replay. A replayed message_complete (a turn that ended and is not
    # stored yet) is quiet by the guards above.
    assert "ev.type !== 'live_replay'" in src


# ── the open chat ──────────────────────────────────────────────────────────────────────────

def test_the_session_ref_moves_with_the_switch():
    src = _page()
    switch = _between(src, "const handleSessionSwitch = (id: string) => {", "const switchAfterDelete")
    assert switch.index("currentSessionIdRef.current = id;") < switch.index("setCurrentSessionId(id);")
    hist = _between(src, "else if (data.type === 'history_update')", "const isActive")
    assert hist.index("currentSessionIdRef.current = data.sessionId;") < hist.index("setCurrentSessionId(data.sessionId);")


def test_a_reconnect_keeps_the_open_chat():
    """MUTATION: drop the autoLoad branch - red."""
    hist = _between(_page(), "else if (data.type === 'history_update')", "const isActive")
    branch = "if (data.autoLoad && prevSessionId && data.sessionId !== prevSessionId"
    assert "                        reaskRef.current = prevSessionId;\n" \
           "                        requestHistory(wsSocketRef.current, prevSessionId, false);\n" \
           "                        return;" in hist
    assert branch in hist
    assert hist.index(branch) < hist.index("setCurrentSessionId(data.sessionId);")


# ── a dropped socket, a chip of another chat ───────────────────────────────────────────────

def test_a_dropped_socket_clears_every_preview_place():
    """MUTATION: no reset in onclose - red."""
    onclose = _between(_page(), "socket.onclose = () => {", "socket.onerror")
    assert "setDocPreviewWaits({});" in onclose


def test_a_chat_opened_from_the_server_drops_its_kept_preview_place():
    hist = _between(_page(), "else if (data.type === 'history_update')", "const isActive")
    assert "if (typeof data.live === 'boolean') clearDocPreviewWait(data.sessionId);" in hist


def test_a_chip_of_one_chat_never_lands_in_another():
    """MUTATION: drop the session term of the flush filter - red."""
    complete = _between(_page(), "else if (data.type === 'message_complete')", "else if (data.type ===")
    assert "&& (!f.sessionId || f.sessionId === data.sessionId));" in complete


# ── the composer per chat, in memory ───────────────────────────────────────────────────────

def test_composer_drafts_are_per_chat_and_bounded():
    """MUTATION: no bound - red; MUTATION: drop the most recently left chat first - red."""
    out = _run(LIVE, """(() => {
        const d = new m.ComposerDrafts(3);
        const draft = (t) => ({text: t, images: [], selections: []});
        d.save('A', draft('text of A'));
        d.save('B', draft(''));                       // an empty box is not kept
        d.save('C', draft('c')); d.save('D', draft('d')); d.save('E', draft('e'));
        const a = d.take('A');                         // A was left longest ago: gone
        const e = d.take('E');
        const again = d.take('E');                     // taken back into the composer
        return {a: a.text, e: e.text, again: again.text, size: d.size, b: d.take('B').text};
    })()""")
    assert out == {"a": "", "e": "e", "again": "", "size": 2, "b": ""}
    kept = _run(LIVE, """(() => {
        const d = new m.ComposerDrafts(5);
        d.save('X', {text: '', images: [], selections: []});
        const emptyKept = d.size;
        d.save('Y', {text: '', images: [], selections: [{start: 1, end: 4}]});
        return {emptyKept, sel: d.take('Y').selections.length};
    })()""")
    assert kept == {"emptyKept": 0, "sel": 1}
    default = _run(LIVE, "m.MAX_COMPOSER_DRAFTS")
    assert default == 20


def test_a_dictation_is_sent_only_into_the_view_it_was_spoken_in():
    """A transcript arrives late and a room can hold other accounts. MUTATION: compare the
    chat only (a room opened meanwhile would get the send) - red; MUTATION: an unknown
    origin sends - red; MUTATION: another chat gets it in its box - red."""
    out = _run(LIVE, """(() => {
        const v = (chatId, roomId) => ({chatId, roomId});
        const L = m.dictationLanding;
        return {
            same: L(v('A', null), v('A', null)),
            sameRoom: L(v('A', 'R'), v('A', 'R')),
            roomOpened: L(v('A', null), v('A', 'R')),
            roomClosed: L(v('A', 'R'), v('A', null)),
            otherRoom: L(v('A', 'R'), v('A', 'S')),
            otherChat: L(v('A', null), v('B', null)),
            otherChatInRoom: L(v('A', null), v('B', 'R')),
            noChatThenChat: L(v(null, null), v('B', null)),
            noChatStill: L(v(null, null), v(null, null)),
            unknown: L(undefined, v('A', null)),
            eq: m.sameView(v('A', 'R'), v('A', 'R')),
            neRoom: m.sameView(v('A', 'R'), v('A', null)),
            neNone: m.sameView(undefined, v('A', null)),
        };
    })()""")
    assert out == {
        "same": "send", "sameRoom": "send", "roomOpened": "box", "roomClosed": "box",
        "otherRoom": "box", "otherChat": "draft", "otherChatInRoom": "draft",
        "noChatThenChat": "drop", "noChatStill": "send", "unknown": "box",
        "eq": True, "neRoom": False, "neNone": False,
    }


def test_composer_swaps_on_every_chat_change():
    src = _page()
    switch = _between(src, "const handleSessionSwitch = (id: string) => {", "const switchAfterDelete")
    assert "swapComposer(currentSessionId, id);" in switch
    hist = _between(src, "else if (data.type === 'history_update')", "const isActive")
    assert "if (prevSessionId) swapComposer(prevSessionId, data.sessionId);" in hist
    assert "if (sessionSwitched) setAttachedImages([]);" not in src
    swap = _between(src, "const swapComposer = (", "\n    };")
    assert "localStorage" not in swap and "sessionStorage" not in swap


# ── no chat message in browser storage ─────────────────────────────────────────────────────

def test_no_message_content_is_written_to_browser_storage():
    """MUTATION: write the cache to localStorage again - red."""
    cache = CACHE.read_text(encoding="utf-8")
    assert "setItem" not in cache
    assert "loadSessionCache" not in cache and "saveSessionCache" not in cache
    src = _page()
    assert "loadSessionCache" not in src and "saveSessionCache" not in src
    assert "vaf_session_cache" not in src
    assert "purgeLegacySessionCache();" in src
    live = LIVE.read_text(encoding="utf-8")
    assert "localStorage" not in live.split("*/", 1)[1] and "setItem" not in live


def test_the_cache_is_bounded_on_every_update():
    """MUTATION: bound the chat only when it first joins the cache - red."""
    out = _run(CACHE, """(() => {
        const opt = {currentSessionId: 'A', sessionIdsInOrder: ['A', 'B']};
        let c = m.cacheChat({}, 'A', [1, 2], opt, {maxSessions: 1, maxMessagesPerSession: 3});
        c = m.cacheChat(c, 'A', [1, 2, 3, 4, 5, 6], opt, {maxSessions: 1, maxMessagesPerSession: 3});
        const afterUpdate = c['A'];
        c = m.cacheChat(c, 'B', [9], {currentSessionId: 'B', sessionIdsInOrder: ['A', 'B']},
                        {maxSessions: 1, maxMessagesPerSession: 3});
        return {afterUpdate, keys: Object.keys(c)};
    })()""")
    assert out == {"afterUpdate": [4, 5, 6], "keys": ["B"]}
    assert "cacheChat(sessionCache.current, currentSessionId, messages," in _page()


def test_a_refused_reask_takes_the_servers_chat():
    """A reconnect re-asks for the open chat; a refusal (deleted, another account) takes the
    chat the server auto-loaded, and says so there until the person goes on. Only the refusal of
    that load does it. MUTATIONS: no fallback - red; fall back at the refusal of another chat,
    or of another command - red; say nothing - red."""
    reask = [{"type": "auto", "id": "newest"}, {"type": "ask", "id": "A", "again": True}]
    out = _loads_run([*reask, _refusal("access_denied")])
    assert out["state"]["requests"] == [["newest", True]]
    assert out["state"]["notice"] == {"chatId": "newest", "key": "chatOpenMoved"}
    out = _loads_run([*reask, _refusal("access_denied"), _loaded("newest")])
    assert out["state"]["notice"] == {"chatId": "newest", "key": "chatOpenMoved"}
    # The person picked another chat before the refusal came, and maybe went back: their choice
    # stands. MUTATION: fall back whenever the asked chat is refused - red.
    ask_b, show_b = {"type": "ask", "id": "B"}, {"type": "show", "id": "B"}
    for since in ([show_b, ask_b], [show_b, ask_b, {"type": "show", "id": "A"}, {"type": "ask", "id": "A"}]):
        out = _loads_run([*reask, *since, _refusal("access_denied")])["state"]
        assert out["requests"] == [] and out["notice"] is None
    out = _loads_run([*reask, *since, _refusal("failed"), _loaded("B"), _refusal("failed")])["state"]
    assert out["requests"] == [] and out["notice"] == {"chatId": "A", "key": "chatOpenFailed"}
    out = _loads_run([{"type": "ask", "id": "B"}, *reask, _refusal("failed")])
    assert out["state"]["requests"] == [] and out["state"]["notice"] is None
    out = _loads_run([*reask, {**_refusal("failed"), "command": "rename_session"}])
    assert out["state"]["requests"] == [] and out["state"]["notice"] is None
    src = _page()
    hist = _between(src, "else if (data.type === 'history_update')", "const isActive")
    assert "reaskRef.current = prevSessionId;" in hist


def test_the_oldest_open_request_is_the_refused_one():
    """MUTATIONS: take the newest - red; keep what was asked before an answered one - red."""
    out = _run(LIVE, """(() => {
        const asks = new m.LoadAsks(), out = [];
        out.push(asks.refused());
        for (const id of ['A', 'B', 'C', 'B']) asks.asked(id);
        out.push(asks.refused(), asks.waiting);     // A
        asks.answered('Z');                         // nobody asked for it
        asks.answered('C');                         // B before it got no answer
        out.push(asks.refused(), asks.waiting, asks.refused());
        asks.asked('D'); asks.reset();
        out.push(asks.refused());
        return out;
    })()""")
    assert out == [None, "A", True, "B", False, None, None]


# A refused load, run through the page's own code: what `error` and `history_update` do for it.
_LOADS_KNOWN = """(() => {
  const state = {requests: [], notice: null, loading: true, released: []};
  const asks = new m.LoadAsks(), reask = {current: null}, auto = {current: null};
  const shown = {current: "A"};
  const page = {state, loadAsksRef: {current: asks}, reaskRef: reask, autoLoadedRef: auto,
    currentSessionIdRef: shown, chatOpenNoticeKey: m.chatOpenNoticeKey, wsSocketRef: {current: null},
    pickedFromListRef: {current: null},
    acts: {ask: (f) => { asks.asked(f.id); if (f.again) reask.current = f.id; },
           auto: (f) => { auto.current = f.id; },
           pick: (f) => { page.pickedFromListRef.current = shown.current = f.id; asks.asked(f.id); },
           choose: () => { page.pickedFromListRef.current = null; },
           show: (f) => { shown.current = f.id; }},
    requestHistory: (_s, id, wait) => { asks.asked(id); state.requests.push([id, wait]); },
    setHistoryLoading: (v) => { state.loading = v; },
    releaseChat: (id) => { state.released.push(id); },
    setChatOpenNotice: (v) => { state.notice = typeof v === "function" ? v(state.notice) : v; }};
  return page;
})()"""


def _loads_run(frames):
    src = _page()
    refusal = _between(src, "if (answers === 'load_session') {",
                       "else if (data.type === 'context_checkpoint')")
    refusal = refusal[:refusal.rindex("}")]
    history = _between(src, "// The answer to a load carries `live`",
                       "if (data.sessionId === reaskRef.current) reaskRef.current = null;")
    more = (f"function onError(data: any) {{ const code = data.code, answers = data.command; {refusal} }}\n"
            f"function onHistory(data: any) {{ const prevSessionId = currentSessionIdRef.current;"
            f" {history} currentSessionIdRef.current = data.sessionId; }}\n"
            "function route(data: any) { return data.type === 'error' ? onError(data)"
            " : onHistory(data); }\n")
    return _run_branches(PAGE, *_PAGE_BRANCHES, frames, _LOADS_KNOWN, more=more)


def _refusal(code):
    return {"type": "error", "code": code, "message": "x", "command": "load_session"}


def _loaded(sid, **fields):
    return {"type": "history_update", "sessionId": sid, "messages": [], "live": False, **fields}


@pytest.mark.parametrize("code, key", [
    ("access_denied", "chatOpenDenied"), ("not_found", "chatOpenGone"),
    ("failed", "chatOpenFailed"), ("something new", "chatOpenFailed")])
def test_a_refused_load_ends_the_placeholder_and_says_why(code, key):
    """MEASURED BEFORE: the placeholder stood for 15 seconds, then the welcome of a new chat
    under the refused chat's name. MUTATIONS: leave the placeholder - red; one text for every
    code - red; keep the loader of the chat - red."""
    out = _loads_run([{"type": "ask", "id": "A"}, _refusal(code)])["state"]
    assert out["notice"] == {"chatId": "A", "key": key}
    assert out["loading"] is False and out["released"] == ["A"] and out["requests"] == []


def test_a_refusal_is_said_in_the_chat_it_is_about_only():
    """The person moved on, or asked again, before the refusal came. MUTATIONS: show it in the
    chat on screen without asking which load it answers - red; show it while the same chat is
    asked for again - red."""
    ask_a, ask_b = {"type": "ask", "id": "A"}, {"type": "ask", "id": "B"}
    show_b = {"type": "show", "id": "B"}
    for frames in ([ask_a, show_b, ask_b, _refusal("failed")], [ask_a, show_b, _refusal("failed")]):
        out = _loads_run(frames)["state"]
        assert out["notice"] is None and out["loading"] is True
    out = _loads_run([ask_a, show_b, ask_b, _refusal("failed"), _refusal("not_found")])["state"]
    assert out["notice"] == {"chatId": "B", "key": "chatOpenGone"}
    out = _loads_run([ask_a, ask_a, _refusal("failed")])["state"]
    assert out["notice"] is None
    # An answered load is no longer open and does not take the screen from the chat asked for
    # after it; a repaint and the server's own pick answer none. MUTATION: show it - red.
    out = _loads_run([ask_b, ask_a, _loaded("B"), _refusal("failed")])["state"]
    assert out["notice"] == {"chatId": "A", "key": "chatOpenFailed"}
    for frame in (_loaded("A", live=None), _loaded("A", autoLoad=True)):
        out = _loads_run([ask_a, frame, _refusal("failed")])["state"]
        assert out["notice"] == {"chatId": "A", "key": "chatOpenFailed"}


def test_a_chat_the_page_picked_itself_is_not_asked_for_again():
    """The first load: the page takes the newest chat from the list, the server passes it over
    because it cannot be shown and sends the next one. That one is on screen, without a word
    about a chat the person never opened. A chat the person had open is asked for again.
    The page's own pick ends with any choice of the person's, also of the same chat. MUTATIONS:
    ask for every chat again; keep the mark when the person picks a chat - red."""
    server_pick = _loaded("next", autoLoad=True)
    out = _loads_run([{"type": "pick", "id": "newest"}, server_pick, _refusal("failed")])["state"]
    assert out["requests"] == [] and out["notice"] is None
    # Another connection later: now it is the person's open chat.
    out = _loads_run([{"type": "pick", "id": "newest"}, _loaded("newest"), server_pick])["state"]
    assert out["requests"] == [["newest", False]]
    src = _page()
    assert "pickedFromListRef.current = chats[0].id;" in src
    switch = _between(src, "const handleSessionSwitch = (id: string) => {",
                      "if (currentSessionId === id) return;")
    assert "pickedFromListRef.current = null;" in switch
    # Back to the picked chat by hand: the server passed it over, and now it is asked for again.
    out = _loads_run([{"type": "pick", "id": "newest"}, {"type": "choose"}, server_pick])["state"]
    assert out["requests"] == [["newest", False]]


def test_the_notice_goes_when_its_chat_opens():
    """MUTATION: keep it until the next switch - red."""
    asked = [{"type": "ask", "id": "A"}, _refusal("failed")]
    assert _loads_run([*asked, _loaded("B")])["state"]["notice"] is not None
    assert _loads_run([*asked, {"type": "ask", "id": "A"}, _loaded("A")])["state"]["notice"] is None
    src = _page()
    switch = _between(src, "// 5. Request sync", "// Entering the chat a stored workflow run")
    assert "setChatOpenNotice(null);" in switch
    send = _between(src, "const sendMessage = async (", "// The waiting room is NOT cleared here")
    assert "setChatOpenNotice(prev => prev?.key === 'chatOpenMoved' ? null : prev);" in send
    assert "loadAsksRef.current.reset();" in _between(
        src, "const socket = new WebSocket(wsUrl);", "socket.onopen = () => {")


def test_sign_out_and_the_sign_in_page_clear_the_workflow_panel():
    """The tab's sessionStorage copy of the workflow panel goes at sign-out, when the app finds
    its session ended, and on the sign-in page (an expired session reaches it through the page
    gate). MUTATION: sign-out keeps the panel - red; the sign-in page keeps it - red."""
    src = _page()
    logout = _between(src, "onLogout={() => {", "}}")
    assert "forgetWorkflowState();" in logout
    assert src.count("forgetWorkflowState();\n") >= 3    # sign-out and the two ended sessions
    store = (ROOT / "web" / "components" / "workflows" / "stores" / "workflowStore.ts").read_text(encoding="utf-8")
    assert "useWorkflowStore.persist.clearStorage();" in _between(store, "export function forgetWorkflowState", "\n}")
    login = (ROOT / "web" / "app" / "login" / "page.tsx").read_text(encoding="utf-8")
    assert "useEffect(() => { forgetWorkflowState(); }, []);" in login


def test_the_legacy_copy_is_removed_and_a_blocked_storage_is_harmless():
    out = _run(CACHE, "(() => { m.purgeLegacySessionCache(); return store; })()", setup=(
        "const store = {vaf_session_cache_v1: '[{...}]', other: 'kept'};"
        "globalThis.window = {localStorage: {removeItem: (k) => { delete store[k]; }}};"))
    assert out == {"other": "kept"}
    out = _run(CACHE, "(() => { m.purgeLegacySessionCache(); return 'ok'; })()", setup=(
        "globalThis.window = {get localStorage() { throw new Error('blocked'); }};"))
    assert out == "ok"


def test_a_stored_answer_still_on_record_is_drawn_once():
    """A5: between the save and turn_left_queue, the stored transcript and the replay both carry
    the turn. The replayed round lands on the stored round's bubble (same turn, same round), and
    a replayed tool start for a stored card is a duplicate start.
    MUTATION: drop turnId from the history rebuild - red."""
    rows = [_run(LIVE, f"m.historyMessage({json.dumps(w)}, {i}, 0)") for i, w in enumerate([
        {"role": "user", "content": "q", "timestamp": "2026-01-01T10:00:00"},
        {"role": "assistant", "content": "the answer", "timestamp": "2026-01-01T10:00:05",
         "round": 1, "roundAnswer": True, "turnId": "t1"}])]
    turn_rounds = ROOT / "web" / "components" / "chat" / "turnRounds.ts"
    placed = _run(turn_rounds, f"m.placeRoundUpdate({json.dumps(rows)}, "
                               "{round: 1, content: 'the answer', turnId: 't1', now: 99})")
    assert placed["created"] is False and len(placed["messages"]) == 2
    tool = _between(_page(), "else if (data.type === 'tool_update') {", "else if (data.type === 'cursor_animation')")
    assert "if (existingIdx !== -1) return prev; // Duplicate start" in tool


SOCKET = ROOT / "web" / "lib" / "socketAccount.ts"


def test_another_account_on_a_reconnect_reloads_the_page():
    """MUTATION: accept another account - red; accept a frame without an account after one with
    an account - red; reload on the first connect - red."""
    verdict = lambda first, incoming: _run(SOCKET, f"m.connectAccount({json.dumps(first)}, {json.dumps(incoming)})")
    assert _run(SOCKET, "m.connectAccount(undefined, 'bob')") == "adopt"      # the first connect
    assert verdict("bob", "bob") == "same"
    assert verdict("bob", "alice") == "reload"
    assert verdict("bob", None) == "reload"
    assert verdict("bob", "") == "reload"
    assert verdict(None, None) == "same"



def test_a_socket_without_a_baseline_reloads_once():
    """The page load's first socket closed before its auth_state: a later socket has nothing to
    compare with and reloads once; after that reload (the flag survives it) it adopts, and the
    flag never holds back a reload for a real change of account.
    MUTATION: adopt on any socket without a baseline - red; ignore the flag (loop) - red."""
    ctx = lambda first_socket, flag: json.dumps({"firstSocket": first_socket, "reloadedForMissingBaseline": flag})
    run = lambda first, incoming, c: _run(SOCKET, f"m.connectAccount({first}, {json.dumps(incoming)}, {c})")
    assert run("undefined", "bob", ctx(True, False)) == "adopt"       # first socket, hello came
    assert run("undefined", "bob", ctx(False, False)) == "reload"     # first socket closed early
    assert run("undefined", "bob", ctx(False, True)) == "adopt"       # after that one reload
    assert run(json.dumps("bob"), "bob", ctx(False, True)) == "same"
    assert run(json.dumps("bob"), "alice", ctx(False, True)) == "reload"   # the flag holds nothing back



def test_a_mark_that_cannot_be_written_is_reported():
    """Blocked storage must not turn the one reload into a loop: the page adopts instead.
    MUTATION: report success when setItem throws - red."""
    out = _run(SOCKET, """(() => {
        const store = {};
        const ok = m.markMissingBaselineReload({setItem: (k, v) => { store[k] = v; }});
        const blocked = m.markMissingBaselineReload({setItem: () => { throw new Error('QuotaExceeded'); }});
        const none = m.markMissingBaselineReload(null);
        return {ok, blocked, none, store};
    })()""")
    assert out == {"ok": True, "blocked": False, "none": False,
                   "store": {"vaf_socket_baseline_reload": "1"}}


def test_a_newer_server_reloads_once_and_nothing_else_reloads():
    """The page's protocol version against the server's: only a server NEWER than the page
    reloads, once per server version; an older server, no version, a malformed one and a
    version already reloaded for go on, also when servers alternate (2, 3, 2).
    MUTATION: reload when the server is older - red; skip the mark check (reload again for a
    version already reloaded for) - red."""
    verdict = lambda server, mark: _run(
        SOCKET, f"m.protocolVerdict({server}, 1, m.reloadedVersions({json.dumps(mark)}))")
    assert verdict("1", None) == "same"
    assert verdict("2", None) == "reload"
    assert verdict("2", "2") == "differs"
    assert verdict("3", "2") == "reload"              # a later bump reloads once more
    assert verdict("2", "2,3") == "differs"           # back to 2: already reloaded for it
    assert verdict("4", "2,3") == "reload"
    assert verdict("2", "junk, 2 ,x") == "differs"    # the mark's other text is ignored
    assert verdict("undefined", None) == "differs"
    assert verdict("0", None) == "differs"            # an older server: a reload cannot help
    assert verdict("'2'", None) == "differs"          # a version that is no number
    assert verdict("2.5", None) == "differs"
    assert verdict("null", None) == "differs"


def test_the_protocol_mark_and_the_one_warning():
    """The mark keeps every version reloaded for (2, then 3: "2,3"; 2 again adds nothing), and
    a mark that cannot be written is reported (then the page must not reload). The console
    warning comes once per page load. MUTATION: write only the newest version - red; report
    success when setItem throws - red; warn on every call - red."""
    out = _run(SOCKET, """(() => {
        const store = {};
        const ok = m.markProtocolReload({setItem: (k, v) => { store[k] = v; }}, 2, []);
        const first = store['vaf_ws_protocol_reload'];
        m.markProtocolReload({setItem: (k, v) => { store[k] = v; }}, 3, m.reloadedVersions(first));
        const both = store['vaf_ws_protocol_reload'];
        m.markProtocolReload({setItem: (k, v) => { store[k] = v; }}, 2, m.reloadedVersions(both));
        const again = store['vaf_ws_protocol_reload'];
        const blocked = m.markProtocolReload({setItem: () => { throw new Error('QuotaExceeded'); }}, 2, []);
        const none = m.markProtocolReload(null, 2, []);
        const said = [];
        const warned = m.warnProtocolOnce(0, 1, (line) => said.push(line));
        const second = m.warnProtocolOnce(3, 1, (line) => said.push(line));
        return {ok, first, both, again, blocked, none, warned, second, said};
    })()""")
    assert (out["first"], out["both"], out["again"]) == ("2", "2,3", "2,3")
    assert (out["ok"], out["blocked"], out["none"]) == (True, False, False)
    assert (out["warned"], out["second"]) == (True, False)
    assert len(out["said"]) == 1 and "protocol 0" in out["said"][0] and "for 1" in out["said"][0]


_NO_WORK = {"composerText": "", "composerImages": 0, "composerSelections": 0, "keptDrafts": 0,
            "dirtyEditors": 0, "runningWork": 0, "voiceCall": False, "recording": False,
            "convertingDictation": 0, "awaitingTranscript": 0, "artifactSaving": False,
            "pendingSend": False,
            "openDialog": False, "focusedFieldText": "", "markedUnsaved": False}


@pytest.mark.parametrize("change,holds", [
    ({}, False),
    ({"composerText": "  \n "}, False),               # MUTATION: count whitespace as text
    ({"composerText": "half a sentence"}, True),
    ({"composerImages": 1}, True),
    ({"composerSelections": 1}, True),
    ({"keptDrafts": 1}, True),                        # MUTATION: ignore the kept drafts
    ({"dirtyEditors": 1}, True),
    ({"runningWork": 1}, True),                       # MUTATION: ignore a running reply
    ({"voiceCall": True}, True),                      # MUTATION: ignore a live call
    ({"recording": True}, True),                      # MUTATION: ignore a recording
    ({"convertingDictation": 1}, True),               # MUTATION: ignore a dictation's conversion
    ({"awaitingTranscript": 1}, True),                # MUTATION: ignore a dictation's wait
    ({"artifactSaving": True}, True),                 # MUTATION: ignore the artifact debounce
    ({"pendingSend": True}, True),                    # MUTATION: ignore a queued first message
    ({"openDialog": True}, True),                     # MUTATION: ignore an open dialog
    ({"focusedFieldText": "a token"}, True),          # MUTATION: ignore the focused field
    ({"focusedFieldText": "   "}, False),             # an empty focused field holds nothing
    ({"markedUnsaved": True}, True),                  # MUTATION: ignore data-unsaved
])
def test_unsaved_work_holds_a_protocol_reload(change, holds):
    """Each kind of work a reload would destroy holds it alone; nothing, or only blanks, holds
    nothing. Each row names the mutation that turns it red."""
    assert _run(SOCKET, f"m.holdsUnsavedWork({json.dumps({**_NO_WORK, **change})})") is holds


# Running work: flags the page keeps for work the server does, ended by a server event.
_RUNNING = ({"runningWork": 1}, {"artifactSaving": True}, {"pendingSend": True},
            {"convertingDictation": 1}, {"awaitingTranscript": 1})
# What the person holds, ended only by the person.
_PERSON = ({"composerText": "x"}, {"composerImages": 1}, {"composerSelections": 1},
           {"keptDrafts": 1}, {"dirtyEditors": 1}, {"voiceCall": True}, {"recording": True},
           {"openDialog": True}, {"focusedFieldText": "x"}, {"markedUnsaved": True})


def test_running_work_holds_a_reload_up_to_the_ceiling_and_person_work_without_one():
    """Every running source holds a protocol reload until it has held for the ceiling without a
    pause, then the reload goes; every source the person holds keeps it waiting past the ceiling.
    An ask that finds no running work resets the count, and a clock that went back restarts it.
    The doc names the ceiling as 10 minutes. MUTATION: count a running source as the person's
    (no ceiling for a queued send) - red; count the recording as running - red; drop the ceiling
    comparison - red; keep the count across an ask without running work - red."""
    out = _run(SOCKET, f"""(() => {{
        const none = {json.dumps(_NO_WORK)};
        const C = m.PROTOCOL_RELOAD_CEILING_MS;
        const at = (change, since, now) => m.protocolReloadHold({{...none, ...change}}, since, now);
        const running = {json.dumps(_RUNNING)}.map(ch => [
            at(ch, null, 1000), at(ch, 1000, 1000 + C - 1).waits, at(ch, 1000, 1000 + C).waits]);
        const person = {json.dumps(_PERSON)}.map(ch => at(ch, null, 5 * C).waits
            && at({{...ch, runningWork: 1}}, 0, 5 * C).waits);
        return {{
            ceiling: C, running, person,
            idle: at({{}}, 1000, 2000),
            reset: at({{}}, 1000, 1000 + C).runningSince,
            restarted: at({{runningWork: 1}}, 1000 + 2 * C, 1000 + C),
        }};
    }})()""")
    assert out["ceiling"] == 10 * 60 * 1000
    for change, (first, before, after) in zip(_RUNNING, out["running"]):
        assert first == {"waits": True, "runningSince": 1000}, change
        assert (before, after) == (True, False), change
    assert all(out["person"]), list(zip(_PERSON, out["person"]))
    assert out["idle"] == {"waits": False, "runningSince": None}
    assert out["reset"] is None
    assert out["restarted"] == {"waits": True, "runningSince": 1000 + 10 * 60 * 1000}


def test_an_unconfirmed_artifact_edit_counts_for_a_bounded_time():
    """An artifact edit holds for 30 seconds after it was made, confirmed or not; an echo that
    never comes cannot hold longer, and a clock that went back counts the edit as old.
    MUTATION: return the dirty flag alone - red; drop the clock check - red."""
    out = _run(SOCKET, """(() => {
        const W = m.ARTIFACT_CONFIRM_WINDOW_MS;
        return {W, fresh: m.artifactUnconfirmed(true, 1000, 1000 + W - 1),
                expired: m.artifactUnconfirmed(true, 1000, 1000 + W),
                confirmed: m.artifactUnconfirmed(false, 1000, 1001),
                clockBack: m.artifactUnconfirmed(true, 5000, 1000)};
    })()""")
    assert out == {"W": 30000, "fresh": True, "expired": False, "confirmed": False,
                   "clockBack": False}


# ── a turn that was dropped, and a turn that ends twice ────────────────────────────────────

CALL = ROOT / "web" / "components" / "VoiceCallLayer.tsx"


def test_only_an_empty_second_end_repeats():
    """The pure rule. MUTATION: call every empty end a repeated one (a draft, a failed turn) -
    red; call a second end with text repeated - red."""
    rows = [("t1", "t1", "", True), ("t1", "t1", "  \n", True), ("t1", "t1", None, True),
            ("t1", "t1", "Corrected.", False), (None, "t1", "", False), ("t1", "t2", "", False),
            ("t1", None, "", False), (None, None, "", False), ("", "", "", False)]
    for last, turn, content, repeated in rows:
        last_js = "undefined" if last is None else json.dumps(last)
        out = _run(LIVE, f"m.repeatsTurnEnd({last_js}, {json.dumps(turn)}, {json.dumps(content)})")
        assert out is repeated, (last, turn, content)


def _run_branches(path: Path, start: str, end: str, frames, known: str, more: str = ""):
    """The `else if` branches of a /ws listener from `start` up to `end`, the file's own code
    transpiled and run on `frames`. Every name the code uses that `known` (a JS object
    expression) does not define is a function that records its call, so nothing the code does
    to the page goes unseen. `known` may use `m`, the exports of liveView.ts; `more` is source
    of the file run before the branches (a function they call). A frame of a type `known`
    names in `acts` runs that function instead of the branches: something the person does
    between two frames. Returns, per frame, what was called, and `known`'s `state`."""
    src = path.read_text(encoding="utf-8")
    code = src[src.index(start):src.index(end)]
    script = (
        "const ts = require(process.argv[1]);"
        "const code = JSON.parse(process.argv[2]), frames = JSON.parse(process.argv[3]);"
        "const js = ts.transpileModule(process.argv[4] + 'function handle(data: any) { if (false) {} '"
        " + code + '}', {compilerOptions: {target: ts.ScriptTarget.ES2019}}).outputText;"
        "const live = require('fs').readFileSync(process.argv[5], 'utf8');"
        "const mod = {exports: {}}; new Function('module', 'exports', ts.transpileModule(live,"
        " {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019}})"
        ".outputText)(mod, mod.exports);"
        "const m = mod.exports;"
        "let calls = [];"
        "const known = (" + known + ");"
        "const env = new Proxy(known, {"
        " has: (t, k) => typeof k === 'string' && (k in t || !(k in globalThis)),"
        " get: (t, k) => k === Symbol.unscopables ? undefined : k in t ? t[k]"
        "   : (...a) => { calls.push([k, ...a.map(x => typeof x === 'function' ? 'fn' : x)]); }});"
        "const {handle, land} = new Function('env', 'with (env) {' + js +"
        " '; return {handle: ' + (js.includes('function route(') ? 'route' : 'handle')"
        " + ', land: () => landDropped()}; }')(env);"
        "known.land = land;"
        "const out = frames.map(f => { calls = [];"
        " if (known.acts && known.acts[f.type]) known.acts[f.type](f); else handle(f);"
        " return calls; });"
        "process.stdout.write(JSON.stringify({calls: out, state: known.state}));"
    )
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    res = subprocess.run(["node", "-e", script, str(_TS), json.dumps(code), json.dumps(frames),
                          more, str(LIVE)],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# What the page's two branches read; everything else they touch is recorded.
_PAGE_KNOWN = """(() => {
  const state = {loading: {current: {"A": {isGenerating: true}, "B": {isGenerating: true}}},
                 ended: {current: {}}, sounds: 0, box: "", notices: [], delays: [], autoSent: []};
  const turns = new m.ChatTurns(), box = {current: ""}, room = {current: null};
  const images = {current: []};
  let hide = null;
  const page = {state, sessionLoadingStates: state.loading, lastEndedTurnRef: state.ended,
    // What the person, the clock and other frames do in between.
    acts: {send: (f) => { turns.sent(f.sessionId, f.id, f.text, !!f.images); box.current = state.box = ""; },
           type: (f) => { box.current = state.box = f.text; },
           stage: () => { images.current = [{id: "i"}]; },
           timeout: () => { const f = hide; hide = null; f(); },
           room: (f) => { room.current = f.open ? {} : null; if (!f.open) page.land(); },
           stream: (f) => turns.frame("agent_message_update", f.sessionId, f.turnId),
           open: (f) => { turns.opened(f.sessionId, f.active, new Set(f.turns)); page.land(); }},
    chatTurnsRef: {current: turns}, restoreDropped: m.restoreDropped, roomViewRef: room,
    holdsRestored: m.holdsRestored, historyMessage: m.historyMessage,
    // A dictation spoken in the open view: its text is sent on its own after the pause.
    sttViewsRef: {current: {shift: () => ({})}}, openView: () => ({}), dictationLanding: () => "send",
    sameView: () => true, pendingSttSendRef: {current: null},
    sendLatest: (_e, text) => { state.autoSent.push(text); },
    composerText: () => box.current, restoredTextRef: {current: null}, insertedSelectionsRef: {current: []},
    setInput: (t) => { box.current = state.box = t; },
    setDroppedNotice: (n) => { state.notices.push(n); },
    attachedImagesRef: images, droppedNoticeTimerRef: {current: null},
    droppedImagesRef: {current: false},
    setTimeout: (fn, ms) => { state.delays.push(ms); if (ms === 500) fn(); else hide = fn; return 1; },
    clearTimeout: () => undefined,
    currentSessionIdRef: {current: "A"}, console,
    messagesRef: {current: [{role: "assistant", content: "Shall I go on?"}]},
    parseThinkBlocks: (t) => ({answer: String(t)}),
    repeatsTurnEnd: m.repeatsTurnEnd,
    completionSoundsRef: {current: new Set()},
    Audio: class { constructor() { state.sounds += 1; } addEventListener() {}
                   play() { return Promise.resolve(); } },
    configRef: {current: {tts_auto_speak: true, speech_tts_enabled: true}},
    playingMessageIdRef: {current: null}, loadingMessageIdRef: {current: null},
    wsSocketRef: {current: {send: (t) => { state.sent = [...(state.sent || []), t]; }}}};
  return page;
})()"""
_PAGE_BRANCHES = ("else if (data.type === 'message_complete') {",
                  "else if (data.type === 'session_delete_result') {")


def _body(src, start, end):
    """The statements of one `else if` branch."""
    branch = _between(src, start, end)
    return branch[branch.index("{") + 1:branch.rindex("}")]


def _page_frames_run(frames):
    """The page's own code on `frames`: the branches above, the refusal of a message (`error`),
    a dictation (`stt_result`), what `history_update` does for the dropped messages (a frame of
    the type `history`), and the two functions they call."""
    src = _page()
    helpers = _between(src, "    const releaseChat = (chatId: string) => {", "    // Stats state")
    error = _between(src, "const answers = data.command as ClientFrameType | undefined;",
                     "// A refused or failed artifact save")
    dictation = _body(src, "else if (data.type === 'stt_result') {",
                      "else if (data.type === 'stt_error') {")
    history = _between(src, "const serverMsgs: Array<", "// Best practice for reload/network stability")
    more = (helpers + f"function onError(data: any) {{ const code = data.code; {error} }}\n"
            + f"function onDictation(data: any) {{ {dictation} }}\n"
            + f"function onHistory(data: any) {{ const isActive = !!data.isActive; {history} }}\n"
            + "function route(data: any) { return data.type === 'error' ? onError(data)"
              " : data.type === 'stt_result' ? onDictation(data)"
              " : data.type === 'history' ? onHistory(data) : handle(data); }\n")
    return _run_branches(PAGE, *_PAGE_BRANCHES, frames, _PAGE_KNOWN, more=more)


def _notices(out):
    """The notices, as short words."""
    return [" ".join(filter(None, ("refused" if n["refused"] else "",
                                   "restored" if n["restored"] else "send_again",
                                   "images" if n["images"] else ""))) if n else "gone"
            for n in out["state"]["notices"]]


def _left(sid, turn, dropped=True):
    return {"type": "turn_left_queue", "sessionId": sid, "turnId": turn, "dropped": dropped}


def _sent(sid, turn, text, images=False):
    """This tab sends a message and the server answers it with its turn."""
    return [{"type": "send", "sessionId": sid, "id": f"id-{turn}", "text": text, "images": images},
            {"type": "chat_queued", "sessionId": sid, "client_id": f"id-{turn}", "turnId": turn}]


def _end(sid, turn, content):
    return {"type": "message_complete", "sessionId": sid, "turnId": turn, "content": content}


_QUIET = {"loading": False, "isGenerating": False, "statusMessage": "", "loadingMessageId": None}


def test_a_dropped_turn_clears_what_waited_and_says_so():
    """The page's own branch: a dropped turn of the open chat clears its place, its kept state,
    the loader and the stop button, and the person is told; one of another chat clears that
    chat's place and state and says nothing here; no bubble, sound, speech, reaction or unread
    mark for either. A turn that ran (`dropped` false) changes and says nothing: the person
    may have sent the next message by then. MUTATIONS: act on `dropped` false - red; add a
    `setMessages` or `setUnreadSessions` - red; drop `setIsGenerating` - red; drop the
    notice - red."""
    out = _page_frames_run([_left("A", "t1", dropped=False), _left("B", "t2"), _left("A", "t3")])
    ran, other, here = out["calls"]
    assert ran == []
    assert other == [["clearChatWait", "B"]]
    assert here == [["clearChatWait", "A"], ["setLoading", False], ["setIsGenerating", False]]
    state = out["state"]
    assert state["loading"]["current"] == {"A": _QUIET, "B": _QUIET}
    assert _notices(out) == ["send_again"] and state["box"] == ""
    assert state["sounds"] == 0 and "sent" not in state


def test_a_drop_leaves_the_running_turn_its_stop_button():
    """Not every drop stops the chat (a removed app device takes only its own waiting turns):
    while another turn is seen running, or another message of this tab still waits, the
    loader and the stop button stay, and go with the last of them. MUTATION: clear on every
    drop - red."""
    stream = {"type": "stream", "sessionId": "A", "turnId": "t1"}
    out = _page_frames_run([stream, _left("A", "t2"), _end("A", "t1", "Done.")])
    assert out["calls"][1] == [["clearChatWait", "A"]]
    assert ["setIsGenerating", False] in out["calls"][2]
    out = _page_frames_run([*_sent("A", "t1", "one"), *_sent("A", "t2", "two"), _left("A", "t2")])
    assert out["calls"][4] == [["clearChatWait", "A"]]
    # The turn that ran has left: a late frame of it starts nothing.
    out = _page_frames_run([stream, _left("A", "t1", dropped=False), stream, _left("A", "t2")])
    assert ["setIsGenerating", False] in out["calls"][3]


def test_the_dropped_text_goes_back_into_an_empty_box():
    """The server stores a message only with its answer, so the text of a dropped one is in this
    tab alone. It goes back into the message box, several in the order they were sent with a
    blank line between them, and the notice says so. A turn that ran gives nothing back.
    MUTATIONS: do not restore - red; restore on `dropped` false - red; join without the blank
    line - red."""
    out = _page_frames_run([*_sent("A", "t1", "first"), *_sent("A", "t2", "second\nline"),
                            *_sent("A", "t3", "third"), _left("A", "t1", dropped=False),
                            _left("A", "t2"), _left("A", "t3")])
    assert out["state"]["box"] == "second\nline\n\nthird"
    assert _notices(out) == ["restored", "restored"]


@pytest.mark.parametrize("between", ["typed", "typed after the first came back", "an image"])
def test_the_dropped_text_never_touches_what_the_person_writes(between):
    """Something typed, a text that came back and was edited, or an image staged for the next
    message: the box stays as it is, and the notice asks to send again. MUTATIONS: append to a
    box that is not empty - red; look at the text alone - red (the image)."""
    typed = {"type": "type", "text": "my own words"}
    frames = [*_sent("A", "t1", "one"), *_sent("A", "t2", "two")]
    if between == "typed":
        out = _page_frames_run([*frames, typed, _left("A", "t1"), _left("A", "t2")])
        assert out["state"]["box"] == "my own words"
        assert _notices(out) == ["send_again", "send_again"]
    elif between == "an image":
        out = _page_frames_run([*frames, {"type": "stage"}, _left("A", "t1")])
        assert out["state"]["box"] == "" and _notices(out) == ["send_again"]
    else:
        edited = {"type": "type", "text": "one, but better"}
        out = _page_frames_run([*frames, _left("A", "t1"), edited, _left("A", "t2")])
        assert out["state"]["box"] == "one, but better"
        assert _notices(out) == ["restored", "send_again"]


def test_a_drop_behind_an_open_room_waits_for_the_chat():
    """A room stands over the chat, and the message box is the room's: nothing is put into it
    and nothing is said there; both happen when the chat is back. MUTATION: drop the room
    check in `landDropped` - red."""
    room = {"type": "room", "open": True}
    held = _page_frames_run([*_sent("A", "t1", "for the chat"), room, _left("A", "t1")])
    assert held["state"]["box"] == "" and held["state"]["notices"] == []
    back = _page_frames_run([*_sent("A", "t1", "for the chat"), room, _left("A", "t1"),
                             {"type": "room", "open": False}])
    assert back["state"]["box"] == "for the chat" and _notices(back) == ["restored"]


def test_a_drop_while_another_chat_was_open_is_found_on_return():
    """The server tells a drop only to the connections showing the chat. Back in the chat, with
    nothing of it running, a message whose turn the transcript does not name was dropped; one
    it names ran. While something of the chat still runs, the missing one is in doubt: it is
    not told and holds no loader, and is told on a later return. MUTATIONS: ignore the
    transcript - red; tell it while the chat is active - red; let it hold the loader - red."""
    def _back(active, turns):
        return {"type": "open", "sessionId": "A", "active": active, "turns": turns}
    sent = [*_sent("A", "t1", "ran"), *_sent("A", "t2", "lost")]
    out = _page_frames_run([*sent, _back(False, ["t1"])])
    assert out["state"]["box"] == "lost" and _notices(out) == ["restored"]
    out = _page_frames_run([*sent, _back(True, ["t1"]), _end("A", "t1", "Done.")])
    assert out["state"]["box"] == "" and out["state"]["notices"] == []
    assert ["setIsGenerating", False] in out["calls"][5]
    out = _page_frames_run([*sent, _back(True, ["t1"]), _end("A", "t1", "Done."),
                            _back(False, ["t1"])])
    assert out["state"]["box"] == "lost"


def test_the_end_of_one_turn_is_not_the_end_of_the_next_message():
    """The answer ended, the person sent the next message, and only then the first turn ends a
    second time (its correction called a tool): the new message keeps its loader and its stop
    button until its own turn ends. A refused message holds nothing. MEASURED BEFORE: the
    second end took them. MUTATION: clear them on every end - red."""
    out = _page_frames_run([*_sent("A", "t1", "one"), _end("A", "t1", "On it."),
                            *_sent("A", "t2", "two"), _end("A", "t1", ""), _end("A", "t2", "Yes.")])
    def _set(calls):
        return [c for c in calls if c[0] in ("clearChatWait", "setLoading", "setIsGenerating")]
    done = [["clearChatWait", "A"], ["setLoading", False], ["setIsGenerating", False]]
    assert _set(out["calls"][2]) == done
    assert _set(out["calls"][5]) == [["setLoading", True], ["setIsGenerating", True]]
    assert _set(out["calls"][6]) == done
    assert out["state"]["loading"]["current"]["A"] == _QUIET
    turns = """(() => { const t = new m.ChatTurns();
        t.sent('A', 'x', 'refused'); t.sent('A', 'y', 'taken'); const at = t.refused(); t.answered('y', 't9');
        const waits = t.waits('A'); t.left('A', 't9', true);
        return [at, waits, t.waits('A'), t.takeDropped('A'), t.takeDropped('A') ?? null]; })()"""
    assert _run(LIVE, turns) == ["A", True, False,
                                 {"texts": ["refused", "taken"], "images": False, "refused": False},
                                 None]


def test_a_turn_that_left_without_naming_its_end_frees_the_chat():
    """The end of this tab's turn named another turn (a turn that failed before it was bound),
    so the message still counted: the turn's departure, which names it, clears the loader. A
    drop's notice is not said for it. MUTATION: act on dropped turns alone - red."""
    out = _page_frames_run([*_sent("A", "t1", "one"), _end("A", "t0", ""),
                            _left("A", "t1", dropped=False)])
    assert ["setIsGenerating", True] in out["calls"][2]
    assert out["calls"][3] == [["clearChatWait", "A"], ["setLoading", False],
                               ["setIsGenerating", False]]
    assert out["state"]["notices"] == [] and out["state"]["box"] == ""


_REFUSED = {"type": "error", "command": "chat", "code": "access_denied"}


def _shown(calls):
    return [c for c in calls if c[0] in ("setLoading", "setIsGenerating")]


def test_a_refused_message_releases_its_chat_and_comes_back():
    """The server did not take a message: no turn will end it, so the loader and the stop
    button that `sendMessage` set go, the box is free again and holds the text, and the notice
    says that VAF did not take it. While another turn is seen running they stay. A refusal of
    something else changes nothing. MEASURED BEFORE: the composer stayed disabled. MUTATIONS:
    do not release - red; release whatever runs - red; do not give the text back - red."""
    send = {"type": "send", "sessionId": "A", "id": "x", "text": "hello", "images": False}
    out = _page_frames_run([send, _REFUSED])
    assert _shown(out["calls"][1]) == [["setLoading", False], ["setIsGenerating", False]]
    assert out["state"]["loading"]["current"]["A"] == _QUIET
    assert out["state"]["box"] == "hello" and _notices(out) == ["refused restored"]
    out = _page_frames_run([{"type": "stream", "sessionId": "A", "turnId": "t1"}, send, _REFUSED])
    assert _shown(out["calls"][2]) == [] and _notices(out) == ["refused restored"]
    # `failed` may mean that the chat cannot be read any more: a load tells, and its refusal says
    # so above the box. MUTATION: do not ask - red.
    out = _page_frames_run([send, {**_REFUSED, "code": "failed"}])
    assert [c[2:] for c in out["calls"][1] if c[0] == "requestHistory"] == [["A", False]]
    assert out["state"]["box"] == "hello"
    out = _page_frames_run([send, {**_REFUSED, "code": "access_denied"}])
    assert not [c for c in out["calls"][1] if c[0] == "requestHistory"]
    notice = _between(_page(), 'marker="data-dropped-notice"', "</ComposerNotice>")
    assert "tMain('droppedTextRestored') : openNotice ? null : tMain('droppedSendAgain')" in notice
    out = _page_frames_run([send, {**_REFUSED, "command": "load_session"}])
    assert out["calls"][1] == [] and _notices(out) == []


def test_a_late_end_leaves_the_turn_that_runs_now():
    """A replayed frame can arrive behind newer live ones: the end of a turn that left, or that
    ended already, comes while the next turn streams. That turn keeps its stop button and its
    running step, and its own end takes them. MUTATION: end whatever runs - red."""
    stream = {"type": "stream", "sessionId": "A", "turnId": "t2"}
    for before in (_left("A", "t1", dropped=False), _end("A", "t1", "Done.")):
        out = _page_frames_run([before, stream, _end("A", "t1", ""), _end("A", "t2", "Yes.")])
        assert _shown(out["calls"][2]) == [["setLoading", False], ["setIsGenerating", True]]
        assert not [c for c in out["calls"][2] if c[0] in ("setMessages", "clearChatWait")]
        assert _shown(out["calls"][3]) == [["setLoading", False], ["setIsGenerating", False]]


def _history(active, turns, live=True):
    frame = {"type": "history", "sessionId": "A", "isActive": active, "messages": [
        {"role": "user", "content": "q", "turnId": turn} for turn in turns]}
    return {**frame, "live": active} if live else frame


def test_a_missed_departure_is_forgotten_when_the_chat_is_opened():
    """A turn was seen running, and it left while another chat was on screen, which only the
    connections showing its chat are told. Back in the chat, the replay names the turn that
    runs now; the old one holds no stop button. MUTATION: keep the turn seen running when an
    active chat is opened - red."""
    gone, waits = {"type": "stream", "sessionId": "A", "turnId": "t1"}, _left("A", "t2")
    out = _page_frames_run([gone, _history(True, ["t2"]), waits])
    assert _shown(out["calls"][2]) == [["setLoading", False], ["setIsGenerating", False]]
    replayed = {"type": "stream", "sessionId": "A", "turnId": "t3"}
    out = _page_frames_run([gone, _history(True, ["t2", "t3"]), replayed, waits])
    assert _shown(out["calls"][3]) == []


def test_an_old_picture_of_the_chat_drops_no_new_message():
    """Two pictures say that nothing runs although a message was just sent: the answer to this
    tab's own load, built before the server read the message (it has not answered it), and a
    repaint for every tab, built before the message was queued and sent after it was
    answered. Neither gives the text back or says that it was dropped; the answer to a load
    that comes after the message does. MUTATIONS: settle an unanswered message - red; settle
    from a repaint - red."""
    send, answer = _sent("A", "t1", "just sent")
    out = _page_frames_run([send, _history(False, []), answer])
    assert _notices(out) == [] and out["state"]["box"] == ""
    out = _page_frames_run([send, answer, _history(False, [], live=False)])
    assert _notices(out) == [] and out["state"]["box"] == ""
    out = _page_frames_run([send, answer, _history(False, [])])
    assert _notices(out) == ["restored"] and out["state"]["box"] == "just sent"


def test_the_notice_says_when_images_were_lost_and_stays_long_enough():
    """Images that went with a message do not come back, and the notice says so. Text that is
    back in the box is enough to see for eight seconds; a loss stays twelve. MUTATIONS: forget
    the images - red; one delay for both - red; another delay - red."""
    def _run_one(images, typed=False):
        between = [{"type": "type", "text": "mine"}] if typed else []
        out = _page_frames_run([*_sent("A", "t1", "look", images=images), *between,
                                _left("A", "t1")])
        return _notices(out), out["state"]["delays"]
    assert _run_one(False) == (["restored"], [8000])
    assert _run_one(True) == (["restored images"], [12000])
    assert _run_one(False, typed=True) == (["send_again"], [12000])
    src = _page()
    shown = _between(src, "{droppedNotice && !roomView && (", "</ComposerNotice>")
    for key in ("messageRefused", "droppedMessages", "droppedTextRestored", "droppedSendAgain"):
        assert f"'{key}'" in shown
    assert "{droppedNotice.images && <span>{tMain('droppedImagesLost')}</span>}" in shown
    # One line, whole sentences: the space is text, or a screen reader and a copy run them
    # together. MUTATION: remove one of the two - red.
    assert shown.count("}</span>{' '}\n") == 2 and "mr-1" not in shown


def test_a_later_drop_keeps_saying_that_images_were_lost():
    """A message with images is dropped, then one of text alone while the notice stands: the
    notice goes on saying that the images are gone, and stays the twelve seconds of a loss. Once
    it is gone, or the chat was left, the next drop starts afresh. MEASURED BEFORE: the second
    drop took the sentence away. MUTATIONS: take the flag of the new drop alone - red; keep it
    when the notice goes, or when the chat is left - red."""
    first = [*_sent("A", "t1", "look", images=True), *_sent("A", "t2", "and this")]
    out = _page_frames_run([*first, _left("A", "t1"), _left("A", "t2")])
    assert _notices(out) == ["restored images", "restored images"]
    assert out["state"]["delays"] == [12000, 12000]
    out = _page_frames_run([*first, _left("A", "t1"), {"type": "timeout"}, _left("A", "t2")])
    assert _notices(out) == ["restored images", "gone", "restored"]
    assert out["state"]["delays"] == [12000, 8000]
    left = _between(_page(), "const swapComposer = (", "// Every message goes out with an id")
    assert "droppedImagesRef.current = false;\n        setDroppedNotice(null);" in left


def test_two_drops_told_at_once_are_joined_by_a_blank_line():
    """Both are collected behind an open room and land together. MUTATION: join them without
    the blank line - red."""
    out = _page_frames_run([*_sent("A", "t1", "one"), *_sent("A", "t2", "two"),
                            {"type": "room", "open": True}, _left("A", "t1"), _left("A", "t2"),
                            {"type": "room", "open": False}])
    assert out["state"]["box"] == "one\n\ntwo" and _notices(out) == ["restored"]


def test_a_dictation_never_sends_a_message_that_came_back():
    """A dictation is sent on its own after a pause. Behind a text that came back it only joins
    the box, also the next segment: the old message goes out by the person's own press. In a
    box of the person's own it is sent as before. MUTATION: send it whatever the box holds -
    red."""
    said = [{"type": "stt_result", "text": "and also"}, {"type": "stt_result", "text": "this"}]
    out = _page_frames_run([*_sent("A", "t1", "old"), _left("A", "t1"), *said])
    assert out["state"]["autoSent"] == [] and out["state"]["box"] == "old and also this"
    out = _page_frames_run([{"type": "type", "text": "mine"}, *said])
    assert out["state"]["autoSent"] == ["mine and also", "mine and also this"]


def test_a_sent_message_ends_the_returned_state():
    """The text that came back was sent: a new box that begins with the same words is the
    person's own, and a dictation behind it is sent on its own again. Before both ways out of
    `sendMessage` for a chat message, the one that first asks for a chat included. MUTATION:
    remove the reset, or put it behind the first way out - red."""
    send = _between(_page(), "const sendMessage = async (", "const sendLatest = useLatestCallback(")
    reset = send.index("restoredTextRef.current = null;")
    assert send.index("if (isIndexing) return;") < reset < send.index("if (!currentSessionId) {")
    assert send.count("restoredTextRef") == 1


def test_the_wiring_of_the_messages_ids():
    """Every `chat` the page sends is named, the answers and refusals reach the bookkeeping, and
    a closed socket forgets it. MUTATION: send one without `client_id` - red."""
    src = _page()
    sends = src.count("type: 'chat',")
    assert sends == 3 and src.count("client_id: nameMessage(") == sends
    assert "chatTurnsRef.current.sent(chatId, clientId, text, images);" in src
    assert "client_id: nameMessage(currentSessionId, textToSend, imagesToSend.length > 0)," in src
    closed = _between(src, "const forgetSocketAnswers = () => {", "const droppedSave")
    assert "chatTurnsRef.current.clear();" in closed
    hist = _between(src, "else if (data.type === 'history_update')", "if (!isActive && !hadLocalGenerating)")
    assert hist.index("swapComposer(") < hist.index("landDropped();"), "restored, then swapped away"
    assert "{droppedNotice && !roomView && (" in src


def test_a_repeated_empty_end_is_no_new_reply():
    """The page's own branch: the answer's end sounds and reacts, the empty end of its
    correction pass does its bookkeeping only; a first empty end sounds as before; for a chat
    that is not open the answer marks it unread and the repeated end does not. MUTATIONS: sound
    on every end - red; mark unread on every end - red; treat a first empty end as repeated -
    red."""
    out = _page_frames_run([_end("A", "t1", "Shall I go on?"), _end("A", "t1", "")])
    first, repeated = [[c[0] for c in calls] for calls in out["calls"]]
    assert "fireAgentReaction" in first and "fireAgentReaction" not in repeated
    assert out["state"]["sounds"] == 1 and len(out["state"]["sent"]) == 1
    for name in ("clearChatWait", "setLoading", "setIsGenerating", "setMessages"):
        assert name in repeated, f"the repeated end no longer does {name}"
    assert _page_frames_run([_end("A", "t2", "")])["state"]["sounds"] == 1
    away = _page_frames_run([_end("B", "t3", "Done."), _end("B", "t3", "")])
    marked = [any(c[0] == "setUnreadSessions" for c in calls) for calls in away["calls"]]
    assert marked == [True, False] and away["state"]["sounds"] == 0


def test_the_page_uses_the_rule_and_lets_the_frame_through():
    """The branch above runs with a stand-in for the imported rule, so the import is pinned
    here, and the master filter lets the frame of a chat just left reach its bookkeeping.
    MUTATION: drop the type from `crossSessionAllowed` - red."""
    src = _page()
    imports = _between(src, "import { historyMessage,", "from '@/components/chat/liveView'")
    assert " repeatsTurnEnd," in imports
    allowed = _between(src, "const crossSessionAllowed = (", ");")
    assert "data.type === 'turn_left_queue' ||" in allowed


_CALL_KNOWN = """(() => {
  const state = {mainTask: "book a table", mainTurnId: "t1"};
  return {state, callSessionRef: {current: "A"}, leftTurnsRef: {current: new Map()},
    t: (k) => k, sessionId: "A", holdLoopRef: {current: false}, recorderRef: {current: null},
    playAgentAudio: (_audio, done) => done(), useVoiceCallStore: {getState: () => ({
      mainTask: state.mainTask, mainTurnId: state.mainTurnId,
      set: (v) => Object.assign(state, v)})}};
})()"""


def test_a_live_call_says_that_its_task_was_dropped():
    """The call's own branch: the task it handed over is dropped, so nothing waits for it and
    the agent, who said it would do it, says that it will not. Another message of the chat
    that is dropped, a drop in another chat and a turn that ran change nothing. MUTATIONS:
    drop the branch - red; clear on any drop of the chat - red; drop the chat check - red;
    say nothing - red."""
    branch = ("else if (data.type === 'turn_left_queue') {",
              "else if (data.type === 'agent_message_append' && data.role !== 'user') {")
    busy = {"mainTask": "book a table", "mainTurnId": "t1"}
    kept = _run_branches(CALL, *branch, [_left("B", "t1"), _left("A", "t2", dropped=False),
                                         _left("A", "t3")], _CALL_KNOWN)
    assert kept == {"calls": [[], [], []], "state": busy}
    # The task's own turn left without an end that named it: nothing waits, nothing is said.
    ran = _run_branches(CALL, *branch, [_left("A", "t1", dropped=False)], _CALL_KNOWN)
    assert ran == {"calls": [[]], "state": {"mainTask": "", "mainTurnId": ""}}
    gone = _run_branches(CALL, *branch, [_left("A", "t1")], _CALL_KNOWN)
    assert gone == {"calls": [[["speakTaskDropped"]]],
                    "state": {"mainTask": "", "mainTurnId": ""}}


@pytest.mark.parametrize("left", [None, True, False])
def test_a_task_that_ended_before_its_reply_was_spoken(left):
    """The reply that names the task is sent once its voice is ready; by then the task can have
    been dropped, or be done. A dropped one is said after the reply, and neither is waited for.
    MUTATION: set `mainTask` whatever became of the turn - red."""
    out = _call_run(([] if left is None else [_left("A", "t7", dropped=left)]) + [_TASK, _HEARD])
    assert out["state"]["asked"] == (["taskDropped"] if left else [])
    waits = {"mainTask": "call the hotel", "mainTurnId": "t7"}
    assert {k: out["state"][k] for k in waits} == (waits if left is None
                                                   else {"mainTask": "", "mainTurnId": ""})


# The call's listen loop, its speech lane and its frames, with a recorder, a player and timers
# that the test moves.
_LOOP_KNOWN = """(() => {
  const state = {mainTask: "", mainTurnId: "", recorders: 0, asked: [], played: 0, stops: []};
  let timers = [], done = null, open = true;
  const discard = {current: false};
  const live = new Set();
  class MediaRecorder {
    static isTypeSupported() { return true; }
    constructor() { this.state = "inactive"; state.recorders += 1; }
    start() { this.state = "recording"; live.add(this); }
    stop() { this.state = "inactive"; live.delete(this); state.stops.push(discard.current);
             if (this.onstop) this.onstop(); } }
  class AudioContext {
    constructor() { this.sampleRate = 48000; }
    createMediaStreamSource() { return {connect() {}}; }
    createAnalyser() { return {frequencyBinCount: 128}; }
    close() {} }
  return {state, MediaRecorder, AudioContext, useCallback: (f) => f, t: (k) => k, sessionId: "A",
    ws: {send: (m) => { if (!open) throw new Error("closed"); state.asked.push(JSON.parse(m).text); }},
    sanitizeForSpeech: (x) => x,
    stopFlag: {current: false}, streamRef: {current: {}}, recorderRef: {current: null},
    holdLoopRef: {current: false}, discardNextRef: discard, pendingTts: {current: null},
    lastSpokenRef: {current: {text: "", at: 0}}, agentAudioRef: {current: {pause() {}}},
    timeouts: {current: []}, callSessionRef: {current: "A"}, leftTurnsRef: {current: new Map()},
    dropDueRef: {current: false}, readingRef: {current: false}, goOnRef: {current: null},
    setTimeout: () => 1, clearTimeout: () => undefined, requestAnimationFrame: () => 1,
    later: (f) => { timers.push(f); }, console,
    playAgentAudio: (_b, f) => { state.played += 1; done = f; },
    acts: {timers: () => { const due = timers; timers = []; due.forEach(f => f());
                           state.live = live.size; },
           socket: (f) => { open = f.open; },
           heard: () => { const f = done; done = null; f(); }},
    useVoiceCallStore: {getState: () => ({mainTask: state.mainTask, mainTurnId: state.mainTurnId,
      set: (v) => Object.assign(state, v)})}};
})()"""


def _call_run(frames):
    """The call's own listen loop and speech lane, and its reply, speech, end, departure and
    busy branches, on `frames`."""
    src = CALL.read_text(encoding="utf-8")
    loop = _between(src, "    const listenLoop = useCallback(() => {", "    // WS replies for the call")
    reply = _body(src, "if (data.type === 'voice_call_reply') {",
                  "else if (data.type === 'voice_call_started') {")
    busy = _body(src, "else if (data.type === 'voice_call_error' && data.error === 'busy') {",
                 "else if (data.type === 'voice_call_error') {")
    more = (loop + f"function onReply(data: any) {{ {reply} }}\n"
            f"function onBusy(data: any) {{ {busy} }}\n"
            "function route(data: any) { return data.type === 'voice_call_reply' ? onReply(data)"
            " : data.type === 'voice_call_error' ? onBusy(data) : handle(data); }\n")
    return _run_branches(CALL, "else if (data.type === 'speaker_enroll_tts') {",
                         "else if (data.type === 'agent_message_append' && data.role !== 'user') {",
                         frames, _LOOP_KNOWN, more=more)


_TASK = {"type": "voice_call_reply", "reply": "I will do it.", "audio": "b64",
         "delegated": "call the hotel", "delegatedTurnId": "t7"}
_VOICE = {"type": "speaker_enroll_tts", "audio": "b64"}
_NO_VOICE = {"type": "speaker_enroll_tts", "audio": None}
_HEARD, _TIMERS = {"type": "heard"}, {"type": "timers"}


def test_one_recorder_and_one_resume_around_an_announcement():
    """The task is dropped while the call still says that it takes it on. The end of that reply
    schedules the listen loop, and the announcement starts before the timer fires: the timer
    starts no recorder, the end of the announcement does, and a second timer finds it. A reply
    without a drop resumes once. MUTATIONS: start whatever is being read out - red; start beside
    a live recorder - red."""
    out = _call_run([_TASK, _left("A", "t7"), _HEARD, _VOICE, _TIMERS])
    assert out["state"]["asked"] == ["taskDropped"] and out["state"]["played"] == 2
    assert out["state"]["recorders"] == 0, "a recorder ran while the announcement was read out"
    out = _call_run([_TASK, _left("A", "t7"), _HEARD, _VOICE, _TIMERS, _HEARD, _TIMERS])
    assert (out["state"]["recorders"], out["state"]["live"]) == (1, 1)
    out = _call_run([_TASK, _HEARD, _TIMERS, {**_TASK, "audio": None, "delegated": None}, _TIMERS])
    assert (out["state"]["recorders"], out["state"]["live"]) == (1, 1)


def test_a_second_attempt_says_the_same():
    """The announcement got no voice: the second attempt says again that the task was dropped,
    never that it is done; for a result that got none it still says that one is there.
    MUTATION: one fallback for both - red."""
    out = _call_run([_TASK, _left("A", "t7"), _NO_VOICE])
    assert out["state"]["asked"] == ["taskDropped", "taskDropped"]
    out = _call_run([_end("A", "t9", "The hotel is booked."), _NO_VOICE])
    assert out["state"]["asked"] == ["The hotel is booked.", "resultReady"]


def test_another_turns_end_does_not_end_the_calls_task():
    """Another turn of the chat ends while the task still waits: it is read out, and the call
    still knows its task, so its drop is said; the task's own end ends the waiting, and so does
    any end when the task's turn is not known. MUTATION: clear the task on every end - red."""
    other = _end("A", "t1", "Something else.")
    out = _call_run([_TASK, other])
    assert out["state"]["asked"] == ["Something else."]
    assert out["state"]["mainTurnId"] == "t7"
    assert _call_run([_TASK, other, _left("A", "t7")])["state"]["asked"][-1] == "taskDropped"
    assert _call_run([_TASK, _end("A", "t7", "Booked.")])["state"]["mainTask"] == ""
    unnamed = {key: value for key, value in _TASK.items() if key != "delegatedTurnId"}
    assert _call_run([unnamed, other])["state"]["mainTask"] == ""


def test_a_second_dropped_task_leaves_the_call_listening():
    """The same line is not said twice in a row, and then nothing else would restart the listen
    loop after the reply. MUTATION: rely on the line that was not said - red."""
    out = _call_run([_left("A", "t7"), _TASK, _HEARD, _VOICE, _HEARD, _TIMERS,
                     _left("A", "t8"), {**_TASK, "delegatedTurnId": "t8"}, _HEARD, _TIMERS])
    assert out["state"]["asked"] == ["taskDropped"]
    assert out["state"]["live"] == 1


def test_a_dropped_task_is_said_after_a_result_that_took_the_replys_place():
    """The call says that it takes the task on, the task is already dropped, and another turn's
    result is read out instead of the rest of that reply: the call says that the task was
    dropped after the result, once, and listens afterwards. The same when the reply ends while
    the result's voice is still on its way. MEASURED BEFORE: the first said it never, the second
    lost it behind the result. MUTATIONS: say it from the end of the reply alone - red; keep the
    sentence due after it was said - red; say it while another voice is awaited - red."""
    result = _end("A", "t9", "The table is booked.")
    for between in ([_VOICE, _HEARD], [_HEARD, _TIMERS, _VOICE, _HEARD]):
        out = _call_run([_left("A", "t7"), _TASK, result, *between, _VOICE, _HEARD, _TIMERS])
        assert out["state"]["asked"] == ["The table is booked.", "taskDropped"]
        assert out["state"]["played"] == 3 and out["state"]["live"] == 1
    # Said once: the end of a later reading finds nothing due.
    out = _call_run([_left("A", "t7"), _TASK, _HEARD, _VOICE, _HEARD, result, _VOICE, _HEARD,
                     _TIMERS])
    assert out["state"]["asked"] == ["taskDropped", "The table is booked."]


def test_a_reply_without_a_voice_waits_for_what_is_read_out():
    """A reply that got no voice arrives while a result is read out, and its task is dropped
    already: no recorder starts beside the result, and the sentence is said when it ends.
    MUTATIONS: free the loop at that reply - red; say the sentence at once - red."""
    frames = [_end("A", "t9", "The table is booked."), _VOICE, _left("A", "t7"),
              {**_TASK, "audio": None}, _TIMERS]
    out = _call_run(frames)
    assert out["state"]["recorders"] == 0 and out["state"]["asked"] == ["The table is booked."]
    out = _call_run([*frames, _HEARD, _VOICE, _HEARD, _TIMERS])
    assert out["state"]["asked"] == ["The table is booked.", "taskDropped"]
    assert out["state"]["live"] == 1


@pytest.mark.parametrize("due", [True, False])
def test_a_result_without_a_voice_leaves_the_running_reading_alone(due):
    """A result arrives while the reply is read out, and neither attempt to give it a voice
    works: the reply goes on, the sentence about the dropped task waits for its end, and no
    recorder runs beside it. MEASURED BEFORE: the sentence was asked for at once and cut the
    reply off; with none due, a recorder ran beside the reply. MUTATION: free the loop whatever
    is read out - red."""
    begin = [*([_left("A", "t7")] if due else []), _TASK, _end("A", "t9", "The table is booked."),
             _NO_VOICE, _NO_VOICE, _TIMERS]
    out = _call_run(begin)["state"]
    assert out["asked"] == ["The table is booked.", "resultReady"] and out["played"] == 1
    assert out["recorders"] == 0
    out = _call_run([*begin, _HEARD, *([_VOICE, _HEARD] if due else []), _TIMERS])["state"]
    assert out["asked"][2:] == (["taskDropped"] if due else []) and out["live"] == 1


def test_a_result_without_a_voice_after_a_reading_lets_the_call_listen():
    """The reply was read out to its end before the result came: nothing plays any more, so the
    failed voice frees the loop. MUTATION: let a reading never end (`readingRef` stays) - red."""
    out = _call_run([_TASK, _HEARD, _end("A", "t9", "The table is booked."), _NO_VOICE,
                     _NO_VOICE, _TIMERS])["state"]
    assert out["live"] == 1


def test_what_the_mic_heard_before_a_voice_is_thrown_away():
    """A voice arrives while the recorder runs (the greeting, a busy line): the recorder stops
    and its recording is discarded, or the agent would transcribe itself, and it starts again
    after the voice. MUTATIONS: do not stop it in `readOut` - red; stop it without the discard
    flag - red."""
    greeting = {"type": "voice_call_reply", "reply": "Hello.", "audio": "b64", "greeting": True}
    begin = [{**greeting, "audio": None}, _TIMERS]
    assert _call_run(begin)["state"]["live"] == 1
    out = _call_run([*begin, greeting, _TIMERS])["state"]
    assert (out["recorders"], out["live"], out["stops"]) == (1, 0, [True])
    out = _call_run([*begin, greeting, _HEARD, _TIMERS])["state"]
    assert (out["recorders"], out["live"]) == (2, 1)


@pytest.mark.parametrize("attempt", ["the first", "the second"])
@pytest.mark.parametrize("reading", [True, False])
def test_a_voice_that_cannot_be_asked_for_leaves_no_call_deaf(attempt, reading):
    """The socket throws when the call asks for a voice, at the first attempt or at the second:
    the call listens again, at once or, while something is still read out, after its end.
    MUTATIONS: swallow the error of either attempt - red."""
    closed = {"type": "socket", "open": False}
    result = _end("A", "t9", "The table is booked.")
    begin = ([_TASK] if reading else []) + (
        [closed, result] if attempt == "the first" else [result, closed, _NO_VOICE])
    out = _call_run([*begin, _TIMERS])["state"]
    assert (out["recorders"], out["live"]) == ((0, 0) if reading else (1, 1))
    if reading:
        assert _call_run([*begin, _HEARD, _TIMERS])["state"]["live"] == 1
    # Nothing waits for a voice any more: a late one is read to nobody.
    assert _call_run([*begin, _VOICE])["state"]["played"] == (1 if reading else 0)


def test_the_busy_line_goes_on_like_every_other_reading():
    """The spoken busy line takes the place of a reply whose task was dropped: its end says so,
    and then the call listens. MUTATION: let the busy line restart the listen loop on its own -
    red."""
    busy = {"type": "voice_call_error", "error": "busy", "audio": "b64", "text": "One moment."}
    out = _call_run([_left("A", "t7"), _TASK, busy, _HEARD, _VOICE, _HEARD, _TIMERS])["state"]
    assert out["asked"] == ["taskDropped"] and out["played"] == 3 and out["live"] == 1


def test_a_new_call_starts_with_the_loop_free():
    """A call that ended while something was read out leaves no hold for the next one, whose
    listen loop would never start, and no sentence about its task. MUTATIONS: keep the hold -
    red; keep the sentence - red."""
    start = _between(CALL.read_text(encoding="utf-8"), "    // Call start / teardown",
                     "getUserMedia(")
    assert "holdLoopRef.current = false;" in start and "pendingTts.current = null;" in start
    assert "dropDueRef.current = false;" in start and "readingRef.current = false;" in start


def test_a_deleted_chat_keeps_no_running_flag():
    """`dropUnlisted` removes every kept per-chat entry whose chat left the server's list, and
    keeps the open chat's (its list may not name it yet). MUTATION: keep unlisted entries -
    red; drop the open chat's - red."""
    out = _run(LIVE, """(() => {
        const kept = {a: {isGenerating: true}, gone: {isGenerating: true}, open: {loading: true}};
        m.dropUnlisted(kept, [{id: 'a'}, {id: 'b'}], 'open');
        return Object.keys(kept).sort();
    })()""")
    assert out == ["a", "open"]


SANITIZE = ROOT / "web" / "lib" / "sanitize.ts"
_PURIFY = ROOT / "web" / "node_modules" / "dompurify" / "dist" / "purify.min.js"
# Model markup posing as the page's own state: every dialog marker `documentWork` reads, and
# the inline-edit marker. Shown in the SubAgentWindow's paper, unsanitized, each holds a reload.
_POSING = ('<div role="dialog">a</div><div role="alertdialog">b</div>'
           '<span aria-modal="true">c</span><dialog open>d</dialog>'
           '<p data-unsaved="true">e</p><p>keep <b>this</b></p>')


def _transpiled(path: Path) -> str:
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    script = ("const ts = require(process.argv[1]);"
              "const src = require('fs').readFileSync(process.argv[2], 'utf8');"
              "process.stdout.write(ts.transpileModule(src, {fileName: process.argv[2],"
              " compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React,"
              " target: ts.ScriptTarget.ES2019}}).outputText);")
    res = subprocess.run(["node", "-e", script, str(_TS), str(path)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return res.stdout


# One line per skip in `pytest -rs`: Playwright's launch error carries an eight-line banner
# after its first line, printed once for every skipped test.
_INSTALL_HINT = ("run `python -m playwright install chromium` in the venv "
                 "the checks use (see .github/CONTRIBUTING.md)")


def _headless_shells(cache):
    """The headless-shell binaries downloaded under the Playwright browsers directory
    `cache`, newest build first."""
    found = sorted(Path(cache).glob("chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell*"),
                   reverse=True)
    return [shell for shell in found if shell.is_file() and shell.suffix in ("", ".exe")]


# Set to 1, a browser test that finds no Chromium fails instead of skipping. The `own-interface`
# job of ci.yml and scripts/ci_check.sh set it, because a skip there reads as a green nobody earned;
# a plain pytest run keeps the skip (.github/CONTRIBUTING.md, "Browser tests").
REQUIRE_CHROMIUM = "VAF_REQUIRE_CHROMIUM"


def _skip_without_chromium(reason):
    """Skip, or fail where ``REQUIRE_CHROMIUM`` is 1, with the first line of a failed launch's
    error and how to install a browser."""
    first = next((line.strip() for line in str(reason).splitlines() if line.strip()),
                 type(reason).__name__)
    text = f"Playwright Chromium is not available: {first}; {_INSTALL_HINT}"
    if os.environ.get(REQUIRE_CHROMIUM) == "1":
        pytest.fail(f"{text}. {REQUIRE_CHROMIUM}=1 asks for one, {REQUIRE_CHROMIUM}=0 skips "
                    "the browser tests", pytrace=False)
    pytest.skip(text)


def _playwright_api():
    """``playwright.sync_api``; without the package the test has no Chromium either."""
    try:
        import playwright.sync_api as sync_api
    except ImportError as exc:
        _skip_without_chromium(exc)
    return sync_api


def _launch_chromium(pw):
    """Playwright's own Chromium, else the newest headless shell already downloaded under
    PLAYWRIGHT_BROWSERS_PATH (a Playwright upgrade asks for a newer build than the one cached);
    skip when neither starts, with the first line of the error and how to install one."""
    try:
        return pw.chromium.launch(headless=True)
    except Exception as exc:  # no browser downloaded for this Playwright
        reason = exc
    cache = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    for shell in _headless_shells(cache) if cache else []:
        try:
            return pw.chromium.launch(headless=True, executable_path=str(shell))
        except Exception as exc:
            reason = exc
    _skip_without_chromium(reason)


def test_a_missing_chromium_skips_in_one_line_with_the_install_hint(tmp_path, monkeypatch):
    """Without a browser, each skip names the first line of Playwright's error and the one
    install command, never the banner that follows it. No browser is started: the launcher
    is a stand-in that fails the way Playwright does.
    With the switch the same words fail the test, and a missing package counts like a missing
    browser. MUTATION: put the whole error into the reason - red; drop the hint - red; skip
    whatever the switch says, or fail whatever it says - red; `importorskip` in
    `_playwright_api` - red."""
    banner = ("BrowserType.launch: Executable doesn't exist at /x/chrome-headless-shell\n"
              "╔════════════╗\n║ Looks like Playwright was just installed or updated. ║\n"
              "║ Please run the following command to download new browsers: ║\n╚════════════╝")

    class _Chromium:
        def launch(self, **_kwargs):
            raise RuntimeError(banner)

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))   # no headless shell here
    playwright = type("PW", (), {"chromium": _Chromium()})()

    def _outcome(call, *args):
        # Both caught: a skip that left this test would skip it, and a skip is no red.
        try:
            call(*args)
        except (pytest.skip.Exception, pytest.fail.Exception) as raised:
            return type(raised), str(raised)

    monkeypatch.delenv(REQUIRE_CHROMIUM, raising=False)
    kind, reason = _outcome(_launch_chromium, playwright)
    assert kind is pytest.skip.Exception
    for value in ("", "0"):
        monkeypatch.setenv(REQUIRE_CHROMIUM, value)
        assert _outcome(_launch_chromium, playwright) == (kind, reason)
    assert "\n" not in reason and "Looks like" not in reason, reason
    assert reason == ("Playwright Chromium is not available: BrowserType.launch: Executable "
                      "doesn't exist at /x/chrome-headless-shell; " + _INSTALL_HINT)
    assert "install chromium` in the venv the checks use" in _INSTALL_HINT
    monkeypatch.setenv(REQUIRE_CHROMIUM, "1")
    kind, text = _outcome(_launch_chromium, playwright)
    assert kind is pytest.fail.Exception
    assert text.startswith(reason) and "VAF_REQUIRE_CHROMIUM=0 skips" in text
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    kind, text = _outcome(_playwright_api)
    assert kind is pytest.fail.Exception and "playwright" in text
    monkeypatch.setenv(REQUIRE_CHROMIUM, "0")
    assert _outcome(_playwright_api)[0] is pytest.skip.Exception


def test_model_markup_cannot_pose_as_a_dialog_or_an_unsaved_edit():
    """The sanitizer of model HTML in the app's own document (`sanitizeUntrustedHtml`, the
    SubAgentWindow's paper) removes `role`, `aria-modal`, `<dialog>` and every `data-*`
    attribute, keeping the text. Run with the REAL DOMPurify in headless Chromium, and the
    result read by the real `documentWork`: it sees nothing, while the same markup unsanitized
    holds (the control that the probe can see it). Skipped without node, the app's DOMPurify or
    a Playwright Chromium; the config is pinned at the source below for those runners.
    MUTATION: drop `role` from FORBID_ATTR - red; drop `aria-modal` - red; drop the `dialog`
    tag - red; drop `ALLOW_DATA_ATTR: false` - red."""
    src = SANITIZE.read_text(encoding="utf-8")
    fragment = _between(src, "const UNTRUSTED_FRAGMENT: Config = {", "};")
    # Each word under its own key: 'dialog' moved into an allow list must not pass.
    keys = {m.group(1): m.group(2) for m in re.finditer(r"\b([A-Z_]+):\s*(\[[^\]]*\]|[^,\n]+)", fragment)}
    assert "'dialog'" in keys.get("FORBID_TAGS", ""), keys
    assert "'role'" in keys.get("FORBID_ATTR", "") and "'aria-modal'" in keys.get("FORBID_ATTR", ""), keys
    assert keys.get("ALLOW_DATA_ATTR", "").strip() == "false", keys
    for allow in ("ADD_TAGS", "ADD_ATTR", "ALLOWED_TAGS", "ALLOWED_ATTR"):
        assert allow not in keys, keys
    sanitize_js, socket_js = _transpiled(SANITIZE), _transpiled(SOCKET)
    if not _PURIFY.is_file():
        pytest.skip("web/node_modules/dompurify is not installed")
    sync_api = _playwright_api()
    with sync_api.sync_playwright() as pw:
        browser = _launch_chromium(pw)
        try:
            page = browser.new_page()
            page.set_content("<!doctype html><html><body><div id='paper'></div></body></html>")
            page.add_script_tag(path=str(_PURIFY))
            out = page.evaluate("""([sanitizeJs, socketJs, html]) => {
                const load = (js, req) => {
                    const mod = {exports: {}};
                    new Function('module', 'exports', 'require', js)(mod, mod.exports, req);
                    return mod.exports;
                };
                const san = load(sanitizeJs, (name) => name === 'dompurify'
                    ? {__esModule: true, default: window.DOMPurify} : {ownImageSrc: () => null});
                const sock = load(socketJs, () => ({}));
                const paper = document.getElementById('paper');
                const clean = san.sanitizeUntrustedHtml(html);
                paper.innerHTML = clean;
                const work = sock.documentWork(document);
                paper.innerHTML = html;
                const raw = sock.documentWork(document);
                paper.innerHTML = '';
                return {clean, work, raw};
            }""", [sanitize_js, socket_js, _POSING])
        finally:
            browser.close()
    assert (out["raw"]["openDialog"], out["raw"]["markedUnsaved"]) == (True, True)
    assert out["work"] == {"openDialog": False, "focusedFieldText": "", "markedUnsaved": False}
    for gone in ("role=", "aria-modal", "<dialog", "data-"):
        assert gone not in out["clean"], (gone, out["clean"])
    for kept in ("a", "b", "c", "d", "e", "keep <b>this</b>"):
        assert kept in out["clean"], (kept, out["clean"])


def test_the_page_drops_stale_running_flags_and_reads_every_chats_workflow():
    """The page wires the bounded sources: the per-chat reply flags and the unconfirmed artifact
    edit go with their socket (`forgetSocketAnswers`, which the close and the effect cleanup
    run), the artifact edit also with a chat switch, a chat that left `session_list` drops its
    flag, the workflow counted is the page's stored run in any chat (not the open chat's flag),
    and the count of running work is reset with the retry timer and with the socket.
    MUTATION: drop the per-chat clear from forgetSocketAnswers - red; drop the artifact clear on
    a switch - red; drop the prune on session_list - red; read `isWorkflowRunningRef` for the
    hold - red; keep the count across sockets - red."""
    src = _page()
    forget = _between(src, "const forgetSocketAnswers = () => {", "\n    };")
    assert "sessionLoadingStates.current = {};" in forget
    assert "artifactDirtyRef.current = false;" in forget
    onclose = _between(src, "socket.onclose = () => {", "socket.onerror")
    assert "forgetSocketAnswers();" in onclose
    switch = _between(src, "const handleSessionSwitch = (id: string) => {", "// 2b.")
    assert "\n        artifactDirtyRef.current = false;\n" in switch
    listed = _between(src, "else if (data.type === 'session_list') {", "else if (data.type === 'app_room_changed')")
    assert "dropUnlisted(sessionLoadingStates.current, data.sessions as Session[], activeSessionId);" in listed
    work = _between(src, "const unsavedWorkNow = (): UnsavedWork => ({", "});")
    assert "isWorkflowRunningRef.current" not in work
    assert "+ (useWorkflowStore.getState().workflow?.status === 'running' ? 1 : 0)" in work
    cleanup = _between(src, "        return () => {\n            cancelled = true;\n            if (reconnectTimeout)",
                       "forgetSocketAnswers();")
    assert "protocolHoldSinceRef.current = null;" in cleanup
    retry = _between(src, "startProtocolReloadWait(() => {", "});")
    assert "stopProtocolReloadWait();" in retry
    assert "protocolHoldSinceRef.current = null;" in retry


def test_the_document_shows_open_dialogs_fields_and_marked_edits():
    """`documentWork` on a stand-in document: a rendered dialog counts, one that is not rendered
    does not; the focused textarea, text input or contenteditable gives its text, a focused
    checkbox none; `data-unsaved` is seen. MUTATION: count a dialog that is not rendered - red;
    read a checkbox's value as text - red; drop the dialog query - red."""
    out = _run(SOCKET, """(() => {
        const doc = (dialogs, active, marked) => ({
            querySelectorAll: (sel) => sel.includes('data-unsaved') ? marked : dialogs,
            activeElement: active,
        });
        const shown = {getClientRects: () => ({length: 1})};
        const hidden = {getClientRects: () => ({length: 0})};
        return {
            none: m.documentWork(null),
            open: m.documentWork(doc([shown], null, [])).openDialog,
            notRendered: m.documentWork(doc([hidden], null, [])).openDialog,
            area: m.documentWork(doc([], {tagName: 'TEXTAREA', value: 'draft'}, [])).focusedFieldText,
            input: m.documentWork(doc([], {tagName: 'INPUT', type: 'password', value: 'tok'}, [])).focusedFieldText,
            emptyInput: m.documentWork(doc([], {tagName: 'INPUT', type: 'text', value: ''}, [])).focusedFieldText,
            checkbox: m.documentWork(doc([], {tagName: 'INPUT', type: 'checkbox', value: 'on'}, [])).focusedFieldText,
            editable: m.documentWork(doc([], {tagName: 'DIV', isContentEditable: true, textContent: 'note'}, [])).focusedFieldText,
            marked: m.documentWork(doc([], null, [{}])).markedUnsaved,
        };
    })()""")
    assert out["none"] == {"openDialog": False, "focusedFieldText": "", "markedUnsaved": False}
    assert out["open"] is True and out["notRendered"] is False
    assert (out["area"], out["input"], out["emptyInput"], out["checkbox"], out["editable"]) == (
        "draft", "tok", "", "", "note")
    assert out["marked"] is True


# The overlays a person types into, which the generic dialog rule has to see.
_DIALOG_ROOTS = ("components/SettingsModal.tsx", "components/CreateAutomationPopup.tsx",
                 "components/SoulWizard.tsx", "components/settings/SkillsEditor.tsx",
                 "components/settings/McpServerEditor.tsx", "components/settings/CustomToolEditor.tsx",
                 "components/settings/WorkflowCreator.tsx",
                 "components/connections/CalendarSetupWizard.tsx",
                 "components/connections/WhatsAppSetupWizard.tsx",
                 "components/connections/CloudSetupWizard.tsx",
                 "components/connections/DiscordSetupWizard.tsx",
                 "components/connections/GitHubSetupWizard.tsx",
                 "components/connections/TelegramSetupWizard.tsx")
_SHELL = "components/connections/SetupWizardShell.tsx"


def test_a_dictation_holds_from_its_recording_to_its_send_on_every_path():
    """Between the recorder's stop and the send (the WAV conversion, the file read) the audio is
    the page's alone: the count goes up before the first await and down exactly once, in the
    read's `finally` (loadend follows a failed read too), on the WAV path and on the fallback,
    and also when the fallback read cannot even start. MUTATION: count up after the conversion
    - red; drop the `finally` - red; drop the fallback's own count down - red; send the WAV
    path without the shared reader - red."""
    src = _page()
    stop = _between(src, "mediaRecorder.onstop = async () => {", "// Stop all tracks")
    assert stop.index("dictationConvertingRef.current += 1;") < stop.index("await toWav16k(audioBlob)")
    assert "if (converted) return;" in stop
    assert "dictationConvertingRef.current = Math.max(0, dictationConvertingRef.current - 1);" in stop
    read = _between(stop, "const readAndSend = (blob: Blob, format?: 'wav') => {", "reader.readAsDataURL(blob);")
    assert read.index("} finally {") < read.index("conversionDone();")
    assert "readAndSend(wavBlob, 'wav');" in stop
    fallback = _between(stop, "} catch (conversionError) {", "\n                }\n")
    assert "readAndSend(audioBlob);" in fallback
    assert "} catch {\n                        conversionDone();" in fallback
    assert stop.count("new FileReader()") == 1


def test_an_artifact_save_goes_to_the_chat_it_was_made_in():
    """`artifactSaveTarget`, the whole table (pending none / no chat / chat A, open chat none /
    A / B, socket open / closed: 18 cases). A pending save goes to the chat its edit was made
    in, also after a switch, and is sent only when it names a chat and the socket is open; its
    word is "saving" then and "not_saved" otherwise, and it goes into the window exactly when
    the open chat is the edit's chat. Nothing waiting: null. MUTATION: send to the open chat -
    red; "saving" for a closed socket - red; send without a chat - red; the word into another
    chat's window - red."""
    out = _run(LIVE, """(() => {
        const rows = [];
        for (const pending of [null, {chatId: null, file: 'a.py', code: 'x'}, {chatId: 'A', file: 'a.py', code: 'x'}])
            for (const open of [null, 'A', 'B'])
                for (const sock of [true, false])
                    rows.push([pending && pending.chatId, pending !== null, open, sock,
                               m.artifactSaveTarget(pending, open, sock)]);
        return rows;
    })()""")
    assert len(out) == 18
    for chat, waiting, open_chat, sock, got in out:
        if not waiting:
            assert got is None, (chat, open_chat, sock, got)
            continue
        send = chat is not None and sock
        assert got == {"sessionId": chat, "send": send, "state": "saving" if send else "not_saved",
                       "inOpenChat": open_chat == chat}, (chat, open_chat, sock, got)


def test_an_artifact_refusal_marks_the_chat_it_names():
    """`artifactRefusalChat`: an `error` frame answering `artifact_edit` is about the chat it
    names, else (a server that names none) the open chat. MUTATION: always the open chat -
    red."""
    out = _run(LIVE, """[
        m.artifactRefusalChat('A', 'B'), m.artifactRefusalChat('B', 'B'),
        m.artifactRefusalChat(undefined, 'B'), m.artifactRefusalChat('', 'B'),
        m.artifactRefusalChat(7, 'B'), m.artifactRefusalChat('A', null),
        m.artifactRefusalChat(undefined, null),
    ]""")
    assert out == [{"sessionId": "A", "inOpenChat": False}, {"sessionId": "B", "inOpenChat": True},
                   {"sessionId": "B", "inOpenChat": True}, {"sessionId": "B", "inOpenChat": True},
                   {"sessionId": "B", "inOpenChat": True}, {"sessionId": "A", "inOpenChat": False},
                   {"sessionId": None, "inOpenChat": True}]


def test_an_artifact_edit_splits_its_save_from_its_shield():
    """An artifact edit has two parts. Its save (`artifactPendingSaveRef`, with the chat it was
    made in) holds a protocol reload until it is sent or dropped, also across a chat switch, and
    is sent through `artifactSaveTarget` to that chat; an edit in another chat sends it first
    instead of replacing it. Its shield (`artifactDirtyRef`) is the open chat's alone: a switch
    ends it, so the next chat's `artifact_update` and `agent_message_update` are not held back
    and cannot confirm the other chat's edit. A closed socket ends both.
    MUTATION: keep the shield across a switch - red; drop the pending save on a switch - red;
    send to the open chat - red; replace another chat's pending save without sending it - red;
    hold only on the shield - red; keep the pending save on a closed socket - red."""
    src = _page()
    assert "const artifactPendingSaveRef = useRef<PendingArtifactSave | null>(null);" in src
    work = _between(src, "const unsavedWorkNow = (): UnsavedWork => ({", "});")
    assert "artifactUnconfirmed(artifactDirtyRef.current || artifactPendingSaveRef.current !== null," in work
    switch = _between(src, "const handleSessionSwitch = (id: string) => {", "// 2b.")
    assert "\n        artifactDirtyRef.current = false;\n" in switch
    assert "artifactPendingSaveRef" not in switch and "artifactSendTimeoutRef" not in switch
    send = _between(src, "const sendArtifactSave = () => {", "\n    };")
    assert ("const target = artifactSaveTarget(pending, currentSessionIdRef.current,\n"
            "            !!sock && sock.readyState === WebSocket.OPEN);") in send
    assert send.index("artifactPendingSaveRef.current = null;") < send.index("sock.send(")
    assert send.index("markArtifactSave(target);") < send.index("if (!target.send || !sock) return;") \
        < send.index("sock.send(")
    assert "sock.send(JSON.stringify({ type: 'artifact_edit', sessionId: target.sessionId," in send
    assert src.count("type: 'artifact_edit'") == 1
    change = _between(src, "const handleArtifactChange = (nextValue: string) => {", "\n    };")
    assert change.index("if (artifactPendingSaveRef.current && artifactPendingSaveRef.current.chatId !== editedIn) {") \
        < change.index("sendArtifactSave();") \
        < change.index("artifactPendingSaveRef.current = { chatId: editedIn, file: nextFile, code: nextValue };")
    assert "artifactSendTimeoutRef.current = setTimeout(sendArtifactSave, 500);" in change
    forget = _between(src, "const forgetSocketAnswers = () => {", "\n    };")
    for step in ("artifactDirtyRef.current = false;",
                 "if (artifactSendTimeoutRef.current) clearTimeout(artifactSendTimeoutRef.current);",
                 "artifactPendingSaveRef.current = null;"):
        assert step in forget, step
    # The dropped save goes through the same target with the socket gone: its chat says so.
    assert forget.index("const droppedSave = artifactSaveTarget(artifactPendingSaveRef.current, "
                        "currentSessionIdRef.current, false);") \
        < forget.index("artifactPendingSaveRef.current = null;") \
        < forget.index("if (droppedSave) markArtifactSave(droppedSave);")
    shield = src[src.index("const artifactDirtyRef = useRef(false);") - 500:src.index("const artifactDirtyRef = useRef(false);")]
    assert "It is the open\n    // chat's alone, so a chat switch ends it" in shield


def test_the_artifact_word_follows_the_save():
    """The artifact editor's word is a token in the page's state and a catalogue word on the
    screen. A save's word goes into the window when its chat is open and into that chat's kept
    view otherwise (`markArtifactSave`); an `error` frame answering `artifact_edit` turns the
    chat it names (its window when open, else its kept view) from "saving" to "not_saved" and
    touches no other word. MUTATION: leave the kept view untouched for a left chat - red; mark
    "not_saved" on any error frame - red; mark the open chat whatever the frame names - red;
    drop the frame at the session filter - red; let a chat that is not open run on into the
    rest of the branch - red; an English status literal back in page.tsx - red; the window shown
    the token - red."""
    src = _page()
    mark = _between(src, "const markArtifactSave = (target: ArtifactSaveOutcome) => {", "\n    };")
    assert "if (target.inOpenChat) {\n            setSubAgentState(prev => ({ ...prev, artifactStatus: target.state }));" in mark
    assert "} else if (target.sessionId && sessionSubAgentStates.current[target.sessionId]) {" in mark
    assert "sessionSubAgentStates.current[target.sessionId] = { ...kept, artifactStatus: target.state };" in mark
    branch = _between(src, "else if (data.type === 'error') {", "if (code === 'room_rate') {")
    assert "if (answers === 'artifact_edit') {" in branch
    assert "const failed = artifactRefusalChat(data.sessionId, currentSessionIdRef.current);" in branch
    assert ("if (failed.inOpenChat) {\n                            setSubAgentState(prev => prev.artifactStatus === 'saving'\n"
            "                                ? { ...prev, artifactStatus: 'not_saved' } : prev);") in branch
    assert "if (failed.sessionId && kept?.artifactStatus === 'saving') {" in branch
    assert "sessionSubAgentStates.current[failed.sessionId] = { ...kept, artifactStatus: 'not_saved' };" in branch
    # For a chat that is not open nothing else of the branch runs (not the reconnect fallback).
    assert ("artifactStatus: 'not_saved' };\n                            }\n"
            "                            return;\n                        }\n                    }") in branch
    # The frame of a chat that is not open passes the page's session filter to get here.
    gate = _between(src, "const crossSessionAllowed = (", ");")
    assert "(data.type === 'error' && data.command === 'artifact_edit')" in gate
    assert "artifactStatus: ArtifactSaveState;" in src
    assert not re.search(r"artifactStatus: ['\"][A-Z]", src)
    word = _between(src, "const artifactStatusWord = (state: ArtifactSaveState): string => {", "\n    };")
    assert re.findall(r"case '([a-z_]+)': return t[A-Za-z]+\('[A-Za-z]+'\);", word) == [
        "idle", "saving", "synced", "editing", "saved", "not_saved"]
    assert "artifactStatus={artifactStatusWord(subAgentState.artifactStatus)}" in src
    for loc in ("de", "en", "ja", "ko", "th", "tr", "zh"):
        main = json.loads((ROOT / "web" / "messages" / f"{loc}.json").read_text(encoding="utf-8"))["main"]
        for key in ("artifactSynced", "artifactEditing", "artifactSaved", "artifactNotSaved", "modelDownloaded"):
            assert main.get(key), (loc, key)


def test_the_forms_a_person_types_into_say_they_are_dialogs():
    """Settings, the setup wizards, the editors and the automation form carry `role="dialog"`,
    so an open one holds a protocol reload, and each is named by its own visible title
    (`aria-labelledby` pointing at the title's id, found exactly once in the file). Each claims
    `aria-modal="true"` once, beside the title, because useDialogFocus holds focus inside
    (tests/test_dialog_focus_web.py pins the hook). A held draft being edited marks itself
    `data-unsaved`. MUTATION: drop the role from SettingsModal - red; drop a title's id - red;
    drop `aria-modal` from one root - red; drop the marker from HeldSendCard - red."""
    for rel in _DIALOG_ROOTS:
        src = (ROOT / "web" / rel).read_text(encoding="utf-8")
        assert 'role="dialog"' in src, rel
        named = re.findall(r'role="dialog"\s+aria-labelledby="([a-z-]+)"\s+aria-modal="true"', src)
        assert len(named) == 1, rel
        assert src.count('aria-modal') == 1, rel
        assert src.count(f'id="{named[0]}"') == 1, rel
        assert re.search(r'<h[23] id="%s"' % re.escape(named[0]), src), rel
    shell = (ROOT / "web" / _SHELL).read_text(encoding="utf-8")
    assert 'role="dialog" aria-modal="true" aria-label={title}' in shell
    socket = SOCKET.read_text(encoding="utf-8")
    note = _between(socket, "// `role=\"dialog\"` alone is enough here.", "const DIALOG_SELECTOR")
    assert "because web/hooks/useDialogFocus.ts moves focus into each of them and holds it there" \
        in " ".join(line.lstrip("/ ") for line in note.splitlines())
    assert "neither\n// move nor trap focus" not in note
    card = (ROOT / "web" / "components" / "outbox" / "HeldSendCard.tsx").read_text(encoding="utf-8")
    assert "data-unsaved={dirty ? 'true' : undefined}" in card


def test_the_page_checks_the_protocol_first_and_reloads_one_way():
    """The version is decided in the `auth_state` branch before the account, from the
    generated registry, and every reload goes through ONE function (a second copy of the
    reload steps is how one of them would forget the close or the hidden screen). A reload
    for a newer server waits while the page holds unsaved work, read through refs (the
    handler's closure is an older render's), asks again on a timer, and keeps the screen only
    for the page's own account. MUTATION: inline a second copy of the reload steps - red;
    decide the account first - red; reload for the protocol without writing the mark - red;
    reload without asking for unsaved work - red; keep the screen for another account - red."""
    src = _page()
    assert "import { WS_PROTOCOL_VERSION, type ClientFrameType, type WsErrorCode } from '@/lib/wsProtocol';" in src
    onmsg = _between(src, "socket.onmessage = (event) => {", "socket.onclose")
    branch = _between(onmsg, "if (data?.type === 'auth_state') {", "handleFrame(data);")
    assert branch.index("protocolVerdict(data.protocolVersion, WS_PROTOCOL_VERSION, reloadedFor)") \
        < branch.index("connectAccount(firstAccountRef.current, data.accountId,")
    assert onmsg.count("window.location.reload();") == 1
    reload_fn = _between(onmsg, "const reloadPage = (keepScreen = false) => {", "window.location.reload();")
    for step in ("reloadingRef.current = true;", "try { socket.close(); } catch { /* already closed */ }",
                 "if (!keepScreen) {", "document.documentElement.style.visibility = 'hidden';",
                 "forgetWorkflowState();"):
        assert step in reload_fn, step
    assert reload_fn.index("if (!keepScreen) {") < reload_fn.index("document.documentElement.style.visibility")
    protocol = _between(branch, "if (protocol === 'reload') {", "let reloadedOnce = false;")
    ask = _between(protocol, "const reloadForServer = ", "const outcome = reloadForServer();")
    assert ask.index("const hold = protocolReloadHold(unsavedWorkNow(), protocolHoldSinceRef.current, Date.now());") \
        < ask.index("protocolHoldSinceRef.current = hold.runningSince;") \
        < ask.index("if (hold.waits) return 'waits';") \
        < ask.index("if (!markProtocolReload(storage, serverVersion, reloadedFor)) return 'refused';") \
        < ask.index("reloadPage(connectAccount(firstAccountRef.current, accountId) === 'same');")
    assert "if (outcome === 'reloaded') return;" in protocol
    assert "startProtocolReloadWait(() => {" in protocol
    assert "sessionStorage.removeItem(PROTOCOL_RELOAD_KEY)" in protocol
    assert "warnProtocolOnce(data.protocolVersion, WS_PROTOCOL_VERSION);" in protocol
    # The account reload stays immediate, with its cleanup (the default).
    account = _between(branch, "if (verdict === 'reload') {", "return;")
    assert "reloadPage();" in account
    # The unsaved work is read live, never through the state of the closure's render.
    work = _between(src, "const unsavedWorkNow = (): UnsavedWork => ({", "});")
    for source in ("composerText()", "attachedImagesRef.current.length",
                   "insertedSelectionsRef.current.length", "composerDraftsRef.current.size",
                   "sessionEditorStateRef.current", "codeViewerStateRef.current.dirty",
                   "isGeneratingRef.current", "sessionLoadingStates.current",
                   "useWorkflowStore.getState().workflow?.status === 'running'",
                   "isSubAgentRunningRef.current",
                   "voiceCall: useVoiceCallStore.getState().active",
                   "recording: mediaRecorderRef.current?.state === 'recording'",
                   "convertingDictation: dictationConvertingRef.current",
                   "awaitingTranscript: sttViewsRef.current.length",
                   "artifactSaving: artifactUnconfirmed(artifactDirtyRef.current || artifactPendingSaveRef.current !== null,",
                   "pendingSend: pendingSendRef.current !== null",
                   "...documentWork(typeof document === 'undefined' ? null : document)"):
        assert source in work, source
    assert "useEffect(() => { isGeneratingRef.current = isGenerating; }, [isGenerating]);" in src
    assert "useEffect(() => { isSubAgentRunningRef.current = isSubAgentRunning; }, [isSubAgentRunning]);" in src
    assert "useEffect(() => { sessionEditorStateRef.current = sessionEditorState; }, [sessionEditorState]);" in src
    assert "useEffect(() => { codeViewerStateRef.current = codeViewerState; }, [codeViewerState]);" in src


def test_the_waiting_reload_ends_with_its_socket_or_a_server_that_asks_for_none():
    """The retry timer of a waiting protocol reload is cleared when the socket effect is torn
    down (unmount, logout, reconnect) and when a later socket's server asks for no reload
    (the same, an older or no version), not only for the same version.
    MUTATION: drop the stop in the effect cleanup - red; stop only on `same` - red."""
    src = _page()
    onmsg = _between(src, "socket.onmessage = (event) => {", "socket.onclose")
    branch = _between(onmsg, "if (data?.type === 'auth_state') {", "handleFrame(data);")
    stop = _between(branch, "if (protocol !== 'reload' && protocolReloadWaitRef.current !== null) {",
                    "if (protocol === 'same') {")
    assert "stopProtocolReloadWait();" in stop
    cleanup = _between(src, "        return () => {\n            cancelled = true;\n            if (reconnectTimeout)",
                       "forgetSocketAnswers();")
    assert "stopProtocolReloadWait();" in cleanup


def test_the_reload_wait_line_shows_exactly_while_the_timer_runs():
    """One function starts the retry timer and shows the quiet line, one stops the timer and
    hides it; no other code touches either, so no path ends one without the other. The line is
    the catalogue's `main.protocolUpdateWaiting` in a `role="status"` row in the quiet tone,
    above the message box. MUTATION: clear the timer in the effect cleanup without the stop
    function - red; set the state true without starting the timer - red; hide the line outside
    the stop function - red; render it amber - red."""
    src = _page()
    start = _between(src, "const startProtocolReloadWait = (ask: () => void) => {", "\n        };")
    stop = _between(src, "const stopProtocolReloadWait = () => {", "\n        };")
    assert "protocolReloadWaitRef.current = setInterval(ask, PROTOCOL_RELOAD_RETRY_MS);" in start
    assert "setProtocolUpdateWaiting(true);" in start
    assert "if (protocolReloadWaitRef.current !== null) return;" in start
    assert "clearInterval(protocolReloadWaitRef.current);" in stop
    assert "protocolReloadWaitRef.current = null;" in stop
    assert "setProtocolUpdateWaiting(false);" in stop
    # Nowhere else: one assignment of the timer, one clear, one null, one setter each way.
    assert src.count("protocolReloadWaitRef.current = setInterval(") == 1
    assert src.count("clearInterval(protocolReloadWaitRef") == 1
    assert src.count("protocolReloadWaitRef.current = ") == 2       # the start and the stop
    assert src.count("setProtocolUpdateWaiting(true)") == 1
    assert src.count("setProtocolUpdateWaiting(false)") == 1
    assert src.count("setProtocolUpdateWaiting(") == 2
    assert "const [protocolUpdateWaiting, setProtocolUpdateWaiting] = useState(false);" in src
    line = _between(src, "{protocolUpdateWaiting && (", "</ComposerNotice>")
    assert ('<ComposerNotice widthClass={chatWidthClass} tone="quiet" '
            'marker="data-protocol-update-notice">') in line
    assert "{tMain('protocolUpdateWaiting')}" in line
    # In the composer's dock, after the two room notices.
    dock = _between(src, "<div ref={dockRef}>", "{voteDockOpen && (")
    assert dock.index("data-app-room-notice") < dock.index("data-room-rate-notice") \
        < dock.index("data-protocol-update-notice")


# ── the notice row above the message box ────────────────────────────────────────────────────

NOTICE = ROOT / "web" / "components" / "chat" / "ComposerNotice.tsx"
# The class strings of the two room notices as the page wrote them by hand before the row
# became one component: the amber tone must stay exactly this.
_AMBER = ("flex-1 min-w-0 text-xs px-3 py-2 rounded-xl border border-amber-200 bg-amber-50 "
          "text-amber-800 dark:border-[#564529] dark:bg-[#292114] dark:text-amber-300")


def _render_notice(widthClass, tone, marker, text):
    """The real ComposerNotice rendered to HTML by React's server renderer in node, with the
    real `cn` from web/lib/utils.ts."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    script = (
        "const ts = require(process.argv[1]);"
        "const fs = require('fs');"
        "const load = (file, req) => {"
        " const js = ts.transpileModule(fs.readFileSync(file, 'utf8'), {compilerOptions: {"
        "  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019, jsx: ts.JsxEmit.ReactJSX}}).outputText;"
        " const mod = {exports: {}}; new Function('module', 'exports', 'require', js)(mod, mod.exports, req);"
        " return mod.exports; };"
        "const utils = load(process.argv[3], require);"
        "const notice = load(process.argv[2], (n) => n === '@/lib/utils' ? utils : require(n));"
        "const React = require('react'); const server = require('react-dom/server');"
        "const args = JSON.parse(process.argv[4]);"
        "process.stdout.write(server.renderToStaticMarkup(React.createElement(notice.ComposerNotice,"
        " {widthClass: args[0], tone: args[1], marker: args[2]}, args[3])));"
    )
    res = subprocess.run(["node", "-e", script, str(_TS), str(NOTICE), str(ROOT / "web" / "lib" / "utils.ts"),
                          json.dumps([widthClass, tone, marker, text])],
                         capture_output=True, text=True, cwd=str(ROOT / "web"))
    assert res.returncode == 0, res.stderr
    return res.stdout


def test_the_notice_row_renders_the_room_notices_as_before():
    """The row the page wrote twice by hand, now one component: the amber notices render the
    same markup as before, and the quiet tone is the page's neutral grey. MUTATION: change one
    amber class - red; drop `role="status"` - red; drop the spacer - red."""
    html = _render_notice("max-w-4xl mx-auto", "amber", "data-room-rate-notice", "Too many")
    assert html == (
        '<div class="max-w-4xl mx-auto mb-2 flex items-center gap-2">'
        '<div class="w-9 shrink-0" aria-hidden="true"></div>'
        f'<div role="status" data-room-rate-notice="true" class="{_AMBER}">Too many</div></div>')
    quiet = _render_notice("max-w-3xl mx-auto", "quiet", "data-protocol-update-notice", "Newer")
    assert 'role="status" data-protocol-update-notice="true"' in quiet
    assert "border-gray-200 bg-gray-50 text-gray-600" in quiet and "amber" not in quiet


def test_the_page_writes_no_notice_row_by_hand():
    """MUTATION: write the room-rate notice by hand again - red; pass the wrong marker - red."""
    src = _page()
    assert "import { ComposerNotice } from '@/components/chat/ComposerNotice';" in src
    assert ('<ComposerNotice widthClass={chatWidthClass} tone="amber" marker="data-app-room-notice">'
            in src)
    assert ('<ComposerNotice widthClass={chatWidthClass} tone="amber" marker="data-room-rate-notice">'
            in src)
    for hand in ('role="status" data-app-room-notice', 'role="status" data-room-rate-notice',
                 'role="status" data-protocol-update-notice', _AMBER):
        assert hand not in src, hand
    assert _AMBER.split("border ", 1)[1] in NOTICE.read_text(encoding="utf-8")


# ── the handlers the page keeps and the ones it lost ───────────────────────────────────────

_CATALOGUES = sorted((ROOT / "web" / "messages").glob("*.json"))


def test_the_page_handles_no_type_nothing_sends():
    """The contact-reply banner, its state and its frames, the `config` branch and the
    `api_models` alias are gone; the catalogues lost the banner's five keys. MUTATION: restore
    the `config` branch - red; leave `contactReplyTitle` in one catalogue - red."""
    src = _page()
    assert "data.type === 'api_models_list'" in src
    for gone in ("'config'", "'api_models'", "contact_reply_pending", "contact_reply_result",
                 "contact_reply_decision", "pendingContactReplies", "PendingContactReply",
                 "contactReply"):
        assert gone not in src, gone
    assert len(_CATALOGUES) == 7
    for path in _CATALOGUES:
        main = json.loads(path.read_text(encoding="utf-8"))["main"]
        assert not [k for k in main if k.startswith("contactReply")], path.name
        for key in ("protocolUpdateWaiting", "sidebarDocumentsDenied",
                    "sidebarDocumentsUnreadable", "sidebarDocumentsNotOwned"):
            assert isinstance(main.get(key), str) and main[key].strip(), (path.name, key)
            assert "\u2014" not in main[key], (path.name, key)


# The sentence every catalogue showed for every refusal before the reasons were split; it
# names the one cause it is true for and moved unchanged to that reason's key.
_UNREADABLE_SENTENCE = {
    "de": "Die Dokumente konnten nicht mit diesem Chat gespeichert werden, weil die Datei dieses Chats nicht gelesen werden kann. Starte bei Bedarf einen neuen Chat.",
    "en": "The documents could not be saved with this chat because the chat's file cannot be read. Start a new chat if needed.",
    "ja": "このチャットのファイルを読み込めないため、ドキュメントをこのチャットに保存できませんでした。必要に応じて新しいチャットを開始してください。",
    "ko": "이 채팅의 파일을 읽을 수 없어서 문서를 이 채팅에 보관하지 못했어요. 필요하면 새 채팅을 시작해 주세요.",
    "th": "ไม่สามารถเก็บเอกสารไว้กับแชทนี้ได้ เนื่องจากอ่านไฟล์ของแชทนี้ไม่ได้ หากต้องการ ให้เริ่มแชทใหม่",
    "tr": "Bu sohbetin dosyası okunamadığı için belgeler bu sohbette saklanamadı. Gerekirse yeni bir sohbet başlat.",
    "zh": "无法读取此聊天的文件，因此文档未能随此聊天保存。如有需要，请开始新的聊天。",
}


def test_a_refused_document_list_has_a_sentence_per_reason():
    """Three sentences: the gate's names no cause (a file that cannot be read and another
    account's chat answer alike there, or chat ids would become testable), the two others
    name theirs. MUTATIONS: put "file" back into the English gate sentence - red; give the
    not-owned key the gate's text - red; reword the unreadable sentence of one catalogue -
    red."""
    texts = {}
    for path in _CATALOGUES:
        main = json.loads(path.read_text(encoding="utf-8"))["main"]
        texts[path.stem] = [main["sidebarDocumentsDenied"], main["sidebarDocumentsUnreadable"],
                            main["sidebarDocumentsNotOwned"]]
        assert len(set(texts[path.stem])) == 3, path.name
        assert main["sidebarDocumentsUnreadable"] == _UNREADABLE_SENTENCE[path.stem], path.name
    assert sorted(texts) == sorted(_UNREADABLE_SENTENCE)
    denied_en, unreadable_en, not_owned_en = texts["en"]
    assert "file" not in denied_en.lower() and "another account" not in denied_en.lower()
    assert "datei" not in texts["de"][0].lower() and "anderen konto" not in texts["de"][0].lower()
    assert "cannot be read" in unreadable_en and "another account" in not_owned_en
    assert "nicht gelesen" in texts["de"][1] and "anderen Konto" in texts["de"][2]


def test_the_page_reads_answer_codes_through_the_registry_and_says_a_refused_document_list():
    """`stt_error`'s code is compared through the generated `WsErrorCode`, so the build fails
    when `busy` leaves the registry; `sidebar_documents_denied` shows the catalogue's sentence
    in the neutral passing toast. MUTATION: compare `data.code === 'busy'` raw - red; drop the
    `sidebar_documents_denied` branch - red; show it as an error toast - red; show the
    unreadable sentence for `access_denied` - red; map `unreadable` to the gate's sentence -
    red."""
    src = _page()
    stt = _between(src, "else if (data.type === 'stt_error') {", "} else {")
    assert "const sttCode = data.code as WsErrorCode | undefined;" in stt
    assert "if (sttCode === 'busy') {" in stt
    assert "data.code === 'busy'" not in src
    denied = _between(src, "else if (data.type === 'sidebar_documents_denied') {",
                      "\n                else if (")
    assert "const deniedReason = typeof data.reason === 'string' ? data.reason : '';" in denied
    assert ("const deniedMessage = deniedReason === 'unreadable' ? tMain('sidebarDocumentsUnreadable')\n"
            "                            : deniedReason === 'not_owned' ? tMain('sidebarDocumentsNotOwned')\n"
            "                            : tMain('sidebarDocumentsDenied');") in denied
    assert denied.count("tMain(") == 3
    assert ("setDownloadToast({ show: true, message: deniedMessage, success: false, "
            "notice: true });") in denied
    assert "setTimeout(() => setDownloadToast(prev => ({ ...prev, show: false })), 4000);" in denied


def test_a_refused_document_list_ends_its_chats_indexing_banner():
    """Attaching sets the chat's banner to indexing as `set_sidebar_documents` goes out,
    and a refused list is never indexed, so no indexing event would end it: typing and closing
    the viewer stayed blocked until Stop. The refusal ends it for its own chat, also after a
    switch away (the frame passes the session filter), and the toast shows only on screen. One
    function drops the state, for the cancel, Stop and the refusal. MUTATION: drop the
    dropAttachmentIndexing call from the refusal branch - red; leave the frame out of the
    session filter - red; show the toast for another chat - red."""
    src = _page()
    # Only a list that went out sets the banner: nothing would answer the other.
    attach = _between(src, "const sent = sendSidebarDocuments(newList);", "return { ...changedPanel")
    assert "if (sent && currentSessionId) {" in attach
    assert "setAttachmentIndexStatus(prev2 => ({ ...prev2, [currentSessionId]: 'indexing' }));" in attach
    denied = _between(src, "else if (data.type === 'sidebar_documents_denied') {",
                      "\n                else if (")
    assert "const deniedSessionId = typeof data.sessionId === 'string' ? data.sessionId : '';" in denied
    assert "if (deniedSessionId) dropAttachmentIndexing(deniedSessionId);" in denied
    assert denied.index("dropAttachmentIndexing(deniedSessionId)") < denied.index(
        "if (!deniedSessionId || deniedSessionId === activeSessionId) {") < denied.index("setDownloadToast(")
    allowed = _between(src, "const crossSessionAllowed = (", ");")
    assert "data.type === 'sidebar_documents_denied'" in allowed
    drop = _between(src, "const dropAttachmentIndexing = (sid: string) => {", "\n    };")
    assert "setAttachmentIndexStatus(prev => { const next = { ...prev }; delete next[sid]; return next; });" in drop
    assert "setAttachmentIndexCount(prev => { const next = { ...prev }; delete next[sid]; return next; });" in drop
    assert src.count("dropAttachmentIndexing(") == 3          # the cancel, Stop and the refusal
    assert src.count("setAttachmentIndexCount(prev => { const next = { ...prev }; delete next[") == 1
    cancelled = _between(src, "if (data.type === 'attachment_index_cancelled') {", "} else {")
    assert "dropAttachmentIndexing(sid);" in cancelled
    stop = _between(src, "const stopGeneration = () => {", "// Stop scope")
    assert "if (isIndexing) dropAttachmentIndexing(currentSessionId);" in stop


def test_the_shared_toast_is_announced():
    """The passing toast (download results, the busy notices, the refused document list) is
    read out by a polite live region that is always mounted, so the message is announced when
    it appears; the visible toast is unchanged. MUTATION: mount the region only while the toast
    shows - red; drop aria-live - red."""
    src = _page()
    region = _between(src, '<div role="status" aria-live="polite" className="sr-only" data-toast-announcer>',
                      "</div>")
    assert "{downloadToast.show ? downloadToast.message : ''}" in region
    before = src[:src.index("data-toast-announcer")]
    tail = before[before.rindex("\n            {"):]
    assert "downloadToast.show &&" not in tail, "the region must stay mounted"
    assert src.index("data-toast-announcer") < src.index("{downloadToast.show && (")


def test_the_page_decides_before_any_other_frame():
    src = _page()
    onmsg = _between(src, "socket.onmessage = (event) => {", "socket.onclose")
    assert onmsg.index("if (reloadingRef.current) return;") < onmsg.index("handleFrame(data);")
    assert onmsg.index("connectAccount(firstAccountRef.current, data.accountId,") < onmsg.index("handleFrame(data);")
    assert "window.location.reload();" in onmsg
    # Before the reload: the screen is hidden at once, and the tab's stored workflow panel goes
    # (a reload keeps sessionStorage). MUTATION: drop either - red.
    reload_at = onmsg.index("window.location.reload();")
    assert onmsg.index("document.documentElement.style.visibility = 'hidden';") < reload_at
    assert onmsg.index("forgetWorkflowState();") < reload_at
    # The one reload without a baseline is marked, ONLY in that case (a reload for a known
    # other account never writes it); a mark that cannot be written means no such reload.
    # MUTATION: write the mark on every reload - red.
    assert "if (verdict === 'reload' && noBaseline) {" in onmsg
    assert "if (!markMissingBaselineReload(storage)) verdict = 'adopt';" in onmsg
    assert onmsg.count("markMissingBaselineReload(") == 1
    assert "sessionStorage.removeItem(MISSING_BASELINE_RELOAD_KEY)" in onmsg
    assert "{ firstSocket, reloadedForMissingBaseline: reloadedOnce }" in onmsg
    # Only the page load's FIRST socket may set a baseline: the count goes up for every socket,
    # before the flag is read off it. MUTATION: firstSocket = true - red.
    opening = _between(src, "const socket = new WebSocket(wsUrl);", "socket.onopen")
    assert opening.index("socketCountRef.current += 1;") < opening.index(
        "const firstSocket = socketCountRef.current === 1;")
    # The old document sends nothing more once the reload is decided: its socket closes, and its
    # close does not reconnect. MUTATION: drop the close - red; reconnect anyway - red.
    assert onmsg.index("try { socket.close(); } catch { /* already closed */ }") < reload_at
    onclose = _between(src, "socket.onclose = () => {", "socket.onerror")
    assert "if (reloadingRef.current) return;" in onclose
    # The check this replaces is gone: no /api/auth/me on reconnect, no pending state.
    for gone in ("accountCheckRef", "deferredReaskRef", "settle(", "forgetAccountState"):
        assert gone not in src, gone


def test_the_same_words_twice_keep_both_and_the_stored_one_is_not_the_orphan():
    """"go", answered and stored, then "go" again within a second: the server's transcript has
    the first. Only the second is the kept prompt; the first is the server's.
    MUTATION: count by content only (no occurrence) - red."""
    now = 1_000_000
    out = _run(LIVE, f"""(() => {{
        const first = {{role: 'user', content: 'go', timestamp: {now - 1000}}};
        const second = {{role: 'user', content: 'go', timestamp: {now}}};
        const kept = [first, {{role: 'assistant', content: 'ok'}}, second];
        const server = [{{role: 'user', content: 'go'}}, {{role: 'assistant', content: 'ok'}}];
        return [m.keepCachedOrphan(first, server, {now}, kept), m.keepCachedOrphan(second, server, {now}, kept)];
    }})()""")
    assert out == [False, True]


def test_the_dedup_never_merges_two_equal_questions():
    """MUTATION: dedupe user messages by text again - red."""
    merge = _between(_page(), "// Deduplicate: when switching back to a session", "// NOTE: Do NOT sort by timestamp here.")
    assert "if (msg.role === 'user') return true;" in merge


def test_a_finished_workflow_closes_only_its_own_chats_panel():
    """MUTATION: close whatever the store holds - red; never close - red."""
    done = {"workerEvents": False, "finishedWorker": False, "workflowDone": True}
    running = dict(done, workflowDone=False)
    close = lambda plan, store_sid, chat: _run(LIVE, f"m.closesOwnWorkflow({json.dumps(plan)}, {json.dumps(store_sid)}, {json.dumps(chat)})")
    assert close(done, "A", "A") is True
    assert close(done, "B", "A") is False          # another chat's workflow keeps its panel
    assert close(done, None, "A") is False
    assert close(running, "A", "A") is False
    replay = _between(_page(), "if (data.type === 'live_replay') {", "if (data.type === 'new_log')")
    assert "if (closesOwnWorkflow(plan, useWorkflowStore.getState().workflow?.sessionId, data.sessionId)) {" in replay


def test_the_docs_name_the_artifact_answer():
    """The protocol doc says a failed artifact save is answered (not "only logged") and what the
    editor's word does; the UI doc has the dialog focus section and the refusal wording.
    MUTATION: restore the old "only logged" sentence - red; the error frame's field list without
    `sessionId` - red."""
    flow = " ".join((ROOT / "docs" / "web-ui" / "WEBUI_WEBSOCKET_FLOW.md").read_text(encoding="utf-8").split())
    line = _between(flow, "- `artifact_edit` (`{ sessionId?, file, code, source? }`)", "- `get_autosuggest`")
    assert ('"code":"failed","message":"The artifact could not be saved","command":"artifact_edit",'
            '"sessionId":"<the chat>"}') in line
    assert "only logged: no reply" not in line and "save is only logged" not in line
    assert "`refusalText` in `web/lib/wsRefusal.ts`" in flow
    frames = _between(flow, "- **Error frames.**", "A client decides")
    assert "the two answers of `artifact_edit` add `sessionId`" in frames
    error = _between(flow, "- `error` (`{ code, message, command }`", "- `generation_stopped`")
    assert "`sessionId` for the two `artifact_edit` answers" in error
    assert "named by an `artifact_edit` answer into \"Not saved\"" in error
    assert "\"Not saved\" for a save that could not leave" in flow
    ui = (ROOT / "docs" / "web-ui" / "WEB_UI.md").read_text(encoding="utf-8")
    section = _between(ui, "### Dialog focus", "### Confirm Dialog")
    assert "`useDialogFocus(ref, active, { initialFocus?, returnFocus? })`" in section
    assert "**Refusals from the server**" in ui and "**Artifact editor word**" in ui
