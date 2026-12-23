# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Public marker constants for special engine return values.

The engine communicates handled failures and control-flow outcomes as
STRINGS inside the normal return channel (docs/CORE_AGENT.md, return
contract). Embedders used to copy those literals out of the docs; compare
against these constants instead so your handling cannot silently break.

Usage:

    from vaf import Agent, markers

    answer = agent.run("...")
    if answer.startswith(markers.SYSTEM_LOG_ONLY):
        ...  # handled failure, not a real answer

The values are pinned against the engine source by
tests/test_markers_sync.py: renaming a literal in the engine without
updating it here fails CI (Rule-2 guard instead of a second silent copy).
"""

# Handled degradation after exhausted internal retries; prefix of the
# returned status string, not a real answer.
SYSTEM_LOG_ONLY = "[SYSTEM_LOG_ONLY]"

# The user (or a stop request) ended the turn. The return carries it exactly
# when the stopped round wrote no answer text (nothing, or only reasoning),
# after any answers the turn had already given. A mid-stream stop that
# already produced answer text returns that text, cleaned, instead, and an
# answer may quote the marker: `last_turn.stopped` is what says that a turn
# was stopped.
GENERATION_STOPPED = "[Generation stopped by user]"

# Loop protection ended the turn (wall clock, tool-turn budget or the daily
# spend cap). The returned string is the marker behind a warning emoji, so a
# plain startswith() misses it. Match by substring: that is the safe side for
# a caller that only has the text, because it also catches a reply that quotes
# the marker. The engine's own check is stricter, the marker at the start
# after that emoji (vaf.core.completion.is_stop_note), since it must let an
# answer that explains the marker through.
LOOP_PROTECTION = "[LOOP_PROTECTION]"

# A delegated sub-agent task was accepted and runs asynchronously; the rest
# of the string is a human-readable status.
ASYNC_ACK = "[ASYNC_ACK]"

# A confirmation-gated tool was refused in non-interactive mode; appears in
# TOOL RESULTS (event sink / history), not as the run() return value.
TOOL_CONFIRMATION_REQUIRED = "requires confirmation"

__all__ = [
    "SYSTEM_LOG_ONLY",
    "GENERATION_STOPPED",
    "LOOP_PROTECTION",
    "ASYNC_ACK",
    "TOOL_CONFIRMATION_REQUIRED",
]
