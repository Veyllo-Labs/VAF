# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A working-memory file that cannot be read costs that file, not the run.

Live incident: two files of one store were encrypted with another installation's key. Every
daily automation then failed for six days after the model had already answered, and the prompt
lost its whole live-state block, the readable plan and notes included.

The file is set aside beside itself, kept byte for byte, and only its part starts empty. That
holds for the working memory alone, and only while the installation's key opens other files:
when no key works, the files are fine and nothing is moved. Nor is anything moved, or written
over, by a read that fails for a reason that passes.
"""
import errno
import json
import logging
import os
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from vaf import ScriptedBackend
from vaf.core import data_files, main_persistence
from vaf.core.main_persistence import MainPersistenceManager

CHAT = "green123456"
SCOPE = "6f9619ff-8b86-d011-b42d-00c04fc964ff"
FILES = ("user_intent.md", "team_state.json", "working_memory.json", "model_health.json",
         "subagent_validation.json")


def _foreign(text="{}", key=b"f" * 32):
    nonce = os.urandom(12)
    return data_files.FILE_MAGIC + nonce + AESGCM(key).encrypt(nonce, text.encode(), None)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home whose chats open with the key in hand."""
    import vaf.core.session as session_module
    import vaf.core.subagent_ipc as ipc
    from vaf.core.context import ContextManager
    from vaf.core.platform import Platform
    from vaf.core.session import Session, SessionManager

    vaf_dir = tmp_path / "home" / ".vaf"
    sessions = vaf_dir / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: vaf_dir))
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "home" / "data"))
    monkeypatch.setattr(main_persistence, "store_dir", lambda: vaf_dir / "main")
    monkeypatch.setattr(ContextManager, "ARCHIVE_DIR", vaf_dir / "context_archive")
    monkeypatch.setattr(session_module, "default_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_module, "_manager", None)
    monkeypatch.setattr(data_files, "_key_cache", None)
    chat = Session(id=CHAT, name=CHAT)
    chat.metadata["user_scope_id"] = SCOPE
    SessionManager().save(chat, sync_state=False)
    assert data_files.is_encrypted((sessions / f"{CHAT}.json").read_bytes())

    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.delenv("VAF_CONVERSATION_ID", raising=False)
    tokens = [(var, var.set(ipc._UNSET)) for var in (ipc._session_ctx, ipc._conversation_ctx)]
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    yield SimpleNamespace(vaf=vaf_dir, sessions=sessions, chat=sessions / f"{CHAT}.json")
    for var, token in tokens:
        var.reset(token)


def _filled(**which):
    store = MainPersistenceManager(**which)
    store.update_user_intent("paint the fence")
    store.update_working_memory(add_notes=["white, matt"], add_plan=["buy, then paint"])
    store.update_subagent_status("t1234567", "coding_agent", "running", details="sanding")
    store.save_model_health({"score": 3})
    store.write_subagent_delegation_intent("paint", "a white fence", "coding_agent")
    return store


def _values(store):
    return {"user_intent.md": store.get_user_intent(),
            "team_state.json": [a.current_task for a in
                                store.get_team_state().active_agents.values()],
            "working_memory.json": [e["text"] for e in
                                    store.get_working_memory().get("notes", [])],
            "model_health.json": store.get_model_health(),
            "subagent_validation.json": store.get_subagent_delegation_intent()}


def _aside(store, name):
    return sorted(p for p in store.context_dir.iterdir()
                  if p.name.startswith(f"{name}.unreadable-"))


# ── one file ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("which", [{}, {"session_id": CHAT}, {"conversation": "room-x.p-0123"}],
                         ids=["no chat", "chat", "room"])
@pytest.mark.parametrize("name", FILES)
def test_a_file_under_another_key_costs_only_itself(home, caplog, which, name):
    """MUTATION: raise in `_read` as every other store does, or set nothing aside - red."""
    store = _filled(**which)
    before = _values(store)
    sealed = _foreign()
    (store.context_dir / name).write_bytes(sealed)

    with caplog.at_level(logging.WARNING, logger="vaf"):
        after = _values(MainPersistenceManager(**which))

    assert not after[name], "the unreadable file still answered"
    assert {k: v for k, v in after.items() if k != name} == \
        {k: v for k, v in before.items() if k != name}
    moved = _aside(store, name)
    assert [p.read_bytes() for p in moved] == [sealed], "the file was not kept as it was"
    lines = [r.getMessage() for r in caplog.records if name in r.getMessage()]
    assert len(lines) == 1 and "another key" in lines[0] and moved[0].name in lines[0], lines


