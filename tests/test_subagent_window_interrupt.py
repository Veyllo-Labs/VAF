# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An interrupted sub-agent window fails its task and its chat step before the interrupt goes on.

`vaf subagent run` caught `Exception` only, so Ctrl+C in a sub-agent window (any agent)
failed no IPC task and sent no window line: the runner waited on a heartbeat that had
stopped, and the chat's Sub-Agent step stayed running. `SystemExit` is not an interrupt:
`finish_terminal` raises it inside the same `try` for an unknown agent type, whose task is
failed already.

`run_subagent` sets `VAF_IN_SUBAGENT_TERMINAL` in its process, so it runs in a fresh
interpreter here, never in the test process (a CLI runner leaks that variable into every
later test).
"""
import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_PRELUDE = r'''
import json
import os
import signal
import sys
from pathlib import Path

import vaf
import vaf.cli.web_listener as web_listener
import vaf.core.subagent_debug as subagent_debug
import vaf.core.subagent_ipc as subagent_ipc

web_listener.install_web_listener = lambda *a, **k: None    # nothing posts to a running VAF
# The run's debug log goes to the scratch folder, not the checkout's logs/debug.
subagent_debug.get_debug_root_dir = lambda: Path(os.environ["PROBE_DEBUG_ROOT"])
calls, statuses, interrupt_after_write, consumed_before_lookup = [], {}, set(), set()
queue_only, signal_inside, signal_in_fail, signal_in_start = set(), set(), set(), set()


class _Ipc:
    # The queue as far as the window uses it: a completed task reads as completed, and the
    # process records what it wrote (`completed_here`), as SubAgentIPC does.
    def __init__(self):
        self.completed_here = set()

    def complete_task(self, task_id, result):
        calls.append(["complete_task", [task_id]])
        if task_id in signal_inside:             # a real Ctrl+C between the two writes
            os.kill(os.getpid(), signal.SIGINT)
        statuses[task_id] = "completed"
        if task_id not in queue_only:            # only the queue knows the delivery
            self.completed_here.add(task_id)
        if task_id in consumed_before_lookup:    # the parent took the result meanwhile
            statuses.pop(task_id, None)
        calls.append(["complete_task_done", [task_id]])
        if task_id in interrupt_after_write:     # after the write, before the return
            raise KeyboardInterrupt()

    def fail_task(self, task_id, error):
        # Whether a second Ctrl+C could still interrupt recording the failure.
        calls.append(["fail_task", [task_id, error],
                      signal.getsignal(signal.SIGINT) is signal.SIG_IGN])
        if task_id in signal_in_fail:            # a real Ctrl+C between the two writes
            signal_in_fail.discard(task_id)
            os.kill(os.getpid(), signal.SIGINT)
        calls.append(["fail_task_done", [task_id, error]])

    def mark_task_running(self, task_id):
        calls.append(["mark_task_running", [task_id]])
        if task_id in signal_in_start:           # a real Ctrl+C between the two writes
            os.kill(os.getpid(), signal.SIGINT)
        calls.append(["mark_task_running_done", [task_id]])

    def get_task_status(self, task_id):
        return statuses.get(task_id)

    def __getattr__(self, name):
        def record(*args, **kwargs):
            if name != "update_heartbeat":
                calls.append([name, list(args)])
        return record


subagent_ipc.get_ipc = lambda: _Ipc()
events = []
vaf.add_event_listener(lambda event: events.append([event.type, event.data]))

from vaf.cli.ui import UI
from vaf.tools.coder import CodingAgentTool


def _interrupted(self, **kwargs):
    raise KeyboardInterrupt()


def _done(self, **kwargs):
    return "finished"


def _broken(self, **kwargs):
    raise RuntimeError("the provider kept failing")


def _interrupt_the_success_line(*args, **kwargs):
    raise KeyboardInterrupt()


_real_success = UI.success


def arrange(case, task_id):
    # interrupted: Ctrl+C while the agent works. delivered: while the window prints its
    # success line. written: inside complete_task, after the result was written. consumed:
    # the same, with the result consumed by the parent before the window asks the queue.
    # queue: the same, with only the queue knowing the delivery. signal: a real SIGINT in the
    # middle of complete_task.
    CodingAgentTool.run = {"interrupted": _interrupted, "error-signal": _broken}.get(case, _done)
    UI.success = (staticmethod(_interrupt_the_success_line) if case == "delivered"
                  else _real_success)
    if case in ("written", "consumed", "queue"):
        interrupt_after_write.add(task_id)
    if case == "consumed":
        consumed_before_lookup.add(task_id)
    if case == "queue":
        queue_only.add(task_id)
    if case == "signal":
        signal_inside.add(task_id)
    if case in ("error-signal", "unknown-signal"):
        signal_in_fail.add(task_id)
    if case == "start-signal":
        signal_in_start.add(task_id)
'''

# run_subagent called directly, case by case, with what it published and asked of the queue.
_CHILD = _PRELUDE + r'''
from vaf.cli.cmd.subagent import run_subagent

report = {}
cases = [("interrupted", "coding_agent"), ("unknown", "nope"), ("delivered", "coding_agent"),
         ("written", "coding_agent"), ("consumed", "coding_agent"), ("queue", "coding_agent")]
if os.name != "nt":                              # SIGINT to one process is a POSIX signal
    cases += [("signal", "coding_agent"), ("error-signal", "coding_agent"),
              ("unknown-signal", "nope"), ("start-signal", "coding_agent")]
for case, agent_type in cases:
    task_id = f"panel-seam-probe-{case}"
    calls.clear()
    events.clear()
    arrange(case, task_id)
    try:
        run_subagent(agent_type, task="x", task_id=task_id, project_path=None,
                     environment=None, deploy_to=None, resume=False, topic=None,
                     format="html", max_results=5, no_auto_close=True)
        ended = "returned"
    except KeyboardInterrupt:
        ended = "KeyboardInterrupt"
    except SystemExit as exc:
        ended = f"SystemExit({exc.code})"
    report[case] = {
        "ended": ended,
        "fail_task": [c[1] for c in calls if c[0] == "fail_task"],
        "ctrl_c_ignored": [c[2] for c in calls if c[0] == "fail_task"],
        "complete_task": [c[1][0] for c in calls if c[0] == "complete_task"],
        "complete_task_done": [c[1][0] for c in calls if c[0] == "complete_task_done"],
        "fail_task_done": [c[1] for c in calls if c[0] == "fail_task_done"],
        "running_done": [c[1][0] for c in calls if c[0] == "mark_task_running_done"],
        "updates": [e[1] for e in events if e[0] == "subagent_update"],
    }
print("REPORT " + json.dumps(report))
'''

# The real exit path: VAF's entry point, as `python -m vaf.main subagent run` starts it. The
# process's exit code is what the piped lane's parent reads (Platform.open_new_terminal).
_EXIT_CHILD = _PRELUDE + r'''
case = sys.argv[1]
task_id = f"panel-seam-probe-exit-{case}"
arrange(case, task_id)
sys.argv = ["vaf", "subagent", "run", "coding_agent", "--task", "x", "--task-id", task_id]
from vaf.main import main
main()
'''


def _scratch_env(tmp_path) -> dict:
    """The whole environment (Windows needs it), with a scratch home, no local model, no
    keyring and a piped spawn (no window held open)."""
    env = dict(os.environ)
    for var in ("VAF_TASK_ID", "VAF_IN_SUBAGENT_TERMINAL", "VAF_USER_SCOPE_ID", "VAF_USER_ROLE",
                "VAF_PARENT_CWD", "VAF_AGENT_TYPE"):
        env.pop(var, None)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_DATA_HOME=str(tmp_path / "data"),
               XDG_CONFIG_HOME=str(tmp_path / "config"), XDG_CACHE_HOME=str(tmp_path / "cache"),
               LOCALAPPDATA=str(tmp_path / "data"), APPDATA=str(tmp_path / "config"),
               VAF_NO_LOCAL_INFERENCE="1", VAF_SESSION_ID="s1", VAF_SPAWN_MODE="piped",
               PROBE_DEBUG_ROOT=str(tmp_path / "debug"),
               PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT), env.get("PYTHONPATH", "")) if p)
    return env


def test_an_interrupted_window_fails_its_task_and_its_step(tmp_path):
    """MUTATION: drop the `except BaseException` handler - red. MUTATION: drop its
    SystemExit exclusion - red (the unknown agent type's task is failed twice and its step
    gets an error line of the interrupt's). MUTATION: drop the delivered branch - red (a
    step reported complete is turned to failed). MUTATION: drop the queue's answer - red
    (the `queue` case: an interrupt inside complete_task, after its write, fails the step).
    MUTATION: drop `completed_here` from the handler - red (a result the parent consumed
    before the lookup fails the step after its delivery). MUTATION: call complete_task
    outside `_ctrl_c_held_back` - red (`signal`: a real Ctrl+C between its writes fails the
    step and cuts the write short). MUTATION: drop `_ignore_ctrl_c()` - red (a second Ctrl+C
    could interrupt recording the failure). MUTATION: call fail_task outside
    `_ctrl_c_held_back` in the error branch - red (`error-signal`: the write is cut short and
    nothing fails the task); the same in the unknown-type branch - red (`unknown-signal`);
    the same for mark_task_running - red (`start-signal`: the move is cut short and the bare
    except swallows the interrupt); drop the raise of the interrupt held back at the start -
    red (the task is never failed).
    MUTATION: show the class name again - red."""
    out = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                         env=_scratch_env(tmp_path), timeout=180, cwd=str(tmp_path))
    lines = [line for line in out.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, (out.returncode, out.stdout[-2000:], out.stderr[-4000:])
    report = json.loads(lines[-1][len("REPORT "):])

    stopped = "Stopped: interrupted in the window (Ctrl+C)"
    coder = report["interrupted"]
    assert coder["ended"] == "KeyboardInterrupt"
    assert coder["fail_task"] == [["panel-seam-probe-interrupted", stopped]]
    assert coder["ctrl_c_ignored"] == [True]
    errors = [u for u in coder["updates"] if u.get("presence") == "error"]
    assert len(errors) == 1 and errors[0]["status"] == stopped, coder
    assert errors[0].get("taskId") == "panel-seam-probe-interrupted"

    unknown = report["unknown"]
    assert unknown["ended"] == "SystemExit(1)"
    assert unknown["fail_task"] == [["panel-seam-probe-unknown", "Unknown sub-agent type: nope"]]
    assert [u for u in unknown["updates"] if u.get("presence") == "error"] == []

    # Interrupted after the delivery: while the window prints its success line, or inside
    # complete_task after the result was written, also when the parent consumed it before
    # the window asked the queue, or when only the queue knows it; and a real Ctrl+C in the
    # middle of complete_task, held back until the call is done. complete_task always runs to
    # its end, nothing is failed, no error line goes out, and the process ends like a
    # finished run (exit code 0 in a piped spawn).
    for case in ("delivered", "written", "consumed", "queue") + (
            ("signal",) if os.name != "nt" else ()):
        done = report[case]
        assert done["complete_task_done"] == [f"panel-seam-probe-{case}"], (case, done)
        assert done["ended"] == "SystemExit(0)", (case, done)
        assert done["complete_task"] == [f"panel-seam-probe-{case}"], (case, done)
        assert done["fail_task"] == [], (case, done)
        assert [u for u in done["updates"] if u.get("presence") == "error"] == [], (case, done)

    # A real Ctrl+C between fail_task's two writes, on the ordinary error's path and on the
    # unknown agent type's: held back until the failure is recorded, then it goes on.
    if os.name != "nt":
        error = report["error-signal"]
        assert error["fail_task_done"] == [["panel-seam-probe-error-signal",
                                            "the provider kept failing"]], error
        assert error["fail_task"] == [["panel-seam-probe-error-signal",
                                       "the provider kept failing"]], error
        assert error["ended"] == "KeyboardInterrupt", error
        errors = [u for u in error["updates"] if u.get("presence") == "error"]
        assert [u["status"] for u in errors] == ["ERROR: the provider kept failing"], error
        unknown = report["unknown-signal"]
        assert unknown["fail_task_done"][0] == ["panel-seam-probe-unknown-signal",
                                                "Unknown sub-agent type: nope"], unknown
        assert unknown["ended"] == "KeyboardInterrupt", unknown
        # At the start: the task is moved to the active list whole, then the interrupt fails
        # it as stopped, before the agent ran.
        start = report["start-signal"]
        assert start["running_done"] == ["panel-seam-probe-start-signal"], start
        assert start["ended"] == "KeyboardInterrupt" and start["complete_task"] == [], start
        assert start["fail_task"] == [["panel-seam-probe-start-signal", stopped]], start

    # The child's debug logs went to the scratch folder, none to the checkout.
    assert (tmp_path / "debug" / "coding_agent" / "panel-seam-probe-interrupted").is_dir()
    assert not any((ROOT / "logs" / "debug" / agent / f"panel-seam-probe-{case}").exists()
                   for agent in ("coding_agent", "nope")
                   for case in ("interrupted", "unknown", "delivered", "written",
                                "consumed", "queue", "signal", "error-signal",
                                "unknown-signal", "start-signal"))


@pytest.mark.parametrize("case, finished", [("interrupted", False), ("delivered", True),
                                            ("written", True)])
def test_the_exit_code_the_parent_reads(tmp_path, case, finished):
    """Through VAF's real entry point. The piped lane's parent reports any exit code but 0
    as an error of the step (Platform.open_new_terminal), after the child's own lines: an
    interrupted run exits with a non-zero code (130 with the typer VAF installs; the step is
    failed already), and a run interrupted after its delivery exits 0, so its completed step
    stays completed.
    MUTATION: re-raise the interrupt in the delivered branch - red (non-zero)."""
    out = subprocess.run([sys.executable, "-c", _EXIT_CHILD, case], capture_output=True,
                         text=True, env=_scratch_env(tmp_path), timeout=180, cwd=str(tmp_path))
    assert (out.returncode == 0) is finished, (out.returncode, out.stdout[-2000:],
                                                out.stderr[-3000:])
    assert not any((ROOT / "logs" / "debug" / "coding_agent" /
                    f"panel-seam-probe-exit-{c}").exists()
                   for c in ("interrupted", "delivered", "written"))


# A real Ctrl+C: SIGINT to the process while the coder works, through VAF's entry point. The
# run tells the test it is working through a file; the records go out at the process's exit.
_SIGINT_CHILD = _PRELUDE + r'''
import atexit
import time


def _working(self, **kwargs):
    # Next to the scratch debug folder: the test's `running` file.
    (Path(os.environ["PROBE_DEBUG_ROOT"]).parent / "running").write_text("working",
                                                                      encoding="utf-8")
    time.sleep(60)
    return "finished"


def _report():
    print("REPORT " + json.dumps({
        "fail_task": [c[1] for c in calls if c[0] == "fail_task"],
        "updates": [e[1] for e in events if e[0] == "subagent_update"]}), flush=True)


atexit.register(_report)
CodingAgentTool.run = _working
sys.argv = ["vaf", "subagent", "run", "coding_agent", "--task", "x", "--task-id",
            "panel-seam-probe-sigint"]
from vaf.main import main
main()
'''


@pytest.mark.skipif(os.name == "nt", reason="SIGINT to one process is a POSIX signal")
def test_a_real_ctrl_c_fails_the_step(tmp_path):
    """Every vaf command imports vaf.cli.cmd.run, which installs at import a SIGINT handler
    that exits 0: a window's Ctrl+C then ended as if the task had finished, and its step
    stayed running. `run_subagent` restores Python's own Ctrl+C.
    MUTATION: drop the `default_int_handler` line - red (exit 0, nothing failed)."""
    import signal

    from timing import wait_until

    running = tmp_path / "running"
    child = subprocess.Popen([sys.executable, "-c", _SIGINT_CHILD], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=_scratch_env(tmp_path),
                             cwd=str(tmp_path))
    try:
        assert wait_until(running.exists, timeout=120), "the coder's run never started"
        child.send_signal(signal.SIGINT)
        stdout, stderr = child.communicate(timeout=60)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=10)
    lines = [line for line in stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, (child.returncode, stdout[-2000:], stderr[-3000:])
    report = json.loads(lines[-1][len("REPORT "):])
    stopped = "Stopped: interrupted in the window (Ctrl+C)"
    assert child.returncode != 0, (child.returncode, stderr[-3000:])
    assert report["fail_task"] == [["panel-seam-probe-sigint", stopped]], report
    errors = [u for u in report["updates"] if u.get("presence") == "error"]
    assert len(errors) == 1 and errors[0]["status"] == stopped, report
    assert "Traceback" not in stderr, stderr[-3000:]


def test_the_interrupt_handler_re_raises():
    """The interrupt goes on after the task and the step are failed: the handler ends with
    a bare `raise`, lets SystemExit through untouched, and ends a delivered run through
    finish_terminal as a success.
    MUTATION: replace the final `raise` with `pass` - red."""
    src = (ROOT / "vaf" / "cli" / "cmd" / "subagent.py").read_text(encoding="utf-8")
    run = next(n for n in ast.walk(ast.parse(src))
               if isinstance(n, ast.FunctionDef) and n.name == "run_subagent")
    handlers = [h for n in ast.walk(run) if isinstance(n, ast.Try) for h in n.handlers
                if h.type is not None and ast.unparse(h.type) == "BaseException"]
    assert len(handlers) == 1
    body = handlers[0].body
    assert isinstance(body[-1], ast.Raise) and body[-1].exc is None
    first = body[0]
    assert isinstance(first, ast.If) and ast.unparse(first.test) == "isinstance(e, SystemExit)"
    assert isinstance(first.body[0], ast.Raise) and first.body[0].exc is None
    delivered = [n for n in body if isinstance(n, ast.If) and ast.unparse(n.test) == "delivered"]
    assert len(delivered) == 1
    assert ast.unparse(delivered[0].body[-1]).startswith("finish_terminal(success=True")


_WINDOW = _PRELUDE + r'''
from vaf.cli.cmd import subagent as window
from vaf.core.helper_answer import HelperAnswer
import vaf.tools.browser_agent, vaf.tools.document_agent, vaf.tools.learn_job
import vaf.tools.librarian, vaf.tools.research_agent

answer = HelperAnswer("TAG7Q call7q()", "Built it.")
handed = []
_Ipc.complete_task = lambda self, task_id, result: handed.append(
    [str(result), getattr(result, "person", None)])
for cls in (CodingAgentTool, vaf.tools.librarian.LibrarianTool,
            vaf.tools.research_agent.ResearchAgentTool, vaf.tools.document_agent.DocumentAgentTool,
            vaf.tools.browser_agent.BrowserAgentTool):
    cls.run = lambda self, **kwargs: answer
vaf.tools.learn_job.run_learn_job = lambda task: answer
for agent_type in ("coding_agent", "librarian_agent", "research_agent", "document_agent",
                   "browser_agent", "learn_agent"):
    print("WINDOW", agent_type)
    try:
        window.run_subagent(agent_type, task="x", task_id="t-" + agent_type, project_path=None,
                            environment=None, deploy_to=None, resume=False, topic=None,
                            format="html", max_results=5, no_auto_close=True)
    except SystemExit:
        pass
print("REPORT " + json.dumps(handed))
'''


def test_the_childs_window_shows_the_persons_text(tmp_path):
    """Its output is also the lines of the web Sub-Agent window. MUTATION: print the result
    itself in one of the six branches."""
    out = subprocess.run([sys.executable, "-c", _WINDOW], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=_scratch_env(tmp_path),
                         timeout=180, cwd=str(tmp_path))
    shown, _, report = out.stdout.partition("REPORT ")
    assert report, (out.returncode, out.stdout[-2000:], out.stderr[-3000:])
    windows = shown.split("WINDOW ")[1:]
    assert len(windows) == 6
    for text in windows:
        assert "Built it." in text and "7q" not in text.lower(), text
    assert json.loads(report.splitlines()[0]) == [["TAG7Q call7q()", "Built it."]] * 6
