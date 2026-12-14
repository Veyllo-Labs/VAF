# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Session-derived paths must key on the session, never process-global state.

Live incident (2026-07-11): with parallel main workers, the fresh
chat's system prompt advertised ANOTHER chat's folder as "this chat's workspace"
because the prompt builder resolved it via the process-global session pointer -
the model dutifully saved the deliverable into the foreign chat's workspace.
Same class: document_writer resolved its output dir via the global, and the
session-workspace anchor (project_path) was only ever set by the SUBPROCESS
notify path, so in-process writes never armed the [SESSION WORKSPACE] note.
"""
import re
from pathlib import Path

import pytest

import vaf.core.platform as platform_mod
import vaf.core.session as session_mod
from vaf.core.session import record_created_file


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


class _FakeSession:
    def __init__(self):
        self.runtime_state = None
        self.project_path = ""


class _FakeMgr:
    def __init__(self):
        self.session = _FakeSession()
        self.saved = 0

    def load(self, sid, **kwargs):
        self.load_kwargs = kwargs
        return self.session

    def save(self, sess, sync_state=False):
        self.saved += 1


# ── record_created_file (shared workspace anchor) ────────────────────────────

def test_record_anchors_project_path_once(fake_home, monkeypatch):
    mgr = _FakeMgr()
    monkeypatch.setattr(session_mod, "get_manager", lambda: mgr)
    ws = fake_home / "Documents" / "VAF_Projects" / "u1" / "chat1"
    ws.mkdir(parents=True)
    (ws / "a.png").write_bytes(b"png")
    record_created_file("chat1", ws / "a.png")
    assert mgr.session.runtime_state["last_project_path"] == str(ws)
    assert mgr.session.project_path == str(ws)
    # second file in a SUB-project updates last_project_path but never the anchor
    sub = ws / "Workflow"
    sub.mkdir()
    (sub / "b.png").write_bytes(b"png")
    record_created_file("chat1", sub / "b.png")
    assert mgr.session.runtime_state["last_project_path"] == str(sub)
    assert mgr.session.project_path == str(ws), "project_path is set once, never overwritten"
    assert mgr.saved == 2


def test_record_ignores_unsafe_dirs(fake_home, monkeypatch):
    mgr = _FakeMgr()
    monkeypatch.setattr(session_mod, "get_manager", lambda: mgr)
    record_created_file("chat1", fake_home / "stray.txt")  # home root = unsafe
    assert mgr.session.project_path == ""
    assert "last_project_path" not in mgr.session.runtime_state
    # The chip is still remembered for the transcript (created_files), nothing is anchored.
    assert [f["name"] for f in mgr.session.runtime_state["created_files"]] == ["stray.txt"]
    assert mgr.saved == 1


def test_record_non_vaf_projects_paths_do_not_anchor(fake_home, monkeypatch):
    mgr = _FakeMgr()
    monkeypatch.setattr(session_mod, "get_manager", lambda: mgr)
    other = fake_home / "Documents" / "VAF_Documents" / "chat1"
    other.mkdir(parents=True)
    (other / "doc.txt").write_text("x", encoding="utf-8")
    record_created_file("chat1", other / "doc.txt")
    assert mgr.session.runtime_state["last_project_path"] == str(other)
    assert mgr.session.project_path == "", "only VAF_Projects paths anchor the workspace"


def test_a_path_that_is_not_on_disk_anchors_nothing(fake_home, monkeypatch):
    """A file path an observer's copy masked: a held credential spanning two folders leaves
    ".../VAF_Projects/[redacted]", whose parent is the root of every chat's workspace. The
    chip is remembered; the one-time anchor is not set from it, so the next real file still
    anchors the chat's own folder. MUTATION: drop the existence check - red."""
    mgr = _FakeMgr()
    monkeypatch.setattr(session_mod, "get_manager", lambda: mgr)
    root = fake_home / "Documents" / "VAF_Projects"
    ws = root / "u1" / "chat1"
    ws.mkdir(parents=True)
    record_created_file("chat1", root / "[redacted]", entry={"turnId": "t1"})
    assert mgr.session.project_path == ""
    assert "last_project_path" not in mgr.session.runtime_state
    assert [f["name"] for f in mgr.session.runtime_state["created_files"]] == ["[redacted]"]
    (ws / "a.md").write_text("x", encoding="utf-8")
    record_created_file("chat1", ws / "a.md")
    assert mgr.session.project_path == str(ws)


def test_an_over_long_name_keeps_its_chip(fake_home, monkeypatch):
    """A path component over the file system's name limit: asking whether it exists must not
    raise (Path.exists does, ENAMETOOLONG), or the chip already added is lost with the save.
    MUTATION: test with Path(file_path).exists() - red."""
    mgr = _FakeMgr()
    monkeypatch.setattr(session_mod, "get_manager", lambda: mgr)
    ws = fake_home / "Documents" / "VAF_Projects" / "u1" / "chat1"
    ws.mkdir(parents=True)
    record_created_file("chat1", ws / ("x" * 300) / "a.md", entry={"turnId": "t1"})
    assert [f["name"] for f in mgr.session.runtime_state["created_files"]] == ["a.md"]
    assert mgr.session.project_path == ""
    assert "last_project_path" not in mgr.session.runtime_state
    assert mgr.saved == 1


