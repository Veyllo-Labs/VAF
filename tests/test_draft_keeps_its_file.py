# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A message that waits for the person's decision goes out with the file it was written with.

A `send_whatsapp` call to somebody else is parked with a copy of its file
(vaf/core/outbound_hold.py, kept by vaf/core/channel_message_store.py). Pinned here: every surface
sends that copy, whatever became of the original; a call whose file cannot be kept is neither
parked nor sent; the copy is sealed on disk and goes with the decision.

The real chat seam, tool, sender and sender loop; only the Node's standard input is a recorder
(`world`), so a send that must not happen shows up in ``world.sent``. The entry is changed at named
moments, nothing depends on timing. Every test names the mutation that turns it red."""
import asyncio
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_checked_file_is_opened import (ALICE, MINE, OTHER, PLACES, _pair, accounts,  # noqa: F401
                                         handles)
from test_outbound_hold_wiring import _bare_agent
from test_sent_file_is_the_checked_file import (_actions, _needs_open_files_to_move, _swap,
                                                _with_loop, wa, world)  # noqa: F401

from vaf.core import channel_message_store as store
from vaf.core import channels, data_files, outbound_hold, secure_store, whatsapp_send
from vaf.core.outbound_hold import FILE_NOT_AVAILABLE, HELD_PREFIX
from vaf.tools.send_whatsapp import SendWhatsAppTool

PHONE = "+491700000042"
WHO = {"username": "alice", "user_scope_id": ALICE}
NOT_SENT = "Nothing was sent or parked."


@pytest.fixture
def chat(world, monkeypatch):  # noqa: F811
    """Alice's web chat: ``ask(path)`` is one `send_whatsapp` call of her agent. A call the seam
    lets through would be a send without a decision, so it fails the test."""
    store._reset_announce_state()
    monkeypatch.setattr("vaf.core.agent_events.announce_change", lambda *_a, **_k: None)
    monkeypatch.setattr("vaf.core.task_queue.enqueue_wake_turn", lambda **_k: None)
    agent = _bare_agent()
    agent._current_user_scope_id = ALICE
    agent._current_user_role = "user"

    def ask(path, **more):
        answer = agent._chat_session_plumbing(
            "send_whatsapp", {"to_phone": PHONE, "message": "here it is", "file_path": str(path),
                              "_agent": agent, **more})
        if answer is None:
            pytest.fail("the call went on to the send")
        return answer
    return SimpleNamespace(agent=agent, ask=ask, world=world)


def _drafts():
    return store.held_sends("alice", ALICE, state="", limit=None)


def _copies():
    return sorted(store._held_files_dir("alice", ALICE).glob("*"))


def _parked(chat, path):
    answer = chat.ask(path)
    assert answer.startswith(HELD_PREFIX), answer
    return _drafts()[0]["id"]


def _send(entry_id):
    return _with_loop(lambda: outbound_hold.send_draft("call", entry_id, user_role="user", **WHO),
                      wa._sender_loop)


def _by_the_card(entry_id, _monkeypatch):
    from vaf.api import outbox_routes
    request = SimpleNamespace(state=SimpleNamespace(user={**WHO, "role": "user"}))
    return asyncio.run(outbox_routes.send_entry("call", entry_id, request))["ok"]


def _by_the_terminal(entry_id, monkeypatch):
    from typer.testing import CliRunner
    from vaf.cli.cmd import outbox
    monkeypatch.setattr(outbox, "_identity", lambda: ("alice", ALICE))
    return CliRunner().invoke(outbox.app, ["send", "call", str(entry_id)]).exit_code == 0


# -- what was approved is what goes out --------------------------------------------------------

@pytest.mark.parametrize("surface", [_by_the_card, _by_the_terminal])
@pytest.mark.parametrize("change", ["other text", "another file", "gone", "folder gone"])
def test_the_file_goes_out_as_it_was_when_the_draft_was_written(
        accounts, chat, monkeypatch, surface, change):  # noqa: F811
    """The Veyllo App's card: `test_ok_sends_the_file_the_draft_was_written_with`. MUTATION: hand
    on ``file_path`` instead of the kept copy in `approve_call` - red."""
    path = _pair(accounts, "Rechnung März (2).txt")
    entry_id = _parked(chat, path)
    if change == "other text":
        path.write_text("something else")
    elif change == "another file":
        path.unlink()
        path.write_text(OTHER)
    elif change == "gone":
        path.unlink()
    else:
        shutil.rmtree(path.parent)
    assert chat.world.sent == []
    assert _with_loop(lambda: surface(entry_id, monkeypatch), wa._sender_loop)
    assert chat.world.sent == [("Rechnung März (2).txt", MINE.encode())]


@pytest.mark.parametrize("place", PLACES)
def test_a_link_in_the_files_place_changes_nothing(accounts, chat, place):  # noqa: F811
    """MUTATION: as above."""
    _needs_open_files_to_move()
    entry_id = _parked(chat, _pair(accounts, "f.txt"))
    _swap(accounts, PLACES[place].format("f.txt"))()
    assert _send(entry_id)["ok"]
    assert chat.world.sent == [("f.txt", MINE.encode())]


def test_an_edit_changes_the_words_and_keeps_the_file(accounts, chat, monkeypatch):  # noqa: F811
    """The rows name the file as it will be sent, never its folder. MUTATION: clear ``file_ref`` in
    `revise_held_send` - red."""
    path = _pair(accounts, "f.txt")
    entry_id = _parked(chat, path)
    path.unlink()
    texts = []
    real = whatsapp_send.send_with_confirmation
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation",
                        lambda user, jid, text, **k: texts.append(text) or real(user, jid, text, **k))
    assert outbound_hold.revise_draft("call", entry_id, body="new words", **WHO)["ok"]
    [row] = outbound_hold.pending("alice", ALICE)
    assert row["attachments"] == ["f.txt"] and str(path.parent) not in json.dumps(row)
    assert _send(entry_id)["ok"]
    assert texts == ["new words"] and chat.world.sent == [("f.txt", MINE.encode())]


def test_an_edit_that_was_accepted_is_what_goes_out(accounts, chat, monkeypatch):  # noqa: F811
    """One edit right before the Send claims the draft, one right after. MUTATION: send the row read
    before the claim in `approve_call` - red."""
    entry_id = _parked(chat, _pair(accounts, "f.txt"))
    texts, edits = [], []
    real_send, real_settle = whatsapp_send.send_with_confirmation, store.settle_held_send
    monkeypatch.setattr(whatsapp_send, "send_with_confirmation", lambda user, jid, text, **k:
                        texts.append(text) or real_send(user, jid, text, **k))

    def edit(words):
        edits.append(outbound_hold.revise_draft("call", entry_id, body=words, **WHO))

    def settle(number, who, state, *args, **kwargs):
        if state != "sending":
            return real_settle(number, who, state, *args, **kwargs)
        edit("just in time")
        claimed = real_settle(number, who, state, *args, **kwargs)
        edit("too late")
        return claimed
    monkeypatch.setattr(store, "settle_held_send", settle)
    assert _send(entry_id)["ok"]
    assert edits == [{"ok": True, "error": ""}, {"ok": False, "error": "not waiting"}]
    assert texts == ["just in time"] and chat.world.sent == [("f.txt", MINE.encode())]


def test_the_file_is_judged_with_the_callers_role(accounts, chat):  # noqa: F811
    """An administrator may send a file outside the own folder, and so may draft one. MUTATION: leave
    ``user_role`` out at the seam - red."""
    _pair(accounts, "f.txt")
    chat.agent._current_user_role = "admin"
    _parked(chat, accounts[1] / "a" / "b" / "f.txt")
    assert _drafts()[0]["file_name"] == "f.txt" and len(_copies()) == 1


def test_an_empty_file_and_a_draft_without_one(accounts, chat):  # noqa: F811
    path = _pair(accounts, "f.txt")
    path.write_bytes(b"")
    assert _send(_parked(chat, path))["ok"]
    assert chat.world.sent == [("f.txt", b"")]
    assert chat.ask("  ").startswith(HELD_PREFIX)
    assert _drafts()[0]["file_ref"] == "" and _copies() == []
    assert outbound_hold.pending("alice", ALICE)[0]["attachments"] == []


# -- a file that cannot be kept ----------------------------------------------------------------

def _broken(*_a, **_k):
    raise OSError(28, "No space left on device")


REASONS = {
    "refused": ("Access denied", lambda c, a, m: a[1] / "a" / "b" / "f.txt"),
    "missing": ("File not found or not a file", lambda c, a, m: a[0] / "nothing.txt"),
    "a folder": ("File not found or not a file", lambda c, a, m: a[0] / "a"),
    "changed": ("changed while it was being opened", lambda c, a, m: (
        c.world.plan.update(judged=[_swap(a, "a/b")]), a[0] / "a" / "b" / "f.txt")[1]),
    "too large": ("larger than 0 MB", lambda c, a, m: (
        m.setitem(channels.CHANNEL_FILE_LIMITS, "whatsapp", 3), a[0] / "a" / "b" / "f.txt")[1]),
    "too much waiting": ("0 MiB together", lambda c, a, m: (
        m.setattr(store, "HELD_FILES_LIMIT", 3), a[0] / "a" / "b" / "f.txt")[1]),
    "copy not written": (os.strerror(28), lambda c, a, m: (
        m.setattr(data_files, "write_bytes_atomic", _broken), a[0] / "a" / "b" / "f.txt")[1]),
    "row not written": (os.strerror(28), lambda c, a, m: (
        m.setattr(store, "_get_conn", _after(store._get_conn, 1)), a[0] / "a" / "b" / "f.txt")[1]),
    "no store": ("could not be saved", lambda c, a, m: (
        m.setattr(store, "init_store", lambda *_a: 1 / 0), a[0] / "a" / "b" / "f.txt")[1]),
    "not decided": ("(RuntimeError)", lambda c, a, m: (
        m.setattr(outbound_hold, "park_refusal", _undecided), a[0] / "a" / "b" / "f.txt")[1]),
    "not looked at": ("(RuntimeError)", lambda c, a, m: (
        m.setattr(outbound_hold, "holds_outward_send", _undecided), a[0] / "a" / "b" / "f.txt")[1]),
}


def _undecided(*_a, **_k):
    raise RuntimeError("no answer")


def _after(real, calls):
    """``real`` for the first ``calls`` calls, then an error (the store is set up, the row fails)."""
    seen = []

    def call(*args):
        seen.append(1)
        return real(*args) if len(seen) <= calls else _broken()
    return call


@pytest.mark.parametrize("asked", [False, True], ids=["person", "app agent"])
@pytest.mark.parametrize("reason", REASONS)
def test_a_file_that_cannot_be_kept_makes_no_draft_and_no_send(
        accounts, handles, chat, reason, asked):  # noqa: F811
    """MUTATION: let `HoldRefused` fall into the seam's general ``except``, or raise the plain
    error in `park_messenger_call` - red; leave out the file in that ``except`` - red; keep the copy
    when the row fails - red; park without the account's jail - red."""
    if reason == "changed":
        _needs_open_files_to_move()
    _pair(accounts, "f.txt")
    chat.agent._turn_asked_by_agent = asked or None
    with pytest.MonkeyPatch.context() as patch:
        said, prepare = REASONS[reason]
        answer = chat.ask(prepare(chat, accounts, patch))
    if asked and said == "(RuntimeError)":
        assert "was NOT sent" in answer
    else:
        assert said in answer and answer.endswith(f". {NOT_SENT}"), answer
        assert answer.startswith("'send_whatsapp' did NOT run: ")
    assert not answer.startswith(HELD_PREFIX) and "cafe1234" not in answer
    assert _drafts() == [] and _copies() == [] and chat.world.sent == [] == chat.world.commands
    assert all(fh.closed for fh in chat.world.handles if hasattr(fh, "fileno") and hasattr(fh, "name"))


