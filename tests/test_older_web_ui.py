# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A web interface somebody wrote earlier still works on today's VAF.

examples/own_web_ui cannot show that: it changes together with the server. So
tests/fixtures/own_ui_protocol_<version>/ holds a complete chat page, written from
docs/BUILD_YOUR_OWN_UI.md against that version of the messages, and nobody edits it afterwards. It
stands for the pages that are out there. One conversation goes through it in a headless browser
against a whole VAF (vaf/harness/ui_try.py, started by tests/_own_ui_world.py), and its content is
pinned here.

WHEN A TEST HERE GOES RED, the page is right and VAF changed. Two ways out:

1. Keep the message compatible: send the old field or type as before, add the new one beside it.
2. Raise ``PROTOCOL_VERSION`` (vaf/harness/ws_protocol.py), describe it under "Breaking changes"
   in CHANGELOG.md, freeze a new page beside the old one as own_ui_protocol_<new version> (with the
   same element ids, so the conversation below runs it) and add it to ``FROZEN``.

The page is frozen, the world it talks to is not. When vaf/harness/ui_try.py changed in the same
breath (what its script answers, where its tools write), look there first: that is no fault of VAF.

The old page stays when the version goes up. VAF speaks one version, so an old page cannot chat any
more, and what is left of the promise is that it says so instead of misreading the messages:
``test_a_frozen_page_says_that_it_needs_an_update`` keeps running every page of ``FROZEN``. The
conversation runs the page of the current version only.

