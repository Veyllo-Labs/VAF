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
import sys
from pathlib import Path

import vaf
import vaf.cli.web_listener as web_listener
import vaf.core.subagent_debug as subagent_debug
import vaf.core.subagent_ipc as subagent_ipc

web_listener.install_web_listener = lambda *a, **k: None    # nothing posts to a running VAF
# The run's debug log goes to the scratch folder, not the checkout's logs/debug.
subagent_debug.get_debug_root_dir = lambda: Path(os.environ["PROBE_DEBUG_ROOT"])
calls, statuses, interrupt_after_write = [], {}, set()


class _Ipc:
    # The queue as far as the window uses it: a completed task reads as completed.
    def complete_task(self, task_id, result):
        calls.append(["complete_task", [task_id]])
        statuses[task_id] = "completed"
        if task_id in interrupt_after_write:     # after the write, before the return
            raise KeyboardInterrupt()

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


def _interrupt_the_success_line(*args, **kwargs):
    raise KeyboardInterrupt()


_real_success = UI.success


def arrange(case, task_id):
    # interrupted: Ctrl+C while the agent works. delivered: while the window prints its
    # success line. written: inside complete_task, after the result was written.
    CodingAgentTool.run = _interrupted if case == "interrupted" else _done
    UI.success = (staticmethod(_interrupt_the_success_line) if case == "delivered"
                  else _real_success)
    if case == "written":
        interrupt_after_write.add(task_id)
'''

# run_subagent called directly, case by case, with what it published and asked of the queue.
_CHILD = _PRELUDE + r'''
from vaf.cli.cmd.subagent import run_subagent

report = {}
for case, agent_type in (("interrupted", "coding_agent"), ("unknown", "nope"),
                         ("delivered", "coding_agent"), ("written", "coding_agent")):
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
        "complete_task": [c[1][0] for c in calls if c[0] == "complete_task"],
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
    (an interrupt inside complete_task, after its write, fails the step). MUTATION: show the
    class name again - red."""
    out = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True, text=True,
                         env=_scratch_env(tmp_path), timeout=180, cwd=str(tmp_path))
    lines = [line for line in out.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, (out.returncode, out.stdout[-2000:], out.stderr[-4000:])
    report = json.loads(lines[-1][len("REPORT "):])

    stopped = "Stopped: interrupted in the window (Ctrl+C)"
    coder = report["interrupted"]
    assert coder["ended"] == "KeyboardInterrupt"
    assert coder["fail_task"] == [["panel-seam-probe-interrupted", stopped]]
    errors = [u for u in coder["updates"] if u.get("presence") == "error"]
    assert len(errors) == 1 and errors[0]["status"] == stopped, coder
    assert errors[0].get("taskId") == "panel-seam-probe-interrupted"

    unknown = report["unknown"]
    assert unknown["ended"] == "SystemExit(1)"
    assert unknown["fail_task"] == [["panel-seam-probe-unknown", "Unknown sub-agent type: nope"]]
    assert [u for u in unknown["updates"] if u.get("presence") == "error"] == []

    # Interrupted after the delivery: while the window prints its success line, or inside
    # complete_task after the result was written. Nothing is failed, no error line goes out,
    # and the process ends like a finished run (exit code 0 in a piped spawn).
    for case in ("delivered", "written"):
        done = report[case]
        assert done["ended"] == "SystemExit(0)", (case, done)
        assert done["complete_task"] == [f"panel-seam-probe-{case}"], (case, done)
        assert done["fail_task"] == [], (case, done)
        assert [u for u in done["updates"] if u.get("presence") == "error"] == [], (case, done)

    # The child's debug logs went to the scratch folder, none to the checkout.
    assert (tmp_path / "debug" / "coding_agent" / "panel-seam-probe-interrupted").is_dir()
    assert not any((ROOT / "logs" / "debug" / agent / f"panel-seam-probe-{case}").exists()
                   for agent in ("coding_agent", "nope")
                   for case in ("interrupted", "unknown", "delivered", "written"))


@pytest.mark.parametrize("case, code", [("interrupted", 130), ("delivered", 0),
                                        ("written", 0)])
def test_the_exit_code_the_parent_reads(tmp_path, case, code):
    """Through VAF's real entry point. The piped lane's parent reports any exit code but 0
    as an error of the step (Platform.open_new_terminal), after the child's own lines: an
    interrupted run exits 130 (the step is failed already), and a run interrupted after
    its delivery exits 0, so its completed step stays completed.
    MUTATION: re-raise the interrupt in the delivered branch - red (130)."""
    out = subprocess.run([sys.executable, "-c", _EXIT_CHILD, case], capture_output=True,
                         text=True, env=_scratch_env(tmp_path), timeout=180, cwd=str(tmp_path))
    assert out.returncode == code, (out.returncode, out.stdout[-2000:], out.stderr[-3000:])
    assert not any((ROOT / "logs" / "debug" / "coding_agent" /
                    f"panel-seam-probe-exit-{c}").exists()
                   for c in ("interrupted", "delivered", "written"))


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