def test_the_waiting_files_of_an_account_have_a_limit_together(accounts, chat, monkeypatch):  # noqa: F811
    """MUTATION: compare the new file alone - red. A decided draft makes room."""
    path = _pair(accounts, "f.txt")
    path.write_bytes(b"x" * 600_000)
    monkeypatch.setattr(store, "HELD_FILES_LIMIT", 1024 * 1024)
    first = _parked(chat, path)
    assert chat.ask(path) == (
        "'send_whatsapp' did NOT run: the files of the drafts waiting for the user would take more "
        f"than 1 MiB together. The user can send or discard one of them. {NOT_SENT}")
    assert len(_drafts()) == 1 and len(_copies()) == 1
    assert outbound_hold.discard_draft("call", first, **WHO)
    _parked(chat, path)


#: Parks one file of 600,000 bytes. Both processes start together, and each waits a moment, with the
#: others counted and nothing saved, for the other one to get as far.
_PARK = """
import sys, time
from pathlib import Path
from vaf.core import channel_message_store as store
meet, me, scope = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
store.HELD_FILES_LIMIT = 1024 * 1024
def both_at(point, seconds):
    (meet / (point + me)).touch()
    end = time.monotonic() + seconds
    while len(list(meet.glob(point + "*"))) < 2 and time.monotonic() < end:
        time.sleep(0.01)
real = store._kept_refs
def counted(conn):
    refs = real(conn)
    both_at("counted", 2)
    return refs
store._kept_refs = counted
both_at("start", 60)
try:
    store.park_held_send("alice", "whatsapp", "send_whatsapp", "{}", user_scope_id=scope,
                         file_name=me, file_data=b"x" * 600_000)
    print("parked")
except store.HeldFilesFull:
    print("full")
"""


