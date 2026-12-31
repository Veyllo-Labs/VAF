# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A web interface of one's own against a whole VAF: the test server VAF ships for interface
builders (vaf/harness/ui_try.py, started by tests/_own_ui_world.py), with the real web server, the
real runner and a scripted model.

The first half is a chat page's connection without a page: it sends what a page sends and reads
every frame that comes back against the tables docs/BUILD_YOUR_OWN_UI.md is written from
(`CHAT_FRAME_FIELD_TYPES` and `PAYLOAD_FIELD_TYPES` in vaf/harness/ws_protocol.py). That run is
what ties the tables to the code: no field undeclared, no value of another type, no declared
field that nothing sends.

The second half shows examples/own_web_ui, unchanged, in a headless browser against the same
kind of world. It skips where Playwright's Chromium is missing.
"""
import re
import shutil
import time
from pathlib import Path

import pytest

from _own_ui_world import World
from _value_types import conformance_problems, frame_types, undeclared_keys
from test_ws_protocol import CHAT_PAGE_FRAMES

from vaf.harness.ws_client import ServiceSocket

CLIENT_ID = "11111111-1111-4111-8111-111111111111"
WAIT_S = 60.0


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    with World(tmp_path_factory.mktemp("own-ui-world")) as running:
        yield running


class Client:
    """A chat page's connection: what it receives is kept in `frames`, a replay's events too."""

    def __init__(self, world, username="alice"):
        self.world = world
        self.socket = ServiceSocket.connect(world.sign_in(username), base=world.base)
        self.frames = [self.socket.greeting]
        opened = self.until("live_replay")
        self.chat = next(f for f in opened if f["type"] == "history_update")["sessionId"]

    def until(self, kind, **fields):
        """The frames up to the first one of `kind` that holds `fields`, waited for."""
        seen, deadline = [], time.monotonic() + WAIT_S
        while time.monotonic() < deadline:
            try:
                frame = self.socket.recv(timeout=max(0.1, deadline - time.monotonic()))
            except TimeoutError:
                break
            assert frame is not None, "the connection ended:\n" + self.world.tail()
            self.frames.append(frame)
            seen.append(frame)
            if frame["type"] == "live_replay":
                self.frames += frame["events"]
            if frame["type"] == kind and all(frame.get(k) == v for k, v in fields.items()):
                return seen
        raise AssertionError(f"no {kind} {fields}: {[f['type'] for f in seen]}\n"
                             + self.world.tail())

    def say(self, text):
        self.socket.send("chat", content=text, sessionId=self.chat, client_id=CLIENT_ID)
        queued = self.until("chat_queued")[-1]
        assert queued["client_id"] == CLIENT_ID and queued["sessionId"] == self.chat
        return queued["turnId"]

    def turn(self, text):
        """A whole turn: every frame up to its end."""
        turn = self.say(text)
        return self.until("turn_left_queue", turnId=turn)

    def close(self):
        self.socket.close()


def spoil(world, chat):
    """Make a chat of alice's unreadable: VAF says so from the next load on."""
    asking = Client(world)
    world.spoil(chat, asking.frames[0]["accountId"])
    asking.socket.send("load_session", id=chat)
    assert asking.until("error")[-1]["code"] == "failed"
    asking.close()


@pytest.fixture
def client(world):
    opened = Client(world)
    yield opened
    opened.close()


def _of(frames, kind):
    return [f for f in frames if f["type"] == kind]


