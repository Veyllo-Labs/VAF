# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The MAIN app must never believe it is a sub-agent child.

Measured live: the backend was restarted from the terminal a finished coder
child had run in, inherited VAF_IN_SUBAGENT_TERMINAL=1 plus the child's stale
task id, and from then on every coder ran invisibly in-process under that
stale id while the event bridge took the child branch inside the main process.
Rule 4.5 guards these markers within a process; this suite pins the guard at
process BIRTH and the two main entry points that must call it.
"""
from pathlib import Path

from vaf.core.platform import _SUBAGENT_ENV_MARKERS, scrub_inherited_subagent_env

ROOT = Path(__file__).resolve().parents[1]


_MARKERS_A_CHILD_LEAVES_BEHIND = (
    "VAF_IN_SUBAGENT_TERMINAL", "VAF_TASK_ID", "VAF_AGENT_TYPE",
    "VAF_SPAWN_MODE", "VAF_PARENT_CWD", "VAF_SESSION_ID", "VAF_ROOM_ID",
    "VAF_CONVERSATION_ID", "VAF_TERMINAL_TITLE", "VAF_WORK_FOLDER",
    "VAF_BACKGROUND_RUN", "VAF_BACKGROUND_RUN_ID",
)


def test_every_inherited_child_marker_is_scrubbed(monkeypatch):
    """MUTATION: drop VAF_IN_SUBAGENT_TERMINAL (or any sibling) from the list.

    One surviving marker is enough to relapse: the terminal flag alone flips
    the bridge into the child branch and suppresses every spawn. The keys are
    OUR OWN list on purpose - seeding from the module's would let a shrunken
    module list pass vacuously (it did, in this test's first version)."""
    for key in _MARKERS_A_CHILD_LEAVES_BEHIND:
        monkeypatch.setenv(key, "stale-value")
    scrub_inherited_subagent_env()
    import os
    for key in _MARKERS_A_CHILD_LEAVES_BEHIND:
        assert os.environ.get(key) is None, f"{key} survived the birth scrub"


def test_the_two_lists_name_the_same_markers():
    """The list above is written by hand, so a marker added to the module alone was scrubbed by
    nobody's test: dropped again, the suite stayed green. MUTATION: drop or add a marker in
    `_SUBAGENT_ENV_MARKERS` - red."""
    assert set(_SUBAGENT_ENV_MARKERS) == set(_MARKERS_A_CHILD_LEAVES_BEHIND)


def test_a_clean_environment_stays_untouched(monkeypatch):
    for key in _SUBAGENT_ENV_MARKERS:
        monkeypatch.delenv(key, raising=False)
    scrub_inherited_subagent_env()  # must not raise, must not invent keys
    import os
    assert all(os.environ.get(k) is None for k in _SUBAGENT_ENV_MARKERS)


def test_the_tray_scrubs_at_birth():
    """MUTATION: remove the call from the tray's run_app - red."""
    tray_src = (ROOT / "vaf" / "tray.py").read_text(encoding="utf-8")
    tray_head = tray_src.split("def run_app():", 1)[1][:600]
    assert "scrub_inherited_subagent_env()" in tray_head, (
        "the tray's run_app no longer scrubs inherited child markers")


def test_a_headless_service_is_no_sub_agent(monkeypatch):
    """`vaf start` and `vaf run --web` start the headless service with the terminal's
    environment, and a terminal a finished coder ran in still has the markers. The real
    `run_headless`, stopped at its singleton check. MUTATION: remove the call from run_headless,
    or make it after the singleton check - red."""
    import os

    import vaf.tray as tray
    for key in _MARKERS_A_CHILD_LEAVES_BEHIND:
        monkeypatch.setenv(key, "1")
    monkeypatch.setattr(tray, "clear_log", lambda: None)
    monkeypatch.setattr(tray.Config, "add_observer", staticmethod(lambda *a: None))
    monkeypatch.setattr(tray, "_seed_network_config", lambda: None)
    monkeypatch.setattr(tray, "_config_file_poll_loop", lambda: None)
    seen = []
    monkeypatch.setattr(tray, "check_singleton", lambda: seen.append(
        [k for k in _MARKERS_A_CHILD_LEAVES_BEHIND if k in os.environ]))
    tray.run_headless()
    assert seen == [[]]