def test_the_limit_holds_for_two_processes_at_once(accounts, chat, tmp_path):  # noqa: F811
    """MUTATION: leave out ``BEGIN IMMEDIATE`` in `park_held_send` - red."""
    store.settle_held_send(_parked(chat, _pair(accounts, "f.txt")), "alice", "discarded", ALICE)
    meet = tmp_path / "meet"
    meet.mkdir()
    env = {**os.environ, "PYTHONPATH": str(Path(store.__file__).parents[2])}
    both = [subprocess.Popen([sys.executable, "-c", _PARK, str(meet), me, ALICE], env=env,
                             stdout=subprocess.PIPE, text=True) for me in "ab"]
    try:
        said = [child.communicate(timeout=120)[0].split()[-1:] for child in both]
    finally:
        for child in both:
            child.kill()
            child.wait()
    assert sorted(said) == [["full"], ["parked"]]
    assert len(store.held_sends("alice", ALICE)) == 1 == len(_copies())


@pytest.mark.parametrize("broken", ["announcement", "answer"])
@pytest.mark.parametrize("file", [True, False], ids=["file", "text"])
def test_a_saved_draft_is_answered_as_one(accounts, chat, monkeypatch, broken, file):  # noqa: F811
    """What fails after the row is saved changes nothing. MUTATION: drop the ``except`` in
    `_announce_changed` or the one around `held_result` - red."""
    path = _pair(accounts, "f.txt") if file else ""
    if broken == "answer":
        monkeypatch.setattr(outbound_hold, "held_result", _undecided)
    else:
        monkeypatch.setattr(store, "_emit_inbox_changed", _undecided)
    answer = chat.ask(path)
    [row] = _drafts()
    assert answer.startswith(HELD_PREFIX) and NOT_SENT not in answer
    assert outbound_hold.created_refs(answer) == [f"call:{row['id']}"]
    assert len(_copies()) == file and chat.world.sent == []


