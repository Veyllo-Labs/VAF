# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The terminal's answer to "allow this tool?", as a confirmation responder.

The classic prompt lane (`vaf run --classic`) has no chat a dialog could be routed to, so it
asks on the terminal it runs in. It registers this function on its agent with
``set_confirmation_responder``, exactly as an application registers its own UI; the engine
itself never prompts a terminal.
"""


def terminal_confirmation(tool_name, reason, preview=None, choices=None) -> str:
    """Ask on the terminal and return the decision; anything not offered is "cancel"."""
    from vaf.cli.ui import UI

    UI.event("Security", f"Tool '{tool_name}' requires confirmation. {reason}", style="warning")
    # Show the arguments, not only the tool name: the person approves a call, and the call
    # is the tool plus what it is given.
    try:
        if isinstance(preview, dict) and preview.get("text"):
            from vaf.core.arg_preview import preview_notes
            UI.event("Security", f"Arguments: {preview['text']}", style="warning")
            _notes = preview_notes(preview)
            if _notes:
                UI.event("Security", f"({_notes})", style="warning")
    except Exception:
        pass
    # Only the answers the gate offers (a forced question has no standing answer).
    _offered = tuple(choices or ("allow_once", "allow_chat", "allow_always", "cancel"))
    _labels = [label for decision, label in (("allow_once", "[o]nce"),
                                             ("allow_chat", "[t]his chat"),
                                             ("allow_always", "[a]lways"))
               if decision in _offered]
    _raw = UI.prompt(f"Allow? {' / '.join(_labels + ['[c]ancel'])}: ").strip().lower()
    _choice = {"o": "allow_once", "once": "allow_once",
               "t": "allow_chat", "chat": "allow_chat",
               "a": "allow_always", "always": "allow_always"}.get(_raw, "cancel")
    return _choice if _choice in _offered else "cancel"