def test_a_second_unreadable_file_gets_a_name_of_its_own(home, monkeypatch):
    """Within one second too. MUTATION: drop the search for a free name - red."""
    import time
    monkeypatch.setattr(time, "strftime", lambda *a: "20261224T060000Z")
    store = _filled()
    sealed = [_foreign("one"), _foreign("two"), _foreign("three")]
    for data in sealed:
        (store.context_dir / "user_intent.md").write_bytes(data)
        assert store.get_user_intent() == ""
    moved = _aside(store, "user_intent.md")
    assert [p.name.rpartition("Z")[2] for p in moved] == ["", "-2", "-3"]
    assert [p.read_bytes() for p in moved] == sealed


@pytest.mark.parametrize("name,data", [
    ("working_memory.json", b'{"notes": ['),
    ("working_memory.json", b"[]"),
    ("team_state.json", b'{"active_agents": {"a": {"unknown": 1}}}'),
    ("team_state.json", b'{"active_agents": null}'),
    ("user_intent.md", b"\xff\xfe\xfa"),
], ids=["cut off", "no object", "unknown field", "no table", "no text"])
def test_a_file_that_makes_no_sense_is_set_aside_too(home, name, data):
    """MUTATION: answer the default without setting it aside - red: the next write replaced it."""
    store = _filled()
    data_files.write_bytes_atomic(store.context_dir / name, data)
    assert not _values(store)[name]
    assert [data_files.read_bytes(p) for p in _aside(store, name)] == [data]
    assert "MAIN AGENT CONTEXT" in store.build_context_injection()


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a file this account cannot read")
def test_a_file_without_read_permission_is_set_aside(home):
    store = _filled()
    path = store.context_dir / "working_memory.json"
    path.chmod(0)
    assert store.get_working_memory() == {}
    assert len(_aside(store, path.name)) == 1
    assert store.get_user_intent() == "paint the fence"


def test_a_file_that_cannot_be_moved_still_costs_only_itself(home, monkeypatch, caplog):
    """MUTATION: let the failed move out of `_read` - red."""
    from vaf.core import secure_store
    store = _filled()
    path = store.context_dir / "working_memory.json"
    sealed = _foreign()
    path.write_bytes(sealed)

    def _refuse(*a, **k):
        raise PermissionError("in use")

    monkeypatch.setattr(secure_store, "set_aside", _refuse)
    with caplog.at_level(logging.WARNING, logger="vaf"):
        assert store.get_working_memory() == {}
    assert "in use" in caplog.text
    with pytest.raises(OSError):        # and it is not written over either
        store.update_working_memory(add_notes=["dry by noon"])
    assert path.read_bytes() == sealed


@pytest.mark.parametrize("again", [False, True])
def test_a_file_somebody_replaced_meanwhile_keeps_its_name(home, monkeypatch, again):
    """Another turn puts a good file in the place of the bad one just before it is moved, and
    in the second row one more right after. The good one is read, nothing is lost.
    MUTATION: drop the comparison in `_set_aside` - red; `put_back` with `os.replace` - red."""
    from vaf.core import secure_store
    store = _filled()
    path = store.context_dir / "user_intent.md"
    path.write_bytes(_foreign())
    real, calls = secure_store.set_aside, []

    def _meanwhile(asked, why):
        calls.append(asked)
        data_files.write_text_atomic(path, "the other turn's goal")
        moved = real(asked, why)
        if again:
            data_files.write_text_atomic(path, "the goal after that")
        return moved

    monkeypatch.setattr(secure_store, "set_aside", _meanwhile)
    assert store.get_user_intent() == ("the goal after that" if again
                                       else "the other turn's goal")
    assert len(calls) == 1
    assert [data_files.read_text(p) for p in _aside(store, path.name)] == \
        (["the other turn's goal"] if again else [])