@pytest.mark.parametrize("more", [{}, {"file_path": ""}, {"file_path": " \t "}, {"file_path": None}])
def test_a_text_that_cannot_be_saved_goes_out(chat, monkeypatch, more):
    """Only a call with a file is refused then. MUTATION: refuse every call in the seam's
    ``except`` - red; look at the raw ``file_path`` there - red."""
    monkeypatch.setattr(store, "_get_conn", _broken)
    assert chat.agent._chat_session_plumbing(
        "send_whatsapp", {"to_phone": PHONE, "message": "hello", **more}) is None


def test_only_a_tool_that_sends_the_kept_file_parks_one(accounts, chat, monkeypatch):  # noqa: F811
    """MUTATION: drop the question for `KEPT_FILE_TOOLS` in `_park` - red."""
    monkeypatch.setattr(outbound_hold, "KEPT_FILE_TOOLS", ())
    answer = chat.ask(_pair(accounts, "f.txt"))
    assert "cannot keep a file" in answer and answer.endswith(NOT_SENT)
    assert _drafts() == [] == _copies()


def test_the_arguments_of_the_parked_tools_are_known():
    """`file_named_by` reads ``file_path`` alone. A new argument of a tool whose calls are parked,
    or a new such tool, belongs here once its files are kept too."""
    known = {"send_whatsapp": {"message", "to_phone", "voice_lang", "file_path"}}
    parked = set(outbound_hold.THIRD_PARTY_SEND_TOOLS) - set(outbound_hold.MAIL_HOLD_TOOLS)
    assert {name: set(outbound_hold.resolve_tool(name).parameters["properties"])
            for name in parked} == known