What a page looks like is not tested here: that is the example's part (tests/test_own_web_ui.py).
"""
import hashlib
from pathlib import Path

import pytest

from _own_ui_world import World
from test_own_web_ui import Client, chromium, spoil  # noqa: F401  (chromium: the fixture)

from vaf.harness.ws_protocol import PROTOCOL_VERSION

FIXTURES = Path(__file__).resolve().parent / "fixtures"
WAIT_MS = 60_000

# protocol version -> file -> SHA-256 of its text with LF line ends. An entry is added with a new
# page and never changed.
FROZEN = {
    1: {
        "index.html": "b95cb29018830c8c4ca2c2b2787b8c6102064049272dc1c5c2735f18759881a3",
        "login.html": "692f0271dbb556f15a83568ad9f6fb7821fc0ac3b200b431d56dff1dcbe32afa",
    },
    2: {
        "index.html": "ac759b32b6199f3a667fdb80dfd2a1f81b215e2b3a7e46d8484c2830a9a0152e",
        "login.html": "692f0271dbb556f15a83568ad9f6fb7821fc0ac3b200b431d56dff1dcbe32afa",
    },
}

DO_NOT_ADAPT = """{name} differs from the page that was frozen.
Do not adapt the page and do not renew the hash: it stands for the web interfaces of other people,
which nobody here can change. Put the file back (git checkout {name}) and either
 - keep the message compatible: the old field or type as before, the new one beside it, or
 - raise PROTOCOL_VERSION, record it under "Breaking changes" in CHANGELOG.md and freeze a new page
   beside this one (the docstring of tests/test_older_web_ui.py)."""


def _folder(version: int) -> Path:
    return FIXTURES / f"own_ui_protocol_{version}"


def test_the_frozen_pages_are_the_ones_that_were_frozen():
    """Every file of every frozen page, and one page for the version VAF speaks. The line ends do
    not count: a Windows checkout may write CRLF. MUTATIONS: change a word of the page; put a third
    file beside it; raise `PROTOCOL_VERSION` alone - red."""
    for version, files in FROZEN.items():
        folder = _folder(version)
        assert sorted(p.name for p in folder.iterdir()) == sorted(files), folder
        for name, digest in files.items():
            text = (folder / name).read_bytes().replace(b"\r\n", b"\n")
            assert hashlib.sha256(text).hexdigest() == digest, DO_NOT_ADAPT.format(
                name=f"tests/fixtures/{folder.name}/{name}")
    assert PROTOCOL_VERSION in FROZEN, (
        f"VAF speaks version {PROTOCOL_VERSION} and no page of that version is frozen: write one from "
        "docs/BUILD_YOUR_OWN_UI.md beside the older ones (the docstring of tests/test_older_web_ui.py).")


class Older:
    """A frozen page in a tab of its own, signed in through its own sign-in page."""

    def __init__(self, browser, world):
        self.world, self.errors = world, []
        self.context = browser.new_context()
        self.tab = self.context.new_page()
        self.tab.set_default_timeout(WAIT_MS)
        self.tab.on("pageerror", lambda error: self.errors.append(str(error)))

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.context.close()

    def sign_in(self):
        self.tab.goto(self.world.base + "/")
        assert self.tab.url.endswith("/login")
        self.tab.fill("#name", "alice")
        self.tab.fill("#password", self.world.users["alice"])
        self.tab.click("button")
        self.tab.locator("#log").wait_for(state="attached")

    def status(self, words):
        self.tab.wait_for_function("w => document.getElementById('status')?.textContent === w", arg=words)

    def say(self, text):
        self.tab.fill("#text", text)
        self.tab.click("#send")

    def ask(self, text):
        self.say(text)
        self.tab.wait_for_function(
            "last => [...document.querySelectorAll('.agent')].pop()?.textContent === last", arg=f"Answer to: {text}")
        self.status("Ready")

    def texts(self, selector):
        return self.tab.locator(selector).all_text_contents()

    def tools(self):
        return self.tab.evaluate("() => [...document.querySelectorAll('.tool')].map("
                                 "card => [...card.querySelectorAll('span')].map(part => part.textContent))")

    def opens_the_file(self):
        link = self.tab.locator(".file a")
        assert link.text_content() == "tea list.txt"
        answer = self.context.request.get(self.world.base + link.get_attribute("href"))
        assert answer.status == 200 and answer.text() == "tea"

    def answer(self, words):
        self.tab.locator("#question").wait_for()
        self.tab.get_by_role("button", name=words, exact=True).click()


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    with World(tmp_path_factory.mktemp("older-ui"), _folder(PROTOCOL_VERSION)) as running:
        yield running


def test_a_page_written_earlier_still_holds_a_whole_conversation(chromium, world):  # noqa: F811
    """Sign-in, the chat list, a new chat, text with its reasoning left out, a tool, a file, a
    question asked again after a reload, a no, a message that waits in line, Stop, two refused
    chats, the way back to a chat, a message dropped meanwhile, a lost connection, sign-out. MUTATIONS, in the
    server: another name for `content` of `agent_message_update`, for `offer_standing` or for
    `protocolVersion`; no `turn_left_queue` for a dropped message - red."""
    with Older(chromium, world) as page:
        tab = page.tab
        page.sign_in()
        page.status("Ready")
        chats = tab.locator("#chats button").count()
        first = tab.get_attribute("#chats button[aria-current]", "data-id")
        tab.click("#new")
        tab.wait_for_function("n => document.querySelectorAll('#chats button').length > n", arg=chats)
        page.status("Ready")
        mine = tab.get_attribute("#chats button[aria-current]", "data-id")
        assert mine != first and page.texts("#log p") == []

        page.ask("read it")
        assert page.texts(".you") == ["read it"]
        assert page.texts(".agent") == ["Let me read it.", "Answer to: read it"]
        assert page.tools() == [["read_note", "done", '{"title": "Tea"}', "The note Tea: buy tea"]]
        page.ask("file")
        page.opens_the_file()
        # A message that comes twice is told by its turn, id, kind and time: each one has them.
        keys = [key.split(" ") for key in tab.evaluate("[...shown]")]
        assert keys and not [key for key in keys if {"", "undefined", "null"} & set(key)], keys

        page.say("ask me")
        tab.locator("#question").wait_for()
        tab.reload()
        tab.locator("#question").wait_for()
        page.status("A question")
        assert tab.evaluate("loadedBusy") is True
        asked, why = tab.text_content("#what").split("? ")
        assert asked == "May I use send_note" and why.strip()
        assert tab.text_content("#input") == '{"text": "<b>hello</b>"}'
        assert page.texts("#buttons button") == ["Once", "In this chat", "Always", "No"]
        page.answer("Once")
        page.status("Ready")
        assert page.texts(".agent")[-2:] == ["I will send it.", "Answer to: ask me"]
        assert page.tools()[-1] == ["send_note", "done", '{"text": "<b>hello</b>"}', "sent: <b>hello</b>"]
        page.say("ask again")
        page.answer("No")
        page.status("Ready")
        assert page.tools()[-1][:2] == ["send_note", "refused"]

        page.say("hold on")
        tab.locator(".state", has_text="runs").wait_for()
        page.status("Working")
        page.say("and then this")
        page.status("Waiting in line")
        tab.click("#stop")
        tab.locator(".dropped").wait_for()
        page.status("Ready")
        assert page.texts(".dropped") == ["and then this"]
        assert page.tools()[-1][:2] == ["hold_on", "unknown"]
        assert tab.locator("#stop").is_disabled()

        tab.evaluate("send('load_session', {id: 'no-such-chat'})")
        tab.locator(".note").wait_for()
        command, code, message = page.texts(".note")[0].split(": ", 2)
        assert (command, code) == ("load_session", "access_denied") and message not in ("", "undefined")

        # A chat whose history cannot be built is refused at once too, and the page, written
        # when nothing was said, ends its wait instead of giving up after 15 seconds.
        spoiled = Client(world)
        spoiled.socket.send("new_session")
        broken = spoiled.until("history_update")[-1]["sessionId"]
        spoiled.close()
        spoil(world, broken)
        tab.evaluate("id => load(id)", broken)
        tab.locator(".note", has_text="failed").wait_for(timeout=10_000)
        assert page.texts(".note")[-1].startswith("load_session: failed: ")
        assert tab.evaluate("wanted") is None

        said = ["read it", "file", "ask me", "ask again", "hold on"]
        tab.click(f"#chats button[data-id='{first}']")
        tab.wait_for_function("() => !document.querySelector('.you')")
        page.status("Ready")
        tab.click(f"#chats button[data-id='{mine}']")
        tab.locator(".you").first.wait_for()
        page.status("Ready")
        assert page.texts(".you") == said
        # The one that was stopped is unknown, the one that got a no is refused, the others ran.
        assert {(name, state) for name, state, _in, _out in page.tools()} >= {
            ("read_note", "done"), ("send_note", "done"), ("send_note", "refused"), ("hold_on", "unknown")}
        page.opens_the_file()
        # The stored words of a turn name it and their round, so a message of that turn finds them.
        turn = tab.get_attribute(".you", "data-turn")
        rounds = tab.evaluate("turn => [...texts.keys()].filter(key => key.startsWith(turn + ' '))", turn)
        assert turn and len(rounds) == 2 and all(key.split(" ")[1].isdigit() for key in rounds), rounds
        # A new chat asked for while another one loads: the other one's answer does not take its place.
        tab.evaluate("id => { load(id); byId('new').click(); }", first)
        tab.wait_for_function("ids => chat && !ids.includes(chat)", arg=[first, mine])
        page.status("Ready")
        assert page.texts("#log p") == []
        tab.click(f"#chats button[data-id='{mine}']")
        tab.locator(".you").first.wait_for()
        page.status("Ready")
        # A message waits, the person looks at another chat, and a Stop elsewhere drops it.
        page.say("hold it there")
        tab.locator(".state", has_text="runs").wait_for()
        page.say("this one waits")
        tab.wait_for_function("() => accepted.size === 2")
        tab.click(f"#chats button[data-id='{first}']")
        tab.wait_for_function("() => !document.querySelector('.you')")
        other = Client(world)
        other.socket.send("stop_generation", sessionId=mine)
        other.until("generation_stopped")
        other.close()
        tab.wait_for_function("() => accepted.size === 1")      # the one that ran has ended
        tab.click(f"#chats button[data-id='{mine}']")
        tab.locator(".note", has_text="did not run").wait_for()
        assert tab.input_value("#text") == "this one waits"
        said.append("hold it there")
        assert page.texts(".you") == said

        tab.evaluate("() => { window.same = true; }")
        world.drop()
        page.status("Not connected")
        page.status("Ready")
        assert tab.evaluate("window.same") is True, "the page was loaded again"
        assert tab.get_attribute("#chats button[aria-current]", "data-id") == mine
        page.ask("still here")
        assert page.texts(".you") == said + ["still here"]
        assert tab.text_content(f"#chats button[data-id='{mine}']").strip()

        tab.click("#leave")
        tab.wait_for_url("**/login")
        tab.goto(world.base + "/")
        assert tab.url.endswith("/login") and page.errors == []


@pytest.mark.parametrize("version", sorted(FROZEN))
def test_a_frozen_page_says_that_it_needs_an_update(chromium, tmp_path, version):  # noqa: F811
    """Against a VAF of a later version the page says so, connects no more and sends nothing. The
    greeting is the real one with its number raised. MUTATION: take the look at `protocolVersion`
    out of the page - red."""
    with World(tmp_path, _folder(version)) as world, Older(chromium, world) as page:
        page.context.add_init_script(
            "window.sent = []; window.sockets = 0;"
            "const RealSocket = window.WebSocket; window.WebSocket = class extends RealSocket {"
            " constructor(...all) { super(...all); window.sockets += 1; }"
            " send(text) { window.sent.push(text); super.send(text); } };"
            "const parse = JSON.parse; JSON.parse = (text) => { const value = parse(text);"
            f" if (value && value.type === 'auth_state') value.protocolVersion = {version + 1}; return value; }};")
        page.sign_in()
        page.status("This page needs an update")
        page.tab.wait_for_timeout(1500)             # its first try to connect again would come after 1 s
        assert page.tab.evaluate("[window.sent.length, window.sockets]") == [0, 1]
        assert page.tab.locator("#send").is_disabled() and page.errors == []
