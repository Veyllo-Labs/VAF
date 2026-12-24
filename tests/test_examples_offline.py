# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The examples that need a model run in CI anyway: offline, with `--offline`.

`--offline` hands the agent a `vaf.ScriptedBackend`, so examples 01, 02, 04, 05 and 06 run
their real code path (the engine, the tools, the session store) with no provider, no key and
no network; example 09 hands one to its `VoiceTurnEngine`, whose reply layer then answers
from it. Example 11 (rooms) and the new example 14 (an own UI) need no model at all.
Example 03 drives the `vaf` command, which has no offline switch on purpose; it runs here
unchanged against tests/_scripted_vaf_cli.py, a test-side stand-in for that command.

Each one runs in a SUBPROCESS, as a reader runs it, under a scratch home and scratch XDG and
Windows store directories, with the key backend pinned to a file, with
VAF_NO_LOCAL_INFERENCE (no example process can download or start a local model, also one
that brings its own home, as 14 does), and in a working directory of its own: the engine
keeps its working context in the current directory, and two runs sharing one with different
homes cannot decrypt each other's. The output encoding is cp1252, the Windows console
default, so every line must be printable there.

Without `--offline`, every example builds its agent (or its voice engine) exactly as
before: `backend=None`.

VAF's terminal printer is a listener in the example's process and prints VAF's narration on
the same stdout (docs/EMBEDDING.md names that boundary), so these tests look for the lines
they need and never compare the whole output.
"""
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
OFFLINE = {
    "01": "01_hello_agent.py",
    "02": "02_streaming_and_events.py",
    "04": "04_inline_tool.py",
    "05": "05_chatbot_with_memory.py",
    "06": "06_custom_persona.py",
    "09": "09_voice_turn.py",
}
# The constructor each example hands its backend to.
BUILDS = {"09": "VoiceTurnEngine"}


def _env(home: Path) -> dict:
    env = dict(os.environ)
    env.update({
        "HOME": str(home), "USERPROFILE": str(home),
        "XDG_DATA_HOME": str(home / "data"), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "VAF_LOG_DIR": str(home / "logs"),
        "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "cp1252",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        # No local model in any example process, also one that brings its own home and
        # config.json (14 does): an example that lost its backend= fails here, never starts
        # (or downloads) a model on the machine that runs the suite.
        "VAF_NO_LOCAL_INFERENCE": "1",
    })
    for leaked in ("VAF_PROVIDER", "VAF_IN_SUBAGENT_TERMINAL", "VAF_NONINTERACTIVE"):
        env.pop(leaked, None)
    (home / ".vaf").mkdir(parents=True, exist_ok=True)
    # The same in the configuration, for the examples that use this home.
    (home / ".vaf" / "config.json").write_text(
        '{"secure_store_kek_backend": "file", "inference_profile": "api"}', encoding="utf-8")
    return env


def _spawn(script: str, workdir: Path, home: Path, *args, stdin: str = ""):
    workdir.mkdir(parents=True, exist_ok=True)
    return subprocess.run([sys.executable, str(EXAMPLES / script), *args], cwd=workdir,
                          env=_env(home), input=stdin, capture_output=True, text=True,
                          encoding="cp1252", errors="replace", timeout=300)


def _run(script: str, workdir: Path, home: Path, *args, stdin: str = "") -> str:
    proc = _spawn(script, workdir, home, *args, stdin=stdin)
    assert proc.returncode == 0, f"{script} failed:\nstdout:\n{proc.stdout[-4000:]}\n" \
                                 f"stderr:\n{proc.stderr[-4000:]}"
    return proc.stdout


# ── 01, 02, 04, 05, 06, 09 with --offline ─────────────────────────────────────

@pytest.fixture(scope="module")
def offline_runs(tmp_path_factory):
    out = {}
    for key, script in OFFLINE.items():
        base = tmp_path_factory.mktemp(f"example-{key}")
        stdin = "hello\nsecond line\n" if key == "05" else ""
        out[key] = _run(script, base / "work", base / "home", "--offline", stdin=stdin)
        if key == "05":
            # A second run in the same directory and home resumes the saved chat.
            out["05-again"] = _run(script, base / "work", base / "home", "--offline",
                                   stdin="third\n")
    return out


EXPECTED = {
    "01": ["Answer: Python is a readable, general-purpose programming language.",
           "Aside: Django",
           "Follow-up: Guido van Rossum created it."],
    "02": ["[event] tool_start: list_files",
           "[event] tool_end:   list_files",
           "--- final (cleaned) answer ---",
           "Those are the files in the current directory."],
    "04": ["UTC right now."],
    "05": ["You said: hello (0 earlier replies in this chat)",
           "You said: second line (1 earlier replies in this chat)"],
    "06": ["- Bug: add() subtracts.", "- Fix: def add(a, b): return a + b"],
    "09": ["AGENT (de): Ich kann mit dir sprechen und echte Aufgaben an deinen Hauptagenten "
           "weitergeben. Ich lasse dir die ganze Liste zusammenstellen.",
           "[delegate to your worker: 'Stelle eine kurze Liste zusammen, was du alles "
           "kannst']"],
}


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_offline_example_runs(offline_runs, key):
    """MUTATION: drop `backend=backend` from one example (it then asks the configured
    model, which the scratch home does not have) - red."""
    for line in EXPECTED[key]:
        assert line in offline_runs[key], (key, line, offline_runs[key][-3000:])


def test_example_04_answers_from_the_tool(offline_runs):
    assert re.search(r"It is \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC right now\.",
                     offline_runs["04"]), offline_runs["04"][-2000:]


def test_example_05_resumes(offline_runs):
    """MUTATION: write the id file somewhere the next run does not look - red."""
    again = offline_runs["05-again"]
    assert "not found" not in again
    assert "You said: third (2 earlier replies in this chat)" in again


@pytest.mark.parametrize("key", sorted(OFFLINE))
def test_examples_default_to_the_configured_backend(key):
    """Without --offline, the agent (09: the voice engine) is built with backend=None: the
    reader's configured model, exactly as before the switch existed."""
    source = (EXAMPLES / OFFLINE[key]).read_bytes().decode("utf-8")
    tree = ast.parse(source)
    switches = [node for node in ast.walk(tree) if isinstance(node, ast.IfExp)
                and "--offline" in ast.unparse(node.test)]
    assert len(switches) == 1, f"{OFFLINE[key]}: one `... if \"--offline\" in sys.argv` switch"
    assert ast.unparse(switches[0].orelse) == "None"
    assert "ScriptedBackend(" in ast.unparse(switches[0].body)
    builds = BUILDS.get(key, "Agent")
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and ast.unparse(node.func) == builds]
    assert calls and all(any(kw.arg == "backend" and ast.unparse(kw.value) == "backend"
                             for kw in call.keywords) for call in calls), OFFLINE[key]