@pytest.mark.parametrize("value", ["/etc/passwd", {"_fh": 1, "name": "x"}, ["x"], True])
def test_a_kept_file_in_a_models_arguments_means_nothing(accounts, chat, value):  # noqa: F811
    """MUTATION: drop the ``isinstance`` question in `SendWhatsAppTool.run` - red."""
    path = _pair(accounts, "f.txt")
    entry_id = _parked(chat, path)
    assert "_held_file" not in _drafts()[0]["args"]
    store.settle_held_send(entry_id, "alice", "discarded", ALICE)
    chat.ask(path, _held_file=value)
    assert "_held_file" not in _drafts()[0]["args"]
    answer = _with_loop(lambda: SendWhatsAppTool().run(
        file_path=str(path), message="m", to_phone=PHONE, user_role="user", _held_file=value, **WHO),
        wa._sender_loop)
    assert answer == "Document sent via WhatsApp."
    assert chat.world.sent == [("f.txt", MINE.encode())]


# -- the copy ----------------------------------------------------------------------------------

def test_the_copy_is_sealed(accounts, chat):  # noqa: F811
    """MUTATION: write it plain - red."""
    _parked(chat, _pair(accounts, "f.txt"))
    [copy] = _copies()
    raw = copy.read_bytes()
    assert raw.startswith(data_files.FILE_MAGIC) and MINE.encode() not in raw
    if os.name == "posix":
        assert copy.stat().st_mode & 0o777 == 0o600 and copy.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("state,stays", [("sent", False), ("discarded", False), ("replaced", False),
                                         ("ambiguous", False), ("sending", True), ("failed", True)])
def test_the_copy_goes_with_the_last_state_it_can_be_sent_from(accounts, chat, state, stays):  # noqa: F811
    """MUTATION: leave out the removal in `settle_held_send` - red; remove it for ``failed`` - red."""
    entry_id = _parked(chat, _pair(accounts, "f.txt"))
    assert store.settle_held_send(entry_id, "alice", state, ALICE)
    assert bool(_copies()) is stays


