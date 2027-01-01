# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A word suggestion never holds anything up, not once (vaf/harness/web_server.py).

The lookup ran on the event loop, which carries every frame of every connection: 1.6 ms for a
word that matches nothing at 48,000 learned prefixes, and 0.1 s before decryption for the first
read of an account's corpus. Now it runs on one worker thread, an ask is never awaited by the
receive loop, a newer ask replaces the one before it, and an answer names the text it is for.
"""
import ast
import asyncio
import json
import os
import random
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.cli.autosuggest as auto_mod
import vaf.harness.web_server as ws
from test_live_view_server import (  # noqa: F401 - server_world is a fixture
    BOB, _connect, _send, _until, world as server_world)

SOURCE = Path(ws.__file__).read_text(encoding="utf-8")


class _Socket:
    def __init__(self):
        self.sent = []

    async def send_json(self, frame):
        self.sent.append(frame)


class _Suggester:
    def __init__(self, wait=0.0):
        self.wait = wait
        self.threads = set()

    def suggest(self, text):
        self.threads.add(threading.current_thread().name)
        time.sleep(self.wait(text) if callable(self.wait) else self.wait)
        return text[::-1]


@pytest.fixture(autouse=True)
def own_worker(monkeypatch):
    monkeypatch.setattr(ws, "_AUTOSUGGEST_POOL", None)


def _beside(answer, held):
    """Run the answer and, on the same event loop, let its lookup go. A lookup that runs on the
    loop is never let go: it waits its time out."""
    async def both():
        task = asyncio.create_task(answer)
        for _ in range(5):
            await asyncio.sleep(0)
        held.set()
        await task

    asyncio.run(both())


def test_a_slow_suggester_never_delays_the_loop(monkeypatch):
    """MUTATION: call the suggester in the coroutine itself - red."""
    held, let_go = threading.Event(), []
    monkeypatch.setattr(ws, "AUTOSUGGEST_BUDGET_S", 30)
    slow = _Suggester(lambda text: let_go.append(held.wait(3)) or 0)
    monkeypatch.setattr(ws, "autosuggest_for", lambda scope: slow)
    socket = _Socket()
    _beside(ws._answer_autosuggest(socket, "alice", "hallo"), held)
    assert let_go == [True], "the event loop stood still while a suggestion was looked up"
    assert socket.sent == [{"type": "autosuggest_result", "text": "hallo", "suggestion": "ollah"}]
    assert slow.threads == {"vaf-autosuggest-0"}


def test_the_first_read_of_a_corpus_is_off_the_loop(monkeypatch):
    """MUTATION: call `autosuggest_for` before the executor - red."""
    held, let_go = threading.Event(), []

    def first_load(scope):
        let_go.append(held.wait(3))
        return _Suggester()

    monkeypatch.setattr(ws, "autosuggest_for", first_load)
    monkeypatch.setattr(ws, "AUTOSUGGEST_BUDGET_S", 30)
    _beside(ws._answer_autosuggest(_Socket(), "alice", "hallo"), held)
    assert let_go == [True], "the event loop stood still while a corpus was read"


def test_a_lookup_past_its_budget_sends_nothing(monkeypatch):
    """MUTATION: drop the `wait_for` - red. The lookup lasts until the answer has given up."""
    given_up = threading.Event()
    monkeypatch.setattr(ws, "AUTOSUGGEST_BUDGET_S", 0.05)
    monkeypatch.setattr(ws, "autosuggest_for",
                        lambda scope: _Suggester(lambda text: given_up.wait(3) and 0))
    socket = _Socket()
    asyncio.run(ws._answer_autosuggest(socket, "alice", "hallo"))
    given_up.set()
    assert socket.sent == []


def test_a_failing_lookup_or_a_closed_socket_is_nobodys_error(monkeypatch):
    class Closed(_Socket):
        async def send_json(self, frame):
            raise RuntimeError("Cannot call send once a close message has been sent")

    def broken(scope):
        raise OSError("no key")

    monkeypatch.setattr(ws, "autosuggest_for", broken)
    asyncio.run(ws._answer_autosuggest(_Socket(), "alice", "hallo"))
    monkeypatch.setattr(ws, "autosuggest_for", lambda scope: _Suggester())
    asyncio.run(ws._answer_autosuggest(Closed(), "alice", "hallo"))
    socket = _Socket()
    monkeypatch.setattr(ws, "autosuggest_for", lambda scope: None)
    asyncio.run(ws._answer_autosuggest(socket, None, "hallo"))
    assert socket.sent == [], "a connection without an account got an answer"


def test_a_newer_ask_supersedes(monkeypatch):
    """MUTATION: stop cancelling the task before - red."""
    held = threading.Event()
    monkeypatch.setattr(ws, "AUTOSUGGEST_BUDGET_S", 30)
    monkeypatch.setattr(ws, "autosuggest_for", lambda scope: _Suggester(lambda text: held.wait(20) and 0))
    socket = _Socket()

    async def asks():
        tasks = [None]
        for text in ("ha", "hal", "hall", "hallo"):
            tasks.append(ws._ask_autosuggest(tasks[-1], socket, "alice", text))
            await asyncio.sleep(0)
        # Nothing to look up any more (the box was emptied): the ask under way is dropped too.
        dropped = [ws._ask_autosuggest(None, socket, "alice", "weg") for _ in range(3)]
        await asyncio.sleep(0)
        for task, empty in zip(dropped, ("", None, 5)):
            assert ws._ask_autosuggest(task, socket, "alice", empty) is None
        held.set()
        await asyncio.wait([*tasks[1:], *dropped])

    asyncio.run(asks())
    assert [f["text"] for f in socket.sent] == ["hallo"]


def test_the_receive_loop_awaits_no_lookup():
    """MUTATION: `await _answer_autosuggest(...)` in the branch, or learn on the loop - red."""
    endpoint = next(n for n in ast.walk(ast.parse(SOURCE))
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == "websocket_endpoint")
    branch = next(n for n in ast.walk(endpoint) if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "type == 'get_autosuggest'")
    body = "\n".join(ast.unparse(n) for n in branch.body)
    assert "_ask_autosuggest(autosuggest_task, websocket, manager.get_connection_user(websocket)" in body
    assert "await" not in body
    used = {n.func.id for n in ast.walk(endpoint) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "autosuggest_for" not in used, "the receive loop loads or reads a corpus itself"
    assert "_autosuggest_pool().submit(TypedLine(manager.get_connection_user(websocket), typed_content).learn)" \
        in ast.unparse(endpoint)


def test_the_socket_answers_and_goes_on(server_world, monkeypatch):  # noqa: F811
    """The real connection: a lookup under way holds up no other command, and the newest ask is
    answered. MUTATION: await the lookup in the branch - red (the next answer never comes)."""
    held = threading.Event()
    monkeypatch.setattr(server_world, "AUTOSUGGEST_BUDGET_S", 30)
    monkeypatch.setattr(server_world, "autosuggest_for",
                        lambda scope: _Suggester(lambda text: held.wait(20) and 0))
    with _connect(server_world, BOB, "bob") as socket:
        _until(socket, "live_replay")       # the greeting brings a session_list of its own
        for text in ("ha", " hallo"):
            _send(socket, {"type": "get_autosuggest", "text": text})
        _send(socket, {"type": "get_sessions"})
        before = [f["type"] for f in _until(socket, "session_list")]
        held.set()
        answer = _until(socket, "autosuggest_result")[-1]
    assert "autosuggest_result" not in before
    # The text comes back as it was asked, blanks included: the page compares it with its own.
    assert answer == {"type": "autosuggest_result", "text": " hallo", "suggestion": "ollah "}


def test_only_the_end_of_a_long_ask_is_looked_up(monkeypatch):
    """MUTATION: look the whole text up, or answer an ask of any size - red."""
    seen = []

    class Seen(_Suggester):
        def suggest(self, text):
            seen.append(text)
            return "x"

    monkeypatch.setattr(ws, "autosuggest_for", lambda scope: Seen())
    socket = _Socket()

    async def asks():
        long = "wort " * 1000 + "ende"
        await ws._ask_autosuggest(None, socket, "alice", long)
        assert ws._ask_autosuggest(None, socket, "alice", "a" * (ws.AUTOSUGGEST_MAX_CHARS + 1)) is None
        return long

    long = asyncio.run(asks())
    assert [len(text) for text in seen] == [ws.AUTOSUGGEST_TAIL_CHARS] and seen[0].endswith(" ende")
    assert [f["text"] for f in socket.sent] == [long], "an older client compares it with the whole text"


def test_suggest_survives_a_concurrent_learn(tmp_path):
    """MUTATION: drop the guard in `suggest` - red. The corpus changes while it is read."""
    class Learning(dict):
        def __iter__(self):
            for n, key in enumerate(list(super().__iter__())):
                if n == 1:
                    raise RuntimeError("dictionary changed size during iteration")
                yield key

    suggester = auto_mod.SmartAutoSuggest(tmp_path / "words.json")
    suggester.learned_phrases = Learning({"xa": Counter(), "xb": Counter()})
    assert suggester.suggest("zz") is None
    suggester.learned_phrases = {"zzz": Counter()}
    assert suggester.suggest("zz") == "z"


def test_ask_interleavings(monkeypatch):
    """Random asks against random lookup times. VAF_FUZZ_DRAWS draws more of them."""
    monkeypatch.setattr(ws, "AUTOSUGGEST_BUDGET_S", 5.0)
    rng = random.Random(622)

    async def draw():
        waits = {}
        monkeypatch.setattr(ws, "autosuggest_for", lambda scope: _Suggester(lambda text: waits[text]))
        socket, asked, task = _Socket(), [], None
        for n in range(rng.randint(1, 12)):
            text = f"{n}-" + "".join(rng.choice("ab ") for _ in range(rng.randint(0, 6)))
            waits[text] = rng.random() * 0.005
            asked.append(text)
            task = ws._ask_autosuggest(task, socket, "alice", text)
            await asyncio.sleep(rng.random() * 0.005)
        await asyncio.wait([task])
        answered = [f["text"] for f in socket.sent]
        order = [asked.index(text) for text in answered]
        assert order == sorted(set(order)), (asked, answered)
        assert answered and answered[-1] == asked[-1], (asked, answered)
        assert all(f["suggestion"] == f["text"][::-1] for f in socket.sent)

    async def draws():
        for _ in range(int(os.environ.get("VAF_FUZZ_DRAWS", "40"))):
            await draw()

    asyncio.run(draws())


# ── a write that does not work ────────────────────────────────────────────────

@pytest.fixture
def words(tmp_path, monkeypatch):
    """A word list whose timers only run when a test says so, and the waits it asked for."""
    from vaf.cli import autosuggest

    class Timer:
        def __init__(self, seconds, call):
            self.seconds, self.call, self.cancelled = seconds, call, False

        def start(self):
            waits.append(self)

        def cancel(self):
            self.cancelled = True
    waits = []
    monkeypatch.setattr(autosuggest.threading, "Timer", Timer)
    path = tmp_path / "autosuggest.json"

    def fire():
        timer = waits.pop()
        assert not waits or all(t.cancelled for t in waits)
        waits.clear()
        timer.call()
        return timer.seconds
    return SimpleNamespace(path=path, waits=waits, fire=fire, make=lambda: autosuggest.SmartAutoSuggest(path))


def _stored(path):
    from vaf.core import data_files
    return json.loads(data_files.read_bytes(path))


@pytest.mark.parametrize("what", ["the write", "the read before it"])
def test_a_failed_write_is_tried_again_without_typing(words, monkeypatch, what):
    """After 3, 30 and 300 seconds and then every 300, until it works; then the waits begin anew.
    MUTATIONS: no new timer after the failure; never forget the failed writes - red."""
    from vaf.core import data_files
    list_ = words.make()
    name = "write_json_atomic" if what == "the write" else "read_bytes"
    real = getattr(data_files, name)

    def refuse(*_a, **_k):
        raise OSError("no space left")
    if what != "the write":
        words.path.write_text('{"good": {"evening": 1}}', encoding="utf-8")
    monkeypatch.setattr(data_files, name, refuse)
    list_.learn("good morning")
    assert [words.fire() for _ in range(6)] == [3.0, 3.0, 30.0, 300.0, 300.0, 300.0]
    monkeypatch.setattr(data_files, name, real)
    assert words.fire() == 300.0 and words.waits == []
    assert _stored(words.path)["good"]["morning"] == 1
    monkeypatch.setattr(data_files, name, refuse)
    words.path.write_text("{}", encoding="utf-8")       # by another process
    list_.learn("good night")
    assert [words.fire() for _ in range(3)] == [3.0, 3.0, 30.0]


def test_typing_goes_on_while_the_file_cannot_be_written(words, monkeypatch):
    """MUTATION: write again on the thread that learns - red."""
    from vaf.core import data_files
    list_, writers = words.make(), []

    def refuse(*_a, **_k):
        writers.append(threading.current_thread())
        raise OSError("no space left")
    monkeypatch.setattr(data_files, "write_json_atomic", refuse)
    for word in ("one two", "three four"):
        list_.learn(word)
        assert list_.suggest(word.split()[0] + " ") == word.split()[1]
    assert writers == [] and len([t for t in words.waits if not t.cancelled]) == 1


@pytest.mark.parametrize("raw", [b"{torn", b"[1]", b'{"good": 3}', b'{"good": {"a": "b"}}', b"\xff\xfe"])
def test_a_damaged_file_is_kept_under_another_name(words, monkeypatch, raw, caplog):
    """Once, when there is something to write, and with one line in the log. MUTATION: write over it
    - red."""
    from vaf.core import data_files
    words.path.write_bytes(raw)
    list_ = words.make()
    list_.flush()
    assert words.path.read_bytes() == raw and words.waits == []
    list_.learn("good morning")
    words.fire()
    assert _stored(words.path)["good"] == {"morning": 1}
    kept = [p for p in words.path.parent.iterdir() if ".damaged-" in p.name]
    assert [p.read_bytes() for p in kept] == [raw]
    assert len([r for r in caplog.records if "damaged" in r.message]) == 1
    list_.learn("good night")
    words.fire()
    assert [p for p in words.path.parent.iterdir() if ".damaged-" in p.name] == kept


@pytest.mark.parametrize("why", ["in use", "its key is not here", "its key is not here, and another one opens the chats"])
def test_a_file_that_is_only_closed_now_stays(words, monkeypatch, why, caplog):
    """A key can come back, so no file is put aside for it. MUTATIONS: take every file that cannot
    be read for damaged; ask whether the key opens other files - red each."""
    from vaf.core import data_files, secure_store
    raw = b'{"good": {"evening": 1}}'
    if why == "in use":
        def read(_path, **_k):
            raise PermissionError("another program has it")
        words.path.write_bytes(raw)
        monkeypatch.setattr(data_files, "read_past_a_writer", read)
        monkeypatch.setattr(secure_store, "read_past_a_writer", read)
    else:
        raw = data_files.FILE_MAGIC + b"x" * 60
        words.path.write_bytes(raw)
        monkeypatch.setattr(data_files, "key_opens_other_files", lambda _p: why != "its key is not here")
    list_ = words.make()
    list_.learn("good morning")
    assert words.fire() == 3.0 and words.fire() == 3.0
    assert words.path.read_bytes() == raw
    assert [p.name for p in words.path.parent.iterdir() if "damaged" in p.name] == []
    assert len([r for r in caplog.records if "cannot be opened" in r.message]) == (why != "in use")