def test_a_chat_pages_whole_life_holds_declared_frames_only(world, client):
    """Connect, a message, a tool, a file, a question answered and answered again, a second
    tab while the question is open, a message that waits in line, Stop, a new chat, a reload
    and a refused load, as a page does it. Every frame keeps the tables, and every field they
    declare was met, but the ones named with their reason, whose builders the next test calls.
    MUTATIONS: take `turnId` out of a table; add a key in `emit_tool_update`; send
    `subagentsKept` as text - red."""
    first = client.turn("read it")
    kinds = [(f["type"], f.get("subType")) for f in first]
    before = [f for f in first[:kinds.index(("tool_update", "start"))]
              if f["type"] == "agent_message_update"]
    assert before[-1]["content"].strip() == "<think>Look it up.</think>Let me read it."
    texts = [f for f in _of(first, "agent_message_update") if f["round"] == 2]
    assert texts[-1]["content"].strip() == "Answer to: read it" and texts[-1]["answer"] is True
    assert [f["subType"] for f in _of(first, "tool_update")] == ["start", "end"]
    assert len(_of(first, "message_complete")) == 1
    assert not _of(first, "session_list"), "the page says that no list comes after a turn"
    twice = _of(client.turn("twice"), "tool_update")
    assert [f["subType"] for f in twice] == ["start", "end", "start", "end"]
    assert len({f["toolId"] for f in twice}) == 1, "the anchor of two calls under one id is gone"
    made = _of(client.turn("file"), "file_created")[0]
    assert made["title"] == "tea list.txt"

    asked = client.say("ask me")
    question = client.until("gate_required")[-1]
    second = Client(world)                      # a second tab, a reload: the question comes along
    assert second.until("gate_required")[-1] == question
    answer = {"gate_id": question["gate_id"], "sessionId": client.chat}
    client.socket.send("gate_response", decision="allow_once", **answer)
    assert client.until("gate_decision")[-1]["decision"] == "allow_once"
    assert second.until("gate_decision")[-1]["gate_id"] == question["gate_id"]
    client.until("turn_left_queue", turnId=asked)
    client.socket.send("gate_response", decision="allow_always", **answer)
    assert client.until("gate_expired")[-1]["gate_id"] == question["gate_id"]

    held = client.say("hold on")
    client.until("tool_update", subType="start")        # before the next wait could swallow it
    waiting = client.say("and then this")
    client.until("chat_wait")
    client.socket.send("load_session", id=client.chat)
    loaded = client.until("live_replay")
    history = _of(loaded, "history_update")[0]
    assert history["chatWait"]["position"] >= 1 and history["isActive"] is True
    # What runs and what waits stand at the end, each with its turn, the running one first.
    assert [(m["content"], m["turnId"]) for m in history["messages"][-2:]] == [
        ("hold on", held), ("and then this", waiting)]
    assert {"tool_update"} <= {e["type"] for e in loaded[-1]["events"]}
    client.socket.send("stop_generation", sessionId=client.chat)
    client.until("generation_stopped")
    ended = client.until("message_complete", turnId=held)
    left = _of(client.frames, "turn_left_queue")
    if not [f for f in left if f["turnId"] == waiting]:
        ended += client.until("turn_left_queue", turnId=waiting)
    dropped = [f for f in _of(client.frames, "turn_left_queue") if f["turnId"] == waiting]
    assert [f["dropped"] for f in dropped] == [True]
    assert "stopped" in [f.get("aborted") for f in _of(client.frames, "tool_update")]

    before = client.chat
    client.socket.send("new_session")
    fresh = client.until("history_update")
    assert fresh[-1]["messages"] == [] and fresh[-1]["sessionId"] != before
    assert "live" not in fresh[-1] and _of(fresh, "session_list")
    client.turn("older chat, newest words")
    client.socket.send("get_sessions")
    rows = [r["id"] for r in client.until("session_list")[-1]["sessions"]]
    assert rows[:2] == [before, fresh[-1]["sessionId"]], "sorted by the last change, newest first"
    client.socket.send("load_session", id=before)
    history = client.until("history_update", sessionId=before)[-1]
    # A message that was dropped is the one the list does not name while nothing runs.
    assert history["isActive"] is False and "live" in history
    assert {held} <= {m.get("turnId") for m in history["messages"]}
    assert waiting not in {m.get("turnId") for m in history["messages"]}
    assert {m["toolStatus"] for m in history["messages"] if m["role"] == "tool"} >= {
        "completed", "unknown"}

    bob = Client(world, "bob")
    client.socket.send("load_session", id=bob.chat)
    refused = client.until("error")[-1]
    assert (refused["code"], refused["command"]) == ("access_denied", "load_session")

    frames = client.frames + second.frames + bob.frames
    bob.close(), second.close()
    declared = frame_types()
    known = [f for f in frames if f["type"] in declared]
    assert sorted({p for f in known for p in undeclared_keys(f)}) == []
    assert sorted({p for f in known for p in conformance_problems(f)}) == []
    met = {(f["type"], key) for f in known for key in f}
    never = {(kind, field) for kind in CHAT_PAGE_FRAMES for field in declared[kind]} - met
    assert never == set(NOT_IN_A_PLAIN_CHAT), sorted(never ^ set(NOT_IN_A_PLAIN_CHAT))


# Declared fields the run above does not meet, with the reason.
NOT_IN_A_PLAIN_CHAT = {
    ("agent_message_append", "content"): "a message of its own: a reminder, an automation",
    ("agent_message_append", "kind"): "the same",
    ("agent_message_append", "role"): "the same",
    ("agent_message_append", "turnId"): "the same",
    ("clear_last_assistant", "round"): "an empty reply the agent takes back before it retries",
    ("file_created", "purpose"): "a screenshot the agent took to check its own work",
    ("gate_required", "command_categories"): "a shell command only",
    ("error", "client_id"): "a room write that was refused",
}


def test_the_builders_of_the_other_fields_keep_the_tables(monkeypatch, tmp_path):
    """The frames a plain chat does not bring, from the code that builds them. MUTATION: rename
    `kind` in `emit_agent_message_append` - red."""
    import vaf
    from vaf.core import agent_events
    from vaf.harness import web_interface
    from vaf.harness.web_interface import WebInterfaceManager
    from vaf.harness.ws_protocol import error_frame
    manager = object.__new__(WebInterfaceManager)
    sent = [error_frame("room_rate", "Too many.", client_id=CLIENT_ID, command="room_say")]
    manager._push_session_update = lambda _sid, frame: sent.append(frame)
    manager.emit_agent_message_append("Time for tea.", session_id="web-1", kind="timer")
    manager.emit_clear_last_assistant("web-1", round=1)
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"x")

    def _hear(event):
        if event.type == "file_created":
            sent.append({"type": event.type, **event.data})

    monkeypatch.setattr(agent_events, "_keep_record", lambda *_a, **_k: None)
    monkeypatch.setattr(web_interface, "post", lambda *_a, **_k: None)      # no server here
    vaf.add_event_listener(_hear)
    try:
        vaf.announce_file("web-1", str(shot), purpose="check")
    finally:
        vaf.remove_event_listener(_hear)
    for frame in sent:
        assert undeclared_keys(frame) == [] and conformance_problems(frame) == [], frame
    met = {(frame["type"], key) for frame in sent for key in frame}
    assert set(NOT_IN_A_PLAIN_CHAT) - met == {("gate_required", "command_categories")}



# ── the example in a browser ──────────────────────────────────────────────────────────

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "own_web_ui"
# VAF's own sign-in page is a build this run does not have, so the folder brings a small one: the
# same requests, and the same way back to `/`. The real one beside a folder without any is in
# tests/test_ui_bundle.py.
LOGIN = """<!DOCTYPE html><title>Sign in</title><form><input id="name"><input id="password">
<button>Sign in</button></form><script>
document.querySelector("form").onsubmit = async (event) => {
  event.preventDefault();
  const value = (id) => document.getElementById(id).value;
  const answer = await fetch("/api/auth/login", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({username: value("name"), password: value("password")})});
  if (answer.ok) location.replace("/");
};
</script>"""