def test_a_file_replaced_before_the_move_is_not_moved_at_all(home, monkeypatch):
    """While a good file is away from its name, another process would find none.
    MUTATION: drop the look before the rename in `_set_aside` - red."""
    from vaf.core import secure_store
    store = _filled()
    path = store.context_dir / "user_intent.md"
    path.write_bytes(_foreign())
    real = data_files.key_opens_other_files

    def _meanwhile(asked):
        data_files.write_text_atomic(path, "the other turn's goal")
        return real(asked)

    monkeypatch.setattr(data_files, "key_opens_other_files", _meanwhile)
    monkeypatch.setattr(secure_store, "set_aside", lambda *a: pytest.fail("moved"))
    assert store.get_user_intent() == "the other turn's goal"


def test_a_name_taken_at_the_last_moment_is_not_replaced(tmp_path, monkeypatch):
    """Each system by its own first step: elsewhere the name is taken with an empty file, on
    Windows the rename itself refuses a taken one. MUTATION: drop `O_EXCL` in
    `secure_store.set_aside` - red (not on Windows)."""
    import time
    from vaf.core import secure_store
    monkeypatch.setattr(time, "strftime", lambda *a: "20261224T060000Z")
    path = tmp_path / "goal"
    path.write_text("mine", encoding="utf-8")
    first = tmp_path / "goal.bad-20261224T060000Z"
    step = "rename" if os.name == "nt" else "open"
    real = getattr(os, step)

    def _somebody_was_faster(*names, **k):
        if str(first) in map(str, names) and not first.exists():
            first.write_bytes(b"theirs")
        return real(*names, **k)

    monkeypatch.setattr(secure_store.os, step, _somebody_was_faster)
    moved = secure_store.set_aside(path, "bad")
    assert (moved.name, moved.read_text(encoding="utf-8")) == (first.name + "-2", "mine")
    assert first.read_text(encoding="utf-8") == "theirs"


def test_a_taken_name_is_not_replaced_by_windows_rename(tmp_path, monkeypatch):
    """The Windows branch, on every system: a rename that refuses a taken name, and one that a
    scanner holds for a moment. MUTATION: `os.replace` there - red."""
    import time
    from vaf.core import secure_store
    monkeypatch.setattr(time, "strftime", lambda *a: "20261224T060000Z")
    monkeypatch.setattr(secure_store, "_on_windows", lambda: True)
    monkeypatch.setattr(secure_store, "_REPLACE_BACKOFF_S", 0.0)
    path, held = tmp_path / "goal", [1]
    path.write_text("mine", encoding="utf-8")
    first = tmp_path / "goal.bad-20261224T060000Z"
    first.write_text("theirs", encoding="utf-8")
    real = os.rename

    def _as_windows(source, target):
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, "exists", str(target))
        if held:
            held.pop()
            raise PermissionError(errno.EACCES, "in use", str(source))
        real(source, target)

    monkeypatch.setattr(secure_store.os, "rename", _as_windows)
    moved = secure_store.set_aside(path, "bad")
    assert (moved.name, moved.read_text(encoding="utf-8")) == (first.name + "-2", "mine")
    assert first.read_text(encoding="utf-8") == "theirs"


def test_a_name_is_free_again_when_nothing_was_moved(tmp_path):
    """MUTATION: leave the reserved name behind when the rename fails - red."""
    from vaf.core import secure_store
    with pytest.raises(FileNotFoundError):
        secure_store.set_aside(tmp_path / "gone", "bad")
    assert list(tmp_path.iterdir()) == []


# ── a read that fails for a reason that passes ────────────────────────────────────────────

CHANGES = {
    "notes": lambda store: store.update_working_memory(add_notes=["dry by noon"]),
    "status": lambda store: store.update_subagent_status("t1234567", "coding_agent", "completed"),
    "turn": lambda store: store.tick_team_state(),
    "retry up": lambda store: store.increment_validation_retry_count(),
    "retry reset": lambda store: store.reset_validation_retry_count(),
    "delegation": lambda store: store.write_subagent_delegation_intent("x", "y", "z"),
    "health": lambda store: store.get_model_health(),
}