def test_a_refused_attempt_keeps_the_file_for_the_next_one(accounts, chat):  # noqa: F811
    """MUTATION: remove the copy on ``failed`` - red."""
    path = _pair(accounts, "f.txt")
    entry_id = _parked(chat, path)
    path.unlink()
    chat.world.outcome = "fail"
    assert _send(entry_id)["state"] == "failed"
    chat.world.sent.clear()
    chat.world.outcome = "ok"
    assert _send(entry_id) == {"ok": True, "state": "sent", "error": ""}
    assert chat.world.sent == [("f.txt", MINE.encode())] and _copies() == []
    assert _send(entry_id)["repeat"] and len(chat.world.sent) == 1


@pytest.mark.parametrize("before,said", [("held", ""), ("failed", "the last reason")])
@pytest.mark.parametrize("step", ["read", "copy", "open file", "interrupted"])
def test_a_send_that_fails_before_the_tool_leaves_the_draft_as_it_was(
        accounts, chat, monkeypatch, step, before, said):  # noqa: F811
    """MUTATION: leave out the way back in `approve_call` - red; go back to ``held`` or without the
    reason - red ("failed")."""
    entry_id = _parked(chat, _pair(accounts, "f.txt"))
    if before == "failed":
        store.settle_held_send(entry_id, "alice", "failed", ALICE, error=said)
    [copy] = _copies()
    with monkeypatch.context() as patch:
        if step == "copy":
            patch.setattr(store, "held_file", _undecided)
        elif step == "open file":
            patch.setattr("vaf.core.outgoing_file.OutgoingFile", _undecided)
        else:
            real, error = store.held_send, KeyboardInterrupt if step == "interrupted" else RuntimeError

            def read(*args):
                row = real(*args)
                if row["state"] == "sending":
                    raise error("no answer")
                return row
            patch.setattr(store, "held_send", read)
        if step == "interrupted":
            with pytest.raises(KeyboardInterrupt):
                outbound_hold.send_draft("call", entry_id, user_role="user", **WHO)
        else:
            res = outbound_hold.send_draft("call", entry_id, user_role="user", **WHO)
            assert (res["ok"], res["state"]) == (False, before) and "Nothing was sent" in res["error"]
    assert chat.world.sent == [] == chat.world.commands
    store.reclaim_stranded_held_sends("alice", ALICE, now=time.time() + 301)
    [row] = _drafts()
    assert (row["state"], row["error"]) == (before, said) and _copies() == [copy]
    assert _send(entry_id)["ok"] and _send(entry_id)["repeat"]
    assert chat.world.sent == [("f.txt", MINE.encode())]


@pytest.mark.parametrize("failing", ["claim", "verdict"])
def test_a_state_that_cannot_be_written_down_leaves_the_draft_waiting(
        accounts, chat, monkeypatch, failing):  # noqa: F811
    """The claim itself, and the word that the copy is gone. MUTATION: commit before the last read in
    `settle_held_send` - red ("claim"); leave out the way back in `approve_call` - red ("verdict")."""
    entry_id = _parked(chat, _pair(accounts, "f.txt"))
    if failing == "verdict":
        _copies()[0].unlink()
        real = store.settle_held_send
        with monkeypatch.context() as patch:
            patch.setattr(store, "settle_held_send", lambda number, who, state, *a, **k:
                          _undecided() if state == "failed" else real(number, who, state, *a, **k))
            assert _send(entry_id)["state"] == "held"
        assert _send(entry_id)["error"] == FILE_NOT_AVAILABLE
        assert chat.world.sent == [] == chat.world.commands
        return
    connect = store._get_conn

    class Conn:
        def __init__(self, *args):
            self._conn = connect(*args)

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def execute(self, sql, *args):
            return _broken() if sql.startswith("SELECT file_ref") else self._conn.execute(sql, *args)
    with monkeypatch.context() as patch:
        patch.setattr(store, "_get_conn", Conn)
        with pytest.raises(OSError):
            outbound_hold.send_draft("call", entry_id, user_role="user", **WHO)
    assert _drafts()[0]["state"] == "held" and chat.world.sent == []
    assert _send(entry_id)["ok"] and chat.world.sent == [("f.txt", MINE.encode())]


