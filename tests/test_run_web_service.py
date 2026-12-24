# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf run --web` finds the VAF service or starts it, and is `vaf run` from there on
(vaf/cli/cmd/run.py, `_WebStart`).

What it starts and when it starts nothing, what the terminal says about the web interface's
address and about the VAF that stays, and that no code of the command line hosts a web server.
The command line, the attached boot and the waits are the real ones (the `start` fixture of
test_run_default_attach.py); the start of the service is recorded, so nothing here starts a VAF.
Each test names the mutation it catches.
"""
import ast
import re
import signal
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_attach_token_lifecycle import (  # noqa: F401 - store and _fresh_lines are fixtures
    _fresh_lines, _handler, store)
from test_run_default_attach import (  # noqa: F401 - start, crash_log, real_door are fixtures
    _ATTACHED, CHAT, INSTEAD, _agents_command, _another_account, _attached, _in_process,
    _no_account, _stop_at_the_door, _store_chat, _wrong_password, crash_log, real_door, start,
    stored_chat)

from vaf.cli.cmd.run import _require_server_extra as _server_extra_gate
from vaf.core.parent_relay import internal_api_base as _internal_api_base

ROOT = Path(__file__).resolve().parents[1]
KEEPS = "VAF keeps running"
ENDED = "VAF ended while it was starting. Its log says why: the-log. `vaf start` tries again."
SILENT = "VAF did not answer in time. `vaf status` shows its state, the-log its log."
SLOW = ("VAF is still starting. `vaf run --web` uses it once it answers; `vaf top` shows its log.")


def _running_note(world):
    return f"The running VAF serves the web interface: http://localhost:{world.port}"


def _started_note(world):
    return ("VAF started and keeps running until `vaf stop`. Web interface: "
            f"http://localhost:{world.port}")


def _last_line(world, serves=True):
    return (KEEPS + (f" at http://localhost:{world.port}" if serves else "")
            + "; `vaf stop` ends it.")


@pytest.fixture
def web(start, monkeypatch):  # noqa: F811
    """`start` with no service. `start_service` is recorded (`started`): it answers `why`, and
    when that is empty and `comes_up` is true the service is there from the look after `looks`
    on, whose process is this one."""
    import vaf.cli.cmd.service as service
    start.started, start.why, start.comes_up, start.looks = [], "", True, 0
    start.up, start.service = start.service, None
    start.alive_pid = None

    def _start_service():
        start.started.append(1)
        if start.why:
            return start.why
        start.alive_pid = 4242 if start.comes_up else None
        return ""

    def _find():
        start.searches += 1
        if start.service is None and start.started and not start.why and start.comes_up:
            if start.looks <= 0:
                start.service = start.up
            start.looks -= 1
        return start.service
    monkeypatch.setattr(service, "start_service", _start_service)
    monkeypatch.setattr(service, "_running_pid", lambda: start.alive_pid)
    monkeypatch.setattr(service, "log_place", lambda: "the-log")
    monkeypatch.setattr(service, "_is_server_mode", lambda: False)
    monkeypatch.setattr(start.instance, "find_service", _find)
    return start


def _run(world, *args):
    return world.invoke("--web", *args)


# ── found or started ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tls, port", [(False, 8001), (True, 8005)])
def test_a_running_service_is_used(web, monkeypatch, tls, port):
    """No process is started; the address is the service's plain local port. MUTATION: start
    without looking first; print port 3000, or `https://` - red."""
    web.service, web.alive_pid = web.up, 4242
    web.config["local_network_tls_enabled"] = tls
    monkeypatch.setattr("vaf.core.parent_relay.internal_api_base", _internal_api_base)
    monkeypatch.setattr(web.instance, "_listens_on", lambda proc, asked: asked == port)
    assert _run(web).exit_code == 0
    assert web.started == [] and web.boots == []
    assert _attached(web) == [[_ATTACHED, "The running VAF serves the web interface: "
                                          f"http://localhost:{port}"]]
    assert KEEPS not in web.output


def test_without_a_service_one_is_started_and_attached_to(web, stored_chat, monkeypatch):  # noqa: F811
    """Started once, waited for, attached, with the message and `--session`. The transcript says
    once that VAF stays; the terminal's last line does, apart from the app's own, with the
    address the app took with it. MUTATION: drop the wait after the start; leave the last line
    out, or the address in it; keep the note of a running VAF too - red."""
    _store_chat(web)
    web.looks = 2                       # its process is young and holds no port yet
    monkeypatch.setattr(web.instance, "_POLL_S", 0.01)
    monkeypatch.setattr(web.instance, "_vaf_starting", lambda: bool(web.started))
    result = _run(web, "--session", CHAT, "do this")
    assert result.exit_code == 0 and web.started == [1] and web.boots == []
    assert _attached(web) == [[_started_note(web)]]
    sent = web.store.service.sent
    assert sent[0] == {"type": "load_session", "id": CHAT}
    assert [f["content"] for f in sent if f["type"] == "chat"] == ["do this"]
    assert web.output.count("The VAF service is starting; waiting for it ...") == 1
    assert web.output.endswith(_last_line(web))
    assert result.output.rstrip().splitlines()[-2].strip() == ""


def test_a_service_ended_meanwhile_is_not_said_to_run(web):
    """`vaf stop` in another terminal while this one was open. MUTATION: say it always - red."""
    web.in_app = lambda app: setattr(web, "alive_pid", None)
    assert _run(web).exit_code == 0
    assert len(_attached(web)) == 1 and KEEPS not in web.output


def test_attach_and_web_go_together(web):
    """`--attach` keeps meaning "never an agent here". MUTATION: refuse the pair; end without
    starting VAF - red."""
    assert _run(web, "--attach").exit_code == 0
    assert web.started == [1] and _attached(web) == [[_started_note(web)]]


@pytest.mark.parametrize("mode", ["modern", "classic", "app"])
def test_tui_mode_does_not_choose_the_interface(web, mode):
    """MUTATION: read `tui_mode` for `--web` too - red."""
    web.config["tui_mode"] = mode
    assert _run(web).exit_code == 0
    assert len(_attached(web)) == 1 and web.boots == []


def test_the_web_ui_key_does_not_decide(web, monkeypatch):
    """`web_ui_enabled` is about the tray's window. MUTATION: ask the key before the start -
    red."""
    from vaf.core.config import Config
    get = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, default=None: False if key == "web_ui_enabled" else get(key, default)))
    assert _run(web).exit_code == 0 and web.started == [1]


def test_without_textual_nothing_is_started(web, monkeypatch):
    """The existing fallback, the prompt interface. MUTATION: start VAF before the app's import -
    red."""
    import sys
    monkeypatch.setitem(sys.modules, "vaf.cli.tui_app.app", None)
    assert _run(web).exit_code == 0
    assert web.boots == ["modern"] and web.started == []


# ── nothing is started ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("missing", ["fastapi", "uvicorn", "websockets"])
@pytest.mark.parametrize("terminal", [True, False])
def test_an_install_without_the_server_extra_starts_nothing(web, monkeypatch, missing, terminal):
    """The real gate, one package missing at a time: named, with the way to install it, before
    anything is looked for. MUTATION: drop one of the three packages; drop the gate for `--web` -
    red."""
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **k: None if name == missing else real(name, *a, **k))
    monkeypatch.setattr(web.run_mod, "_require_server_extra", _server_extra_gate)
    web.terminal = terminal
    assert _run(web).exit_code == 1
    assert f"(missing: {missing})" in web.output and 'pip install "vaf[server]"' in web.output
    assert web.started == web.boots == web.shown == [] and web.searches == 0


def _port_taken(world, monkeypatch):
    world.taken = True


@pytest.mark.parametrize("stop", [_wrong_password, _agents_command, _stop_at_the_door],
                         ids=lambda f: f.__name__.lstrip("_"))
@pytest.mark.parametrize("terminal", [True, False])
def test_a_closed_door_starts_nothing(real_door, web, monkeypatch, stop, terminal):  # noqa: F811
    """MUTATION: ask for the password after the start - red."""
    web.real_door, web.terminal = real_door, terminal
    stop(web, monkeypatch)
    assert _run(web).exit_code == 1, web.output
    assert web.started == web.boots == web.shown == [] and KEEPS not in web.output


@pytest.mark.parametrize("args", [("--local",), ("--classic",)])
def test_flags_that_do_not_go_with_web(web, args):
    """One sentence, exit 1. MUTATION: drop one of the two checks - red."""
    assert _run(web, *args).exit_code == 1
    assert {"--local": "--local and --web do not go together: --local runs the agent in this "
                       "terminal, --web uses the VAF service.",
            "--classic": "--web opens the full-screen app; the plain prompt (--classic) does not "
                         "attach. Leave out one of the two."}[args[0]] in web.output
    assert web.started == web.boots == web.shown == [] and web.searches == 0


# ── VAF cannot be used ──────────────────────────────────────────────────────────────

def _does_not_answer(world, monkeypatch):
    world.why = "A VAF process (PID 7) runs but does not answer; `vaf restart` starts it again."


def _ends_while_starting(world, monkeypatch):
    world.comes_up = False


def _is_silent_under_systemd(world, monkeypatch):
    """The unit was started and no record names a process: ended or slow, nobody here knows."""
    import vaf.cli.cmd.service as service
    world.comes_up = False
    monkeypatch.setattr(service, "_is_server_mode", lambda: True)


def _is_slow(world, monkeypatch):
    """Its process lives and holds no port when the wait ends."""
    import vaf.cli.cmd.service as service
    world.comes_up = False
    monkeypatch.setattr(service, "_running_pid", lambda: 4242 if world.started else None)


def _strangers(world, monkeypatch):
    world.service = world.up
    _another_account(world, monkeypatch)


_TAKEN = ("Another program, or a VAF of another account of this computer, holds VAF's port 8002.")
_STRANGER = ("The VAF that runs on this computer belongs to another account, or runs with "
             "administrator rights.")
_NO_ACCOUNT = ("There is no active account named 'admin-test' on this machine (`vaf users list` "
               "shows them).")
# (what is wrong, the sentence, how often a start was asked for, whether VAF stays)
_FAILS = [
    (_port_taken, _TAKEN, 0, False),
    (_does_not_answer, "A VAF process (PID 7) runs but does not answer; `vaf restart` starts it "
                       "again.", 1, False),
    (_ends_while_starting, ENDED, 1, False),
    (_is_silent_under_systemd, SILENT, 1, False),
    (_is_slow, SLOW, 1, True),
    (_strangers, _STRANGER, 0, False),
    (_no_account, _NO_ACCOUNT, 1, True),
]
_IDS = [row[0].__name__.lstrip("_") for row in _FAILS]


@pytest.mark.parametrize("wrong, reason, starts, stays", _FAILS, ids=_IDS)
def test_the_terminal_runs_its_own_agent_and_says_why(web, monkeypatch, wrong, reason, starts,
                                                      stays):
    """The address stands only behind a VAF of this account that serves it: the sign-in that
    failed after the start is that case. MUTATION: end instead of falling back; show the address
    without asking whose VAF it is - red."""
    wrong(web, monkeypatch)
    assert _run(web).exit_code == 0, web.output
    assert web.boots == [("app", None, False)] and len(web.started) == starts
    [notes] = _in_process(web)
    serves = wrong is _no_account
    assert notes == [reason + INSTEAD] + ([_started_note(web)] if serves else [])
    assert web.output.endswith(_last_line(web, serves)) if stays else KEEPS not in web.output
    assert ("localhost" in web.output) is serves


@pytest.mark.parametrize("wrong, reason, starts, stays", _FAILS, ids=_IDS)
def test_attach_web_ends_with_the_reason(web, monkeypatch, wrong, reason, starts, stays):
    """MUTATION: fall back under `--attach` - red."""
    wrong(web, monkeypatch)
    assert _run(web, "--attach").exit_code == 1
    assert reason in web.output and web.boots == web.shown == []
    assert len(web.started) == starts and (KEEPS in web.output) is stays


@pytest.mark.parametrize("terminal", [True, False])
def test_ctrl_c_during_the_wait_says_that_vaf_stays(web, monkeypatch, terminal):
    """The service was started and runs on. MUTATION: print the line only on the normal way out -
    red."""
    web.terminal = terminal
    real, pressed = web.instance.find_service, []

    def _find():
        if web.started and not pressed:
            pressed.append(1)
            web.comes_up = False                    # it serves nothing yet
            _handler()(signal.SIGINT, None)
        return real()
    monkeypatch.setattr(web.instance, "find_service", _find)
    assert _run(web).exit_code == 1
    assert web.started == [1] and web.boots == web.shown == []
    assert web.output.endswith(_last_line(web, serves=False))


# ── no terminal ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("args", [(), ("--attach",)])
@pytest.mark.parametrize("runs", [True, False])
def test_without_a_terminal_the_address_is_the_answer(web, runs, args):
    """No app, no agent, no sign-in. MUTATION: open the app without a terminal - red."""
    web.terminal = False
    if runs:
        web.service = web.up
    assert _run(web, *args).exit_code == 0
    assert web.output.endswith(_running_note(web) if runs else _started_note(web))
    assert web.output.count("http") == 1 and KEEPS not in web.output
    # The address ends the line: nothing sticks to it in a terminal or a script.
    assert re.findall(r"http\S*", web.output) == [f"http://localhost:{web.port}"]
    assert web.started == ([] if runs else [1])
    assert web.boots == web.shown == [] and web.store.minted == []


@pytest.mark.parametrize("wrong, reason, starts, stays", _FAILS[:-1], ids=_IDS[:-1])
def test_without_a_terminal_a_refusal_is_one_line(web, monkeypatch, wrong, reason, starts, stays):
    """MUTATION: print the address of a VAF nobody asked whose it is; exit 0 - red."""
    web.terminal = False
    wrong(web, monkeypatch)
    assert _run(web).exit_code == 1
    assert reason in web.output and "localhost" not in web.output
    assert web.output.endswith(_last_line(web, serves=False) if stays else reason)
    assert web.boots == web.shown == []


def test_without_a_terminal_a_silent_web_server_is_no_address(web):
    """VAF was started and its web server does not open. MUTATION: print the address without the
    wait - red."""
    web.terminal = False
    web.listener.close()
    assert _run(web).exit_code == 1
    assert "its web server does not answer" in web.output and "localhost" not in web.output
    assert web.output.endswith(_last_line(web, serves=False))


@pytest.mark.parametrize("runs", [True, False])
def test_a_message_without_a_terminal_is_refused(web, runs):
    """It would reach nobody. MUTATION: drop it silently - red."""
    web.terminal = False
    if runs:
        web.service = web.up
    assert _run(web, "do this").exit_code == 1
    assert "`vaf run --web` sends a message only from a terminal; in a script use `vaf prompt`." in (
        web.output)
    assert web.started == web.boots == web.shown == [] and web.searches == 0


# ── the start itself (`service.start_service`) ──────────────────────────────────────

@pytest.fixture
def launcher(monkeypatch, tmp_path):
    """`start_service` with the launch, systemd and the pid file recorded or the test's own."""
    import vaf.cli.cmd.service as service
    rec = SimpleNamespace(launched=[], systemd=[], server=False, code=0, error=None,
                          pid_file=tmp_path / "service.pid", service=service)

    def _launch(mode, **k):
        if rec.error:
            raise rec.error
        rec.launched.append(mode)
        return 4242

    def _systemctl(argv, **k):
        if rec.error:
            raise rec.error
        rec.systemd.append(argv)
        return SimpleNamespace(returncode=rec.code)
    monkeypatch.setattr(service, "start_instance", _launch)
    monkeypatch.setattr(service, "_is_server_mode", lambda: rec.server)
    monkeypatch.setattr(service, "_pid_file", lambda: rec.pid_file)
    monkeypatch.setattr(service.instance, "read_record", lambda: None)
    monkeypatch.setattr(service.instance, "is_live_vaf_pid", lambda pid: pid == 7)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(run=_systemctl))
    return rec


