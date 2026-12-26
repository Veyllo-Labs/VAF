# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A terminal attached to the service never loads the engine.

The service runs the agent, so the terminal does not need `vaf.core.agent` and would only pay
for it in memory and start time. The whole start runs in a process of its own,
from the command line's entry point to the opened chat and the running app, with
`attach_harness.FakeService` for the service.
"""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_START = """
    import sys
    import vaf.main
    def loaded():
        return [m for m in ("vaf.core.agent", "vaf.framework") if m in sys.modules]
    assert loaded() == [], "vaf.main"
    import vaf.cli.cmd.run as run_mod
    import vaf.cli.cmd.update as update_mod
    import vaf.cli.gate as gate
    import vaf.core.instance as instance
    from vaf.cli.tui_app import app as app_mod, service_bridge as sb
    from vaf.harness import ws_client
    from attach_harness import FakeService

    instance.find_service = lambda: instance.Instance(pid=1, mode="tray")
    instance.wait_until_serving = lambda *a, **k: instance.SERVING
    gate.is_interactive = lambda: True
    gate.require_admin_password = lambda *a, **k: True
    update_mod.update_notice = lambda: ""
    sb.mint_token = lambda: ("tok", lambda: None)
    service = FakeService()
    ws_client.ServiceSocket.connect = classmethod(lambda cls, token, **k: service)

    class App(app_mod.VafApp):
        def run(self):
            import asyncio
            async def _go():
                async with self.run_test(size=(110, 32)) as pilot:
                    await pilot.pause()
            asyncio.run(_go())
            assert self._bridge.attached and self._bridge.session.id == service.new_id
            assert loaded() == [], "the attached start"
            print("ATTACHED")
    app_mod.VafApp = App
    sys.argv = ["vaf", "run"]
    vaf.main.main()
"""


def test_the_attached_start_loads_no_engine(tmp_path):
    """MUTATION: import the agent at the module level of vaf/cli/cmd/run.py again - red."""
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "c"), XDG_DATA_HOME=str(tmp_path / "d"),
               XDG_CACHE_HOME=str(tmp_path / "k"), XDG_STATE_HOME=str(tmp_path / "s"),
               LOCALAPPDATA=str(tmp_path / "d"), APPDATA=str(tmp_path / "c"),
               VAF_SKIP_DEP_CHECK="1",
               PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT), str(ROOT / "tests"),
                                                         os.environ.get("PYTHONPATH")))))
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(_START)], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=180)
    assert done.returncode == 0 and "ATTACHED" in done.stdout, done.stdout + done.stderr
