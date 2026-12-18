# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Streaming plus structured events: the two observability channels.

- on_token streams raw text deltas (reasoning models may include
  <think>...</think> blocks; run() still returns the cleaned final answer).
- The event sink receives structured dicts for tool execution:
  tool_start / tool_end / gate_required / gate_decision.

Full channel contract: docs/OBSERVABILITY.md.

Everything printed here passes vaf.terminal_text first: the model's text can be steered by
a web page or a mail it read, and an escape sequence in it would otherwise reach your
terminal as a command (set the title, clear the screen, write the clipboard).

    venv/bin/python examples/02_streaming_and_events.py --offline   # no model needed

--offline answers from a script (vaf.ScriptedBackend): the scripted model calls the real
list_files tool, so the events below are real ones.
"""
import os
import sys

import vaf
from vaf import Agent


def on_token(delta: str) -> None:
    print(vaf.terminal_text(delta), end="", flush=True)


def on_event(evt: dict) -> None:
    # Keep sink callbacks cheap and non-blocking; a raising sink is swallowed
    # by the engine, so you would lose events silently.
    kind = evt.get("type")
    if kind == "tool_start":
        print(vaf.terminal_text(f"\n[event] tool_start: {evt.get('tool')} args={evt.get('args')}"))
    elif kind == "tool_end":
        print(vaf.terminal_text(f"\n[event] tool_end:   {evt.get('tool')}"))
    else:
        # gate_required / gate_decision (gate_decision never fires in
        # non-interactive mode; gated tools return an error string instead).
        print(vaf.terminal_text(f"\n[event] {kind}: {evt}"))


def said_by_the_tool(request) -> str:
    """The offline answer to round 2: what the tool really returned, read out of the request
    the engine sent (the listing, or the tool's error)."""
    result = [m["content"] for m in request.messages if m.get("role") == "tool"][-1]
    if result.startswith("Directory Listing"):
        return "Those are the files in the current directory."
    return f"The listing did not work: {result}"


def main() -> None:
    # Only --offline is a flag here: a mistyped one must not quietly run on your model.
    usage = f"usage: python {os.path.basename(sys.argv[0])} [--offline]"
    if sys.argv[1:] in (["-h"], ["--help"]):
        print(usage)
        return
    if sys.argv[1:] not in ([], ["--offline"]):
        sys.exit(usage)
    # Offline: round 1 calls the built-in list_files tool, round 2 answers.
    backend = vaf.ScriptedBackend([
        vaf.ScriptedBackend.tool_call("list_files", {"path": os.getcwd()},
                                      text="Let me look at the directory."),
        said_by_the_tool,
    ]) if "--offline" in sys.argv else None
    agent = Agent(backend=backend)
    # Accessing .core builds the engine (and, in local mode, loads the model).
    agent.core.set_event_sink(on_event)

    print("--- streamed turn ---")
    answer = agent.run(
        "List the files in the current directory, then say how many there are.",
        on_token=on_token,
    )
    print("\n--- final (cleaned) answer ---")
    print(vaf.terminal_text(answer))


if __name__ == "__main__":
    main()