def _smallest_page() -> str:
    """The page the example's README prints, as it is printed."""
    text = (EXAMPLE / "README.md").read_text(encoding="utf-8")
    (page,) = re.findall(r"```html\n(.*?)```", text, re.DOTALL)
    return page


@pytest.fixture(scope="module")
def shown_world(tmp_path_factory):
    base = tmp_path_factory.mktemp("own-ui-shown")
    folder = base / "interface"
    shutil.copytree(EXAMPLE, folder)
    (folder / "login.html").write_text(LOGIN, encoding="utf-8")
    (folder / "smallest.html").write_text(_smallest_page(), encoding="utf-8")
    with World(base, folder) as running:
        yield running


@pytest.fixture(scope="module")
def chromium():
    from test_live_view_web import _launch_chromium, _playwright_api
    with _playwright_api().sync_playwright() as pw:
        browser = _launch_chromium(pw)
        yield browser
        browser.close()


class Page:
    """The example in a tab of its own, signed in; a script error or a console error fails."""

    def __init__(self, chromium, world, **options):
        self.world, self.errors = world, []
        self.context = chromium.new_context(**options)
        self.tab = self.context.new_page()
        self.tab.set_default_timeout(WAIT_S * 1000)
        self.tab.on("pageerror", lambda error: self.errors.append(str(error)))
        self.tab.goto(world.base + "/")
        assert self.tab.url.endswith("/login"), "a page without a sign-in was shown"
        self.tab.fill("#name", "alice")
        self.tab.fill("#password", world.users["alice"])
        self.tab.click("button")
        self.status("Ready")

    def status(self, words):
        """Wait for the status line. "Ready" is also said as the news that an answer came."""
        self.tab.wait_for_function(
            "words => words.includes(document.getElementById('status')?.textContent)",
            arg=[words, "The answer is there"] if words == "Ready" else [words])

    def say(self, text):
        self.tab.fill("#text", text)
        self.tab.keyboard.press("Enter")

    def ask(self, text):
        self.say(text)
        self.tab.wait_for_function(
            "text => [...document.querySelectorAll('.entry.agent .words')].some(e => e.textContent === text)",
            arg=f"Answer to: {text}")
        self.status("Ready")

    def texts(self, selector):
        return [text.strip() for text in self.tab.locator(selector).all_text_contents()]

    def cards(self):
        """(tool, state, input, output) of every card on screen."""
        return self.tab.evaluate(
            "() => [...document.querySelectorAll('.card')].map(c => [c.querySelector('code').textContent,"
            " c.dataset.state, c.querySelector('.input').textContent, c.querySelector('.output').textContent])")

    def new_chat_on_a_phone(self):
        assert not self.tab.locator("#side").is_visible()
        self.tab.click("#menu")
        self.new_chat()
        assert not self.tab.locator("#side").is_visible()

    def new_chat(self):
        before = self.tab.locator("#chats button").count()
        self.tab.click("#new")
        self.tab.wait_for_function(
            "n => document.querySelectorAll('#chats button').length > n", arg=before)
        self.tab.locator("#log .note").first.wait_for()
        self.status("Ready")


@pytest.fixture
def page(chromium, shown_world):
    opened = Page(chromium, shown_world)
    opened.new_chat()
    yield opened
    opened.context.close()
    assert opened.errors == []


def test_the_example_streams_shows_tools_and_keeps_them_over_a_reload(page):
    """A message and its answer once each, the reasoning folded away, a card per tool call also
    when two calls share an id, a link to a file that opens, and the same view after a reload.
    MUTATIONS: append text in `agent_message_update`; find a card by its id for good - red."""
    page.ask("hello there")
    page.ask("read it")
    page.ask("twice")
    page.ask("file")
    assert page.texts(".entry.you .words") == ["hello there", "read it", "twice", "file"]
    answers = ["Answer to: hello there", "Let me read it.", "Answer to: read it",
               "Answer to: twice", "Answer to: file"]
    assert page.texts(".entry.agent .body > .words") == answers
    assert page.texts(".entry.agent details .words") == ["Look it up."]
    cards = [["read_note", "done", '{"title": "Tea"}', "The note Tea: buy tea"],
             ["read_note", "done", '{"title": "One"}', "The note One: buy tea"],
             ["read_note", "done", '{"title": "Two"}', "The note Two: buy tea"],
             ["make_file", "done", "{}", "made"]]
    assert page.cards() == cards
    # The same turn told once more without a round, as some lanes end: the last block, no new one.
    page.tab.evaluate("""() => receive({type: 'agent_message_update', role: 'assistant',
        sessionId: current, turnId: lastTurn, content: 'Answer to: file'})""")
    assert page.texts(".entry.agent .body > .words") == answers
    link = page.tab.locator(".file a")
    assert link.text_content() == "tea list.txt" and "tea%20list.txt" in link.get_attribute("href")
    page.tab.reload()
    page.status("Ready")
    assert page.texts(".entry.you .words") == ["hello there", "read it", "twice", "file"]
    assert page.texts(".entry.agent .body > .words") == answers
    # The store keeps one result per call id, so of the two calls that shared one the first is left.
    del cards[2]
    assert [[c[0], c[1], c[3]] for c in page.cards()] == [[c[0], c[1], c[3]] for c in cards]
    assert page.texts(".file a") == ["tea list.txt"]


