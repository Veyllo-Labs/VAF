# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A turn that runs while its chat is deleted does not bring the chat back.

Through the real runner loop, the real `chat_step` and a scripted model: the chat goes while the
answer streams. Before, the save took the missing file for a chat's first message and the chat was
in the list again with the last exchange. MUTATIONS: drop `_refuse_a_deleted_chat` in front of the
save; compare without the time of the message in `deleted_after` (the second test)."""
import pytest

from test_runner_turn_binding import (OWNER_SCOPE, OWNER_SESSION, _Provider, _run_loop, _Web, world)  # noqa: F401
from test_stop_flag_lifetime import _add, tq  # noqa: F401 - a fixture
from test_stream_callback_errors import LANES, serve
from vaf.core.session import SessionManager


def _turn(world, monkeypatch, tq, during):
    agent = world.make()
    serve(agent, monkeypatch, LANES[0], [["The sea ", during, "is wide."]])
    _add(tq, "Tell me about the sea")
    _run_loop(monkeypatch, agent, [], None, _Provider(), web=_Web(), queue=tq)
    return SessionManager()


@pytest.mark.parametrize("how", ["delete", "archive", "for good"])
def test_a_running_turn_does_not_revive_a_deleted_chat(world, monkeypatch, tq, how):  # noqa: F811
    def gone():
        manager = SessionManager()
        assert {"delete": lambda: manager.delete(OWNER_SESSION),
                "archive": lambda: manager.archive(OWNER_SESSION),
                "for good": lambda: manager.delete(OWNER_SESSION, for_good=True)}[how]()
    manager = _turn(world, monkeypatch, tq, gone)
    assert OWNER_SESSION not in [r["id"] for r in manager.list(user_scope_id=OWNER_SCOPE)]
    assert len(manager.list_deleted(OWNER_SCOPE)) == (how == "delete")


@pytest.mark.parametrize("in_the_list", [True, False], ids=["another chat in the list", "its first turn"])
def test_a_copy_deleted_from_the_archive_stops_no_answer(world, monkeypatch, tq, in_the_list):  # noqa: F811
    """The chat of that id which is being answered is another one, also before it has a file.
    MUTATION: note that deletion like one from the list."""
    manager = SessionManager()
    live = manager.storage_dir / f"{OWNER_SESSION}.json"
    was = live.read_bytes()
    assert manager.archive(OWNER_SESSION)
    if in_the_list:
        live.write_bytes(was)
    manager = _turn(world, monkeypatch, tq,
                    lambda: manager.delete_archived(OWNER_SESSION, OWNER_SCOPE) or pytest.fail("not there"))
    said = [m.content for m in manager.load(OWNER_SESSION, restore_state=False, repoint=False).messages]
    assert "sea" in said[-1]
    assert len(manager.list_deleted(OWNER_SCOPE)) == 1


@pytest.mark.parametrize("why", ["in use", "the disk"])
@pytest.mark.parametrize("how", ["delete", "archive"])
def test_a_refused_deletion_changes_nothing(world, monkeypatch, tq, how, why):  # noqa: F811
    """A second message waits. The chat is byte for byte as before, and each question is in it once,
    with its answer. MUTATIONS: store the words before the lock of the deleted chats; drop
    `_as_it_was`."""
    import contextlib
    from pathlib import Path
    from vaf.core import deleted_chats
    from vaf.core.session import ChatNotRemoved
    file = SessionManager().storage_dir / f"{OWNER_SESSION}.json"
    seen = []

    @contextlib.contextmanager
    def busy(*_a, **_k):
        yield False
    real = Path.replace

    def refuse(self, target):
        if self == file and "sessions" in str(target):
            raise PermissionError(13, "refused")
        return real(self, target)

    def gone():
        _add(tq, "And about the wind")
        before = file.read_bytes(), file.stat().st_mtime_ns
        with monkeypatch.context() as m:
            m.setattr(*((deleted_chats, "_lock", busy) if why == "in use" else (Path, "replace", refuse)))
            try:
                seen.append(getattr(SessionManager(), how)(OWNER_SESSION))
            except ChatNotRemoved:
                seen.append(False)
        assert (file.read_bytes(), file.stat().st_mtime_ns) == before
    agent = world.make()
    serve(agent, monkeypatch, LANES[0], [["The sea ", gone, "is wide."], ["The wind blows."]])
    _add(tq, "Tell me about the sea")
    _run_loop(monkeypatch, agent, [], None, _Provider(), web=_Web(), queue=tq)
    assert seen == [False]
    chat = SessionManager().load(OWNER_SESSION, restore_state=False, repoint=False)
    said = [m.content for m in chat.messages if m.role in ("user", "assistant")]
    assert said[-4:] == ["Tell me about the sea", "The sea is wide.", "And about the wind", "The wind blows."]
    assert len([m for m in chat.messages if m.role == "user"]) == 3


def test_the_old_answer_does_not_reach_a_newer_chat(world, monkeypatch, tq):  # noqa: F811
    """A tool writes a file under the id after the deletion, before the answer ends. MUTATION: let
    `deleted_after` say no while a file has the id."""
    def gone():
        manager = SessionManager()
        assert manager.delete(OWNER_SESSION)
        manager.save(manager.load_or_new(OWNER_SESSION, user_scope_id=OWNER_SCOPE, repoint=False))
    manager = _turn(world, monkeypatch, tq, gone)
    assert manager.load(OWNER_SESSION, restore_state=False, repoint=False).messages == []


@pytest.mark.parametrize("stored", [True, False], ids=["a stored chat", "its first turn"])
def test_only_the_owners_words_go_with_the_chat(world, tq, stored):  # noqa: F811
    """Another account has a turn under the same id. MUTATION: store every waiting message."""
    from types import SimpleNamespace
    manager = SessionManager()
    if not stored:
        manager.delete(OWNER_SESSION, for_good=True)
    _add(tq, "Tell me about the sea")
    _add(tq, "a stranger's words", identity=SimpleNamespace(
        scope="cafe1234-0000-4000-8000-0000000000bb", username="bob", role="user"))
    assert manager.delete(OWNER_SESSION)
    [row] = manager.list_deleted(OWNER_SCOPE)
    chat = manager.load(manager.restore_deleted(row["entry"], OWNER_SCOPE), restore_state=False, repoint=False)
    words = [m.content for m in chat.messages if m.role == "user"]
    assert words[-1] == "Tell me about the sea" and "a stranger's words" not in words


def test_pictures_and_the_kind_of_a_message_go_with_it(world, tq):  # noqa: F811
    """Also of a message that is one picture and no word. MUTATIONS: store the text alone; take
    messages with text alone; drop the kind."""
    picture = {"name": "a.png", "mime_type": "image/png", "path": "/home/user/a.png"}
    for text, more in (("What is this?", {"images": [picture]}), ("", {"images": [picture]}),
                       ("Write it down", {"origin_channel": "voice_call"})):
        _add(tq, text).metadata.update(more)
    manager = SessionManager()
    assert manager.delete(OWNER_SESSION)
    [row] = manager.list_deleted(OWNER_SCOPE)
    chat = manager.load(manager.restore_deleted(row["entry"], OWNER_SCOPE), restore_state=False, repoint=False)
    last = [m for m in chat.messages if m.role == "user"][-3:]
    assert [(m.content, (m.metadata or {}).get("images"), m.kind) for m in last] == [
        ("What is this?", [picture], None), ("", [picture], None), ("Write it down", None, "voice_delegation")]


@pytest.mark.parametrize("how", ["delete", "archive"])
@pytest.mark.parametrize("first", [True, False], ids=["its first turn", "a later turn"])
def test_what_the_person_wrote_goes_with_the_chat(world, monkeypatch, tq, first, how):  # noqa: F811
    """Running and waiting messages are in the chat that can be brought back, once each, and the chat
    is not in the list again. MUTATION: drop `_keep_what_was_asked` in `delete` or in `archive`."""
    manager = SessionManager()
    if first:
        manager.delete(OWNER_SESSION, for_good=True)

    def gone():
        _add(tq, "And about the wind")
        assert getattr(manager, how)(OWNER_SESSION)
    manager = _turn(world, monkeypatch, tq, gone)
    assert OWNER_SESSION not in [r["id"] for r in manager.list(user_scope_id=OWNER_SCOPE)]
    if how == "archive":
        assert manager.restore_archived(OWNER_SESSION, OWNER_SCOPE) == OWNER_SESSION
    else:
        [row] = manager.list_deleted(OWNER_SCOPE)
        assert manager.restore_deleted(row["entry"], OWNER_SCOPE) == OWNER_SESSION
    words = [m.content for m in manager.load(OWNER_SESSION, restore_state=False, repoint=False).messages
             if m.role == "user"]
    assert words[-2:] == ["Tell me about the sea", "And about the wind"]
    assert len(words) == (2 if first else 3)


def test_the_next_message_of_the_id_knows_nothing_of_the_deleted_chat(world, monkeypatch, tq):  # noqa: F811
    """The same engine answers both. MUTATION: drop `note_transcript_changed` in `note`."""
    agent = world.make()

    def gone():
        assert SessionManager().delete(OWNER_SESSION)
        _add(tq, "Good morning")
    log = serve(agent, monkeypatch, LANES[0], [["The sea ", gone, "is wide."]])
    _add(tq, "Tell me about the sea")
    _run_loop(monkeypatch, agent, [], None, _Provider(), web=_Web(), queue=tq)
    last = str(log.requests[-1])
    assert "Good morning" in last
    assert "about the sea" not in last and "OWNER7QHIST" not in last


def test_a_message_after_the_deletion_starts_a_new_chat(world, monkeypatch, tq):  # noqa: F811
    """And the old one can still be brought back, under a new id."""
    manager = SessionManager()
    assert manager.delete(OWNER_SESSION)
    manager = _turn(world, monkeypatch, tq, lambda: None)
    [answer] = [m.content for m in manager.load(OWNER_SESSION, restore_state=False, repoint=False).messages
                if m.role == "assistant"]
    assert "sea" in answer
    [row] = manager.list_deleted(OWNER_SCOPE)
    assert manager.restore_deleted(row["entry"], OWNER_SCOPE) not in (None, OWNER_SESSION)


def test_a_refused_turn_does_not_revive_it_either(world, monkeypatch, tq):  # noqa: F811
    """The save of a turn that could not run at all. MUTATION: drop the question in
    `refuse_turn_without_backend`."""
    from vaf.core.headless_runner import refuse_turn_without_backend
    manager = SessionManager()
    task = _add(tq, "Tell me about the sea")
    monkeypatch.setattr("vaf.harness.web_interface.get_web_interface", lambda: _Web())
    manager.delete(OWNER_SESSION)
    refuse_turn_without_backend(task, "no model", manager)
    assert OWNER_SESSION not in [r["id"] for r in manager.list(user_scope_id=OWNER_SCOPE)]
    refuse_turn_without_backend(_add(tq, "And now?"), "no model", manager)
    assert OWNER_SESSION in [r["id"] for r in manager.list(user_scope_id=OWNER_SCOPE)]
