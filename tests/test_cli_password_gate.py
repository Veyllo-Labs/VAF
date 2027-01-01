# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The terminal door, and the lanes that must never see it.

The shield model has one rule that is easy to break by accident: everything
running INSIDE keeps working unattended. A password prompt that leaks into the
tray, the headless runner, a sub-agent spawn or a cron-driven automation does
not make anything safer - it makes an unattended machine stop working after a
reboot, which is the one outcome the design rules out. So the tests that matter
most here are the negative ones.
"""
import json

import pytest

from vaf.auth import owner_password
from vaf.cli import gate


@pytest.fixture(autouse=True)
def _locked():
    gate._unlocked = False
    yield
    gate._unlocked = False


@pytest.fixture
def stored_hash(monkeypatch):
    from vaf.auth.crypto import hash_password

    value = hash_password("correct horse")
    monkeypatch.setattr("vaf.auth.owner_password.stored_hash", lambda: (value, False))
    return value


# ── the lanes that must never be prompted ───────────────────────────────────────

def test_a_non_interactive_lane_is_never_prompted(monkeypatch, stored_hash):
    """`vaf run -p`, cron, systemd, a pipe: no tty, no prompt, no blocking."""
    monkeypatch.setattr(gate, "is_interactive", lambda: False)
    monkeypatch.setattr(gate.getpass, "getpass", _explode)

    assert gate.require_admin_password() is True


def test_the_agents_own_command_never_opens_the_door(monkeypatch, stored_hash):
    """host_bash and python_exec have no terminal, and "no terminal" opened the door, so any
    account's agent ran `vaf session export`, `vaf outbox send` or `vaf secrets` as the
    machine owner. The mark refuses it before the gate setting, the escape hatch and the
    terminal check. MUTATION: drop the refuse_agent_command check - red."""
    from vaf.core.processes import AGENT_COMMAND_ENV
    monkeypatch.setattr(gate.getpass, "getpass", _explode)
    monkeypatch.setenv(AGENT_COMMAND_ENV, "1")
    for interactive in (False, True):
        monkeypatch.setattr(gate, "is_interactive", lambda i=interactive: i)
        assert gate.require_admin_password() is False
    monkeypatch.setenv("VAF_SKIP_PASSWORD_GATE", "1")
    monkeypatch.setattr(gate, "gate_enabled", lambda: False)
    assert gate.require_admin_password() is False


def test_a_command_the_agent_starts_cannot_open_the_door():
    """End to end: host_bash runs a child that asks the door itself; the door refuses it.
    MUTATION: drop the mark from agent_env - red."""
    import sys

    from vaf.tools.host_bash import HostBashTool
    probe = (f'"{sys.executable}" -c "import sys; from vaf.cli import gate; '
             f'sys.exit(0 if gate.require_admin_password() else 3)"')
    out = HostBashTool().run(command=probe)
    assert out.rstrip().endswith("Exit 3"), out
    assert "for a person at the terminal" in out


def test_every_command_started_for_the_agent_carries_the_mark(monkeypatch, tmp_path):
    """One environment for host_bash, python_exec and a background command. MUTATION: build
    any of the three by hand again - red."""
    import subprocess

    from vaf.core import processes
    from vaf.tools.host_bash import HostBashTool
    from vaf.tools.python_exec import PythonExecTool

    envs = []

    def _foreground(command, **kw):
        envs.append(kw.get("env") or {})
        return subprocess.CompletedProcess(command, 0, "ok", "")

    def _no_spawn(command, **kw):
        envs.append(kw.get("env") or {})
        raise OSError("not started in a test")

    monkeypatch.setattr(processes, "run_foreground", _foreground)
    HostBashTool().run(command="true")
    PythonExecTool().run(code="print(1)", _call_confirmed=True)
    monkeypatch.setattr(processes.subprocess, "Popen", _no_spawn)
    monkeypatch.setattr(processes, "_log_dir", lambda session_id: tmp_path)
    with pytest.raises(processes.ProcessRefused):
        processes.start("true", session_id="s1")
    assert len(envs) == 3 and all(processes.started_by_agent(e) for e in envs), envs


def test_the_escape_hatch_lets_a_supervisor_through(monkeypatch, stored_hash):
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setenv("VAF_SKIP_PASSWORD_GATE", "1")
    monkeypatch.setattr(gate.getpass, "getpass", _explode)

    assert gate.require_admin_password() is True


def test_turning_the_gate_off_skips_it(monkeypatch, stored_hash):
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr(gate, "gate_enabled", lambda: False)
    monkeypatch.setattr(gate.getpass, "getpass", _explode)

    assert gate.require_admin_password() is True


def test_a_fresh_install_without_a_password_is_not_locked_out(monkeypatch):
    """No web account yet means there is nothing to verify - prompting would be
    an unopenable door, not a secure one."""
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr("vaf.auth.owner_password.stored_hash", lambda: ("", False))
    monkeypatch.setattr(gate.getpass, "getpass", _explode)

    assert gate.require_admin_password() is True


def test_the_background_lanes_do_not_import_the_gate():
    """Mutation guard: adding the prompt to a background lane is the failure mode.

    A behavioural test cannot cover every entry point, but the ones that must
    stay silent are enumerable, and importing the gate there is the first step
    of getting it wrong.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    for rel in (
        "vaf/core/headless_runner.py",
        "vaf/tray.py",
        "vaf/core/automation.py",
        # `vaf automation run` is what a scheduled run spawns into a terminal window.
        "vaf/cli/cmd/automation.py",
        "vaf/workflows/engine.py",
        "vaf/cli/cmd/subagent.py",
        "vaf/framework.py",
    ):
        assert "cli.gate" not in (root / rel).read_text(encoding="utf-8"), (
            f"{rel} must never prompt - it runs inside the shield"
        )