def test_the_example_asks_before_a_tool_runs(page):
    """The question is text, never markup; it is there again after a reload, one answer closes
    it, and "No" does not run the tool. MUTATIONS: no `gate_required`; send `decision` without
    `gate_id`; write the preview with innerHTML - red."""
    page.say("ask me")
    page.tab.locator("#gate").wait_for()
    page.status("The agent waits for your answer")
    assert page.tab.text_content("#gate-title") == "May the agent use send_note?"
    # What the agent says before it asks is there in full, above the card of the tool.
    assert page.texts(".entry.agent .words")[-1] == "I will send it."
    # The question has the focus, none of its answers: a hurried Enter decides nothing.
    assert page.tab.evaluate("document.activeElement.id") == "gate"
    page.tab.keyboard.press("Enter")
    assert page.tab.text_content("#gate-args") == '{"text": "<b>hello</b>"}'
    assert page.texts("#gate-buttons button") == ["Only this time", "In this chat", "Always", "No"]
    page.tab.reload()
    page.tab.locator("#gate").wait_for()
    page.tab.get_by_role("button", name="Only this time").click()
    page.status("Ready")
    assert not page.tab.locator("#gate").is_visible()
    assert page.tab.evaluate("document.activeElement.id") == "text"
    assert page.cards()[-1] == ["send_note", "done", '{"text": "<b>hello</b>"}', "sent: <b>hello</b>"]
    page.say("ask again")
    page.tab.locator("#gate").wait_for()
    page.tab.get_by_role("button", name="No", exact=True).click()
    page.status("Ready")
    assert page.cards()[-1][:2] == ["send_note", "refused"]
    page.tab.reload()
    page.status("Ready")
    assert page.cards()[-1][:2] == ["send_note", "refused"]


def test_the_example_stops_and_says_what_is_unknown(page):
    """Stop is heard, the turn ends with its own message, and the abandoned tool is neither done
    nor failed. MUTATION: take `generation_stopped` for the end - red."""
    page.say("hold on")
    page.tab.locator(".card[data-state=running]").wait_for()
    page.status("The agent is working")
    assert not page.tab.locator("#stop").is_disabled()
    page.tab.evaluate(
        "() => { window.stops = []; new MutationObserver(() => window.stops.push("
        "document.getElementById('status').textContent + '|' + document.querySelector('.card').dataset.state))"
        ".observe(document.getElementById('status'), {childList: true}); }")
    page.tab.click("#stop")
    page.status("Ready")
    assert page.tab.evaluate("window.stops") == ["Stopping|running", "Ready|outcome unknown"]
    assert not page.tab.locator("#stop").is_visible()
    page.ask("and now")


def test_the_example_comes_back_to_its_own_chat(page):
    """After a lost connection the page connects by itself and stays on the chat it showed,
    though the server opens the newest one, and shows what was said there meanwhile. A turn that
    ends in another chat marks that chat. MUTATIONS: follow `autoLoad`; do not load the chat
    again; no mark at `message_complete` - red."""
    page.ask("first chat")
    title_row = "#chats button[aria-current]"
    page.new_chat()
    assert page.texts(".entry") == []
    page.ask("second chat")
    page.tab.locator("#chats button").nth(1).click()
    page.tab.locator(".entry.you", has_text="first chat").wait_for()
    page.status("Ready")
    assert page.tab.locator(title_row).count() == 1
    page.tab.evaluate("() => { window.same = true; }")
    page.tab.route("**/api/auth/me", lambda route: route.abort())
    page.world.drop()
    page.tab.locator("#banner").wait_for()
    page.status("Not connected")
    other = Client(page.world)                      # the same account, in another window
    rows = other.socket.send("get_sessions") or other.until("session_list")[-1]["sessions"]
    second = other.chat                             # the newest: the server's pick
    other.chat = rows[1]["id"]
    other.turn("said meanwhile")
    other.chat = second
    other.turn("and here")                          # the server's pick is the other chat again
    page.tab.unroute("**/api/auth/me")
    page.tab.get_by_role("button", name="Try now").click()
    page.tab.locator(".entry.you", has_text="said meanwhile").wait_for()
    page.status("Ready")
    assert page.tab.evaluate("window.same") is True, "the page was loaded again"
    assert not page.tab.locator("#banner").is_visible()
    page.ask("still here")
    assert page.texts(".entry.you .words") == ["first chat", "said meanwhile", "still here"]
    other.turn("and here again")
    other.close()
    page.tab.locator("#chats button", has_text="(new)").wait_for()
    assert page.tab.locator("#chats button[aria-current]", has_text="(new)").count() == 0


FRAME = """(frame) => receive({sessionId: current, timestamp: '2026-01-05T10:00:01.123456', ...frame})"""


def test_the_example_offers_a_lasting_permission_only_when_vaf_does(page):
    """`offer_standing` true: four answers; false or missing: this time, or no. MUTATION: offer
    them unless it is false - red."""
    for value, answers in ((True, 4), (False, 2), (None, 2)):
        question = {"type": "gate_required", "gate_id": f"g{answers}{value}", "tool": "send_note"}
        page.tab.evaluate(FRAME, question if value is None else {**question, "offer_standing": value})
        shown = page.texts("#gate-buttons button")
        assert len(shown) == answers and shown[0] == "Only this time" and shown[-1] == "No"


def test_the_example_tells_a_repeated_message_from_a_repeated_id(page):
    """What came live comes once more in the replay of a load, and the other way round, and is
    one card and one file; two calls that share an id AND a timestamp are two cards, because both
    came live. MUTATIONS: no check; one set for both ways - red."""
    call = {"type": "tool_update", "toolId": "k1", "turnId": "t1", "name": "read_note"}
    start, end = {**call, "subType": "start", "data": "{}"}, {**call, "subType": "end", "data": "tea"}
    made = {"type": "file_created", "turnId": "t1", "filePath": "/x/a.txt", "title": "a.txt"}
    for frame in (start, end, start, end, made):
        page.tab.evaluate(FRAME, frame)
    assert [card[1] for card in page.cards()] == ["done", "done"]
    stamp = {"timestamp": "2026-01-05T10:00:01.123456"}
    page.tab.evaluate(FRAME, {"type": "live_replay", "events": [
        {**start, **stamp}, {**end, **stamp}, made,
        {**start, "toolId": "k2", **stamp}]})
    assert [card[1] for card in page.cards()] == ["done", "done", "running"]
    page.tab.evaluate(FRAME, {**start, "toolId": "k2"})             # the live copy, a moment late
    assert len(page.cards()) == 3 and page.texts(".file a") == ["a.txt"]