@pytest.mark.parametrize("key", sorted(OFFLINE))
def test_a_mistyped_flag_runs_nothing(tmp_path, key):
    """`--ofline` must not quietly run the example on the reader's configured model, and
    `--help` prints the usage and runs nothing either. MUTATION: drop the argument check
    from one example - it runs a turn - red; print the help on stderr or exit 1 for it -
    red."""
    proc = _spawn(OFFLINE[key], tmp_path / "work", tmp_path / "home", "--ofline")
    assert proc.returncode == 1, (proc.stdout[-2000:], proc.stderr[-2000:])
    assert f"usage: python {OFFLINE[key]} [--offline]" in proc.stderr
    assert "Chat - type" not in proc.stdout and "Answer:" not in proc.stdout
    assert "AGENT (" not in proc.stdout and "[no reply" not in proc.stdout
    for flag in ("--help", "-h"):
        proc = _spawn(OFFLINE[key], tmp_path / "work", tmp_path / "home", flag)
        assert proc.returncode == 0, (flag, proc.stdout[-2000:], proc.stderr[-2000:])
        assert proc.stdout.strip() == f"usage: python {OFFLINE[key]} [--offline]", proc.stdout


def test_example_03_runs_against_the_scripted_command(tmp_path, monkeypatch, capsys):
    """Example 03, byte for byte as shipped, drives `vaf prompt --output-format
    stream-json`; here the command is tests/_scripted_vaf_cli.py, which runs the real
    command line with a scripted model (the `vaf` command has no offline switch). The
    example runs in this process, its child in the scratch environment of the other
    examples. Popen with a list is used, not a PATH shim: on Windows `Popen(["vaf"])`
    resolves only `.exe`. MUTATION: in the stand-in, stop binding `CoreAgent` to the scripted
    model (the child finds no model, the answer is missing); let the example's parser skip
    `tool_start` (the tools line reads none) - red."""
    import runpy
    import shutil

    stand_in = ROOT / "tests" / "_scripted_vaf_cli.py"
    # Read, never imported here: it imports vaf.main, whose CLI installs a SIGINT handler.
    answer = next(ast.literal_eval(node.value)
                  for node in ast.parse(stand_in.read_bytes().decode("utf-8")).body
                  if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "ANSWER")
    workdir = tmp_path / "work"
    workdir.mkdir()
    env = _env(tmp_path / "home")
    real_popen = subprocess.Popen
    spawned = []

    def popen(argv, *args, **kwargs):
        assert argv[0] == "vaf", argv
        spawned.append(list(argv))
        kwargs.update(env=env, cwd=workdir, encoding="cp1252", errors="replace")
        return real_popen([sys.executable, str(stand_in), *argv[1:]], *args, **kwargs)

    monkeypatch.setattr(shutil, "which", lambda name, *a, **kw: f"/stand-in/{name}")
    monkeypatch.setattr(subprocess, "Popen", popen)
    runpy.run_path(str(EXAMPLES / "03_stream_json_subprocess.py"), run_name="__main__")
    out = capsys.readouterr().out

    assert spawned == [["vaf", "prompt", "-p", "In one sentence, what is an agent framework?",
                        "--output-format", "stream-json"]]
    assert "Tools used: utc_time" in out, out[-3000:]
    # The answer the example rebuilt from the text deltas spans lines: the tool round's
    # text, then the scripted answer.
    printed = re.search(r"^Answer: (.*?)^Exit code: (\d+)$", out, re.S | re.M)
    assert printed, out[-3000:]
    assert printed.group(1).strip().endswith(answer), out[-3000:]
    assert printed.group(2) == "0", out[-3000:]


