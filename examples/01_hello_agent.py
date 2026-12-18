# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Hello Agent: the minimal VAF embedding.

Runs one prompt against your configured backend and shows that repeated
run() calls continue the same conversation. Uses whatever provider your
~/.vaf/config.json selects; pass config={...} to override per instance
(nothing is written to disk). Docs: docs/EMBEDDING.md.

Model text is printed through vaf.terminal_text: a web page or a mail the model read can
steer what it writes, and a terminal obeys the escape sequences in it.

    venv/bin/python examples/01_hello_agent.py             # your configured model
    venv/bin/python examples/01_hello_agent.py --offline   # no model, no key

--offline answers from a script (vaf.ScriptedBackend) instead of a model; drop backend=
to talk to your configured model.
"""
import os
import sys

import vaf
from vaf import Agent


def main() -> None:
    # Only --offline is a flag here: a mistyped one must not quietly run on your model.
    usage = f"usage: python {os.path.basename(sys.argv[0])} [--offline]"
    if sys.argv[1:] in (["-h"], ["--help"]):
        print(usage)
        return
    if sys.argv[1:] not in ([], ["--offline"]):
        sys.exit(usage)
    # Offline: the turns are answered from this script, complete() from `aside`.
    backend = vaf.ScriptedBackend(
        ["Python is a readable, general-purpose programming language.",
         "Guido van Rossum created it."],
        aside="Django",
    ) if "--offline" in sys.argv else None

    # config=None -> your on-disk VAF config decides provider and model.
    # Override per instance, e.g.:
    #   Agent(config={"provider": "deepseek", "api_key_deepseek": "sk-..."})
    # Local mode note: the FIRST run may download a multi-GB model.
    agent = Agent(backend=backend)

    answer = agent.run("In one short sentence, what is Python?")
    print("Answer:", vaf.terminal_text(answer))

    # A one-shot on the side: complete() never enters the conversation - no
    # history, no tools, no memory. Returns text or None (never an exception).
    aside = agent.complete("Name one Python web framework, one word only.", max_tokens=20)
    print("Aside:", vaf.terminal_text(aside))

    # One Agent instance = one conversation: this follow-up sees the first turn
    # (and nothing of the complete() call above).
    follow_up = agent.run("And in one sentence: who created it?")
    print("Follow-up:", vaf.terminal_text(follow_up))


if __name__ == "__main__":
    main()