def _bytes(store):
    return {p.name: p.read_bytes() for p in store.context_dir.iterdir()}


@pytest.mark.parametrize("code", ["EMFILE", "ENFILE", "EIO", "ENOMEM", "ESTALE", "EINTR"])
def test_a_passing_read_error_costs_nothing(home, monkeypatch, code):
    """MUTATION: count every OSError as unreadable - red; change a file from the empty answer
    - red."""
    from pathlib import Path
    store = _filled()
    before = _values(store)
    kept = _bytes(store)
    real = Path.read_bytes

    def _fails(path):
        if path.parent == store.context_dir:
            raise OSError(getattr(errno, code), "for now")
        return real(path)

    with monkeypatch.context() as broken:
        broken.setattr(Path, "read_bytes", _fails)
        assert store.get_user_intent() == ""
        assert store.get_working_memory() == {}
        assert store.get_team_state().active_agents == {}
        assert store.get_validation_retry_count() == 0
        assert store.get_subagent_delegation_intent() is None
        assert "MAIN AGENT CONTEXT" in store.build_context_injection()
        for name, change in CHANGES.items():
            with pytest.raises(OSError):
                change(store)
                pytest.fail(f"{name} went on from an empty file")
    assert _bytes(store) == kept
    assert _values(store) == before


@pytest.mark.skipif(os.name == "nt", reason="the limit of open files is a POSIX one")
def test_no_free_file_handle_costs_nothing(home):
    """The real shortage: a rename needs no handle and still works where the read failed.
    MUTATION: count every OSError as unreadable - red."""
    import resource
    store = _filled()
    before, kept = _values(store), _bytes(store)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    held = []
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(soft, 512), hard))
        with pytest.raises(OSError) as full:
            while True:
                held.append(os.open(os.devnull, os.O_RDONLY))
        assert full.value.errno == errno.EMFILE
        goal, memory = store.get_user_intent(), store.get_working_memory()
        with pytest.raises(OSError):
            store.update_working_memory(add_notes=["dry by noon"])
    finally:
        for handle in held:
            os.close(handle)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert (goal, memory) == ("", {})
    assert _bytes(store) == kept
    assert _values(store) == before


def test_a_file_another_program_holds_on_windows_is_not_moved(home, monkeypatch):
    """There the refusal means "in use". MUTATION: drop the question about Windows - red."""
    from pathlib import Path
    from vaf.core import secure_store
    store = _filled()
    kept = _bytes(store)
    monkeypatch.setattr(secure_store, "_on_windows", lambda: True)
    monkeypatch.setattr(secure_store, "_REPLACE_BACKOFF_S", 0)
    real, tries = Path.read_bytes, []

    def _held(path):
        if path.name == "user_intent.md":
            tries.append(path)
            raise PermissionError(errno.EACCES, "in use")
        return real(path)

    with monkeypatch.context() as broken:
        broken.setattr(Path, "read_bytes", _held)
        assert store.get_user_intent() == ""
    assert len(tries) == secure_store._REPLACE_ATTEMPTS
    assert _bytes(store) == kept


def test_opening_a_store_replaces_nothing_it_cannot_look_at(home, monkeypatch):
    """MUTATION: ask `Path.exists` in `_init_files`, which on newer Pythons answers False for
    any error - red with that answer."""
    from pathlib import Path
    store = _filled()
    kept = _bytes(store)
    real = Path.stat

    def _fails(path, **kw):
        if path.parent == store.context_dir:
            raise OSError(errno.EIO, "for now")
        return real(path, **kw)

    with monkeypatch.context() as broken:
        broken.setattr(Path, "stat", _fails)
        broken.setattr(Path, "exists", lambda path, **kw: False)
        MainPersistenceManager()
    assert _bytes(store) == kept


