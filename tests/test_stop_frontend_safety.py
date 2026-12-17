# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""stop_frontend must never take the tray down with the frontend.

The "Killed" right after "Stopping frontend..." crash was os.killpg signalling the TRAY's own process
group: a silently-dead frontend's PID gets recycled (or shares our group), and killpg on it hits VAF
itself. These tests pin the two safety rules: reap-if-dead (never killpg a possibly-recycled PID), and
never killpg our own group.
"""
import os
import types

import pytest

import vaf.harness.frontend_manager as fmmod
from vaf.harness.frontend_manager import FrontendManager

# os.killpg / os.getpgid are POSIX-only; on Windows stop_frontend takes the
# taskkill branch and never reaches them. These process-group safety tests
# patch os.killpg directly, so skip them where the attribute does not exist.
_posix_only = pytest.mark.skipif(
    not hasattr(os, "killpg"), reason="os.killpg is POSIX-only"
)


class _FakeProc:
    def __init__(self, alive=True, pid=777777):
        self._alive = alive
        self.pid = pid
        self.terminated = False
        self.killed = False

    def poll(self):
        return None if self._alive else 0

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def _fm(proc, monkeypatch):
    fm = FrontendManager()
    fm.process = proc
    fm.port = 0  # falsy → skip the port-wait / lsof cleanup paths
    monkeypatch.setattr(fmmod.platform, "system", lambda: "Linux")
    monkeypatch.setattr(fmmod.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr=""))
    monkeypatch.setattr(fm, "get_port_file", lambda: "/nonexistent/vaf-port", raising=False)
    return fm


@_posix_only
def test_dead_frontend_is_reaped_never_killpg(monkeypatch):
    calls = []
    monkeypatch.setattr(fmmod.os, "killpg", lambda pgid, sig: calls.append((pgid, sig)))
    monkeypatch.setattr(fmmod.os, "getpgid", lambda pid: 4242)
    fm = _fm(_FakeProc(alive=False), monkeypatch)
    fm.stop_frontend(wait_for_exit=False)
    assert calls == []  # dead → reap only


@_posix_only
def test_never_killpg_when_frontend_shares_our_group(monkeypatch):
    calls = []
    monkeypatch.setattr(fmmod.os, "killpg", lambda pgid, sig: calls.append((pgid, sig)))
    monkeypatch.setattr(fmmod.os, "getpgid", lambda pid: 1234)  # proc.pid AND 0 → same group
    proc = _FakeProc(alive=True)
    fm = _fm(proc, monkeypatch)
    fm.stop_frontend(wait_for_exit=False)
    assert calls == []          # must NOT killpg our own group
    assert proc.terminated      # only its own PID was signalled


@_posix_only
def test_killpg_only_when_frontend_is_isolated(monkeypatch):
    proc = _FakeProc(alive=True, pid=777)
    calls = []
    monkeypatch.setattr(fmmod.os, "killpg", lambda pgid, sig: calls.append((pgid, sig)))
    monkeypatch.setattr(fmmod.os, "getpgid", lambda pid: 555 if pid == 777 else 1234)
    fm = _fm(proc, monkeypatch)
    fm.stop_frontend(wait_for_exit=False)
    assert calls and calls[0][0] == 555   # killed the frontend's OWN group, not ours


def _lsof_cleanup(monkeypatch, listeners):
    """Run stop_frontend's port cleanup with `listeners` as lsof's answer; the pids `kill -9`
    was run on."""
    kill_targets = []

    def fake_run(cmd, *a, **k):
        if cmd[:2] == ["lsof", "-ti"]:
            assert "-sTCP:LISTEN" in cmd  # only LISTENERS, never connected clients
            stdout = "".join(f"{pid}\n" for pid in listeners)
            return types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        if cmd[:2] == ["kill", "-9"]:
            kill_targets.append(cmd[2])
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        return types.SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(fmmod.platform, "system", lambda: "Linux")
    monkeypatch.setattr(fmmod.subprocess, "run", fake_run)
    fm = FrontendManager()
    fm.process = _FakeProc(alive=False)  # frontend already dead → straight to the port cleanup
    fm.port = 3000                       # truthy → run the lsof cleanup
    monkeypatch.setattr(fm, "is_port_in_use", lambda p: False, raising=False)
    monkeypatch.setattr(fm, "get_port_file", lambda: "/nonexistent/vaf-port", raising=False)
    fm.stop_frontend(wait_for_exit=False)
    return kill_targets


def test_lsof_port_cleanup_never_kills_our_own_pid(monkeypatch):
    """The real "Killed on every live restart" bug: the tray is CONNECTED to :3000 (its proxy forwards
    there + the webview renders it), so `lsof -ti :3000` returned the tray's own pid and `kill -9` took
    VAF down. The cleanup must use -sTCP:LISTEN and skip our own pid and our own process group.

    Every pid here is derived from ours and the process groups are stubbed: a hardcoded "foreign"
    pid can be a live thread of this very test run on a busy machine, which the own-group skip then
    rightly spares. MUTATION: drop -sTCP:LISTEN; drop the kill; drop the own-group skip - red."""
    my_pid = os.getpid()
    webview = my_pid + 1    # shares our process group: must never be killed
    listener = my_pid + 2   # a genuine leftover listener in a foreign group: must be killed
    our_group, foreign_group = 4242, 4343
    monkeypatch.setattr(fmmod.os, "getpgid",
                        lambda pid: our_group if pid in (0, my_pid, webview) else foreign_group,
                        raising=False)

    kill_targets = _lsof_cleanup(monkeypatch, [my_pid, webview, listener])

    assert kill_targets == [str(listener)]


def test_lsof_port_cleanup_spares_our_pid_without_a_process_group(monkeypatch):
    """Where the process group cannot be read (Windows has no getpgid), the own-pid rule alone
    keeps the tray alive. MUTATION: drop the own-pid skip - red."""
    my_pid = os.getpid()
    listener = my_pid + 2

    def no_group(pid):
        raise OSError("no process groups here")

    monkeypatch.setattr(fmmod.os, "getpgid", no_group, raising=False)

    kill_targets = _lsof_cleanup(monkeypatch, [my_pid, listener])

    assert kill_targets == [str(listener)]
