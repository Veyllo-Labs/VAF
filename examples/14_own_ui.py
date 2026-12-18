# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Your own UI on VAF: everything a chat window needs, from the public facade.

VAF is the backend; the interface is yours. This builds a small plain-text one and walks
through what any chat UI does:

  1. show the reply as it streams                 run(prompt, on_token=...)
  2. draw a card per tool call                    agent.add_event_listener, "tool_update"
  3. ask the person before a tool runs            agent.set_confirmation_responder
  4. list the chats                               vaf.list_sessions
  5. switch to another chat and continue it       agent.load_session_context
  6. a Stop button                                vaf.stop_session

It runs OFFLINE: the model is a script (vaf.ScriptedBackend), so it needs no provider, no
API key and no network, and the tools, the confirmation, the chats and Stop are the real
ones. It runs against a throwaway home directory and working directory, so your own
installation is untouched. That home has no model and runs none ("inference_profile":
"api"), so to put the same UI on your configured model, delete the sandbox block below
AND `backend=`: the agent then uses your installation, and the chats land in it.

    venv/bin/python examples/14_own_ui.py

Lines starting with `ui>` are this UI. Lines starting with `|` are VAF's own terminal
printer, which prints VAF's narration in any process that runs an agent.

Docs: docs/EMBEDDING.md, "Build your own UI".
"""
import atexit
import logging
import os
import shutil
import tempfile
import threading
from pathlib import Path

# ── a throwaway HOME and working directory, set up BEFORE vaf is imported ───────
# The chats, an answer to a confirmation and a Stop are stored under the VAF directory,
# and VAF resolves that directory at import time. The engine also keeps its working
# context in the current directory. The key backend is pinned to a FILE so the example
# runs the same on every platform; a real install uses the per-platform default. The
# profile "api" means this home runs no local model: an agent built here without
# `backend=` fails its turn instead of downloading and starting one.
SANDBOX = Path(tempfile.mkdtemp(prefix="vaf-own-ui-example-"))
atexit.register(shutil.rmtree, SANDBOX, ignore_errors=True)
os.environ.update({
    "HOME": str(SANDBOX),
    "USERPROFILE": str(SANDBOX),                         # Windows
    "XDG_DATA_HOME": str(SANDBOX / ".local" / "share"),
    "XDG_CONFIG_HOME": str(SANDBOX / ".config"),
    "XDG_CACHE_HOME": str(SANDBOX / ".cache"),
    "APPDATA": str(SANDBOX / "AppData" / "Roaming"),    # Windows
    "LOCALAPPDATA": str(SANDBOX / "AppData" / "Local"),  # Windows
    "VAF_LOG_DIR": str(SANDBOX / "logs"),
})
(SANDBOX / ".vaf").mkdir()
(SANDBOX / ".vaf" / "config.json").write_text(
    '{"secure_store_kek_backend": "file", "inference_profile": "api"}', encoding="utf-8")
(SANDBOX / "work").mkdir()
os.chdir(SANDBOX / "work")
logging.getLogger("vaf").setLevel(logging.ERROR)

import vaf  # noqa: E402  (imported after the sandbox)

SB = vaf.ScriptedBackend


class SendNote(vaf.BaseTool):
    """Something a person should confirm before it happens."""

    name = "send_note"
    description = "Send a note to the person."
    permission_level = "dangerous"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}},
                  "required": ["text"]}

    def __init__(self):
        self.sent = []

    def run(self, text: str = "", **kwargs) -> str:
        self.sent.append(text)
        return f"note sent: {text}"


class PlainTextUI:
    """The UI. Everything it knows about the agent arrives through the facade."""

    def __init__(self):
        self.chunks = []
        self.chats = {}            # session id -> the name this UI shows
        self.answers = []          # what the person will click, in order
        self.stop_after = None     # the person presses Stop after this many chunks
        self.at_stop = False       # the reply reached that chunk
        self.wake = threading.Event()          # set at that chunk, or when the turn is over
        self.stop_pressed = threading.Event()
        self.agent = None

    def show(self, line: str) -> None:
        print("ui> " + vaf.terminal_text(line))

    # 1. the streamed reply (called on the turn's worker thread, see say)
    def on_token(self, delta: str) -> None:
        self.chunks.append(delta)
        if self.stop_after is not None and len(self.chunks) == self.stop_after:
            # The model is slow right here, and the person presses Stop meanwhile.
            self.at_stop = True
            self.wake.set()
            self.stop_pressed.wait(timeout=30)

    def say(self, prompt: str) -> str:
        """One turn. run() blocks until the turn is over, so a UI never calls it on its own
        thread: the turn runs on a worker, and on_token, the event listener and the
        confirmation responder are called on that worker. A real UI hands what they bring
        to its own thread (a queue, or its toolkit's "call this on the UI thread"); this
        one only prints. `await agent.run_async(...)` is the same for an asyncio UI."""
        self.chunks = []
        self.at_stop = False
        self.wake.clear()
        self.stop_pressed.clear()
        self.show(f"you: {prompt}")
        result = {}

        def turn():
            try:
                result["answer"] = self.agent.run(prompt, on_token=self.on_token)
            except BaseException as error:      # handed to the UI thread, raised there
                result["error"] = error
            finally:
                self.wake.set()                 # a reply shorter than the Stop point

        worker = threading.Thread(target=turn)
        worker.start()
        if self.stop_after is not None and self.wake.wait(timeout=30) and self.at_stop:
            # 6. the Stop button, pressed on the UI's own thread while run() is still
            # going: it ends this chat's reply at its next chunk.
            vaf.stop_session(self.agent.session_id)
            self.stop_pressed.set()
        worker.join()
        if "error" in result:
            raise result["error"]
        # run() returning IS the end of the turn: an agent you run yourself publishes no
        # "turn over" event of its own. A real UI appends each chunk as it arrives; this
        # one prints the streamed text once, on one line.
        self.show(f"agent: {' '.join(''.join(self.chunks).split())}")
        self.show(f"(streamed in {len(self.chunks)} chunks)")
        return result.get("answer", "")

    # 2. the tool cards
    def on_event(self, event) -> None:
        if event.type == "tool_update":
            card = event.data
            self.show(f"[card] {card['name']}: {card['subType']}")

    # 3. the confirmation: a modal the person answers
    def ask(self, tool_name, reason, *, choices=None, gate_id=None, session_id=None):
        answer = self.answers.pop(0)
        self.show(f"asked in {self.chats.get(session_id, 'no chat')}: may {tool_name} run? "
                  f"(question id given: {bool(gate_id)}, choices: {', '.join(choices)}) "
                  f"-> {answer}")
        return answer


def remembers(request) -> str:
    """A scripted reply that reads the conversation it was sent: proof that the chat's
    history came back after the switch (what the person wrote in it, not a hint about
    other chats)."""
    said = [str(m.get("content") or "") for m in request.messages if m.get("role") == "user"]
    found = any("buy milk" in text for text in said)
    return f"Back in this chat. Earlier we talked about milk: {found}."


def main() -> None:
    note = SendNote()
    ui = PlainTextUI()
    backend = SB([
        # chat A, first turn: a tool call the person allows, then the answer
        SB.tool_call("send_note", {"text": "buy milk"}, text="I will send the note."),
        "Done, the note about milk is on its way.",
        # chat B: the same call, which the person cancels
        SB.tool_call("send_note", {"text": "call the bank"}),
        "All right, I did not send it.",
        # chat A again, after the switch
        remembers,
        # a long reply the person stops
        "Here is a very long story about milk that goes on and on and on for a while.",
    ])
    agent = vaf.Agent(backend=backend)   # see the top of the file for your own model
    agent.add_tool(note)
    agent.add_event_listener(ui.on_event)
    agent.set_confirmation_responder(ui.ask)
    ui.agent = agent

    # A chat of its own, stored, so it can be listed, switched to and stopped.
    chat_a = agent.new_session()
    ui.chats[chat_a] = "chat A"
    ui.answers = ["allow_once"]
    ui.say("Send me a note: buy milk")
    agent.save_session()

    chat_b = agent.new_session()
    ui.chats[chat_b] = "chat B"
    ui.answers = ["cancel"]
    ui.say("Send me a note: call the bank")
    agent.save_session()
    ui.show(f"the tool ran {len(note.sent)} time(s): {note.sent}")

    # 4. the chat list, as a sidebar would draw it
    listed = [row["id"] for row in vaf.list_sessions()]
    ui.show(f"chats listed: {len(listed)}; "
            f"A and B among them: {chat_a in listed and chat_b in listed}")

    # 5. switch back to chat A and continue it
    agent.load_session_context(chat_a)
    ui.show(f"switched to {ui.chats[agent.session_id]}")
    ui.say("Do you remember what we talked about?")

    # 6. Stop, pressed after the third chunk
    ui.stop_after = 3
    ui.say("Tell me a long story.")
    notice = [i for i, c in enumerate(ui.chunks) if "[Generation stopped by user]" in c]
    ui.show(f"Stop pressed after 3 chunks; the reply ended there with the stop notice: "
            f"{notice == [3]}")

    print()
    print("To put this UI on your own model, delete the sandbox block at the top of this")
    print("file and `backend=`; the UI stays the same.")


if __name__ == "__main__":
    main()