@pytest.mark.parametrize("fails", [False, True])
def test_a_score_that_could_not_be_read_is_not_replaced(home, monkeypatch, fails):
    """The turn reads the chat's model score at its start and writes it at its end.
    MUTATION: drop the `unread` question in the agent - red."""
    store = _filled(session_id=CHAT)
    agent = _agent_class(monkeypatch, [])(run_kind="chat")
    agent.init_chat()
    agent.load_session_context(CHAT)
    agent._current_chat_source = "web"
    if fails:
        def _error():
            raise OSError(errno.EMFILE, "for now")
        monkeypatch.setattr(agent.main_persistence, "get_model_health", _error)
    path = store.context_dir / "model_health.json"
    before = path.read_bytes()
    agent.chat_step(user_input="Is it done?", raw_user_input="Is it done?",
                    stream_callback=lambda t: None)
    assert (path.read_bytes() == before) is fails


def test_a_delegation_does_not_run_on_an_older_note(home, monkeypatch):
    """The result would be judged against what the same agent was asked before.
    MUTATION: go on when the note cannot be written - red."""
    agent = _agent_class(monkeypatch, [])(run_kind="chat")
    agent.init_chat()

    agent.main_persistence.write_subagent_delegation_intent("old", "old", "research_agent")

    def _error(*a):
        raise OSError(errno.EMFILE, "for now")

    monkeypatch.setattr(agent.main_persistence, "write_subagent_delegation_intent", _error)
    ran = []
    monkeypatch.setattr(agent.tools["research_agent"], "run",
                        lambda **kw: ran.append(kw) or "found")
    told = agent.execute_tool("research_agent", {"topic": "fence paint"})
    assert not ran, told
    assert "for now" in str(told)


# ── no key works ──────────────────────────────────────────────────────────────────────────

def _assert_nothing_moved(store):
    before = {p.name: p.read_bytes() for p in store.context_dir.iterdir()}
    for read in (store.get_user_intent, store.get_working_memory, store.get_team_state,
                 store.get_model_health, store.get_validation_retry_count,
                 store.build_context_injection):
        with pytest.raises(ValueError, match="could not be decrypted"):
            read()
    assert {p.name: p.read_bytes() for p in store.context_dir.iterdir()} == before


def test_a_locked_keyring_moves_nothing(home, monkeypatch):
    """MUTATION: skip the question about the key in `_read` - red."""
    store = _filled()

    def _locked():
        raise RuntimeError("the keyring is locked")

    monkeypatch.setattr(data_files, "_key", _locked)
    _assert_nothing_moved(store)


def test_a_locked_key_store_is_asked_once_for_the_file_and_once_for_the_question(
        home, monkeypatch):
    """It can be one that asks a person. MUTATION: drop the first look at the key in
    `key_opens_other_files` - red: once more per chat."""
    from vaf.core import data_keyring
    store = _filled()
    for n in range(5):
        (home.sessions / f"web-{n}.json").write_bytes(home.chat.read_bytes())
    asked = []

    def _locked(name):
        asked.append(name)
        raise RuntimeError("locked")

    monkeypatch.setattr(data_files, "_key_cache", None)
    monkeypatch.setattr(data_keyring, "get_data_key", _locked)
    with pytest.raises(ValueError):
        store.get_user_intent()
    assert len(asked) == 2


def test_a_key_store_that_failed_once_does_not_make_a_file_foreign(home, monkeypatch):
    """MUTATION: do not decrypt a second time in `_decrypted` - red."""
    store = _filled()
    real, calls = data_files._key, []

    def _once():
        calls.append(1)
        if len(calls) == 1:
            raise OSError(errno.EMFILE, "for now")
        return real()

    monkeypatch.setattr(data_files, "_key", _once)
    assert store.get_user_intent() == "paint the fence"
    assert _aside(store, "user_intent.md") == []


def test_a_key_that_opens_no_chat_moves_nothing(home):
    """The key was replaced: the files of the working memory written since then open, the
    chats do not. MUTATION: let the working memory answer before the chats - red."""
    store = _filled()
    for name in FILES:
        (store.context_dir / name).write_bytes(_foreign())
    home.chat.write_bytes(_foreign())
    for path in _filled(session_id="web-written-since").context_dir.iterdir():
        os.utime(path, (1, 1))      # copied or restored: its date does not tell
    _assert_nothing_moved(store)


