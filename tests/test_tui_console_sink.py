# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The narration channel, made subscribable: VAF's narration is an event of the port.

WHY THIS EXISTS: the engine narrates through `UI.event` (Router, Context, Memory), which
once only PRINTED. The full-screen lane needs those lines as data, and the web interface
shows them in a chat's step list. Every narration call publishes one `new_log` event, and
each audience is a listener of the port: the terminal printer (`vaf.cli.tui._print_narration`),
the terminal app, the web interface. Two invariants are pinned here: the helpers all go
through the one funnel, and app mode silences only the printer, so the app and the web still
hear every line.
"""
import pytest

from vaf.cli.tui import UI, _print_narration
from vaf.core import agent_events


@pytest.fixture(autouse=True)
def _port(monkeypatch):
    """The printer plus a recorder as the only listeners; app mode off."""
    seen = []
    monkeypatch.setattr(agent_events, "_listeners",
                        (_print_narration, lambda e: seen.append(e)))
    monkeypatch.setattr(UI, "_app_mode", False)
    monkeypatch.delenv("VAF_IN_WORKFLOW_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    return seen


def _lines(seen):
    return [(e.data["entry"]["source"], e.data["entry"]["message"], e.data["entry"]["level"])
            for e in seen if e.type == "new_log"]


def test_a_listener_receives_every_line(_port):
    UI.event("Router", "3 tools selected", style="info")
    assert _lines(_port) == [("Router", "3 tools selected", "info")]


def test_the_helper_methods_funnel_through_the_one_event(_port):
    """error/success/warning/info go through `UI.event` - one funnel, not five. A helper
    printing directly would silently vanish from every app-mode lane. MUTATION: print in
    `Narration.error` instead of calling `cls.event` - red."""
    UI.error("boom")
    UI.success("done")
    UI.warning("careful")
    UI.info("fyi")
    assert [(s, lvl) for s, _m, lvl in _lines(_port)] == [
        ("Error", "error"), ("Success", "success"), ("Warning", "warning"), ("Info", "info")]


def test_app_mode_silences_the_printer_not_the_listeners(_port, capsys):
    """While a full-screen app owns the terminal, the raw print must not fire - it would land
    inside (or after) the app's alternate screen - and every listener still hears the line.
    MUTATION: drop the app-mode check in `_print_narration` - red."""
    UI.set_app_mode(True)
    UI.event("Router", "APP_MODE_PROBE", style="info")
    assert "APP_MODE_PROBE" not in capsys.readouterr().out
    assert _lines(_port) == [("Router", "APP_MODE_PROBE", "info")]


def test_default_state_prints(capsys):
    """No app mode - the state of every non-TUI lane, always."""
    UI.event("Router", "DEFAULT_PROBE", style="info")
    assert "DEFAULT_PROBE" in capsys.readouterr().out


def test_a_raising_listener_never_breaks_the_line(monkeypatch, capsys):
    """The listener polarity: a broken observer must not fail a run or starve its neighbour."""
    def _boom(event):
        raise RuntimeError("broken listener")

    seen = []
    monkeypatch.setattr(agent_events, "_listeners",
                        (_boom, _print_narration, lambda e: seen.append(e.type)))
    UI.event("Router", "RAISING_LISTENER_PROBE", style="info")
    assert seen == ["new_log"]
    assert "RAISING_LISTENER_PROBE" in capsys.readouterr().out