@pytest.mark.parametrize("pid", [None, "8"])
def test_the_desktop_starts_headless(launcher, pid):
    """Also over a pid file whose process is gone. MUTATION: start in tray mode - red."""
    if pid:
        launcher.pid_file.write_text(pid)
    assert launcher.service.start_service() == ""
    assert launcher.launched == ["headless"] and launcher.systemd == []


def test_a_silent_vaf_is_not_started_twice(launcher):
    """MUTATION: drop the look at the recorded process - red."""
    launcher.pid_file.write_text("7")
    assert launcher.service.start_service() == (
        "A VAF process (PID 7) runs but does not answer; `vaf restart` starts it again.")
    assert launcher.launched == []


def test_a_server_starts_its_unit(launcher):
    """MUTATION: launch a process beside the unit; let `_systemctl` end the command - red."""
    launcher.server = True
    assert launcher.service.start_service() == ""
    assert launcher.systemd == [["systemctl", "--user", "start", "vaf"]]
    launcher.code = 5
    assert launcher.service.start_service() == (
        "systemd did not start VAF; `systemctl --user status vaf` shows why.")
    assert launcher.launched == []


@pytest.mark.parametrize("server, words", [(True, "systemd could not be asked to start VAF: no."),
                                           (False, "VAF could not be started: no.")])