def test_from_the_first_new_chat_on_a_replaced_key_counts_as_the_key(home):
    """Named in the docstring of `key_opens_other_files`: the file is kept, so it is good
    enough for scratch state."""
    store = _filled()
    sealed = _foreign("the old goal")
    (store.context_dir / "user_intent.md").write_bytes(sealed)
    (home.sessions / "web-new.json").write_bytes(home.chat.read_bytes())
    home.chat.write_bytes(_foreign())
    assert store.get_user_intent() == ""
    assert [p.read_bytes() for p in _aside(store, "user_intent.md")] == [sealed]


def test_files_vaf_writes_by_itself_do_not_vouch_for_the_key(home):
    """An installation without a chat, whose one file is under the right key while the key in
    hand is a wrong one. Opening the store writes the missing files anew, a look at the team
    another one. MUTATION: count files younger than the one asked about - red."""
    home.chat.unlink()
    folder = MainPersistenceManager().context_dir
    for path in folder.iterdir():
        path.unlink()
    (folder / "working_memory.json").write_bytes(_foreign('{"notes": ["the right key"]}'))
    store = MainPersistenceManager()
    store.get_team_state()
    kept = (folder / "working_memory.json").read_bytes()
    with pytest.raises(ValueError):
        store.get_working_memory()
    with pytest.raises(ValueError):
        store.update_working_memory(add_notes=["a new one"])
    assert (folder / "working_memory.json").read_bytes() == kept
    assert _aside(store, "working_memory.json") == []


@pytest.mark.parametrize("chats", [True, False])
def test_a_file_somebody_moved_meanwhile_does_not_doubt_the_key(home, chats):
    """Two processes meet the same bad file. MUTATION: answer False when it is gone - red: the
    slower one reported a locked key."""
    store = _filled()
    if not chats:
        home.chat.unlink()
    assert data_files.key_opens_other_files(store.context_dir / "moved.json")


def test_a_file_without_any_other_to_judge_by_moves_nothing(home):
    home.chat.unlink()
    store = _filled()
    for name in FILES:
        (store.context_dir / name).write_bytes(_foreign())
    _assert_nothing_moved(store)


def test_without_chats_the_other_files_of_the_working_memory_answer(home):
    """An embedded agent that stores no chat. MUTATION: never ask the working memory - red."""
    home.chat.unlink()
    store = _filled()
    os.utime(store.context_dir / "working_memory.json", (1, 1))     # there before the bad one
    (store.context_dir / "user_intent.md").write_bytes(_foreign())
    assert store.get_user_intent() == ""
    assert len(_aside(store, "user_intent.md")) == 1


def test_one_foreign_chat_does_not_lock_the_working_memory(home):
    """MUTATION: ask only the newest chat - red."""
    store = _filled()
    (store.context_dir / "user_intent.md").write_bytes(_foreign())
    (home.sessions / "web-newer.json").write_bytes(_foreign())
    os.utime(home.chat, (1, 1))
    assert store.get_user_intent() == ""


def test_plain_files_do_not_use_up_the_tries(home):
    """Chats from before the encryption, or written with it switched off.
    MUTATION: cut the list before asking what is encrypted - red."""
    store = _filled()
    for name in FILES:                  # so only the chat can answer
        (store.context_dir / name).write_bytes(_foreign())
    for n in range(data_files._PROBE_FILES + 1):
        (home.sessions / f"web-plain-{n}.json").write_bytes(b"{}")
    os.utime(home.chat, (1, 1))
    assert data_files.key_opens_other_files(store.context_dir / "user_intent.md")


def test_the_tries_are_limited(home):
    """MUTATION: try every encrypted file - red."""
    store = _filled()
    for n in range(data_files._PROBE_FILES):
        (home.sessions / f"web-foreign-{n}.json").write_bytes(_foreign())
    os.utime(home.chat, (1, 1))
    assert not data_files.key_opens_other_files(store.context_dir / "user_intent.md")