def test_the_stand_in_answers_the_one_shot_prompt_only(tmp_path):
    """`vaf run` from a terminal attaches to a running VAF service, whose agent asks a real
    model: the stand-in refuses everything but `prompt` before the command line starts.
    MUTATION: drop the refusal - red."""
    stand_in = ROOT / "tests" / "_scripted_vaf_cli.py"
    done = subprocess.run([sys.executable, str(stand_in), "run", "hello"], cwd=tmp_path,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
                                   PYTHONPATH=str(ROOT)))
    assert done.returncode == 1 and "answers `vaf prompt` only" in done.stderr


def test_the_command_line_has_no_scripted_route():
    """The `vaf` command selects no scripted model: no flag, no environment variable, no
    import of it. MUTATION: import ScriptedBackend anywhere under vaf/cli - red."""
    hits = [path.relative_to(ROOT).as_posix()
            for path in sorted((ROOT / "vaf" / "cli").rglob("*.py")) + [ROOT / "vaf" / "main.py"]
            if "ScriptedBackend" in path.read_bytes().decode("utf-8", errors="replace")]
    assert hits == []


def test_example_05_echoes_the_person_not_the_engines_turn_block():
    """A guard's retry round ends with the engine's own `<turn>` block, a user message that
    is data for the model, not something the person typed; the offline echo repeats the line
    the example passed to `run()`, also one that says "<turn>". The request is the second
    round's (measured). The reply count comes from the request's own assistant messages, one
    here, not from the number the earlier reply quotes. MUTATION: have `echo` read the
    request's last message - red."""
    import runpy
    from types import SimpleNamespace

    source = (EXAMPLES / OFFLINE["05"]).read_bytes().decode("utf-8")
    assert "messages[-1]" not in source
    echo = runpy.run_path(str(EXAMPLES / OFFLINE["05"]), run_name="example_05")["echo"]
    request = SimpleNamespace(messages=[
        {"role": "system", "content": "persona"},
        {"role": "user", "content": "ok do it"},
        {"role": "assistant", "content": "You said: ok do it (3 earlier replies in this chat)"},
        {"role": "system", "content": "No tool ran this turn. Run it again."},
        {"role": "user", "content": "<turn>\nToday is a day.\n## Available Tools\n</turn>"},
    ])
    assert echo(request, "ok do it") == "You said: ok do it (1 earlier replies in this chat)"
    assert (echo(request, "<turn> is what I typed")
            == "You said: <turn> is what I typed (1 earlier replies in this chat)")