def test_copies_without_a_draft_are_swept(accounts, chat):  # noqa: F811
    """Any listing sweeps. MUTATION: sweep without looking at the age, the state or the other names
    in the same database - red; leave out the sweep - red."""
    path = _pair(accounts, "f.txt")
    waiting, failed, stranded = (_parked(chat, path) for _ in range(3))
    store.settle_held_send(failed, "alice", "failed", ALICE)
    store.settle_held_send(stranded, "alice", "sending", ALICE)
    theirs = store.park_held_send("bob", "whatsapp", "send_whatsapp", "{}", user_scope_id=ALICE,
                                  file_name="b", file_data=b"b")
    fresh, orphan = (store._held_files_dir("alice", ALICE) / n for n in ("fresh.bin", "orphan.bin"))
    old = time.time() - 400
    for copy in (*_copies(), orphan):
        copy.touch()
        os.utime(copy, (old, old))
    fresh.touch()
    store.reclaim_stranded_held_sends("alice", ALICE)
    refs = {store.held_send(i, who, ALICE)["file_ref"] for i, who in
            ((waiting, "alice"), (failed, "alice"), (stranded, "alice"), (theirs, "bob"))}
    assert {c.name for c in _copies()} == refs | {"fresh.bin"}
    # the lease of the interrupted send runs out: it can only be dropped now
    store.reclaim_stranded_held_sends("alice", ALICE, now=time.time() + 301)
    gone = store.held_send(stranded, "alice", ALICE)
    assert gone["state"] == "ambiguous" and gone["file_ref"] not in {c.name for c in _copies()}


def test_the_rest_of_a_write_that_was_cut_off_is_swept(accounts, chat, monkeypatch):  # noqa: F811
    """MUTATION: sweep the copies alone - red."""
    def killed(*_a):
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(secure_store, "_replace_with_retry", killed)
        with pytest.raises(KeyboardInterrupt):
            chat.ask(_pair(accounts, "f.txt"))
    [rest] = _copies()
    store.reclaim_stranded_held_sends("alice", ALICE)
    assert _copies() == [rest] and _drafts() == []
    old = time.time() - 400
    os.utime(rest, (old, old))
    store.reclaim_stranded_held_sends("alice", ALICE)
    assert _copies() == []


@pytest.mark.parametrize("name", ["../secret.bin", "absolute", "../held_files/{own}", "{own}\n", "x.bin"])
def test_a_row_names_only_a_copy_of_its_own_folder(accounts, chat, name):  # noqa: F811
    """Neither sent nor removed. MUTATION: join the name unchecked in `_held_file_path` - red."""
    entry_id = _parked(chat, _pair(accounts, "f.txt"))
    [copy] = _copies()
    outside = copy.parent.parent / "secret.bin"
    data_files.write_bytes_atomic(outside, MINE.encode())
    data_files.write_bytes_atomic(copy.parent / "x.bin", MINE.encode())
    ref = str(outside) if name == "absolute" else name.format(own=copy.name)
    db = sqlite3.connect(store._db_path("alice", ALICE))
    db.execute("UPDATE held_sends SET file_ref = ?", (ref,))
    db.commit()
    db.close()
    assert _send(entry_id) == {"ok": False, "state": "failed", "error": FILE_NOT_AVAILABLE}
    assert outbound_hold.discard_draft("call", entry_id, **WHO)
    assert outside.exists() and copy.exists() and (copy.parent / "x.bin").exists()
    assert chat.world.sent == [] == chat.world.commands


@pytest.mark.parametrize("damage", ["missing", "cut off", "another file", "never kept",
                                    "of an earlier store"])
