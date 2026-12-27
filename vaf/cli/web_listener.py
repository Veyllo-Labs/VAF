# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Install VAF's web interface as an event listener in a CLI process.

What the browser shows of an agent's work (tool cards, the context panels, the files and
documents a tool announces with ``vaf.announce_file`` / ``vaf.announce_document``, the live
views of the sub-agents and the browser, the Workflow Runtime panel, the document panel, a
piped sub-agent's output lines and VAF's narration lines) reaches it through the listener
``vaf.harness.web_interface`` registers when it is imported. The engine and
its tools no longer import that module on their own, so every CLI lane that runs an agent or
a tool installs it here before the first one runs: the interactive agent (``vaf run`` and the
lanes built on ``_make_cli_agent``), a sub-agent process (``vaf subagent run``), a
background workflow (``vaf workflow run``) and the two commands that run automations
(``vaf automation run`` and ``vaf automation start``, whose result bubble is an event too).
Without it, a file a coder, research or document sub-agent writes would silently never reach
the chat. Outside the server the listener posts each file to the server's
/api/workflow/update, which delivers it there, relays a live view to /api/subagent/stream,
and posts the workflow and document panels' frames and a sub-agent's output lines to
/api/subagent/stream synchronously, in publish order; the file's record is written by
``announce_file`` itself.
"""
import logging


def install_web_listener() -> None:
    """Import the web interface, which registers its listener. A slim install has no web
    UI and nothing to install: there ``fastapi``, the one package of the ``[server]`` extra
    that module imports itself, is what is missing. Anything else is a defect (a broken
    install, a module that breaks on import), so it is said, a warning on ``vaf.cli``, and the
    lane still starts, without the web UI's view of this process's agents."""
    try:
        import vaf.harness.web_interface  # noqa: F401
    except Exception as exc:                                      # noqa: BLE001
        if isinstance(exc, ModuleNotFoundError) and exc.name == "fastapi":
            return
        logging.getLogger("vaf.cli").warning(
            "web UI listener not installed, so the web UI will not show what this process "
            "does (tool cards, files, context): %s", exc)