def test_every_other_store_still_refuses(home):
    """A chat that does not open is said out loud and left where it is.
    MUTATION: move the rule into `data_files.read_bytes` - red."""
    from vaf.core.session import SessionManager
    sealed = _foreign()
    lost = home.sessions / "web-lost.json"
    lost.write_bytes(sealed)
    with pytest.raises(Exception):
        SessionManager().load("web-lost")
    with pytest.raises(ValueError):
        data_files.read_bytes(lost)
    assert lost.read_bytes() == sealed
    assert sorted(p.name for p in home.sessions.glob("*.json*")) == \
        [f"{CHAT}.json", "web-lost.json"]


# ── the turn and the run ──────────────────────────────────────────────────────────────────

def _agent_class(monkeypatch, made):
    import vaf.core.agent as agent_mod
    real = agent_mod.Agent

    def _make(*args, **kwargs):
        kwargs.update(register_signals=False,
                      backend=ScriptedBackend(lambda request: "The fence is white.", aside="no"))
        agent = real(*args, **kwargs)
        monkeypatch.setattr(agent, "_try_workflow", lambda *a, **k: None)
        monkeypatch.setattr(agent, "load_model", lambda *a, **k: None)
        made.append(agent)
        return agent
    return _make


@pytest.mark.parametrize("chat", [None, CHAT])
def test_a_turn_with_an_unreadable_goal_is_answered(home, monkeypatch, chat):
    """The goal is read once more after the model answered, with nothing around it.
    MUTATION: raise in `_read` - red."""
    store = _filled(session_id=chat)
    made = []
    agent = _agent_class(monkeypatch, made)(run_kind="chat")
    agent.init_chat()
    if chat:
        agent.load_session_context(chat)
    # A background turn: a person's own message would write the goal anew first.
    for name in ("user_intent.md", "model_health.json"):
        (store.context_dir / name).write_bytes(_foreign())
    agent._background_run = True
    monkeypatch.setattr(agent, "_turn_is_from_a_person", lambda *a, **k: False)
    answer = agent.chat_step(user_input="Is it done?", stream_callback=lambda t: None)
    assert "The fence is white." in str(answer)
    requests = "\n".join(str(r.messages) for r in made[0].api_backend.requests)
    assert "white, matt" in requests, "the readable notes were lost with the goal"


def test_an_automation_run_with_an_unreadable_goal_completes(home, monkeypatch, tmp_path):
    """The live incident, through the real `run_task`. MUTATION: raise in `_read` - red."""
    import vaf.core.agent as agent_mod
    from vaf.core import automation
    from vaf.core.automation import AutomationManager, AutomationTask, load_run_log
    from vaf.core.lock_manager import LockManager
    monkeypatch.setattr(automation, "bind_identity", lambda *a, **k: None)
    monkeypatch.setattr(automation, "resolve_scope_identity", lambda *a, **k: None)
    monkeypatch.setattr(automation, "_resolve_username", lambda scope: "alice")
    monkeypatch.setattr("vaf.memory.rag.turn_memory_context", lambda *a, **k: "")
    monkeypatch.setattr(LockManager, "acquire", lambda lock_id: True)
    monkeypatch.setattr(LockManager, "release", lambda lock_id: None)
    told = []
    monkeypatch.setattr(automation, "_push_result_to_web_ui",
                        lambda task, status, summary, **k: told.append((status, summary)))
    monkeypatch.setattr(AutomationManager, "_sync_workspace_automation_state",
                        lambda *a, **k: None)
    monkeypatch.setattr(agent_mod, "Agent", _agent_class(monkeypatch, []))
    monkeypatch.setenv("VAF_IN_AUTOMATION", "1")

    store = _filled()                       # the store of the lanes without a chat
    for name in ("user_intent.md", "model_health.json"):
        (store.context_dir / name).write_bytes(_foreign())
    tasks = tmp_path / "tasks"
    AutomationManager(storage_dir=str(tasks)).create(AutomationTask(
        id="0c0e0001", name="report", prompt="Write the report.", frequency="daily",
        time="06:00"))
    manager = AutomationManager(storage_dir=str(tasks))
    manager.run_task(manager.get("0c0e0001"), new_terminal=False)

    assert [r["status"] for r in load_run_log(tasks / "0c0e0001.json")] == ["success"], told
    assert told and "The fence is white." in told[0][1]
    assert json.loads((tasks / "0c0e0001.json").read_text(encoding="utf-8"))["last_run"]