def test_a_draft_without_its_file_is_not_sent(accounts, chat, damage):  # noqa: F811
    """It says what to do, stays with the person, and the original is not used instead. MUTATION:
    fall back to ``file_path`` - red; leave out the hash - red ("another file")."""
    path = _pair(accounts, "f.txt")
    entry_id = _parked(chat, path)
    [copy] = _copies()
    if damage == "missing":
        copy.unlink()
    elif damage == "cut off":
        copy.write_bytes(copy.read_bytes()[:-3])
    elif damage == "another file":
        data_files.write_bytes_atomic(copy, b"something else")
    else:
        db = sqlite3.connect(store._db_path("alice", ALICE))
        if damage == "never kept":
            db.execute("UPDATE held_sends SET file_ref = '', file_name = '', file_sha256 = ''")
        else:
            for column in ("file_ref", "file_name", "file_sha256"):
                db.execute(f"ALTER TABLE held_sends DROP COLUMN {column}")
        db.commit()
        db.close()
    for _ in range(2):
        assert _send(entry_id) == {"ok": False, "state": "failed", "error": FILE_NOT_AVAILABLE}
    [row] = outbound_hold.pending("alice", ALICE)
    assert (row["state"], row["error"], row["attachments"]) == ("failed", FILE_NOT_AVAILABLE, ["f.txt"])
    assert chat.world.sent == [] == chat.world.commands
    assert outbound_hold.discard_draft("call", entry_id, **WHO)


def test_a_forgotten_credential_leaves_the_files_name_too(accounts, chat):  # noqa: F811
    """MUTATION: leave ``file_name`` out of `scrub_values` - red."""
    secret = "Zq8-hunter-9911"
    _parked(chat, _pair(accounts, f"{secret}.txt"))
    store.scrub_values({"TOKEN": secret}, username="alice", user_scope_id=ALICE)
    assert secret not in json.dumps(_drafts())
    assert outbound_hold.pending("alice", ALICE)[0]["attachments"] == ["[TOKEN].txt"]


# -- any order of events -----------------------------------------------------------------------

def draft_mismatches(chat, accounts, seed, draws):  # noqa: F811
    """``draws`` drafts, each with up to six changes of the entry while it is parked, while it
    waits and while it is sent: those that sent anything but the file as it was when the draft was
    written, or sent or parked a refused one."""
    rng, wrong, world = random.Random(seed), [], chat.world  # noqa: F811
    for number in range(draws):
        mine, other = (folder / f"d{number}" for folder in accounts)
        for folder, text in ((mine, f"{MINE}{number}."), (other, OTHER)):
            (folder / "a" / "b").mkdir(parents=True)
            (folder / "a" / "b" / "f.txt").write_text(text)
        path = mine / "a" / "b" / "f.txt"
        actions = _actions(mine, other, path)
        world.sent.clear()
        world.plan, events = {}, []
        for _ in range(rng.randint(1, 6)):
            moment, which = (rng.choice(["judged", "waiting", "network"]), rng.randrange(len(actions)))
            events.append((moment, which))

            def action(run=actions[which]):
                try:
                    run()
                except OSError:
                    pass
            world.plan.setdefault(moment, []).append(action)
        before = len(_drafts())
        answer = chat.ask(path)
        world.at("waiting")
        if answer.startswith(HELD_PREFIX):
            ended = _send(_drafts()[0]["id"])["ok"]
            own = f"{MINE}{number}.".encode()
            appended = sum(event == ("judged", 5) for event in events)
            good = ended and len(world.sent) == 1 and world.sent[0][0] == "f.txt" \
                and world.sent[0][1] in [own + b"+" * n for n in range(appended + 1)]
        else:
            good = answer.endswith(NOT_SENT) and len(_drafts()) == before and world.sent == []
        if not good or "cafe1234" in answer or _copies():
            wrong.append((number, events, list(world.sent), answer))
        for folder in (mine, other):
            shutil.rmtree(folder)
    return wrong


def test_no_order_of_events_sends_another_file(accounts, handles, chat):  # noqa: F811
    """MUTATION: send the path instead of the copy - red."""
    _needs_open_files_to_move()
    assert draft_mismatches(chat, accounts, seed=937, draws=100) == []
