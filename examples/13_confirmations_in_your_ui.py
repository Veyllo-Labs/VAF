# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Answer "allow this tool?" in your own UI.

A tool behind VAF's confirmation gate (anything `permission_level = "dangerous"`) asks a
person before it runs. Your application decides who that person is and where the question
appears. Two ways:

  set_confirmation_responder(fn)
                      a function that answers on the agent's thread, for a UI that can
                      block (a terminal prompt, a modal you wait on).
  vaf.wait_for_confirmation + listeners
                      the question waits in VAF's store, one per chat; your UI hears it
                      through vaf.add_confirmation_listener, shows it wherever it likes
                      (a browser, a phone, a chat message) and answers later, from any
                      thread, with vaf.answer_confirmation(chat, decision, gate_id=...).
                      VAF's own web UI and terminal app are built on exactly these names.

This example drives the second way through `ToolCaller`, so it needs NO provider, NO API key
and NO network; an `Agent` takes the same responder with
`agent.set_confirmation_responder(vaf.wait_for_confirmation)` (it needs `session=` for a chat
to key the question on). It prints three outcomes: a question answered, a stale answer
ignored and the question then cancelled, and a call with nobody to ask refused at once.

    venv/bin/python examples/13_confirmations_in_your_ui.py

Docs: docs/EMBEDDING.md, "Asking your users: confirmations in your own UI".
"""
import atexit
import os
import queue
import shutil
import tempfile
import threading
from pathlib import Path

# ── a throwaway HOME, set up BEFORE vaf is imported ─────────────────────────────
# An "always" answer is stored per account under the config dir; this keeps it, and
# everything else, out of your own installation.
SANDBOX = Path(tempfile.mkdtemp(prefix="vaf-confirm-example-"))
atexit.register(shutil.rmtree, SANDBOX, ignore_errors=True)
os.environ.update({
    "HOME": str(SANDBOX),
    "USERPROFILE": str(SANDBOX),                       # Windows
    "XDG_DATA_HOME": str(SANDBOX / ".local" / "share"),
    "XDG_CONFIG_HOME": str(SANDBOX / ".config"),
    "XDG_CACHE_HOME": str(SANDBOX / ".cache"),
    "APPDATA": str(SANDBOX / "AppData" / "Roaming"),   # Windows
    "LOCALAPPDATA": str(SANDBOX / "AppData" / "Local"),  # Windows
    "VAF_LOG_DIR": str(SANDBOX / "logs"),
})

import vaf  # noqa: E402  (imported after the sandbox)
from vaf import BaseTool, ToolCaller  # noqa: E402

CHAT = "example-chat"
ALICE = "6f9619ff-8b86-d011-b42d-00c04fc964ff"      # a synthetic account


class EmptyTrash(BaseTool):
    """Something a person should confirm."""

    name = "empty_trash"
    description = "Pretend to empty the trash for good."
    permission_level = "dangerous"
    side_effect_class = "irreversible"
    parameters = {"type": "object", "properties": {}, "required": []}

    def run(self, **kwargs) -> str:
        return "(pretended to empty the trash)"


# ── your UI: it hears questions and answers them later, from its own thread ─────
# A listener runs on the thread that asked (the agent's) and must not block, so it
# only hands the notice over. Route it by notice.session_id / notice.user_scope_id:
# the question belongs to that chat and that account, never to everyone.
shown: "queue.Queue[vaf.ConfirmationNotice]" = queue.Queue()
asked = []


def ui_listener(notice):
    if notice.type == "gate_required":
        asked.append(notice.gate_id)
        shown.put(notice)


vaf.add_confirmation_listener(ui_listener)


def call_in_background(caller):
    box = {}
    worker = threading.Thread(target=lambda: box.update(out=caller.execute("empty_trash", {})))
    worker.start()
    return worker, box


caller = ToolCaller({"empty_trash": EmptyTrash()}, user_scope_id=ALICE, session_id=CHAT,
                    interactive=True, decide=vaf.wait_for_confirmation)

# 1. A question, shown and answered by its id.
worker, box = call_in_background(caller)
first = shown.get(timeout=10)
print(f"asked in {first.session_id}: may '{first.tool}' run? "
      f"(question {first.gate_id[:8]}...)")
vaf.answer_confirmation(first.session_id, "allow_once", gate_id=first.gate_id)
worker.join(10)
print("1. answered:", box["out"])

# 2. An answer from a dialog that is no longer open (another tab, an old screen) is
#    ignored: it names another question. Then the person cancels this one.
worker, box = call_in_background(caller)
second = shown.get(timeout=10)
stale = vaf.answer_confirmation(CHAT, "allow_always", gate_id=first.gate_id)
print("2. a stale answer was accepted:", stale)
print("   still open:", vaf.pending_confirmation(CHAT)["gate_id"] == second.gate_id)
vaf.answer_confirmation(CHAT, "cancel", gate_id=second.gate_id)
worker.join(10)
print("   cancelled:", box["out"])

# 3. Nobody to ask: a caller that is not interactive (an agent with no responder and no
#    chat behaves the same) is refused at once; no question is opened, nothing is shown.
nobody = ToolCaller({"empty_trash": EmptyTrash()}, user_scope_id=ALICE, interactive=False)
print("3. nobody to ask:", nobody.execute("empty_trash", {}))
# The refusal is written for the model ("Re-run interactively ..."). For you, the cure is a
# responder: an agent with one asks it, whatever VAF_NONINTERACTIVE says.
print("   to ask a person instead: agent.set_confirmation_responder(your_function)")
print("   or with vaf.wait_for_confirmation in its place, to answer later")
print("   questions the UI was shown in all:", len(asked))

vaf.remove_confirmation_listener(ui_listener)
