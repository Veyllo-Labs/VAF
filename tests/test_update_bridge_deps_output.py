# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf update` shows one warning when the WhatsApp packages cannot be installed, not npm's output.

Measured before, in a process without a log handler (the update's own): the bridge logs the full
npm output as an error, Python's last-resort handler prints it to stderr, and a person read npm's
paths and its cache log above the warning. A failed swap printed both folders the same way.
Runs in a child process, because pytest installs log handlers of its own; npm is a stub.
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_CHILD = textwrap.dedent('''
    import json, logging, os, sys
    from pathlib import Path
    from types import SimpleNamespace

    from vaf.api import whatsapp_bridge as wa
    from vaf.cli.cmd import update as upd
    from vaf.core import node_runtime

    case, node_dir = sys.argv[1], Path(sys.argv[2])
    wa._wa_bridge_path = lambda: node_dir / "wa-bridge.js"
    wa.bridge_deps_drift = lambda: [node_runtime.NpmDrift("node_modules/a", "1", "2")]
    node_runtime.find = lambda name, **k: "/usr/bin/npm" if name == "npm" else None
    node_runtime.child_env = lambda *a, **k: dict(os.environ)
    package = Path("node_modules/@whiskeysockets/baileys/package.json")

    def npm(cmd, **kwargs):
        if case == "npm":
            return SimpleNamespace(returncode=1, stdout="", stderr=(
                "npm error code ENOTFOUND\\nnpm error A complete log: /home/user/.npm/_logs/x-debug-0.log\\n"))
        target = Path(kwargs["cwd"]) / package
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({"version": "7.3.1"}))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    wa.subprocess = SimpleNamespace(run=npm, TimeoutExpired=TimeoutError, CREATE_NO_WINDOW=0)
    if case == "swap":
        def replace(src, dst):
            raise PermissionError(13, "Access is denied", str(src))
        wa.os = SimpleNamespace(**{**vars(os), "replace": replace})
    shown = []
    upd.UI.warning = lambda m, *a, **k: shown.append(["warning", m])
    upd.UI.info = lambda m, *a, **k: shown.append(["info", m])
    log = logging.getLogger("vaf.api.whatsapp_bridge")
    before = (log.propagate, list(log.handlers))
    upd._install_bridge_deps()
    print("RESULT " + json.dumps({"shown": shown, "restored": (log.propagate, list(log.handlers)) == before}))
''')


@pytest.mark.parametrize("case", ["npm", "swap"])
def test_the_update_warns_once_and_names_the_log(tmp_path, case):
    """MUTATION: leave the bridge's logger attached - npm's lines (or the folders) on stderr, red;
    log through `describe_error` in the swap - red; do not put the logger back - red; drop the
    path - red."""
    home, node_dir, logs = tmp_path / "home", tmp_path / "whatsapp_node", tmp_path / "logs"
    home.mkdir()
    node_dir.mkdir()
    (node_dir / "wa-bridge.js").write_text("", encoding="utf-8")
    (node_dir / "package.json").write_text('{"name": "x"}', encoding="utf-8")
    (node_dir / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {
        "node_modules/@whiskeysockets/baileys": {"version": "7.3.1"}}}), encoding="utf-8")
    if case == "swap":
        (node_dir / "node_modules").mkdir()
    env = dict(os.environ)
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_DATA_HOME=str(home / ".local" / "share"), XDG_CACHE_HOME=str(home / ".cache"),
               LOCALAPPDATA=str(home / ".local" / "share"), APPDATA=str(home / ".config"),
               VAF_LOG_DIR=str(logs), PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8",
               PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    child = subprocess.run([sys.executable, "-c", _CHILD, case, str(node_dir)], env=env, cwd=str(tmp_path),
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
    lines = [ln for ln in child.stdout.splitlines() if ln.startswith("RESULT ")]
    assert lines, child.stderr[-2000:]
    out = json.loads(lines[0][len("RESULT "):])
    assert child.stderr == ""
    (log,) = logs.glob("whatsapp_qr_*.log")
    (warned, text), details = out["shown"]
    assert warned == "warning" and details == ["info", f"Details: {log}"]
    reason = "(ENOTFOUND)" if case == "npm" else "could not replace node_modules: "
    assert reason in text and "_logs" not in text and ".deps-staging" not in text
    assert ("/home/user/.npm/_logs" if case == "npm" else str(node_dir)) in log.read_text(encoding="utf-8")
    assert out["restored"] is True