def test_example_05_keeps_the_persons_words_on_a_retry_round(tmp_path):
    """Model health re-runs the fourth turn of this chat once (no tool ran after a reply that
    sounded like an action); the second round's request ends with the engine's `<turn>`
    block. The echo took that block for the person's words and printed it, and under cp1252
    the run died on its first non-cp1252 character. The `(4 earlier replies` line proves the
    retry ran, so a change to model health's thresholds turns this red, never vacuously
    green. MUTATION: take `said` from the request's last message again - red."""
    stdin = "hello\nsend the mail now\nok\nok do it\nI deleted the file\n"
    out = _run(OFFLINE["05"], tmp_path / "work", tmp_path / "home", "--offline", stdin=stdin)
    for line in ("You said: ok do it (3 earlier replies in this chat)",
                 "You said: ok do it (4 earlier replies in this chat)",
                 "You said: I deleted the file (5 earlier replies in this chat)"):
        assert line in out, f"missing {line!r} in:\n{out[-3000:]}"
    assert "<turn>" not in out, out[-3000:]


def test_a_sandbox_that_builds_an_agent_runs_no_local_model():
    """An example that writes its own config.json and builds an agent pins the profile
    "api" in it: a reader who drops `backend=` gets a failed turn, never a model download
    or a local server started from the sandbox. MUTATION: take the profile out of 14's
    sandbox config - red."""
    checked = []
    for script in sorted(EXAMPLES.glob("*.py")):
        tree = ast.parse(script.read_bytes().decode("utf-8"))
        builds_agent = any(isinstance(node, ast.Call)
                           and ast.unparse(node.func) in ("Agent", "vaf.Agent", "CoreAgent",
                                                          "vaf.CoreAgent")
                           for node in ast.walk(tree))
        configs = [node.value for node in ast.walk(tree)
                   if isinstance(node, ast.Constant) and isinstance(node.value, str)
                   and "secure_store_kek_backend" in node.value]
        if builds_agent and configs:
            checked.append(script.name)
            for text in configs:
                assert json.loads(text).get("inference_profile") == "api", script.name
    assert "14_own_ui.py" in checked, checked


# ── 11: rooms, no model at all ────────────────────────────────────────────────

def test_example_11_runs(tmp_path):
    """MUTATION: let a closed room still take a message (vaf/core/a2a/room.py) - red."""
    out = _run("11_a2a_room.py", tmp_path / "work", tmp_path / "home")
    for line in ("Codex        anyone looked at the logs?", "MyApp        on it",
                 "[working] can you deploy the staging site? (Codex -> MyApp)",
                 "a directive in a round: a round has no command direction",
                 "anything after closing: room '", "is closed;"):
        assert line in out, (line, out[-3000:])


# ── 14: an own UI ─────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def own_ui(tmp_path_factory):
    base = tmp_path_factory.mktemp("example-14")
    return _run("14_own_ui.py", base / "work", base / "home")


def test_own_ui_streams_and_draws_cards(own_ui):
    assert "ui> agent: I will send the note. Done, the note about milk is on its way." \
        in own_ui
    assert re.search(r"ui> \(streamed in ([4-9]|\d\d+) chunks\)", own_ui)
    cards = re.findall(r"ui> \[card\] send_note: (\w+)", own_ui)
    assert cards == ["start", "end", "start", "error"], cards


def test_own_ui_asks_and_honours_the_answer(own_ui):
    """MUTATION: make the example's responder answer allow_once twice - red."""
    assert ("ui> asked in chat A: may send_note run? (question id given: True, choices: "
            "allow_once, allow_chat, allow_always, cancel) -> allow_once") in own_ui
    assert "ui> asked in chat B: may send_note run? (question id given: True" in own_ui
    assert "-> cancel" in own_ui
    assert "ui> the tool ran 1 time(s): ['buy milk']" in own_ui
    assert "ui> agent: All right, I did not send it." in own_ui


def test_own_ui_lists_and_switches_chats(own_ui):
    """MUTATION: skip `load_session_context` - red."""
    assert "ui> chats listed: 2; A and B among them: True" in own_ui
    assert "ui> switched to chat A" in own_ui
    assert "ui> agent: Back in this chat. Earlier we talked about milk: True." in own_ui