def test_the_example_ends_a_turn_that_only_leaves_the_line(page):
    """A turn whose worker died has no `message_complete`: `turn_left_queue` ends it, and the
    tool that never told its end is unknown. MUTATIONS: end it only when `dropped`; leave the
    card - red."""
    page.tab.evaluate(FRAME, {"type": "tool_update", "toolId": "k1", "turnId": "t1",
                              "name": "read_note", "subType": "start", "data": "{}"})
    page.status("The agent is working")
    page.tab.evaluate(FRAME, {"type": "turn_left_queue", "turnId": "t1", "dropped": False})
    page.status("Ready")
    assert page.cards()[0][1] == "outcome unknown" and not page.tab.locator("#stop").is_visible()


def test_the_example_keeps_two_words_of_vafs_own_apart(page):
    """Text without a turn is VAF speaking by itself, about a helper's result; the next one is a
    message of its own. MUTATION: one block for all of them - red."""
    for text in ("First helper", "Second helper"):
        for part in (text[:5], text):
            page.tab.evaluate(FRAME, {"type": "agent_message_update", "role": "assistant",
                                      "turnId": None, "content": part})
        for _ in range(2):                          # a second end adds nothing
            page.tab.evaluate(FRAME, {"type": "message_complete", "turnId": None, "content": text})
    assert page.texts(".entry.agent .words") == ["First helper", "Second helper"]


def test_the_example_loses_no_text_of_the_person(page):
    """A message VAF refused, and one that went out as the connection broke, are back in the box
    before what the person writes meanwhile, several in the order they were written. MUTATIONS:
    put only the message there; put nothing back; put each one at the top - red."""
    page.tab.evaluate("() => { WebSocket.prototype.send = () => {}; }")
    page.say("not taken")
    page.tab.fill("#text", "my draft")
    page.tab.evaluate(FRAME, {"type": "error", "command": "chat", "code": "failed",
                              "message": "It did not work."})
    assert page.tab.input_value("#text") == "not taken\nmy draft"
    assert page.texts(".entry.you") == []
    page.tab.fill("#text", "")
    page.say("one")
    page.say("two")
    page.tab.fill("#text", "three")
    for _ in range(2):                              # refused one after the other: their order stays
        page.tab.evaluate(FRAME, {"type": "error", "command": "chat", "code": "failed",
                                  "message": "It did not work."})
    assert page.tab.input_value("#text") == "one\ntwo\nthree"
    page.tab.fill("#text", "")
    page.say("on its way")
    page.tab.fill("#text", "next draft")
    page.world.drop()
    page.tab.locator(".note", has_text="back in the text box").wait_for()
    assert page.tab.input_value("#text") == "on its way\nnext draft"


def test_the_example_gives_back_a_message_that_was_dropped_elsewhere(page):
    """A message waits in line, the person looks at another chat, and a Stop in another window
    drops it: opening the chat again says so and puts the text back; a message that ran stays
    where it is. MUTATIONS: forget what was accepted; ask only for the chat on screen - red."""
    page.say("hold on")
    page.tab.locator(".card[data-state=running]").wait_for()
    page.say("this one waits")
    page.tab.wait_for_function("() => accepted.size === 2")
    title = page.tab.evaluate("current")
    page.new_chat()
    other = Client(page.world)
    other.socket.send("stop_generation", sessionId=title)
    other.until("generation_stopped")
    other.close()
    page.tab.wait_for_function("() => accepted.size === 1")         # the one that ran has ended
    page.tab.evaluate("(id) => open(id)", title)
    page.tab.locator(".note", has_text="never ran").wait_for()
    assert page.tab.input_value("#text") == "this one waits"
    assert page.texts(".entry.you .words") == ["hold on"]


def test_the_example_asks_again_about_a_message_when_the_running_turn_ends(page):
    """The chat was loaded in the moment between the answer and the end of its turn: it still says
    `isActive`, and nothing about the message that is gone. The end of that turn asks once more; a
    message that waits on screen asks for nothing. MUTATIONS: leave the second look out; look also
    for what is on screen - red."""
    page.tab.evaluate("""() => { window.left = 0; const real = on.turn_left_queue;
        on.turn_left_queue = (frame) => { left += 1; real(frame); }; }""")
    page.ask("the one that ran")
    # The answer is there before its turn leaves the line, and that end would be the one below.
    page.tab.wait_for_function("() => left === 1")
    page.tab.evaluate("""() => { window.loads = 0; const real = WebSocket.prototype.send;
        WebSocket.prototype.send = function (text) {
          if (JSON.parse(text).type === 'load_session') loads += 1; real.call(this, text); };
        accepted.set('waits', {chat: current, text: 'still in line'});
        say('you', 'still in line').dataset.turn = 'waits';
        receive({type: 'turn_left_queue', sessionId: current, turnId: 'other', dropped: false}); }""")
    assert page.tab.evaluate("loads") == 0
    page.tab.evaluate("""() => { accepted.clear(); accepted.set('gone', {chat: current, text: 'dropped meanwhile'});
        waitFor(current); receive({type: 'history_update', sessionId: current, isActive: true, live: true,
          messages: [{role: 'user', content: 'the one that ran', turnId: 'ran'}]}); }""")
    assert page.tab.evaluate("accepted.size") == 1 and page.tab.input_value("#text") == ""
    page.tab.evaluate("""() => receive({type: 'turn_left_queue', sessionId: current, turnId: 'ran',
                                        dropped: false})""")
    page.tab.locator(".note", has_text="never ran").wait_for()
    assert page.tab.input_value("#text") == "dropped meanwhile"