# ── the door itself ─────────────────────────────────────────────────────────────

def test_an_unreadable_key_store_refuses_instead_of_opening(monkeypatch):
    """Failing OPEN on an error, while announcing "no password set", was the
    worst of both: it let the visitor in exactly when something was wrong."""
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr("vaf.auth.owner_password.stored_hash", lambda: ("", True))
    monkeypatch.setattr(gate.getpass, "getpass", _explode)

    assert gate.require_admin_password() is False


def test_only_the_machine_owner_holds_the_door_slot(monkeypatch):
    """A second admin, or a password reset for someone else, must not take it."""
    from vaf.core.config import Config

    real_get = Config.get
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, k, d=None: {
        "local_admin_username": "owner", "local_admin_scope_id": "scope-owner",
    }.get(k, real_get(k, d))))

    assert owner_password.is_local_admin_account(username="owner") is True
    assert owner_password.is_local_admin_account(username="someone-else") is False
    assert owner_password.is_local_admin_account(user_scope_id="scope-owner") is True
    assert owner_password.is_local_admin_account(user_scope_id="other-scope") is False


def test_the_right_password_opens_it_once(monkeypatch, stored_hash):
    asked = []
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr(gate.getpass, "getpass", lambda _p: asked.append(1) or "correct horse")

    assert gate.require_admin_password() is True
    assert gate.require_admin_password() is True
    assert len(asked) == 1, "one prompt per process, not per call"


def test_a_temporary_password_opens_the_door_with_a_note(monkeypatch, stored_hash, capsys):
    """Another administrator set it. Said once the password was right, on stderr, and never a
    refusal: a new password needs the database, which may be down. A later password has another
    fingerprint and no note. MUTATIONS: refuse at the door; compare nothing - red."""
    from vaf.auth.crypto import password_fingerprint
    from vaf.core import data_keyring
    kept = {owner_password.TEMPORARY_KEY: password_fingerprint(stored_hash)}
    monkeypatch.setattr(data_keyring, "peek_data_secret", lambda key, *_a, **_k: kept.get(key, ""))
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr(gate.getpass, "getpass", lambda _p: "correct horse")
    assert gate.require_admin_password() is True
    said = capsys.readouterr()
    assert "an administrator set this password" in said.err and "web interface" in said.err
    assert "vaf users reset-password" in said.err and "resets 2FA and signs out every device" in said.err
    assert said.out == ""
    for other in ("", password_fingerprint("another hash")):
        kept[owner_password.TEMPORARY_KEY] = other
        monkeypatch.setattr(gate, "_unlocked", False)
        assert gate.require_admin_password() is True
        assert capsys.readouterr().err == ""