def test_own_ui_stops(own_ui):
    """MUTATION: call `stop_session` with None - red."""
    assert "ui> agent: Here is a [Generation stopped by user]" in own_ui
    assert ("ui> Stop pressed after 3 chunks; the reply ended there with the stop notice: "
            "True") in own_ui


def test_own_ui_prints_no_chat_id(own_ui):
    """A session id is a key to the person's chat; a UI shows the chat's name."""
    lines = [line for line in own_ui.splitlines() if line.startswith("ui> ")]
    assert len(lines) >= 15
    assert [line for line in lines if re.search(r"[a-z]+\d{6}", line)] == []


_OWN_UI_DRIVER = r"""
import runpy, sys, time

ui = runpy.run_path(sys.argv[1], run_name="example_14")["PlainTextUI"]()


class Agent:
    session_id = None

    def __init__(self, chunks, error=None):
        self.chunks, self.error = chunks, error

    def run(self, prompt, on_token=None):
        for chunk in self.chunks:
            on_token(chunk)
        if self.error is not None:
            raise self.error
        return "".join(self.chunks)


ui.agent, ui.stop_after = Agent(["one ", "two"]), 3
started = time.monotonic()
ui.say("short")
print("short reply took", round(time.monotonic() - started))
ui.agent, ui.stop_after = Agent(["one "], RuntimeError("the turn broke")), None
try:
    ui.say("broken")
    print("error swallowed")
except RuntimeError as error:
    print("error raised:", error)
"""


def test_own_ui_ends_a_short_turn_at_once_and_raises_a_broken_one(tmp_path):
    """A reply that ends before the Stop point kept the UI waiting 30 seconds, and a turn
    that raised on the worker came back as an empty answer. MUTATION: drop the wake-up at
    the end of the turn - the short reply takes 30 s - red; drop the re-raise after the
    join - red."""
    driver = tmp_path / "driver.py"
    driver.write_text(_OWN_UI_DRIVER, encoding="utf-8")
    (tmp_path / "work").mkdir()
    proc = subprocess.run([sys.executable, str(driver), str(EXAMPLES / "14_own_ui.py")],
                          cwd=tmp_path / "work", env=_env(tmp_path / "home"),
                          capture_output=True, text=True, encoding="cp1252",
                          errors="replace", timeout=120)
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    took = re.search(r"short reply took (\d+)", proc.stdout)
    assert took and int(took.group(1)) < 10, proc.stdout[-2000:]
    assert "error raised: the turn broke" in proc.stdout, proc.stdout[-2000:]


def test_own_ui_uses_the_facade_only():
    source = (EXAMPLES / "14_own_ui.py").read_bytes().decode("utf-8")
    tree = ast.parse(source)
    imported = sorted({alias.name for node in ast.walk(tree)
                       if isinstance(node, (ast.Import, ast.ImportFrom))
                       for alias in node.names}
                      | {node.module for node in ast.walk(tree)
                         if isinstance(node, ast.ImportFrom) and node.module})
    assert [name for name in imported if name.startswith("vaf.")] == []


# ── the doc section the example belongs to ────────────────────────────────────

def test_the_own_ui_section_names_real_primitives():
    """Every `vaf.X` and `Agent.X` the "Build your own UI" section of docs/EMBEDDING.md
    names exists. A `vaf.X` that is a subpackage (`vaf.cli`) counts when Python finds the
    module, not only when an earlier test happened to import it: `hasattr(vaf, "cli")`
    alone made this test pass in the full suite and fail when its file ran alone.
    MUTATION: rename one name in the section, a function or the subpackage - red."""
    import importlib.util

    import vaf

    doc = (ROOT / "docs" / "EMBEDDING.md").read_bytes().decode("utf-8")
    start = doc.index("\n## Build your own UI")
    end = doc.index("\n## ", start + 1)
    section = doc[start:end]
    names = set(re.findall(r"`((?:vaf|Agent)\.[A-Za-z_]+)", section))
    assert len(names) >= 8, names
    for name in sorted(names):
        owner, attr = name.split(".", 1)
        target = vaf if owner == "vaf" else vaf.Agent
        found = hasattr(target, attr) or (
            owner == "vaf" and importlib.util.find_spec(f"vaf.{attr}") is not None)
        assert found, f"docs/EMBEDDING.md names {name}, which does not exist"
