# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Per-instance tool registration: give ONE Agent instance an extra tool.

No pip package, no file drop-in: define a BaseTool subclass and register it
with add_tool() before the first run(). The tool exists only on this Agent
instance. For distribution, prefer the entry-point package lane
(vaf_example_tool/). Docs: docs/EMBEDDING.md "Writing a tool".

    venv/bin/python examples/04_inline_tool.py --offline   # no model needed

--offline answers from a script (vaf.ScriptedBackend): round 1 calls utc_time, and round 2
is a callable step that reads the tool's result out of the request the engine sent.
"""
import datetime
import os
import sys

import vaf
from vaf import Agent
from vaf import BaseTool


class UtcTimeTool(BaseTool):
    name = "utc_time"
    description = "Return the current UTC date and time."
    permission_level = "read"
    side_effect_class = "none"
    parameters = {"type": "object", "properties": {}, "required": []}

    def run(self, **kwargs) -> str:
        return datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )


def answer_from_the_tool(request) -> str:
    """A callable step: called with the round's request, returns the round's reply."""
    results = [m["content"] for m in request.messages if m.get("role") == "tool"]
    return f"It is {results[-1]} right now."


def main() -> None:
    # Only --offline is a flag here: a mistyped one must not quietly run on your model.
    usage = f"usage: python {os.path.basename(sys.argv[0])} [--offline]"
    if sys.argv[1:] in (["-h"], ["--help"]):
        print(usage)
        return
    if sys.argv[1:] not in ([], ["--offline"]):
        sys.exit(usage)
    backend = vaf.ScriptedBackend([
        vaf.ScriptedBackend.tool_call("utc_time"),
        answer_from_the_tool,
    ]) if "--offline" in sys.argv else None
    agent = Agent(backend=backend)
    agent.add_tool(UtcTimeTool())  # must happen before the first run()

    answer = agent.run("What time is it in UTC right now? Use your tool.")
    print(vaf.terminal_text(answer))   # model text: no escape sequence reaches the terminal


if __name__ == "__main__":
    main()
