# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A chatbot that survives restarts.

save_session() persists the conversation into VAF's standard session store
(~/.vaf/sessions/); Agent(session=<id>) resumes it. Run this script, chat,
quit, run it again - the agent remembers. Docs: docs/EMBEDDING.md
"Persistent conversations".

    venv/bin/python examples/05_chatbot_with_memory.py --offline   # no model needed

--offline answers from a script (vaf.ScriptedBackend) that echoes what you typed; the
conversation is saved into your VAF session store like any other.
"""
import sys
from pathlib import Path

import vaf
from vaf import Agent

ID_FILE = Path("chat_session_id.txt")  # where THIS app remembers its session id


def echo(request) -> str:
    """The offline reply: what the person just typed, and how many replies came before it
    in this chat (the count goes on after a restart)."""
    # The engine adds a user message of its own to a request, its `<turn>` block (the
    # clock, the tool notes): data for the model, not something the person typed.
    said = [m["content"] for m in request.messages if m.get("role") == "user"
            and not str(m.get("content") or "").startswith("<turn>")]
    replies = [m for m in request.messages if m.get("role") == "assistant"]
    return f"You said: {said[-1]} ({len(replies)} earlier replies in this chat)"


def make_agent(backend) -> Agent:
    if ID_FILE.exists():
        sid = ID_FILE.read_text().strip()
        try:
            return Agent(session=sid, backend=backend)
        except ValueError:
            print(f"(session {sid} not found, starting fresh)")
    return Agent(backend=backend)


def main() -> None:
    # Only --offline is a flag here: a mistyped one must not quietly run on your model.
    if sys.argv[1:] not in ([], ["--offline"]):
        sys.exit(f"usage: {sys.argv[0]} [--offline]")
    backend = vaf.ScriptedBackend(echo) if "--offline" in sys.argv else None
    agent = make_agent(backend)
    print("Chat - type 'quit' to exit. The conversation persists across restarts.")
    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line or line.lower() in ("quit", "exit"):
            break
        print(agent.run(line))
        # Saving after every turn is safe: the same session is updated in place.
        ID_FILE.write_text(agent.save_session())


if __name__ == "__main__":
    main()
