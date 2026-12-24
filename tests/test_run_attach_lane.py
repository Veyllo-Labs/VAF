# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf run --attach` on the command line (vaf/cli/cmd/run.py).

`--attach` refuses, each with one sentence and exit 1, before anything starts: with `--web`,
with `--classic`, with `--local`, without `websockets`, and when no VAF service runs. It never
falls back to the in-process lane. What plain `vaf run` does is in
tests/test_run_default_attach.py. Each test names the mutation it catches.
"""
from types import SimpleNamespace

import click
import pytest
from typer.testing import CliRunner


@pytest.fixture
def lane(monkeypatch):
    """`vaf run` with every start-up seam recorded: the full-screen app, the door, the token,
    the socket, the agent and the service lookup."""
    import vaf.cli.cmd.run as run_mod
    import vaf.cli.cmd.update as update_mod
    import vaf.cli.gate as gate
    import vaf.core.instance as instance_mod
    import vaf.cli.tui_app.app as app_mod
    from vaf import CoreAgent
    from vaf.auth import sessions
    from vaf.harness import ws_client

    rec = SimpleNamespace(run_tui=[], door=0, mint=0, connect=0, agents=0, service=None)
    monkeypatch.setattr(update_mod, "update_notice", lambda: "")
    monkeypatch.setattr(app_mod, "run_tui", lambda **k: rec.run_tui.append(k))

    def _door(*a, **k):
        rec.door += 1
        return True
    monkeypatch.setattr(gate, "require_admin_password", _door)

    async def _mint(*a, **k):
        rec.mint += 1
        return ("t", "s")
    monkeypatch.setattr(sessions, "mint_terminal_token", _mint)

    def _connect(cls, *a, **k):
        rec.connect += 1
        raise AssertionError("no socket may be opened")
    monkeypatch.setattr(ws_client.ServiceSocket, "connect", classmethod(_connect))

    def _agent(self, *a, **k):
        rec.agents += 1
        raise AssertionError("no agent may be built")
    monkeypatch.setattr(CoreAgent, "__init__", _agent)
    monkeypatch.setattr(instance_mod, "find_service", lambda: rec.service)
    monkeypatch.setattr(instance_mod, "_vaf_starting", lambda: False)
    monkeypatch.setattr(instance_mod, "port_held_by_another", lambda: False)
    # The lane's own check of the server extra sees websockets installed, also on an install
    # without it; the test about that check hides it again.
    import importlib.util
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: (
        SimpleNamespace(name=name) if name == "websockets" else real_find_spec(name, *a, **k)))
    from vaf.core.config import Config
    real_get = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: "app" if key == "tui_mode" else real_get(key, default)))

    def invoke(*args):
        result = CliRunner().invoke(run_mod.app, list(args))
        return SimpleNamespace(exit_code=result.exit_code,
                               output=click.unstyle(result.output))     # `-s` in a terminal
    rec.invoke = invoke
    return rec


def _nothing_started(lane):
    assert lane.run_tui == [] and lane.door == 0 and lane.mint == 0
    assert lane.connect == 0 and lane.agents == 0


def test_attach_without_service_exits_before_anything(lane):
    """MUTATION: look for the service after the door; fall back to the in-process lane -
    red."""
    from vaf.core.instance import Instance
    lane.service = None
    result = lane.invoke("--attach")
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "No VAF service runs on this machine" in said
    assert "`vaf start`" in said and "`vaf tray`" in said and "`vaf run --local`" in said
    _nothing_started(lane)
    # With the service found, the app starts attached, with the chat asked for.
    lane.service = Instance(pid=4242, mode="tray")
    result = lane.invoke("--attach", "--session", "web_chat-ab12cd34")
    assert result.exit_code == 0, result.output
    assert lane.run_tui[0]["attach"] is True
    assert lane.run_tui[0]["session_id"] == "web_chat-ab12cd34"


@pytest.mark.parametrize("flag, words", [
    ("--web", "--attach and --web do not go together"),
    ("--classic", "the plain prompt (--classic) does not attach"),
    ("--local", "--local and --attach do not go together"),
])
def test_attach_refuses_web_classic_and_local(lane, flag, words):
    """MUTATION: drop one of the combination checks - red."""
    from vaf.core.instance import Instance
    lane.service = Instance(pid=4242, mode="tray")
    result = lane.invoke("--attach", flag)
    assert result.exit_code == 1
    assert words in " ".join(result.output.split())
    _nothing_started(lane)


def test_attach_needs_websockets(lane, monkeypatch):
    """Only `websockets` hidden. MUTATION: drop the check - red."""
    import importlib.util

    from vaf.core.instance import Instance
    lane.service = Instance(pid=4242, mode="tray")
    real = importlib.util.find_spec                   # the fixture's, which knows websockets
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == "websockets" else real(name, *a, **k))
    result = lane.invoke("--attach")
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "needs the package websockets" in said and 'pip install "vaf[server]"' in said
    _nothing_started(lane)


def test_help_names_the_flags(lane):
    result = lane.invoke("--help")
    assert result.exit_code == 0 and "--attach" in result.output and "--local" in result.output