def test_the_example_draws_the_open_chat_again_when_vaf_changed_it(page):
    """A `history_update` without `live` for the chat on screen, with no replay behind it, is
    drawn at once; one for the chat on screen does not end the wait for another chat. MUTATIONS:
    want `live`; take the chat on screen before the one asked for - red."""
    page.ask("first words")
    page.tab.evaluate(FRAME, {"type": "history_update", "isActive": False, "messages": [
        {"role": "user", "content": "[redacted]"}]})
    assert page.texts(".entry .words") == ["[redacted]"]
    page.tab.evaluate("""() => { waitFor('elsewhere'); receive({type: 'history_update',
        sessionId: current, isActive: false, live: false, messages: []}); }""")
    assert page.texts(".entry .words") == ["[redacted]"]
    assert page.tab.evaluate("asked") == "elsewhere"
    page.tab.evaluate("() => forgetAsked()")


def test_the_example_keeps_its_small_promises(page):
    """One line each: a connection that is not signed in is closed, the chat list is asked for
    after a turn, a network that is back is tried at once, the offline line interrupts nobody,
    and the skip link leads to the text box, or to the question while one hides it on a low
    screen. MUTATIONS: leave one of the lines out - red."""
    page.tab.evaluate("""() => { window.sent = []; const real = WebSocket.prototype.send;
        WebSocket.prototype.send = function (text) { sent.push(JSON.parse(text).type); real.call(this, text); }; }""")
    page.ask("hello")
    assert page.tab.evaluate("sent") == ["chat", "get_sessions"]
    page.tab.focus("#skip")
    page.tab.keyboard.press("Enter")
    assert page.tab.evaluate("document.activeElement.id") == "text"
    page.tab.set_viewport_size({"width": 640, "height": 360})
    page.tab.evaluate(FRAME, {"type": "gate_required", "gate_id": "g1", "tool": "send_note"})
    page.tab.focus("#skip")
    page.tab.keyboard.press("Enter")
    assert page.tab.evaluate("document.activeElement.id") == "gate"
    page.tab.evaluate(FRAME, {"type": "gate_decision", "gate_id": "g1"})
    page.tab.route("**/api/auth/me", lambda route: route.abort())
    page.tab.evaluate("() => receive({type: 'auth_state', authenticated: false,"
                      " protocolVersion: 2, accountId: account})")
    page.status("Not connected")
    assert page.tab.get_attribute("#banner", "role") == "status"
    page.tab.evaluate("() => clearTimeout(retryTimer)")
    page.tab.unroute("**/api/auth/me")
    page.tab.evaluate("() => { clearTimeout(retryTimer); dispatchEvent(new Event('online')); }")
    page.status("Ready")


def test_the_example_opens_the_new_chat_although_another_one_loads(page):
    """New chat, pressed while another chat is still on its way: that chat's answer does not take
    its place. MUTATION: take any answer for the new chat - red."""
    page.ask("in the first")
    page.new_chat()
    page.ask("in the second")
    page.tab.evaluate("""() => { const other = chats.find((row) => row.id !== current);
                                 open(other.id); document.getElementById('new').click(); }""")
    page.tab.locator("#log .first").wait_for()
    page.status("Ready")
    assert page.texts(".entry") == []
    page.ask("in the third")


@pytest.mark.parametrize("why", ["gone", "unreadable"])
def test_the_example_says_at_once_that_a_chat_cannot_be_opened(page, why):
    """Its file gone, or one no history can be built from: the page says so well
    under its own 15 seconds, although it was written before VAF answered every load. MEASURED
    BEFORE: nothing came for an unreadable one. MUTATION: name the chat in the refusal
    (`sessionId`), which this page takes for another chat's message - red."""
    page.ask("words to lose")
    lost = page.tab.evaluate("current")
    page.new_chat()
    if why == "gone":
        page.world.chat_file(lost).unlink()
        said = "Access denied"
    else:
        spoil(page.world, lost)
        said = "VAF cannot read it"
    page.tab.evaluate("id => open(id)", lost)
    page.tab.locator(".note", has_text="could not be opened").wait_for(timeout=10_000)
    assert said in page.texts(".note")[-1]
    page.tab.click("#new")                      # and the page goes on
    page.tab.locator("#log .first").wait_for()
    page.status("Ready")
    page.ask("still here")


def test_the_example_gives_back_a_message_for_a_chat_that_became_unreadable(page):
    """The chat is on screen and its file breaks: the message is refused with an `error` the page
    has known from the start, and the words are back in the box. MEASURED BEFORE: the message was
    taken and answered with the inner text of an exception. MUTATION: take the message - red."""
    page.ask("while it still works")
    spoil(page.world, page.tab.evaluate("current"))
    page.say("words to keep")
    page.tab.locator(".note", has_text="VAF refused").wait_for(timeout=10_000)
    assert "VAF cannot read it" in page.texts(".note")[-1]
    assert page.tab.input_value("#text") == "words to keep"
    assert "words to keep" not in page.texts(".entry .words")
    page.tab.fill("#text", "")
    page.new_chat()


def test_the_example_says_when_the_sign_out_failed(page):
    """MUTATION: go to the sign-in page whatever the answer is - red."""
    page.tab.route("**/api/auth/logout", lambda route: route.fulfill(status=503, body="{}"))
    page.tab.click("#signout")
    page.tab.locator(".note", has_text="still signed in").wait_for()
    assert not page.tab.url.endswith("/login")


