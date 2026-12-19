# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The LAN-enable crash regression.

Enabling LAN/server mode writes SEVERAL config keys in ONE save (local_network_enabled +
local_network_tls_enabled + local_network_https_port + ...). The tray's config observer fires once per
changed key. The old code spawned one restart thread per key, so the whole burst ran CONCURRENTLY —
multiple threads tearing down the same FrontendManager singleton and the global uvicorn server at the
same instant. That race is the untraceable hard crash users hit on "Apply Change".

_schedule_network_restart must collapse such a burst into a SINGLE restart, while still running a second
restart for a genuinely later change (so it doesn't over-coalesce and ignore real updates).
"""
import time

import vaf.tray as tray


def _drive(keys, gap=0.02):
    for k in keys:
        tray._schedule_network_restart(k, True)
        time.sleep(gap)


def test_key_change_burst_coalesces_into_one_restart(monkeypatch):
    calls = []
    # Replace the real (process-killing) restart with a short stand-in that records each invocation.
    monkeypatch.setattr(tray, "_do_network_restart", lambda key, value: (calls.append(key), time.sleep(0.2)))

    # Simulate one 'enable LAN' save flipping four keys in rapid succession.
    _drive([
        "local_network_enabled",
        "local_network_tls_enabled",
        "local_network_https_port",
        "local_network_port",
    ])

    # Wait past the debounce window + the stand-in restart.
    time.sleep(1.8)
    assert len(calls) == 1, f"burst should coalesce into one restart, got {len(calls)}: {calls}"


def test_separated_changes_each_restart(monkeypatch):
    calls = []
    monkeypatch.setattr(tray, "_do_network_restart", lambda key, value: (calls.append(key), time.sleep(0.2)))

    tray._schedule_network_restart("local_network_enabled", False)
    time.sleep(1.8)  # let the first restart fully complete
    tray._schedule_network_restart("local_network_enabled", True)
    time.sleep(1.8)

    assert len(calls) == 2, f"two separated changes should each restart, got {len(calls)}: {calls}"


def test_the_restart_restarts_only_the_backend_and_navigates_to_its_port(monkeypatch):
    """The backend serves the web interface, so a network restart restarts the backend alone
    and sends the window to the web interface's address once it answers: 8005 with TLS on,
    8001 without. MUTATION: restore a frontend stop/start call; navigate to 3000 - red."""
    import subprocess

    from vaf.core.config import Config
    from vaf.harness import desktop_window
    spawned, restarts, navigated, asked = [], [], [], []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: spawned.append(a))
    monkeypatch.setattr(tray, "restart_backend_server", lambda: restarts.append(1) or True)
    monkeypatch.setattr(desktop_window, "navigate", navigated.append)

    def _answers(url, timeout=None):
        asked.append(url)

        class _Answer:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _Answer()

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", _answers)
    real = Config.get.__func__      # once: a wrapper must never wrap the previous wrapper
    for tls, port in ((True, 8005), (False, 8001)):
        monkeypatch.setattr(Config, "get", classmethod(
            lambda cls, key, default=None, _tls=tls: _tls if key == "local_network_tls_enabled"
            else real(cls, key, default)))
        tray._do_network_restart("local_network_tls_enabled", tls)
        assert navigated[-1] == f"http://127.0.0.1:{port}"
        assert asked[-1] == f"http://127.0.0.1:{port}/api/version"
    assert restarts == [1, 1] and spawned == []
    source = (tray.__file__ and open(tray.__file__, encoding="utf-8").read())
    assert "frontend_manager" not in source and "FrontendManager" not in source
