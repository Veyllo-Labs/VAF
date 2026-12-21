# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What VAF says it is doing, as events: the router's choice, the context compression, the
runner's steps, a tool's progress line.

One call, ``narrate(source, message, level)``, publishes one ``new_log`` event on the event
port (``vaf.core.agent_events``); every audience is a listener. VAF's terminal printer is one
(``vaf.cli.tui._print_narration``, registered when ``vaf.cli.tui`` is imported), VAF's web
interface another (it shows a line whose speaker is registered for the step list,
``vaf.harness.ws_protocol.STEP_LIST_SOURCE_WORDS``, in its chat's live step line), the terminal
app a third, and an application's own UI hears the same event with ``vaf.add_event_listener``.
A direct ``narrate`` speaker is one of those words (tests/test_narration_port.py), so every
line VAF narrates directly reaches the web step list too.

The vocabulary is the wire's (the port's one-vocabulary rule): the type is ``new_log`` and the
data is ``{"entry": {"timestamp", "message", "level", "source"}}``, the frame VAF's web
interface sends. ``timestamp`` is the local time in ISO 8601, ``message`` the text as written
(never markup), ``source`` the speaker (``Router``, ``Context``, ``System``) with ``|`` and the
outer whitespace removed, and ``level`` one of ``LEVELS``: any other style a caller passes
(``"bold red"``, ``"yellow"``) is ``"normal"``, which the terminal shows in white, as it always
showed an unknown style.

The stamp: inside a tool call the line is the producing agent's (``agent_events.producing``),
so that agent's listeners hear it too and it carries the chat, account and room the call
started with. Outside one it is stamped from what the publishing thread declared for its turn
(``subagent_ipc.set_current_session_id``, ``set_current_room_id``,
``set_current_background_run`` and the account of ``log_helper.set_log_scope``), and an explicit
``session_id`` wins in both cases. Every listener gets it with the chat's credentials hidden,
like every event of the port.

``Narration`` is the static call shape the engine's narration sites use (``event``, ``error``,
``warning``, ``success``, ``info``); ``vaf.cli.tui.UI`` is a subclass that adds the terminal's
own members. ``narrate_failed_turn(session_id, message)`` closes a chat turn that did not run:
one ``System`` error line for the chat, then the turn's end (``message_complete``, no text).

Named boundaries, so nobody looks for them elsewhere:

* No closed set of speakers. ``source`` is free text; which speakers a product shows in a live
  step line is that product's presentation choice. The one consumer of such a set is VAF's web
  page, so the list lives in its wire registry, ``vaf.harness.ws_protocol``; the terminal
  printer and the terminal app show every speaker.
* No facade name for the publisher. VAF's engine and CLI are its only callers; a stranger's
  tool narrates with ``BaseTool.log``, and a listener needs nothing new (``new_log`` is one more
  type on ``vaf.add_event_listener``).
* Outside a tool call there is no agent: the 477 narration sites carry none, so such a line
  reaches only the process's listeners, never an agent's own (``CoreAgent.add_event_listener``).
  Running a whole turn as the agent's work would change the attribution of every agentless
  event of that turn, which needs its own measurement.
* An application's process prints no narration on its stdout: the printer
  (``vaf.cli.tui``) is registered only where VAF's own lanes import it, and building an agent
  imports no ``vaf.cli``. VAF's terminal panels of the coder, the research agent and the
  librarian are listeners too (``vaf.cli.agent_panels``).

Stdlib-only at import: the port and the thread's declarations are imported when a line is
published.
"""
from datetime import datetime

from vaf.core import agent_events

# The terminal theme's names (``vaf.cli.tui.UI.theme``); the closed set a listener can switch on.
LEVELS = frozenset({"info", "warning", "error", "success", "highlight", "dim", "normal"})

_UNSET = agent_events._UNSET


def narrate(source, message, level="info", *, session_id=_UNSET) -> None:
    """Publish one ``new_log`` line (module docstring). ``session_id`` names the chat
    explicitly; by default the stamp's. Never raises; costs one ``publish`` when nobody
    listens."""
    try:
        entry = {
            "timestamp": datetime.now().isoformat(),
            "message": "" if message is None else str(message),
            "level": level if isinstance(level, str) and level in LEVELS else "normal",
            "source": str(source).replace("|", "").strip(),
        }
        agent_events.publish_declared("new_log", {"entry": entry}, session_id=session_id)
    except Exception:
        pass


def narrate_failed_turn(session_id, message) -> None:
    """Close the chat turn of ``session_id`` that did not run: one ``System`` line at level
    ``error`` saying why, then ``message_complete`` with empty content, both for that chat.

    ``System`` is a step-list speaker, so VAF's web page shows the line in the chat; the empty
    ``message_complete`` ends the page's wait for the reply, and with no text nothing is read
    out. Both are events of no agent: a turn that did not run has no agent holding its chat,
    so the process's listeners hear them. VAF's web interface admits one line per chat per
    ``LOG_PUSH_THROTTLE_SEC`` (``vaf.harness.web_interface``) and drops the rest, so a caller
    publishes no other line for the chat right before this one, or the page gets only the
    turn's end. Each publish runs on its own, so a failed line still closes the turn. Never
    raises."""
    try:
        narrate("System", message, "error", session_id=session_id)
    except Exception:
        pass
    try:
        agent_events.publish(None, "message_complete", {"content": ""}, session_id=session_id)
    except Exception:
        pass


class Narration:
    """The narration calls by the shape the engine uses them: ``Narration.event("Router",
    "...", style="info")``, and ``error`` / ``warning`` / ``success`` / ``info`` for one line
    of that level. Text is text, never markup. The four wrappers go through ``cls.event``, so a
    subclass (``vaf.cli.tui.UI``) that replaces ``event`` gets them too."""

    @staticmethod
    def event(type_name: str, title: str, style: str = "info") -> None:
        narrate(type_name, title, style)

    @classmethod
    def error(cls, text: str) -> None:
        cls.event("Error", text, style="error")

    @classmethod
    def success(cls, text: str) -> None:
        cls.event("Success", text, style="success")

    @classmethod
    def warning(cls, text: str) -> None:
        cls.event("Warning", text, style="warning")

    @classmethod
    def info(cls, text: str) -> None:
        cls.event("Info", text, style="info")