@pytest.mark.parametrize("width,height", [(740, 360), (640, 360), (320, 568)])
def test_the_example_can_be_answered_on_a_low_screen(chromium, shown_world, width, height):
    """A phone on its side, a page zoomed to 200 %, a small phone: every answer is in view and
    can be pressed, also with long arguments, and the message box is back afterwards.
    MUTATIONS: let the answers scroll away; keep the message box - red."""
    page = Page(chromium, shown_world, viewport={"width": width, "height": height})
    try:
        page.new_chat_on_a_phone() if width <= 700 else page.new_chat()
        page.say("ask me")
        page.tab.locator("#gate").wait_for()
        page.tab.evaluate("() => { document.getElementById('gate-args').textContent = 'x '.repeat(400); }")
        hidden = page.tab.evaluate("""() => [...document.querySelectorAll('#gate-buttons button')]
            .filter((button) => { const box = button.getBoundingClientRect();
                const x = box.left + box.width / 2, y = box.top + box.height / 2;
                return ![[box.left + 2, y], [box.right - 2, y], [x, box.top + 2], [x, box.bottom - 2]].every(
                    ([x, y]) => button.contains(document.elementFromPoint(x, y))); })
            .map((button) => button.textContent)""")
        assert hidden == []
        # What is being asked is in view too: at least a line of the arguments above the answers.
        seen = page.tab.evaluate("""() => document.getElementById('gate-buttons').getBoundingClientRect().top
            - document.getElementById('gate-args').getBoundingClientRect().top""")
        assert seen >= 30, seen
        shown = page.tab.locator("#gate-title").bounding_box()
        assert shown["y"] >= page.tab.locator("header").bounding_box()["height"]
        assert not page.tab.locator("#text").is_visible()
        page.tab.get_by_role("button", name="No", exact=True).click()
        page.status("Ready")
        assert page.tab.locator("#text").is_visible() and page.errors == []
    finally:
        page.context.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_example_fits_a_phone_in_both_colour_schemes(chromium, shown_world, scheme):
    """360 px wide: nothing scrolls sideways with a long word, a tool card and a question open,
    the chat list opens and closes, and the text keeps a contrast of 4.5 on its ground.
    MUTATIONS: drop `overflow-wrap` from the words; one palette for both schemes - red."""
    page = Page(chromium, shown_world, viewport={"width": 360, "height": 740}, color_scheme=scheme)
    try:
        page.new_chat_on_a_phone()
        page.say("ask " + "x" * 200)
        page.tab.locator("#gate").wait_for()
        page.tab.locator(".card summary").first.click()
        wide = page.tab.evaluate(
            "() => [...document.querySelectorAll('body, #log, #gate, .entry, .card')]"
            ".filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.id || e.className || e.tagName)")
        assert wide == [] and page.tab.evaluate("document.documentElement.scrollWidth") == 360
        for box in page.tab.locator("#gate-buttons button").all():
            assert box.bounding_box()["height"] >= 44
        page.tab.get_by_role("button", name="No", exact=True).click()
        page.status("Ready")
        for selector in (".entry.you .words", ".entry.agent .words", ".quiet", "#status",
                         ".state", "#send", ".card pre"):
            assert _contrast(page.tab, selector) >= 4.5, (scheme, selector)
        for selector in ("#text", "#menu"):                     # the edge of a box, on both sides
            for ground in (selector, "body", "header"):
                assert _contrast(page.tab, selector, "borderTopColor", ground) >= 3, (
                    scheme, selector, ground)
        # The open list covers the chat, so Tab does not wander behind it.
        page.tab.click("#menu")
        assert page.tab.evaluate("document.querySelector('main').inert") is True
        page.tab.keyboard.press("Escape")
        assert page.tab.evaluate("document.querySelector('main').inert") is False
        ground = page.tab.evaluate("getComputedStyle(document.body).backgroundColor")
        assert (sum(int(n) for n in re.findall(r"\d+", ground)[:3]) > 380) is (scheme == "light")
        assert page.errors == []
    finally:
        page.context.close()


def _contrast(tab, selector, colour="color", ground=None) -> float:
    """The WCAG contrast of the first element of `selector` with the ground behind it, or behind
    the first element of `ground`."""
    colours = tab.locator(selector).first.evaluate(
        "(node, [name, other]) => { const text = getComputedStyle(node)[name];"
        " let e = other ? document.querySelector(other) : node, ground; do { ground = getComputedStyle(e).backgroundColor; e = e.parentElement; }"
        " while (e && ground === 'rgba(0, 0, 0, 0)'); return [text, ground]; }", [colour, ground])

    def _light(colour):
        parts = [int(n) / 255 for n in re.findall(r"\d+", colour)[:3]]
        parts = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    low, high = sorted(_light(c) for c in colours)
    return (high + 0.05) / (low + 0.05)


def test_the_example_signs_out_and_refuses_another_version(chromium, shown_world):
    """Signing out ends at the sign-in page and the page is not reachable any more; a server that
    speaks another version is not talked to. MUTATIONS: no `POST /api/auth/logout`; ignore
    `protocolVersion` - red."""
    page = Page(chromium, shown_world)
    try:
        page.tab.click("#signout")
        page.tab.wait_for_url("**/login")
        page.tab.goto(shown_world.base + "/")
        assert page.tab.url.endswith("/login")
        page.tab.add_init_script(
            "const real = JSON.parse; JSON.parse = (text) => { const value = real(text);"
            " if (value && value.type === 'auth_state') value.protocolVersion = 99; return value; };")
        page.tab.fill("#name", "alice")
        page.tab.fill("#password", shown_world.users["alice"])
        page.tab.click("button")
        page.tab.locator("#banner", has_text="version 99").wait_for()
        assert page.tab.locator("#send").is_disabled()
        assert page.errors == []
    finally:
        page.context.close()


