# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Where a supported Python cannot run what a test drives, said once.

The supported range is 3.10 to 3.13 on Linux, macOS and Windows, and inside it the standard
library is not one thing: macOS and Windows get 3.10.11 and 3.11.9 from python.org's last
installers of those series, and a distribution may ship an early patch release. A test that
reaches a stdlib feature those builds lack does not find a defect there, it stops at the
missing name. The nightly matrix found two such classes on its 3.10 and 3.11 jobs:

  * tarfile without the "data" filter (3.10 before 3.10.12, 3.11 before 3.11.4; Debian 12
    ships 3.11.2). VAF refuses to unpack a tar archive without it, so a test that installs
    from one stops at that refusal before anything it checks happens. The refusal itself is
    pinned by tests that simulate the old tarfile on every host and stay unmarked.
  * os.set_blocking, which Windows has only from 3.12. folder_mount.run_guarded calls it, and
    its only entry is namespace_available(), which needs Linux and bubblewrap; the tests make
    that lane available on any host, so on Windows before 3.12 they die on the missing name.

And one is a package: browser-use needs Python 3.11, so requirements.txt leaves it out on 3.10,
and with it cdp_use, the browser protocol client VAF imports from it. scripts/hostile_env.py
hides both and says so in VAF_SIMULATED_PY310_PACKAGES.

Named boundary: run_guarded keeps calling os.set_blocking without a fallback. Its lane runs
on Linux only, so a fallback there would be dead code written for tests;
tests/test_windows_path_hygiene.py section 25 keeps every lane patch going through
namespace_lane_on below, which skips where the name is missing.
"""
import os
import sys
import tarfile

import pytest

NEEDS_TAR_DATA_FILTER = pytest.mark.skipif(
    not hasattr(tarfile, "data_filter"),
    reason="this Python's tarfile has no data filter (3.10.11, the last macOS and Windows "
           "installer of 3.10, and Debian 12's 3.11.2 among them): VAF refuses to unpack a "
           "tar archive here, so the install stops before anything this test checks happens; "
           "the refusal tests pin that refusal")

# Not importorskip: on 3.11 and later the package is a requirement, and a missing one must
# fail the test instead of skipping it.
NEEDS_CDP_CLIENT = pytest.mark.skipif(
    sys.version_info < (3, 11) or os.environ.get("VAF_SIMULATED_PY310_PACKAGES") == "1",
    reason="browser-use needs Python 3.11, and cdp_use comes with it: render_check has no "
           "browser protocol client on 3.10")


def namespace_lane_on(monkeypatch, *, shell=True, git=False, starts=True):
    """Make the Linux-only namespace lane available on any host: ``shell`` for the coder's
    jailed shell (workspace_exec._bwrap_available), ``git`` for the git runner
    (folder_mount.namespace_available). The ONE place a test turns the lane on, so the skip
    below cannot be forgotten: folder_mount.run_guarded calls os.set_blocking, which Windows
    has only from Python 3.12, and in the product its only entry is namespace_available(),
    which is false off Linux. ``starts=False`` is for a test that asserts the lane refuses
    before anything starts: it never reaches run_guarded, so it runs on every Python (and
    goes red there, not silently, if it ever does reach it)."""
    if starts and not hasattr(os, "set_blocking"):
        pytest.skip("os.set_blocking is missing (Windows before Python 3.12): "
                    "folder_mount.run_guarded needs it, and its lane runs on Linux only")
    if shell:
        from vaf.tools import workspace_exec
        monkeypatch.setattr(workspace_exec, "_bwrap_available", lambda: True)
    if git:
        from vaf.core import folder_mount
        monkeypatch.setattr(folder_mount, "namespace_available", lambda: True)


def starting_run(ran, *, start=True):
    """A stand-in for `workspace_exec._run`: records each argv in ``ran`` and reports a start
    the way the folder guard does, one byte into the started pipe, unless ``start`` is False
    (folder_mount.run_guarded repeats a start without it)."""
    def _run(argv, hard_timeout, **kwargs):
        ran.append(argv)
        if start:
            for fd in kwargs.get("pass_fds", ()):
                os.write(fd, b"x")
        return 0, "ok", ""
    return _run