@pytest.mark.parametrize("name, typed", [
    ("alice", "alice"), ("J\u00f6rg", "J\u00f6rg"), ("\u5f20\u4f1f", "\u5f20\u4f1f"), ("Anna Lee", '"Anna Lee"'),
    ("o'neil", '"o\'neil"'), ("a$b", "NAME"), ("-x", "NAME"), ('a"b', "NAME"), ("a!b", "NAME"), ("", "NAME"),
    ("@alice", '"@alice"'), ("a@b.c", "a@b.c"), ("_x", "_x"), ("\u0301alice", "NAME"), ("e\u0301ve", "e\u0301ve"),
    ("\u0967\u0968", "\u0967\u0968"), ("\u24d0b", "NAME")])
def test_a_command_names_the_account_the_way_it_is_typed(name, typed):
    """In the terminal's note and on the web pages alike. MUTATION: a question mark for what is not
    ASCII, which names another account; leave a leading @ without quotes, or let a combining mark
    begin a name, in one of the two - red."""
    import shutil
    import subprocess
    from pathlib import Path
    assert gate.name_to_type(name) == typed
    web = Path(__file__).resolve().parents[1] / "web"
    if shutil.which("node") is None or not (web / "node_modules" / "typescript").is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    script = ("const ts = require(process.argv[1]), src = require('fs').readFileSync(process.argv[2], 'utf8');"
              "const js = ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,"
              " target: ts.ScriptTarget.ES2019}}).outputText;"
              "const m = {exports: {}}; new Function('module', 'exports', js)(m, m.exports);"
              "process.stdout.write(JSON.stringify(m.exports.resetCommand(JSON.parse(process.argv[3]))));")
    done = subprocess.run(["node", "-e", script, str(web / "node_modules" / "typescript"),
                           str(web / "lib" / "resetCommand.ts"), json.dumps(name)],
                          capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(done.stdout) == f"vaf users reset-password {typed}"


def test_three_wrong_attempts_refuse(monkeypatch, stored_hash):
    attempts = []
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr(gate.getpass, "getpass", lambda _p: attempts.append(1) or "nope")

    assert gate.require_admin_password() is False
    assert len(attempts) == 3


def test_ctrl_c_refuses_instead_of_letting_the_caller_in(monkeypatch, stored_hash):
    def _interrupt(_prompt):
        raise KeyboardInterrupt

    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr(gate.getpass, "getpass", _interrupt)

    assert gate.require_admin_password() is False


def test_the_check_needs_no_database(monkeypatch):
    """Verified against the keyring copy: the auth DB is a container and is
    often down on a desktop, and a door that needs it is a lockout."""
    from vaf.auth.crypto import hash_password
    from vaf.core.data_keyring import set_data_secret

    set_data_secret(owner_password.RING_KEY, hash_password("from the ring"))
    monkeypatch.setattr(gate, "is_interactive", lambda: True)
    monkeypatch.setattr(gate.getpass, "getpass", lambda _p: "from the ring")

    assert gate.require_admin_password() is True


def test_the_hash_is_mirrored_when_an_admin_password_is_set():
    from vaf.auth.crypto import hash_password, verify_password
    from vaf.core.data_keyring import peek_data_secret

    owner_password.mirror_admin_password_hash(hash_password("neues passwort"))

    assert verify_password(peek_data_secret(owner_password.RING_KEY), "neues passwort")


def _explode(_prompt):
    raise AssertionError("this lane must never prompt for a password")