def test_resolve_failure_still_records_the_chip(fake_home, monkeypatch):
    """A file that is not on disk is not resolved at all: resolving its folder can raise
    (Windows' realpath on an over-long component), and that would cost the chip and the save.
    An existing file in a safe project folder still anchors the chat.
    MUTATION: move the parent's resolve() back above the existence check - red."""
    mgr = _FakeMgr()
    monkeypatch.setattr(session_mod, "get_manager", lambda: mgr)
    ws = fake_home / "Documents" / "VAF_Projects" / "u1" / "chat1"
    ws.mkdir(parents=True)
    missing = ws / "gone" / "a.md"
    real_resolve = Path.resolve

    def resolve(self, *a, **k):
        if self == missing.parent:
            raise OSError("realpath failed")
        return real_resolve(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", resolve)
    record_created_file("chat1", missing, entry={"filePath": missing.as_posix(),
                                                 "turnId": "t1"})
    assert [f["name"] for f in mgr.session.runtime_state["created_files"]] == ["a.md"]
    assert mgr.saved == 1
    assert mgr.session.project_path == ""
    (ws / "b.md").write_text("x", encoding="utf-8")
    record_created_file("chat1", ws / "b.md")
    assert mgr.session.project_path == str(ws)
    assert mgr.saved == 2


def test_record_never_raises(monkeypatch):
    monkeypatch.setattr(session_mod, "get_manager",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    record_created_file("chat1", "/x/y.txt")  # must not raise
    record_created_file(None, None)


# ── an announced file is anchored in the server process ──────────────────────

def test_in_process_notify_calls_shared_setter(monkeypatch, tmp_path):
    """`announce_file` outside a sub-agent child runs the shared setter itself, with or
    without a listener: the record is the announcer's, not a UI's."""
    from vaf.core import agent_events
    calls = []
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.setattr(session_mod, "record_created_file",
                        lambda sid, fp, entry=None: calls.append((sid, str(fp), entry)))
    monkeypatch.setattr(agent_events, "_listeners", ())
    agent_events.announce_file("chatX", tmp_path / "somefile.txt")
    assert calls and calls[0][0] == "chatX"
    assert calls[0][1] == (tmp_path / "somefile.txt").resolve().as_posix()
    assert calls[0][2]["sessionId"] == "chatX"   # the event's fields are the stored entry
    assert calls[0][2]["filePath"] == calls[0][1]


# ── source guards: no process-global session resolution in prompt content ────

def test_prompt_builder_never_uses_global_workspace_fallback():
    src = Path(session_mod.__file__).parent.joinpath("system_prompt.py").read_text(encoding="utf-8")
    assert not re.search(r"get_session_workspace_dir\(\s*create=", src), (
        "system_prompt.py resolves the workspace without a session id - that falls "
        "back to the PROCESS-GLOBAL session pointer and leaks another chat's "
        "workspace into this chat's prompt under parallel workers"
    )
    assert not re.search(r"get_session_workspace_dir\(\s*get_current_session_id\(\)", src), (
        "system_prompt.py resolves the workspace via the process-global session "
        "pointer - must use the session_id passed into build_prompt"
    )


def test_agent_passes_session_id_to_build_prompt():
    import vaf.core.agent as agent_mod
    src = Path(agent_mod.__file__).read_text(encoding="utf-8")
    starts = [m.end() for m in re.finditer(r"prompt_manager\.build_prompt\(", src)]
    assert starts, "build_prompt call sites not found"
    for pos in starts:
        window = src[pos:pos + 700]
        assert "session_id=" in window, (
            f"build_prompt call without explicit session_id near: {window[:120]}"
        )


def test_headless_runner_derives_workspace_from_task_session():
    import inspect

    import vaf.core.headless_runner as hr_mod
    paths = inspect.getsource(hr_mod._chat_project_paths)
    assert "get_session_workspace_dir(session_id, create=False,\n" in paths, (
        "headless_runner lost the deterministic workspace fallback keyed on the "
        "chat's own session"
    )
    assert "user_scope_id=owner_scope)" in paths, "the fallback asks for another scope"
    # ...and the chat is the task's own, for the turn's VAF.md and for its note alike.
    assert "_chat_project_paths(session_mgr, task.session_id)" in inspect.getsource(
        hr_mod._task_turn_binding)
    assert "_chat_project_paths(session_mgr, task.session_id)" in inspect.getsource(
        hr_mod.run_headless_agent)


# ── document_writer resolves its output dir with the injected session ────────

def test_document_writer_passes_its_declared_session(monkeypatch, tmp_path):
    """The chat is the declared `session_id` the funnel assigns; the name-set `_session_id`
    is gone (a lane without the chat hook passed the model's through)."""
    import vaf.tools.document_writer as dw_mod
    captured = {}

    def fake_resolve(default, session_id=None):
        captured["session_id"] = session_id
        return tmp_path

    monkeypatch.setattr(session_mod, "resolve_agent_output_dir", fake_resolve)
    from vaf.tools.document_writer import DocumentWriterTool
    DocumentWriterTool().run(document_type="letter", content="x",
                             filename="a.txt", session_id="chat42")
    assert captured.get("session_id") == "chat42"
    assert "session_id" in DocumentWriterTool.identity_kwargs