def test_the_smallest_page_runs_as_it_is_printed(chromium, shown_world):
    """The page in the example's README, taken out of it: it answers in the chat, one paragraph
    per round holding the text once, and shows a turn that failed; it leaves out another chat and
    what VAF says by itself, goes to the sign-in when the session has ended, says when there is no
    connection, and does not talk to another version. The account is new: the server makes its
    first chat, and Send works in it. MUTATIONS, in the README: append in `agent_message_update`;
    leave `round` out of the key; send `text` instead of `content`; no look at `sessionId`, at
    `turnId`, at the 401, at `authenticated` or at `protocolVersion`; no `catch` - red."""
    page = Page(chromium, shown_world)
    try:
        tab = page.tab
        page.context.clear_cookies()
        signed_in = {"name": "vaf_token", "value": shown_world.sign_in("bob"), "url": shown_world.base}
        page.context.add_cookies([signed_in])
        tab.goto(shown_world.base + "/smallest")

        def _state(words):
            tab.wait_for_function("w => document.getElementById('state')?.textContent === w", arg=words)

        def _said(last):
            tab.wait_for_function(
                "last => [...document.querySelectorAll('#log p')].pop()?.textContent.trim() === last", arg=last)
            return page.texts("#log p")
        _state("Ready")
        account = Client(shown_world, "bob")
        assert [row["id"] for row in _of(account.frames, "session_list")[-1]["sessions"]] == [
            tab.evaluate("chat")], "the account had a chat before"
        account.close()
        page.say("read it")
        assert _said("Agent: Answer to: read it") == [
            "You: read it", "Agent: <think>Look it up.</think>Let me read it.",
            "Agent: Answer to: read it"]
        page.say("and now")
        assert len(_said("Agent: Answer to: and now")) == 5
        page.say("fail")
        tab.wait_for_function("() => document.querySelectorAll('#log p').length === 7")
        assert "the model is gone" in page.texts("#log p")[-1]
        for other in ({"sessionId": "another"}, {"turnId": None}):
            tab.evaluate("(other) => receive({type: 'agent_message_update', sessionId: chat, turnId: 't9',"
                         " round: 1, content: 'not here', ...other})", other)
        assert len(page.texts("#log p")) == 7
        tab.evaluate("receive({type: 'auth_state', authenticated: false, protocolVersion: 2})")
        _state("Not connected. Load the page again.")
        assert tab.locator("button").is_disabled()
        tab.route("**/api/auth/me", lambda route: route.abort())
        tab.goto(shown_world.base + "/smallest")
        _state("Not connected. Load the page again.")
        tab.unroute("**/api/auth/me")
        page.context.clear_cookies()                # the sign-in has ended, and the page asks again
        tab.evaluate("() => { connect(); }")
        tab.wait_for_url("**/login")
        page.context.add_cookies([signed_in])
        tab.add_init_script(
            "const real = JSON.parse; JSON.parse = (text) => { const value = real(text);"
            " if (value && value.type === 'auth_state') value.protocolVersion = 99; return value; };")
        tab.goto(shown_world.base + "/smallest")
        _state("This page needs an update.")
        assert tab.locator("button").is_disabled() and page.errors == []
    finally:
        page.context.close()


def test_the_test_servers_sign_in_page_leaves_the_sign_in_at_localhost_alone(chromium, tmp_path):
    """The example without a `login.html`, as a person builds a page: every page leads to the test
    server's own sign-in page, which stays at 127.0.0.1, so a sign-in the same browser has at
    `localhost` (their own VAF) stays too, and a development server at 127.0.0.1 gets the new one.
    Then carol's second step, wrong digits first. MUTATIONS: send the browser to `localhost` from
    the page; forget the `Authorization` header of `setup-2fa` - red."""
    import pyotp
    with World(tmp_path, EXAMPLE) as world:
        context = chromium.new_context()
        errors = []
        try:
            theirs = {"name": "vaf_token", "value": "their-own-vaf", "url": "http://localhost:8001"}
            context.add_cookies([theirs])
            tab = context.new_page()
            tab.set_default_timeout(WAIT_S * 1000)
            tab.on("pageerror", lambda error: errors.append(str(error)))
            tab.goto(world.base + "/")
            assert tab.url == world.base + "/login"
            tab.get_by_role("button", name="alice", exact=True).click()
            tab.wait_for_url(world.base + "/")
            tab.wait_for_function("() => document.getElementById('status')?.textContent === 'Ready'")
            (at_localhost,) = context.cookies("http://localhost:8001")
            assert at_localhost["value"] == "their-own-vaf"
            (here,) = context.cookies("http://127.0.0.1:5173")
            assert here["name"] == "vaf_token" and here["value"] != "their-own-vaf"

            context.clear_cookies(domain="127.0.0.1")
            tab.goto(world.base + "/")
            tab.fill("#name", "alice")
            tab.fill("#secret", "wrong")
            tab.get_by_role("button", name="Sign in").click()
            tab.wait_for_function("() => document.getElementById('problem').textContent === 'Wrong name or password.'")
            tab.get_by_role("button", name="carol (with a second step)").click()
            tab.locator("#picture").wait_for()
            assert tab.locator("#picture").evaluate("(image) => image.decode().then(() => image.naturalWidth > 50)")
            assert not tab.locator("#accounts").is_visible() and not tab.locator("#password").is_visible()
            tab.fill("#code", "000000")
            tab.get_by_role("button", name="Go on").click()
            tab.wait_for_function("() => document.getElementById('problem').textContent === 'Wrong digits.'")
            tab.fill("#code", pyotp.TOTP(tab.text_content("#key")).now())
            tab.get_by_role("button", name="Go on").click()
            tab.wait_for_url(world.base + "/")
            me = context.request.get(world.base + "/api/auth/me").json()
            assert (me["username"], me["role"], errors) == ("carol", "user", [])
        finally:
            context.close()