def test_a_start_the_system_refuses_is_a_sentence(launcher, server, words):
    """MUTATION: let the OSError out - red."""
    launcher.server, launcher.error = server, OSError("no")
    assert launcher.service.start_service() == words


@pytest.mark.parametrize("server, place", [(True, "`journalctl --user -u vaf`"),
                                           (False, "vaf_run.log")])
def test_the_log_a_person_is_sent_to(launcher, server, place):
    launcher.server = server
    assert launcher.service.log_place().endswith(place)


# ── the lane hosts nothing ──────────────────────────────────────────────────────────

def test_the_command_line_hosts_no_web_server():
    """One process serves the web interface, and it is not a terminal's. MUTATION: import the web
    server in vaf/cli again, lazily too - red."""
    found = []
    for path in sorted((ROOT / "vaf" / "cli").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_bytes())):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [f"{node.module}.{a.name}" for a in node.names]
                     if isinstance(node, ast.ImportFrom) else [])
            found += [f"{path.relative_to(ROOT).as_posix()}:{node.lineno} {name}" for name in names
                      if name.startswith(("uvicorn", "vaf.harness.web_server"))]
    assert found == []


# What `vaf run --web` was: a server in the terminal, ending with it, for the owner alone.
_OLD_LANE = re.compile(
    r"\bhost(s|ed|ing)?\b(?!:)|declin|ends with (it|the)|\bmodern\b|previous prompt|0\.0\.0\.0|"
    r"second server|input_queue|serves (one|the) (instance|backend)|only while (it|this) is", re.I)


def test_no_text_describes_the_old_lane():
    """README, the docs, the code's comments and `--help`: around every mention of the flag.
    MUTATION: put one of the old sentences back - red."""
    paths = [ROOT / "README.md", ROOT / "web" / "README.md", *(ROOT / "docs").rglob("*.md"),
             *(ROOT / "vaf").rglob("*.md"), *(ROOT / "vaf").rglob("*.py"),
             *(ROOT / "scripts").rglob("*.py")]
    found, mentions = [], 0
    for path in paths:
        text = path.read_bytes().decode("utf-8", errors="replace")
        for hit in re.finditer(r"run(`|\s)*--web\b", text):
            mentions += 1
            around = " ".join(re.sub(r"\n\s*#", "\n", text[max(0, hit.start() - 160):
                                                           hit.end() + 200]).split())
            old = _OLD_LANE.search(around)
            if old:
                found.append(f"{path.relative_to(ROOT).as_posix()}: {old.group(0)!r} in {around}")
    assert mentions > 5 and found == [], "\n".join(found)
