# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every tool and editor that saves into the chat's folder saves only where its name says.

One table of the tools, each called the way a run calls it, with the caller's own write jail.
An ordinary folder takes the file. With a link in the place of the chat's or the account's
folder nothing changes behind it, for a user and for an administrator, and the same holds for a
folder that is replaced after the tool asked for it. The second half is about a file that is put
in place finished: `write_file`, `edit_file`, `edit_spreadsheet` and the web editors' saves."""
import ast
import asyncio
import base64
import errno
import hashlib
import inspect
import io
import json
import os
import random
import shutil
import sys
import textwrap
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_clock import only_on_thread
from vaf.core import path_jail
from vaf.core import session as session_mod
from vaf.core.path_jail import PathEscape
from windows_file_semantics import folders_in_use_stay

ALICE = "ab12cd34-0000-4000-8000-000000000000"
STAMP = "20260102_030405"
REASON = "This chat has no folder to save into"


class _Now(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 1, 2, 3, 4, 5)


def _writer(name):
    def save(mp):
        from vaf.tools.document_writer import DocumentWriterTool
        return DocumentWriterTool().run(document_type="note", filename=name, content="mine")
    return save


def _doc_agent(fmt):
    def save(mp):
        from vaf.core.document_formatting import infer_document_model
        from vaf.tools.document_agent import DocumentAgentTool
        model = infer_document_model(title="T", document_type="report", content="mine")
        return DocumentAgentTool.__new__(DocumentAgentTool)._save_document(
            model, f"d.{fmt}", fmt, "report")
    return save


def _research(mp):
    import vaf.tools.research_agent as ra
    tool = ra.ResearchAgentTool
    mp.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    mp.setenv("VAF_NONINTERACTIVE", "1")
    mp.delenv("VAF_IN_WORKFLOW", raising=False)
    mp.setattr(tool, "_generate_title", lambda self, t: t)
    mp.setattr(tool, "_generate_query_profile", lambda self, t, l: {})
    mp.setattr(ra, "datetime", _Now)
    mp.setattr(tool, "_augment_queries", lambda self, **k: [k["base_query"]])

    def search(self, **kwargs):
        self._last_search_errors = []
        SEARCHES.append(kwargs)
        return [{"href": "https://example.org/a", "title": "Topic Intro", "body": "Topic Intro"}]
    mp.setattr(tool, "_search_parallel", search)
    mp.setattr(tool, "_summarize_section_html", lambda self, **k: (
        "<h2>Intro</h2><p>" + "One plain sentence about the topic. " * 60 + "</p>"))
    return tool().run(topic="Topic", sections=["Intro"])


SEARCHES = []


def _render(mp):
    from vaf.tools.render_check import RenderCheckTool
    return RenderCheckTool.__new__(RenderCheckTool)._save_screenshot(
        base64.b64encode(b"mine").decode())


def _export(mp):
    from vaf.core import containers
    from vaf.tools.python_sandbox import PythonSandboxTool

    def cp(cmd, *a, **kw):
        Path(cmd[-1]).write_bytes(b"mine")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    mp.setattr(containers, "docker", cp)
    return " ".join(PythonSandboxTool()._export_artifacts(
        ["page.html"], "/tmp/vaf_abc", container="c", session_id="chat1"))


def _workbook(mp):
    from vaf.tools.spreadsheet import EditSpreadsheetTool
    return EditSpreadsheetTool().run(path="b.xlsx", session_id="chat1", user_scope_id=ALICE,
                                     operations=[{"op": "set_values", "start": "A1",
                                                  "values": [[1]]}])


def _write_file(mp):
    """The chat's own lane: the agent hands the tool the chat's folder, or refuses."""
    import vaf.core.agent as agent_mod
    from vaf.tools.filesystem import WriteFileTool
    agent = agent_mod.Agent.__new__(agent_mod.Agent)
    agent.current_session_id, agent._current_chat_source = "chat1", "web"
    args = {"path": "w.txt", "content": "mine"}
    return agent._chat_session_plumbing("write_file", args) or WriteFileTool().run(**args)


def _download(mp):
    import vaf.network.egress as egress
    from vaf.tools.download_file import DownloadFileTool

    class Web:
        status_code, headers = 200, {"Content-Type": "text/plain"}

        def get(self, *_a, **_k):
            return self

        def iter_content(self, chunk_size=1):
            yield b"mine"

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False
    mp.setattr(egress, "egress_session", lambda *a, **k: Web())
    return DownloadFileTool().run(url="https://example.org/f.txt")


def _ssh(mp):
    from vaf.tools import ssh
    path = ssh.transfer_local_path({"remote_path": "/srv/s.txt"}, download=True)
    path.write_bytes(b"mine")
    return f"Saved {path}"


def _sandbox_folder(mp):
    from vaf.tools.environments import _fresh_project_folder
    return f"Made {_fresh_project_folder('chat1', ALICE, 'p')[0]}"


# The tool -> what it does, and the name it saves under (None: one nobody knows in advance).
WRITERS = {
    "document_writer md": (_writer("d.md"), "d.md"),
    "document_writer txt": (_writer("d.txt"), "d.txt"),
    "document_writer docx": (_writer("d.docx"), "d.docx"),
    "document_agent md": (_doc_agent("md"), "d.md"),
    "document_agent txt": (_doc_agent("txt"), "d.txt"),
    "document_agent docx": (_doc_agent("docx"), "d.docx"),
    "document_agent pdf": (_doc_agent("pdf"), "d.txt"),
    "research_agent": (_research, f"research_Topic_{STAMP}.docx"),
    "render_check": (_render, None),
    "python_sandbox": (_export, "page.html"),
    "edit_spreadsheet": (_workbook, "b.xlsx"),
    "write_file": (_write_file, "w.txt"),
    "download_file": (_download, "f.txt"),
    "ssh": (_ssh, "s.txt"),
    "sandbox_manage": (_sandbox_folder, "p"),
}


def _tree(folder):
    return {p.relative_to(folder).as_posix(): p.is_file() and p.read_bytes()
            for p in folder.rglob("*")}


def _link(link, target):
    try:
        link.symlink_to(target, target_is_directory=not target.is_file())
    except (OSError, NotImplementedError):
        pytest.skip("no links on this host")


@pytest.fixture(params=[True, False], ids=["handles", "by path"])
def chat(request, tmp_path, monkeypatch):
    if request.param and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", request.param)
    return _chat(tmp_path, monkeypatch)


def _chat(tmp_path, monkeypatch):
    """The chat's folder (not made yet), and a folder elsewhere with a file under every name."""
    home = (tmp_path / "home").resolve()
    home.mkdir()
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    projects = home / "Documents" / "VAF_Projects"
    folder, other = projects / "ab12cd34" / "chat1", projects / "cafe1234" / "chat1"
    folder.parent.mkdir(parents=True)
    other.mkdir(parents=True)
    for _save, name in WRITERS.values():
        if name:
            (other / name).write_bytes(b"theirs")
    monkeypatch.setattr(session_mod, "get_manager", lambda: SimpleNamespace(
        load=lambda *_a, **_k: SimpleNamespace(metadata={"user_scope_id": ALICE})))
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "chat1")
    for name in ("announce_file", "announce_document"):
        monkeypatch.setattr(f"vaf.core.agent_events.{name}", lambda *a, **k: None)
    return SimpleNamespace(folder=folder, other=other, docs=home / "Documents", cwd=cwd)


def _save(tool, monkeypatch, role="user"):
    """The tool in the caller's write jail, and what it answered or raised."""
    from vaf.tools.filesystem import user_jail
    if tool.endswith("docx") or tool == "research_agent":
        pytest.importorskip("docx")
    if tool == "edit_spreadsheet":
        pytest.importorskip("openpyxl")
    with user_jail(ALICE, role, mode="write"):
        try:
            return str(WRITERS[tool][0](monkeypatch))
        except (OSError, ValueError) as e:
            return f"Tool Error: {e}"


@pytest.mark.parametrize("tool", WRITERS)
def test_an_ordinary_folder_takes_the_file(chat, monkeypatch, tool):
    said = _save(tool, monkeypatch)
    names = [p.name for p in chat.folder.iterdir()]
    assert names == [WRITERS[tool][1] or names[0]], said


@pytest.mark.parametrize("missing", [False, True], ids=["there", "missing"])
@pytest.mark.parametrize("at", ["chat", "account"])
@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize("tool", WRITERS)
def test_nothing_is_saved_behind_a_link(chat, monkeypatch, tool, role, at, missing):
    """MUTATION, one each - red: no question where the folder lies in `chat_output_dir`; the
    folder from `get_session_workspace_dir` in one of the tools."""
    link, target = ((chat.folder, chat.other) if at == "chat"
                    else (chat.folder.parent, chat.other.parent))
    if missing:
        target = target.with_name("gone") if at == "chat" else chat.docs / "empty"
        if at == "account":
            target.mkdir()
    if at == "account":
        link.rmdir()
    _link(link, target)
    before = _tree(chat.docs)
    said = _save(tool, monkeypatch, role)
    assert REASON in said, said
    assert _tree(chat.docs) == before and not list(chat.cwd.iterdir())


# Lanes that judge the folder and then put a finished file in place by its path.
BY_PATH = ("ssh",)


@pytest.mark.parametrize("tool", [t for t in WRITERS if t not in BY_PATH])
def test_a_folder_replaced_after_the_question_takes_nothing(chat, monkeypatch, tool):
    """An administrator's run, which no write jail bounds. MUTATION, one each - red: no question
    about the own folder in `open_for_write`, or in `place_for_write` (write_file)."""
    real = session_mod.chat_output_dir

    def then_replaced(*args, **kwargs):
        folder = real(*args, **kwargs)
        chat.folder.rename(chat.folder.with_name("moved"))
        _link(chat.folder, chat.other)
        return folder
    monkeypatch.setattr(session_mod, "chat_output_dir", then_replaced)
    if tool == "research_agent":            # asks twice: replaced after the second question
        asked = []
        monkeypatch.setattr(session_mod, "chat_output_dir", lambda *a, **k: (
            asked.append(1), (real if len(asked) == 1 else then_replaced)(*a, **k))[1])
    before = _tree(chat.other)
    said = _save(tool, monkeypatch, "admin")
    assert chat.folder.is_symlink(), said
    assert _tree(chat.other) == before, said


def test_the_open_holds_a_file_to_the_chats_folder(chat):
    """A link further in may lead to another place of the same chat's folder and nowhere else;
    outside VAF_Projects the open has no such rule. MUTATION, one each - red: the inner folder
    by its name instead of its real path; no question whether that path is in the chat's."""
    inside, site = chat.folder / "real", chat.docs / "site"
    for folder in (inside, site):
        folder.mkdir(parents=True)
    _link(chat.folder / "alias", inside)
    _link(chat.folder / "out", chat.other)
    _link(chat.docs / "linked", site)
    for folder, lands in ((chat.folder / "alias", inside), (chat.docs / "linked", site)):
        with path_jail.open_for_write(folder / "a.txt", "w") as f:
            f.write("mine")
        assert (lands / "a.txt").read_text() == "mine"
    before = _tree(chat.other)
    with pytest.raises(path_jail.WriteRefused):
        path_jail.open_for_write(chat.folder / "out" / "d.txt", "w")
    assert _tree(chat.other) == before


def test_a_folder_that_could_not_be_made_is_never_another_folder(chat, monkeypatch):
    """The folder could not be made and nothing stands in its way any more. MUTATION: the default
    for a chat whose folder is missing in `resolve_agent_output_dir` - red."""
    def refused(*_a, **_k):
        raise PathEscape("a link")
    monkeypatch.setattr(session_mod, "chat_folder_for_write", refused)
    default = chat.docs / "VAF_Documents"
    with pytest.raises(PathEscape, match=REASON):
        session_mod.resolve_agent_output_dir(default, "chat1")
    assert not default.exists()


def test_the_research_asks_for_its_folder_first(chat, monkeypatch):
    """MUTATION: no question before the planning in `ResearchAgentTool.run` - red."""
    pytest.importorskip("docx")
    _link(chat.folder, chat.other)
    SEARCHES.clear()
    assert REASON in _save("research_agent", monkeypatch)
    assert SEARCHES == []


def test_a_rooms_folder_is_made_only_where_its_name_says(chat, monkeypatch):
    """The account's folder is replaced after the question where it lies. MUTATION: make the
    room's folder with ``mkdir(parents=True)`` in `Room.workspace_dir` - red."""
    from vaf.core.a2a.room import Room
    place = chat.folder.parent / "room-1"
    room = Room.__new__(Room)
    monkeypatch.setattr(Room, "_workspace_place", lambda self: place)
    room.manifest = {}
    real = session_mod.folder_where_it_lies

    def then_replaced(folder):
        answer = real(folder)
        monkeypatch.setattr(session_mod, "folder_where_it_lies", real)
        place.parent.rmdir()
        _link(place.parent, chat.other.parent)
        return answer
    monkeypatch.setattr(session_mod, "folder_where_it_lies", then_replaced)
    before = _tree(chat.other.parent)
    assert room.workspace_dir(create=True) is None
    assert _tree(chat.other.parent) == before


@pytest.mark.parametrize("fails", ["write", "replace"])
def test_replace_below_leaves_no_temporary_file(chat, monkeypatch, fails):
    """MUTATION: keep the temporary file on a failure, on each of the two branches - red."""
    chat.folder.mkdir()
    (chat.folder / "label.json").write_bytes(b"old")
    if fails == "replace":
        def refused(*_a, **_k):
            raise OSError("disk")
        monkeypatch.setattr(path_jail.os, "replace", refused)
    with pytest.raises((OSError, TypeError)):
        path_jail.replace_below(chat.folder, "label.json", "text" if fails == "write" else b"new")
    assert _tree(chat.folder) == {"label.json": b"old"}


def test_the_answer_says_why_the_new_project_folder_is_missing(chat):
    """MUTATION: no `PathEscape` answer in sandbox_manage's create - red."""
    from vaf.tools.environments import SandboxManageTool
    _link(chat.folder, chat.other)
    said = SandboxManageTool().run(action="create", kind="project", name="p",
                                   session_id="chat1", user_scope_id=ALICE)
    assert REASON in said


def test_a_word_document_makes_no_folder_behind_a_link(chat):
    """MUTATION: ``file_path.parent.mkdir(parents=True)`` in `save_document_model_as_docx` - red."""
    pytest.importorskip("docx")
    from vaf.core.document_formatting import infer_document_model, save_document_model_as_docx
    _link(chat.folder, chat.other)
    before = _tree(chat.other)
    model = infer_document_model(title="T", document_type="report", content="mine")
    with pytest.raises(PathEscape):
        save_document_model_as_docx(model, chat.folder / "new" / "d.docx")
    assert _tree(chat.other) == before


def _spellings(chat):
    """The chat's folder under other names of the same folder, as far as this host has them."""
    plain = str(chat.folder)
    found = {}
    if os.path.exists("//" + plain.lstrip("/")) and os.sep == "/":
        found["two slashes"] = "/" + plain
    if os.path.isdir("/proc/self/root"):
        found["the process's root"] = "/proc/self/root" + plain
    second = chat.docs.parent / "second"
    _link(second, chat.docs / "VAF_Projects")
    found["a second way"] = str(second / chat.folder.parent.name / chat.folder.name)
    upper = chat.folder.parent.with_name("AB12CD34") / "CHAT1"
    # A volume that ignores case. By path only on Windows itself, whose `normcase` folds it: no
    # other host is without folder handles.
    if upper.parent.exists() and (path_jail._DIR_FD or os.name == "nt"):
        found["another case"] = str(upper)
        found["another case above"] = str(
            chat.docs.with_name("DOCUMENTS") / "vaf_projects" / "ab12cd34" / "Chat1")
    return found


def test_another_spelling_of_the_folder_is_the_same_folder(chat):
    """A file lands under every spelling while the folders are ordinary, and under none while the
    chat's folder is a link. On a volume that ignores case (macOS's default, the CASELESS TEMP run
    of ``scripts/hostile_env.py``) another case is one of them.

    MUTATION, one each - red: the parts by ``relative_to`` in `own_folder_for_write`; the folder
    nearest to the file first in `_relative_in`; on a volume that ignores case: names compared as
    text in `_same_entry`; ``os.path.realpath`` in `real_folder`."""
    chat.folder.mkdir()
    (chat.folder / "Drafts").mkdir()
    spellings = _spellings(chat)
    for number, folder in enumerate(spellings.values()):
        for inner in ("", "Drafts") + (("dRAFTS",) if "another case" in spellings else ()):
            with path_jail.open_for_write(os.path.join(folder, inner, f"{number}.txt"), "w") as f:
                f.write("mine")
            assert (chat.folder / inner / f"{number}.txt").read_text() == "mine"
    chat.folder.rename(chat.folder.with_name("moved"))
    _link(chat.folder, chat.other)
    # Leads back to the top: the way to the file passes VAF_Projects twice.
    _link(chat.other / "top", chat.docs / "VAF_Projects")
    before = sorted(p.name for p in chat.other.iterdir())
    for name, folder in spellings.items():
        for inner in ("", "top/cafe1234/chat1"):
            with pytest.raises(path_jail.WriteRefused, match="is a link or no folder"):
                path_jail.open_for_write(os.path.join(folder, inner, "d.md"), "w")
                pytest.fail(name)
    assert sorted(p.name for p in chat.other.iterdir()) == before


def test_another_unicode_form_is_the_same_folder(chat):
    """MUTATION: no ``unicodedata.normalize`` in `_same_entry` - red on a volume that ignores the
    form."""
    composed, split = "caf\u00e9", "cafe\u0301"
    folder = chat.docs / "VAF_Projects" / composed
    folder.mkdir()
    other = folder.with_name(split)
    if not other.exists():
        pytest.skip("this volume keeps the two forms apart")
    with path_jail.open_for_write(other / "a.txt", "w") as f:
        f.write("mine")
    assert (folder / "a.txt").read_text() == "mine"


def test_the_refusal_names_the_link_and_what_to_do(chat):
    """MUTATION: the message without the folder's name - red."""
    site = chat.docs / "site"
    site.mkdir()
    project = chat.docs / "VAF_Projects" / "Website"
    _link(project, site)
    with pytest.raises(path_jail.WriteRefused) as refused:
        path_jail.open_for_write(project / "a.txt", "w")
    assert f"{project} is a link" in str(refused.value)
    assert "by its own path" in str(refused.value)
    with path_jail.open_for_write(site / "a.txt", "w") as f:
        f.write("mine")


def test_an_account_folder_in_capitals_is_an_account_folder(chat):
    """Its chat's folder is judged too, also where it leads to another chat of the same account.
    MUTATION: only small letters in the pattern of `own_folder_for_write` - red."""
    account = chat.docs / "VAF_Projects" / "EF56AB78"
    (account / "chat2").mkdir(parents=True)
    _link(account / "chat1", account / "chat2")
    with pytest.raises(path_jail.WriteRefused):
        path_jail.open_for_write(account / "chat1" / "a.txt", "w")
    assert list((account / "chat2").iterdir()) == []


@pytest.mark.parametrize("below", ["VAF_Projects/ab12cd34/a\0b", "a\0b"])
def test_a_nul_character_is_refused(chat, below):
    """MUTATION: no question for it in `open_for_write` - red."""
    with pytest.raises(path_jail.WriteRefused, match="NUL"):
        path_jail.open_for_write(os.path.join(str(chat.docs), below, "x.txt"), "w")


def test_an_upload_reads_from_a_linked_folder(chat, monkeypatch):
    """An administrator may read there; the user's jail refuses it, and a download is refused for
    both (`test_nothing_is_saved_behind_a_link`). MUTATION: one question for both directions in
    `transfer_local_path` - red."""
    from vaf.tools.filesystem import user_jail
    from vaf.tools.ssh import transfer_local_path
    _link(chat.folder, chat.other)
    with user_jail(ALICE, "admin", mode="read"):
        path = transfer_local_path({"local_path": "d.md"}, download=False)
    assert path.read_bytes() == b"theirs"
    with user_jail(ALICE, "user", mode="read"), pytest.raises(ValueError):
        transfer_local_path({"local_path": "d.md"}, download=False)


def test_a_folder_moved_while_it_is_looked_up_is_refused(chat, monkeypatch):
    """MUTATION: no comparison of the opened folder's path in `folder_below` - red."""
    if not path_jail._DIR_FD:
        pytest.skip("no folder handles in this branch")
    chat.folder.mkdir()
    real = path_jail._fd_path

    def moved(fd, fallback):
        if os.path.basename(fallback) == chat.folder.name and chat.folder.exists():
            chat.folder.rename(chat.docs / chat.folder.name)
        return real(fd, fallback)
    monkeypatch.setattr(path_jail, "_fd_path", moved)
    with pytest.raises(path_jail.FolderMoved):
        path_jail.folder_below(path_jail.real_folder(chat.docs / "VAF_Projects"),
                               (chat.folder.parent.name, chat.folder.name))


# -- a finished file put in place: write_file, edit_file, edit_spreadsheet, the editors' saves ----

def _book():
    openpyxl = pytest.importorskip("openpyxl")
    wb, out = openpyxl.Workbook(), io.BytesIO()
    wb.active["A1"] = 1
    wb.save(out)
    return out.getvalue()


def _route(name, path, role, base, **more):
    """The save route ``name`` called with a real request: "ok", or its status and detail."""
    from fastapi import HTTPException
    from starlette.requests import Request
    from vaf.harness import web_server as ws
    body = dict(path=str(path), base_revision=base, **more)
    raw, sent = json.dumps(body).encode(), []

    async def receive():
        sent.append(1)
        return ({"type": "http.request", "body": raw, "more_body": False} if len(sent) == 1
                else {"type": "http.disconnect"})
    request = Request({"type": "http", "method": "POST", "path": f"/api/file/{name}", "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]},
        receive)
    request.state.user = {"user_id": "7", "username": "alice", "role": role,
                          "user_scope_id": ALICE}
    try:
        if name == "save-xlsx":
            answer = asyncio.run(ws.save_file_as_xlsx(request))
        elif name == "save-docx-native":
            if os.path.isfile(body["path"]):
                # An edit of the file that is there; without it, only a new file is written.
                from vaf.core.office_convert import convert
                model = json.loads(convert(body["path"], "word", want="model",
                                           model_path=body["path"]).data)
                model["sections"][0]["blocks"][0]["runs"][0]["text"] = "new"
                body = {**body, "document": model}
            answer = asyncio.run(ws.save_file_as_docx_native(
                ws.FileSaveDocxNativeRequest(**body), request))
        else:
            route = ws.save_file if name == "save" else ws.save_file_as_pptx
            answer = asyncio.run(route(ws.FileSaveRequest(**body), request))
        assert answer["status"] == "ok"
        return "ok"
    except HTTPException as e:
        return f"{e.status_code} {e.detail}"


OPS = [{"op": "set_values", "start": "A1", "values": [[2]]}]


def _put_by_write_file(path, role, base):
    from vaf.tools.filesystem import WriteFileTool
    return WriteFileTool().run(path=str(path), content="new", user_scope_id=ALICE, user_role=role)


def _put_by_edit_file(path, role, base):
    from vaf.tools.filesystem import EditFileTool
    return EditFileTool().run(path=str(path), edits=[{"search": "old", "replace": "new"}],
                              user_scope_id=ALICE, user_role=role)


def _put_by_edit_spreadsheet(path, role, base):
    from vaf.tools.spreadsheet import EditSpreadsheetTool
    return EditSpreadsheetTool().run(path=str(path), operations=OPS, session_id="chat1",
                                     user_scope_id=ALICE, user_role=role)


def _put_by_route(name, **more):
    return lambda path, role, base: _route(name, path, role, base, **more)


# lane -> (the call, the file it changes)
PUTS = {
    "write_file": (_put_by_write_file, "t.txt"),
    "edit_file": (_put_by_edit_file, "t.txt"),
    "edit_spreadsheet": (_put_by_edit_spreadsheet, "t.xlsx"),
    "save": (_put_by_route("save", content="new"), "t.txt"),
    "save-xlsx": (_put_by_route("save-xlsx", operations=OPS), "t.xlsx"),
}


@pytest.fixture
def files(chat, monkeypatch):
    """The same text and workbook in the chat's folder and in the one a link leads to, so no
    comparison of the content can stand in for the one of the folder."""
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "auto")
    monkeypatch.setattr("vaf.core.memory_admission.host_mem_available_mb", lambda: 64_000)
    chat.folder.mkdir()
    for folder in (chat.folder, chat.other):
        (folder / "t.txt").write_bytes(b"old")
        (folder / "t.xlsx").write_bytes(_book())
    return chat


def _call(lane, path, role="user"):
    base = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    return PUTS[lane][0](path, role, base)


def _said_saved(said):
    return said.startswith(("ok", "File written", "Edited", "Saved"))


@pytest.mark.parametrize("lane", PUTS)
def test_a_finished_file_replaces_the_old_one(files, lane):
    path = files.folder / PUTS[lane][1]
    old, names = path.read_bytes(), sorted(p.name for p in files.folder.iterdir())
    said = _call(lane, path)
    assert _said_saved(said) and path.read_bytes() != old, said
    assert sorted(p.name for p in files.folder.iterdir()) == names


def _download_file(path, role, transfer):
    from vaf.network import egress
    from vaf.tools.download_file import DownloadFileTool

    class Web:
        status_code, headers = transfer.status, {"Content-Length": str(transfer.declared)}
        get = lambda self, *_a, **_k: self
        iter_content = lambda self, chunk_size=1: transfer.chunks()
        __enter__ = lambda self: self
        __exit__ = lambda self, *_a: False
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(egress, "egress_session", lambda *a, **k: Web())
        mp.setattr("vaf.tools.download_file.MAX_DOWNLOAD_BYTES", transfer.limit)
        return DownloadFileTool().run(url="https://example.org/f.txt", save_to=str(path),
                                      user_scope_id=ALICE, user_role=role)


def _download_by_ssh(path, role, transfer):
    from vaf.core import ssh
    from vaf.tools.ssh import SshTool

    def run(_target, _command, *, sink, **_kwargs):
        size, result = 0, ssh.Result(returncode=0, stdout="", stderr="")
        if transfer.status != 200:
            result.returncode, result.auth_failed = 255, True
            return result
        try:
            for chunk in transfer.chunks():
                size += len(chunk)
                if size > transfer.limit:
                    result.returncode, result.too_large = -15, True
                    break
                sink.write(chunk)
        except TimeoutError:                    # what a watcher makes of a Stop or the time limit
            result.returncode, result.timed_out = transfer.ended
        except ConnectionError:
            result.returncode = 255
        result.bytes_out = size
        return result
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ssh, "require_openssh", lambda: None)
        mp.setattr(ssh, "is_known", lambda *a, **k: True)
        mp.setattr(ssh, "public_key", lambda *a, **k: "ssh-ed25519 AAAA")
        mp.setattr(ssh, "run", run)
        return SshTool().run(server="tester@example.org", action="download", remote_path="/f.txt",
                             local_path=str(path), user_scope_id=ALICE, user_role=role)


def _download_by_ftp(path, role, transfer):
    from vaf.core import ftp
    from vaf.tools.ftp import FtpTool

    def retrbinary(_command, write):
        if transfer.status != 200:
            raise ftp.ftplib.error_perm("550 no such file")
        for chunk in transfer.chunks():
            write(chunk)
    session = SimpleNamespace(ftp=SimpleNamespace(retrbinary=retrbinary), first_contact=False,
                              notes=[])

    def limited(*args, _real=ftp.download, **kwargs):
        return _real(*args, **{**kwargs, "limit": transfer.limit})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ftp, "is_known", lambda *a, **k: True)
        mp.setattr(ftp, "connect", lambda *a, **k: session)
        mp.setattr(ftp, "close", lambda *_a: None)
        mp.setattr(ftp, "download", limited)
        return FtpTool().run(server="ftps://tester@example.org", action="download",
                             remote_path="/f.txt", local_path=str(path), user_scope_id=ALICE,
                             user_role=role)


DOWNLOADS = {"download_file": _download_file, "ssh": _download_by_ssh, "ftp": _download_by_ftp}


def _transfer(during=lambda: None, *, status=200, declared=3, limit=1000, ended=(-15, True)):
    """A file of three bytes in two parts; ``during`` runs between them."""
    def chunks():
        yield b"ne"
        during()
        yield b"w"
    return SimpleNamespace(chunks=chunks, status=status, declared=declared, limit=limit,
                           ended=ended)


def _downloaded(said):
    return "Saved " in said or "Downloaded " in said


@pytest.mark.parametrize("there", [True, False], ids=["replaced", "new"])
@pytest.mark.parametrize("lane", DOWNLOADS)
def test_a_download_is_put_in_place_finished(files, lane, there):
    """The old file is there until the new one is complete, and a file the person calls
    ``<name>.part`` is theirs."""
    path, seen = files.folder / ("t.txt" if there else "new.txt"), []
    (files.folder / "t.txt.part").write_bytes(b"mine")
    names = {p.name for p in files.folder.iterdir()}

    def during():
        seen.append(path.read_bytes() if there else path.exists())
    said = DOWNLOADS[lane](path, "user", _transfer(during))
    assert _downloaded(said) and seen == [b"old" if there else False], said
    assert path.read_bytes() == b"new" and (files.folder / "t.txt.part").read_bytes() == b"mine"
    assert {p.name for p in files.folder.iterdir()} == names | {path.name}


@pytest.mark.parametrize("when", ["asked", "named", "judged", "transfer", "last"])
@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize("lane", DOWNLOADS)
def test_a_download_lands_in_the_judged_folder(files, monkeypatch, lane, role, when):
    """MUTATION, one each - red: `place_for_write` asked again in `ftp.download`, or right before
    the transfer in the two tools; no comparison of the folder in the last step of
    `replacing_below`; `describe_error` for `folder_error`."""
    if when == "transfer" and os.name == "nt":
        pytest.skip("a folder with an open file in it cannot be renamed there: the next test")
    before = _replace_the_folder(files, monkeypatch, when)
    said = DOWNLOADS[lane](files.folder / "t.txt", role, _transfer(
        before.swap if when == "transfer" else lambda: None))
    assert files.folder.is_symlink(), said
    assert _tree(files.other) == before, said
    assert _downloaded(said) == (when == "last" and path_jail._DIR_FD), said
    assert "cafe1234" not in said


@pytest.mark.parametrize("lane", DOWNLOADS)
def test_windows_keeps_the_folder_of_a_transfer_in_its_place(files, monkeypatch, lane):
    """The file that is written is open below the folder, so nobody can put a link there meanwhile,
    and the download is saved. MUTATION: the file written after the transfer, from memory - red."""
    if path_jail._DIR_FD or not (folders_in_use_stay(monkeypatch) or os.name == "nt"):
        pytest.skip("only where a folder in use cannot be renamed")
    before, refused = _tree(files.other), []

    def during():
        with pytest.raises(PermissionError) as stopped:
            files.folder.rename(files.folder.with_name("moved"))
        refused.append(stopped.value)
    said = DOWNLOADS[lane](files.folder / "t.txt", "user", _transfer(during))
    assert refused and _downloaded(said), said
    assert (files.folder / "t.txt").read_bytes() == b"new" and _tree(files.other) == before


@pytest.mark.parametrize("by", ["a link", "another folder"])
@pytest.mark.parametrize("lane", DOWNLOADS)
def test_a_download_outside_the_chats_keeps_to_its_folder_too(files, monkeypatch, lane, by):
    """An administrator's ordinary folder, replaced right after it was judged or during the
    transfer. MUTATION, one each - red: `place_for_write` asked again before `replacing_below` in
    either tool or in `ftp.download`; no `samestat` in the last step of `replacing_below`."""
    from vaf.tools import filesystem
    site, real = files.docs / "site", filesystem.place_allowed
    site.mkdir()

    def swap():
        site.rename(files.docs / "moved")
        site.mkdir() if by == "another folder" else _link(site, files.other)

    def then_replaced(path):
        answer = real(path)
        swap()
        return answer
    before = _tree(files.other)
    if by == "a link":
        monkeypatch.setattr(filesystem, "place_allowed", then_replaced)
    said = DOWNLOADS[lane](site / "t.txt", "admin",
                           _transfer(swap if by == "another folder" else lambda: None))
    assert not _downloaded(said) and _tree(files.other) == before, said
    assert _tree(files.docs / "moved") == {} or not path_jail._DIR_FD


@pytest.mark.parametrize("at", ["chat", "account", "replaced"])
@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize("lane", DOWNLOADS)
def test_a_download_makes_folders_only_in_ordinary_places(files, monkeypatch, lane, role, at):
    """The file's own folder is missing. MUTATION: ``os.makedirs`` for the target's folder in
    `DownloadFileTool.run` or in `replacing_below` - red."""
    if at == "account":
        files.folder.parent.rename(files.folder.parent.with_name("moved"))
        _link(files.folder.parent, files.other.parent)
    elif at == "chat":
        files.folder.rename(files.folder.with_name("moved"))
        _link(files.folder, files.other)
    before = (_replace_the_folder(files, monkeypatch, "judged") if at == "replaced"
              else _tree(files.other))
    said = DOWNLOADS[lane](files.folder / "sub" / "deeper" / "n.txt", role, _transfer())
    assert files.folder.resolve() == files.other.resolve()
    assert not _downloaded(said) and _tree(files.other) == before, said


def test_a_download_makes_a_missing_folder_once_there_is_an_answer(files):
    """MUTATION: the folder made before the request - red."""
    sub = files.folder / "sub" / "deeper"
    refused = _download_file(sub / "n.txt", "user", _transfer(status=404))
    assert "answered 404" in refused and not sub.parent.exists()
    assert _downloaded(_download_file(sub / "n.txt", "user", _transfer()))
    assert (sub / "n.txt").read_bytes() == b"new"


BREAKS = {"status": dict(status=404), "size": dict(limit=2), "declared": dict(declared=2000),
          "stop": dict(ended=(-15, False)), "time limit": dict(ended=(0, True)),
          "connection": {}, "full disk": {}, "the last step": {}}


@pytest.mark.parametrize("why", BREAKS)
@pytest.mark.parametrize("name", ["t.txt", "sub/deeper/n.txt"], ids=["over a file", "new folders"])
@pytest.mark.parametrize("lane", DOWNLOADS)
def test_a_download_that_breaks_off_changes_nothing(files, monkeypatch, lane, name, why):
    """MUTATION, one each - red: no exception for an ssh result that is not good; the temporary
    file kept; `_drop_empty` left out."""
    if why == "declared" and lane != "download_file":
        pytest.skip("only a web server says the size first")
    if "sub" in name and lane != "download_file":
        (files.folder / "sub" / "deeper").mkdir(parents=True)
    before = _tree(files.folder)

    def during():
        if why in ("stop", "time limit"):
            raise TimeoutError("timed out") if lane != "ftp" else _ftp_stopped()
        if why == "connection":
            raise ConnectionResetError(104, "Connection reset by peer")

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    if why in ("full disk", "the last step"):
        monkeypatch.setattr(path_jail.os, "fsync" if why == "full disk" else "replace", full)
    said = DOWNLOADS[lane](files.folder / name, "user", _transfer(during, **BREAKS[why]))
    assert not _downloaded(said) and _tree(files.folder) == before, said


def _ftp_stopped():
    from vaf.core import ftp
    return ftp._Stopped()


def test_only_the_empty_folders_it_made_are_removed_again(files):
    """Somebody puts a file into one of them meanwhile, and one was there before. MUTATION:
    `remove_below` in `_drop_empty`; one level too many - red."""
    (files.folder / "was").mkdir()
    mine = files.folder / "was" / "new" / "n.txt"

    def write(levels):
        with path_jail.replacing_below(files.folder.joinpath("was", "new", "deep", *levels), "f",
                                       create=True):
            if levels:
                mine.write_bytes(b"mine")
            raise ValueError("breaks off")
    with pytest.raises(ValueError):
        write([])
    assert (files.folder / "was").is_dir() and not list((files.folder / "was").iterdir())
    with pytest.raises(ValueError):
        write(["deeper"])
    assert _tree(files.folder / "was") == {"new": False, "new/n.txt": b"mine"}


def test_a_folder_that_cannot_be_made_leaves_none_of_the_others(chat):
    """The third level has a name no file system takes. MUTATION: no `_drop_empty` in
    `make_folder` - red."""
    chat.folder.mkdir()
    with pytest.raises(OSError):
        path_jail.make_folder(chat.folder / "a" / "b" / ("x" * 300) / "c")
    assert not list(chat.folder.iterdir())


def test_a_name_windows_calls_invalid_is_no_folder_that_is_there(chat, monkeypatch):
    """Windows says ERROR_INVALID_NAME (EINVAL) to a name of 300 characters, not ENAMETOOLONG.
    MUTATION: only ENAMETOOLONG in `_from_nearest` - red, the two made before it stay."""
    def as_windows(real):
        def call(path, *args, **kwargs):
            try:
                return real(path, *args, **kwargs)
            except OSError as e:
                if e.errno != errno.ENAMETOOLONG:
                    raise
                error = OSError(errno.EINVAL, "The filename syntax is incorrect", str(path))
                error.winerror = 123
                raise error from None
        return call
    for name in ("lstat", "mkdir"):
        monkeypatch.setattr(path_jail.os, name, as_windows(getattr(os, name)))
    chat.folder.mkdir()
    with pytest.raises(OSError):
        path_jail.make_folder(chat.folder / "a" / "b" / ("x" * 300) / "c")
    assert not list(chat.folder.iterdir())


def test_only_the_folders_that_were_made_are_removed_again(chat):
    """The new folders are renamed while the file is written, and somebody makes empty ones of the
    same names. MUTATION, one each - red: no comparison of a level with the one that was made, with
    folder handles and without."""
    chat.folder.mkdir()
    new = chat.folder / "new"
    with pytest.raises(ValueError):
        with path_jail.replacing_below(str(new / "deeper"), "f.txt", create=True) as f:
            f.write(b"x")
            f.close() if os.name == "nt" else None
            new.rename(chat.folder / "moved")
            (new / "deeper").mkdir(parents=True)
            raise ValueError("broken off")
    assert (new / "deeper").is_dir()


def _write_the_file(path, role, _transfer):
    from vaf.tools.filesystem import WriteFileTool
    return WriteFileTool().run(path=str(path), content="new", user_scope_id=ALICE, user_role=role)


def _move_there(path, role, _transfer):
    from vaf.tools.filesystem import MoveFileTool
    src = path.parents[2] / "ab12cd34" / "chat1" / "src.txt"
    src.write_bytes(b"new")
    return MoveFileTool().run(src=str(src), dst=str(path), user_scope_id=ALICE, user_role=role)


def _move_away(path, role, _transfer):
    from vaf.tools.filesystem import MoveFileTool
    dst = path.parents[2] / "ab12cd34" / "chat1" / "away"
    return MoveFileTool().run(src=str(path), dst=str(dst), user_scope_id=ALICE, user_role=role)


PLACES = {**DOWNLOADS, "write_file": _write_the_file, "move_file to it": _move_there,
          "move_file from it": _move_away}


@pytest.mark.parametrize("whose", ["foreign", "own", "administrator"])
@pytest.mark.parametrize("lane", PLACES)
def test_a_link_belongs_to_the_folder_it_lies_in(files, lane, whose):
    """A link that leads into the caller's own data is not the caller's when it lies in another
    account's folder: it stays. In the caller's own folder it is replaced, or moved, itself; an
    administrator does that anywhere. MUTATION, one each - red: the link's folder not asked about in
    `place_allowed`; the link refused wherever it lies."""
    link = (files.folder if whose == "own" else files.other) / "way.txt"
    _link(link, files.folder / "t.txt")
    said = PLACES[lane](link, "admin" if whose == "administrator" else "user", _transfer())
    assert (files.folder / "t.txt").read_bytes() == b"old", said
    if whose == "foreign":
        assert link.is_symlink() and "outside your own data" in said, said
    elif lane == "move_file from it":
        assert not os.path.lexists(link) and (files.folder / "away").is_symlink(), said
    else:
        assert not link.is_symlink() and link.read_bytes() == b"new", said


@pytest.mark.parametrize("linked", ["VAF_Projects", "a folder of one's own"])
@pytest.mark.parametrize("lane", DOWNLOADS)
def test_a_download_arrives_in_a_folder_reached_through_a_link(files, lane, linked):
    """MUTATION: the path as given handed on in place of the judged one, one each in
    `transfer_local_path` and `download_file` - red."""
    if linked == "VAF_Projects":
        projects, disk, role = files.folder.parents[1], files.docs.parent / "disk", "user"
        projects.rename(disk)
        _link(projects, disk)
        place, there = files.folder / "n.txt", disk / "ab12cd34" / "chat1" / "n.txt"
    else:
        disk, role = files.docs.parent / "disk", "admin"
        disk.mkdir()
        _link(files.docs.parent / "Downloads", disk)
        place, there = files.docs.parent / "Downloads" / "n.txt", disk / "n.txt"
    said = DOWNLOADS[lane](place, role, _transfer())
    assert _downloaded(said) and there.read_bytes() == b"new", said


class _Behind(dict):
    """What lies behind the link, and the swap itself for a caller that picks the moment."""


def _replace_the_folder(files, monkeypatch, when):
    """Make the chat's folder a link to the other one during the next save: right before its place
    is asked for, right after it was named, after it was judged, or when the finished file waits
    under its temporary name; for any other word at the caller's own moment (``swap``). Returns what
    lies behind the link, filled in at that moment."""
    from vaf.core import file_revision
    from vaf.harness import web_server
    from vaf.tools import filesystem
    names, before = {p.name for p in files.folder.iterdir()}, _Behind()

    def swap():
        if files.folder.is_symlink():
            return
        for path in files.folder.iterdir():        # a file under the temporary name there too
            if path.name not in names:
                (files.other / path.name).write_bytes(b"theirs")
        files.folder.rename(files.folder.with_name("moved"))
        _link(files.folder, files.other)
        before.update(_tree(files.other))

    def around(real, first):
        def wrapped(*args, **kwargs):
            waiting = when != "last" or (
                files.folder.is_dir() and {p.name for p in files.folder.iterdir()} - names)
            if first and waiting:
                swap()
            answer = real(*args, **kwargs)
            if not first:
                swap()
            return answer
        return wrapped
    if when in ("asked", "named"):
        named = around(path_jail.place_for_write, when == "asked")
        for module in (path_jail, filesystem, web_server):
            monkeypatch.setattr(module, "place_for_write", named)
    elif when == "judged":
        monkeypatch.setattr(filesystem, "replace_below", around(path_jail.replace_below, True))
        monkeypatch.setattr(path_jail, "replacing_below", around(path_jail.replacing_below, True))
        monkeypatch.setattr(file_revision, "write_if_revision",
                            around(file_revision.write_if_revision, True))
    elif when == "last":
        monkeypatch.setattr(path_jail, "folder_below", around(path_jail.folder_below, True))
        monkeypatch.setattr(os, "replace", around(os.replace, True))
    before.swap = swap
    return before


@pytest.mark.parametrize("when", ["asked", "named", "judged", "last"])
@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize("lane", PUTS)
def test_a_folder_replaced_before_the_file_is_put_in_place(files, monkeypatch, lane, role, when):
    """Nothing behind the link changes, whenever the folder becomes one.

    MUTATION, one each - red: `replace_below` puts by path; no second `folder_below` in it;
    `write_if_revision` on `atomic_write_bytes`; by path in `WriteFileTool._put`; no answer for
    `WriteRefused` in `_place_of_a_save`."""
    before = _replace_the_folder(files, monkeypatch, when)
    said = _call(lane, files.folder / PUTS[lane][1], role)
    assert files.folder.is_symlink(), said
    assert _tree(files.other) == before, said
    assert _said_saved(said) == (when == "last" and path_jail._DIR_FD), said
    assert "cafe1234" not in said


@pytest.mark.parametrize("lane", ["write_file", "save"])
def test_no_folder_is_made_behind_a_link(files, monkeypatch, lane):
    """The file's own folder is missing when the chat's folder is replaced. MUTATION:
    ``os.makedirs`` in `replace_below` - red."""
    before = _replace_the_folder(files, monkeypatch, "judged")
    said = _call(lane, files.folder / "report" / "summary.txt", "admin")
    assert files.folder.is_symlink() and not _said_saved(said), said
    assert _tree(files.other) == before


def _office_files(files):
    """A document and a deck an editor saves in place: it can write all they hold."""
    docx = pytest.importorskip("docx")
    pytest.importorskip("pptx")
    from vaf.harness import web_server as ws
    document, deck = docx.Document(), ws._render_pptx(ws._html_body("<h2>old</h2>"))
    document.add_paragraph("old")
    for folder in (files.folder, files.other):
        document.save(folder / "t.docx")
        (folder / "t.pptx").write_bytes(deck)


@pytest.mark.parametrize("when", ["", "judged"], ids=["stays", "replaced"])
@pytest.mark.parametrize("lane, name", [("save-docx-native", "t.docx"), ("save-pptx", "t.pptx")])
def test_the_document_saves_keep_to_the_folder_too(files, monkeypatch, lane, name, when):
    """MUTATION: no answer for `PathEscape` and `WriteRefused` in `_save_editor_file` - red."""
    from vaf.harness.web_server import _WORKSPACE_IS_A_LINK
    _office_files(files)
    path = files.folder / name
    base, before = hashlib.sha256(path.read_bytes()).hexdigest(), _tree(files.other)
    if when:
        _replace_the_folder(files, monkeypatch, when)
    said = STANDING[lane](path, "admin", base)
    assert said == (f"409 {_WORKSPACE_IS_A_LINK}" if when else "ok"), said
    assert _tree(files.other) == before
    assert when or hashlib.sha256(path.read_bytes()).hexdigest() != base


@pytest.mark.parametrize("where", ["the comparison", "the copy that is there"])
def test_an_answer_speaks_only_of_the_file_that_was_judged(files, monkeypatch, where):
    """A conflict names the file's revision, never the one of a file behind a link. MUTATION: no
    ``expect_folder`` in `revision_of` - red."""
    from vaf.harness.web_server import _WORKSPACE_IS_A_LINK
    copy = where != "the comparison"
    name = "t (bearbeitet).txt" if copy else "t.txt"
    for folder, text in ((files.folder, b"old"), (files.other, b"theirs alone")):
        (folder / name).write_bytes(text)
    theirs = hashlib.sha256(b"theirs alone").hexdigest()
    if copy:
        real = Path.exists

        def then_replaced(self, **kwargs):
            answer = real(self, **kwargs)
            if self.name == name and not files.folder.is_symlink():
                files.folder.rename(files.folder.with_name("moved"))
                _link(files.folder, files.other)
            return answer
        monkeypatch.setattr(Path, "exists", then_replaced)
        said = _route("save", files.folder / "t.txt", "user", None, content="new", as_copy=True)
    else:
        _replace_the_folder(files, monkeypatch, "judged")
        said = _call("save", files.folder / name)
    assert files.folder.is_symlink() and theirs not in said, said
    assert said == f"409 {_WORKSPACE_IS_A_LINK}"


def test_edit_file_reads_the_file_that_was_judged(files, monkeypatch):
    """The folder is replaced right before the read; a search that is not found answers with
    text of the file. MUTATION: ``open(res)`` in `EditFileTool.run` - red."""
    from vaf.tools.filesystem import EditFileTool
    path = files.folder / "t.txt"
    (files.other / "t.txt").write_bytes(b"theirs alone")
    real = os.path.isfile

    def then_replaced(asked):
        answer = real(asked)
        if str(asked) == str(path) and not files.folder.is_symlink():
            files.folder.rename(files.folder.with_name("moved"))
            _link(files.folder, files.other)
        return answer
    monkeypatch.setattr(os.path, "isfile", then_replaced)
    said = EditFileTool().run(path=str(path), edits=[{"search": "nowhere", "replace": "x"}],
                              user_scope_id=ALICE, user_role="user")
    assert files.folder.is_symlink() and "theirs alone" not in said, said


def test_a_workbook_goes_into_the_folder_that_was_answered(files, monkeypatch):
    """The chat's folder is replaced right after the tool was told it. An administrator's run.
    MUTATION: the workspace by ``os.path.realpath`` in `EditSpreadsheetTool.run` - red."""
    real, before = session_mod.resolve_agent_output_dir, _tree(files.other)

    def then_replaced(*args, **kwargs):
        folder = real(*args, **kwargs)
        files.folder.rename(files.folder.with_name("moved"))
        _link(files.folder, files.other)
        return folder
    monkeypatch.setattr(session_mod, "resolve_agent_output_dir", then_replaced)
    said = _put_by_edit_spreadsheet("t.xlsx", "admin", None)
    assert files.folder.is_symlink() and _tree(files.other) == before
    assert "is a link" in said and "Nothing was saved" in said, said


def test_a_workbook_behind_a_link_is_refused_without_a_path(files):
    """MUTATION: no answer for `WriteRefused` in `EditSpreadsheetTool.run`, or its text - red."""
    project, before = files.folder.with_name("project"), _tree(files.other)
    _link(project, files.other)
    said = _put_by_edit_spreadsheet(project / "new.xlsx", "admin", None)
    assert said.startswith("Error: ") and "ordinary folder" in said, said
    assert str(files.docs) not in said and _tree(files.other) == before


def test_replace_below_takes_only_a_real_path(chat):
    """MUTATION: no ``expect_folder`` for the folder in `replace_below` - red."""
    _link(chat.folder, chat.other)
    before = _tree(chat.other)
    with pytest.raises(PathEscape):
        path_jail.replace_below(chat.folder, "n.txt", b"new")
    assert _tree(chat.other) == before


STANDING = {**{k: v[0] for k, v in PUTS.items() if k in ("write_file", "save", "save-xlsx")},
            "save-docx-native": _put_by_route("save-docx-native", document={}),
            "save-pptx": _put_by_route("save-pptx", content="<h2>a</h2>")}


@pytest.mark.parametrize("below", ["", "new/deeper"], ids=["there", "missing"])
@pytest.mark.parametrize("at", ["chat", "account", "to a folder outside"])
@pytest.mark.parametrize("role", ["user", "admin"])
@pytest.mark.parametrize("lane", STANDING)
def test_no_save_behind_a_link_named_by_its_full_path(chat, lane, role, at, below):
    """MUTATION, one each - red: no comparison with the spelled path in `_place_of_a_save`;
    `real_folder` instead of `own_folder_for_write` in `place_for_write`; the missing folders by
    ``os.makedirs`` in `WriteFileTool._put`."""
    from vaf.harness.web_server import _WORKSPACE_IS_A_LINK
    site = chat.docs / "site"
    site.mkdir()
    link, target = {"chat": (chat.folder, chat.other), "to a folder outside": (chat.folder, site)
                    }.get(at, (chat.folder.parent, chat.other.parent))
    if at == "account":
        link.rmdir()
    _link(link, target)
    suffix = {"save-xlsx": "xlsx", "save-docx-native": "docx", "save-pptx": "pptx"}.get(lane, "txt")
    path = chat.folder / below / f"n.{suffix}"
    before = _tree(chat.docs / "VAF_Projects")
    said = STANDING[lane](path, role, None)
    if lane == "write_file":
        assert ("outside your own data" in said if role == "user"
                else said.startswith("❌ ") and "Replace it with an ordinary folder" in said), said
    else:
        assert said == ("403 Access denied" if role == "user" else f"409 {_WORKSPACE_IS_A_LINK}")
    assert _tree(chat.docs / "VAF_Projects") == before and not list(site.iterdir())


@pytest.mark.parametrize("lane", ["write_file", "save"])
@pytest.mark.parametrize("case", ["VAF_Projects", "Documents", "home", "a missing folder",
                                  "a file in the same folder", "a file outside VAF_Projects",
                                  "a folder link outside VAF_Projects"])
def test_what_is_still_saved(chat, tmp_path, monkeypatch, case, lane):
    """MUTATION, one each - red: refuse every folder that differs from its spelling in
    `_place_of_a_save`; no ``create`` in `write_if_revision` and in `WriteFileTool._put`."""
    chat.folder.mkdir()
    path = lands = chat.folder / "n.txt"
    role = "admin" if "outside" in case else "user"
    linked = {"VAF_Projects": chat.docs / "VAF_Projects", "Documents": chat.docs,
              "home": chat.docs.parent}.get(case)
    if linked:
        # The web file routes serve what lies in Documents, wherever Documents is.
        disk = (chat.docs if case == "VAF_Projects" else tmp_path) / "disk"
        linked.rename(disk)
        _link(linked, disk)
        lands = disk / path.relative_to(linked)
    elif case == "a missing folder":
        path = lands = chat.folder / "new" / "deeper" / "n.txt"
    elif case == "a folder link outside VAF_Projects":
        (chat.docs / "site").mkdir()
        _link(chat.docs / "linked", chat.docs / "site")
        path, lands = chat.docs / "linked" / "n.txt", chat.docs / "site" / "n.txt"
    else:
        lands = (chat.folder if "same" in case else chat.docs / "site") / "kept.txt"
        lands.parent.mkdir(exist_ok=True)
        lands.write_bytes(b"old")
        path = (chat.folder if "same" in case else chat.docs) / "alias.txt"
        _link(path, lands)
        if lane == "write_file":            # it puts a file in the link's place, as ever
            lands = path
    said = _call(lane, path, role)
    assert _said_saved(said) and lands.read_bytes() == b"new", said


def test_an_administrator_saves_into_the_data_directory(chat):
    """MUTATION: no ``judged`` in `write_if_revision` - red."""
    from vaf.core.platform import Platform
    path = Platform.data_dir() / "notes.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        assert _call("save", path, "admin") == "ok" and path.read_bytes() == b"new"
        assert "Access denied" in _call("write_file", path, "admin")
        assert _call("save", path, "user").startswith("403")
    finally:
        path.unlink(missing_ok=True)


def test_a_folder_at_the_name_is_not_called_a_link(chat):
    """MUTATION: no None for a folder in `revision_of` - red."""
    (chat.folder / "n.txt").mkdir(parents=True)
    from vaf.core.file_revision import write_if_revision
    with pytest.raises(OSError) as refused:
        write_if_revision(chat.folder / "n.txt", b"new", None)
    assert not isinstance(refused.value, path_jail.WriteRefused)


def test_a_linked_file_says_that_it_is_one(chat):
    """The chat's own folders are ordinary, so the answer is about the file. MUTATION: one sentence
    for both in `_place_of_a_save` - red."""
    from vaf.harness.web_server import _FILE_IS_A_LINK
    (chat.folder / "reports").mkdir(parents=True)
    kept = chat.folder / "reports" / "2026.md"
    kept.write_bytes(b"old")
    _link(chat.folder / "latest.md", kept)
    assert _call("save", chat.folder / "latest.md") == f"409 {_FILE_IS_A_LINK}"
    assert kept.read_bytes() == b"old"
    assert _call("save", kept) == "ok" and kept.read_bytes() == b"new"


def test_a_link_to_the_home_folder_is_refused_and_not_put_elsewhere(chat):
    """A missing folder behind it would be a new one in the home folder, which goes to the output
    folder otherwise. MUTATION: no `place_for_write` before the reroute in `WriteFileTool.run` -
    red."""
    from vaf.core.platform import Platform
    chat.folder.mkdir()
    home, out = chat.docs.parent, Platform.get_vaf_output_dir()
    _link(chat.folder / "up", home)
    said = _put_by_write_file(chat.folder / "up" / "new" / "f.txt", "admin", None)
    assert said.startswith("❌ ") and "a link in it leads out" in said, said
    assert not (home / "new").exists() and not list(out.iterdir())


@pytest.mark.parametrize("first", ["new", "dangling", "chain"])
def test_a_deep_path_is_asked_about_once(chat, monkeypatch, first):
    """The longest path a request may name, all of it missing: the disk is searched a dozen times
    and the folder asked for once, or twice behind a link that leads nowhere. Counted, not timed.

    MUTATION: one question per missing level in `_from_nearest` - red; no second search - red."""
    chat.folder.mkdir()
    _link(chat.folder / "dangling", chat.folder / "gone")
    _link(chat.folder / "chain", chat.folder / "dangling")
    start = str(chat.folder / first)
    levels = (path_jail.PATH_CHARS_MAX - len(start) - len("/f.txt")) // 2
    path, asked, looked = os.sep.join([start, *["a"] * levels, "f.txt"]), [], []
    real, lstat = session_mod.own_folder_for_write, os.lstat
    monkeypatch.setattr(session_mod, "own_folder_for_write",
                        lambda folder: (asked.append(folder), real(folder))[1])
    monkeypatch.setattr(path_jail.os, "lstat", lambda *a, **k: (looked.append(1), lstat(*a, **k))[1])
    assert levels > 1500
    try:
        folder, name = path_jail.place_for_write(path)
        assert os.path.join(folder, name) == path
    except OSError:                                 # a system with shorter paths
        assert sys.platform == "darwin"
    monkeypatch.undo()
    # `os.path.realpath` uses `lstat` too, once per level that is there.
    assert len(asked) <= 3 and len(looked) <= 300, (len(asked), len(looked))


def _deep_move(chat, folder):
    from vaf.tools.filesystem import MoveFileTool
    (chat.folder / "a.txt").write_bytes(b"mine")
    return MoveFileTool().run(src=str(chat.folder / "a.txt"), dst=f"{folder}/f.txt",
                              user_scope_id=ALICE, user_role="user").startswith("Moved ")


def _deep_download(chat, folder):
    return _downloaded(_download_file(Path(folder, "f.txt"), "user", _transfer()))


def _deep_project(chat, folder):
    from vaf.tools import coder
    choice = coder._settled(folder, None, "", "", scope=ALICE, role="user")
    return choice.base_dir == folder and not coder._make_project_folder(folder)


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="paths are shorter there")
@pytest.mark.parametrize("lane", [_deep_move, _deep_download, _deep_project],
                         ids=["move", "download", "project"])
def test_a_deep_folder_costs_no_more_questions(files, monkeypatch, lane):
    """Seven times as many missing levels: as many questions for the folder, and work per level
    that does not grow with the depth. Counted, not timed.

    MUTATION: one question per missing level in `_from_nearest` - red."""
    if not path_jail._DIR_FD:
        pytest.skip("every new level is judged by its whole path there")
    counts = []
    for levels in (200, 1400):
        asked, looked = [], []
        real, lstat = session_mod.own_folder_for_write, os.lstat
        with monkeypatch.context() as mp:
            mp.setattr(session_mod, "own_folder_for_write",
                       lambda folder: (asked.append(folder), real(folder))[1])
            mp.setattr(path_jail.os, "lstat", lambda *a, **k: (looked.append(1), lstat(*a, **k))[1])
            assert lane(files, str(files.folder / "deep") + "/a" * levels)
        counts.append((len(asked), len(looked)))
        path_jail.remove_below(files.folder, "deep")
    (few, short), (many, long) = counts
    assert many <= few + 2 and long <= short * 9, counts


def test_missing_folders_are_made_in_one_walk(chat, monkeypatch):
    """MUTATION: one try per missing level in `make_folder` - red."""
    chat.folder.mkdir()
    levels, walks, named = 200, [], []
    real, entry = path_jail.folder_below, path_jail._entry_name
    monkeypatch.setattr(path_jail, "folder_below", lambda *a, **k: (walks.append(1), real(*a, **k))[1])
    monkeypatch.setattr(path_jail, "_entry_name", lambda part: (named.append(1), entry(part))[1])
    folder = str(chat.folder / "new") + "/a" * (levels - 1)
    path_jail.replace_below(folder, "f.txt", b"new", create=True)
    assert Path(folder, "f.txt").read_bytes() == b"new"
    assert len(walks) <= 4 and len(named) <= levels + 4
    path_jail.remove_below(chat.folder, "new")


@pytest.mark.parametrize("fails", ["", "write", "replace"])
@pytest.mark.parametrize("lane", ["write_file", "save"])
def test_a_neighbour_and_the_folder_stay_as_they_are(chat, monkeypatch, lane, fails):
    """MUTATION, one each - red: ``<name>.tmp`` as the temporary name; the temporary file kept on
    a failure."""
    chat.folder.mkdir()
    (chat.folder / "plan").write_bytes(b"old")
    (chat.folder / "plan.tmp").write_bytes(b"mine")

    def refused(*_a, **_k):
        raise OSError(28, "No space left on device")
    if fails:
        monkeypatch.setattr(path_jail.os, "fsync" if fails == "write" else "replace", refused)
    said = _call(lane, chat.folder / "plan")
    assert _said_saved(said) is not bool(fails), said
    assert _tree(chat.folder) == {"plan": b"old" if fails else b"new", "plan.tmp": b"mine"}


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
@pytest.mark.parametrize("lane, new", [("write_file", 0o600), ("save", 0o644)])
@pytest.mark.parametrize("old", [None, 0o600, 0o640, 0o755])
def test_a_file_keeps_its_permissions(chat, monkeypatch, lane, new, old):
    """MUTATION, one each - red: no ``new_mode`` in either caller; the temporary file made with
    0666."""
    from vaf.core.account_names import account_key
    account_key(ALICE)                          # the first question is recorded, in a file of its own
    chat.folder.mkdir()
    path, seen, real = chat.folder / "n.sh", [], os.fsync
    if old is not None:
        path.write_bytes(b"old")
        path.chmod(old)

    def look(fd):
        seen.append(os.fstat(fd).st_mode & 0o777)
        return real(fd)
    monkeypatch.setattr(path_jail.os, "fsync", look)
    umask = os.umask(0)
    try:
        assert _said_saved(_call(lane, path))
    finally:
        os.umask(umask)
    assert path.stat().st_mode & 0o777 == (new if old is None else old)
    assert seen == [0o600]


def test_replace_below_asks_about_the_final_name(chat):
    """MUTATION: no `_protected` in `replace_below` - red."""
    home = chat.docs.parent
    with pytest.raises(path_jail.WriteRefused, match="configuration"):
        path_jail.replace_below(home, ".bashrc", b"x")
    assert not (home / ".bashrc").exists()
    path_jail.replace_below(home, ".bashrc", b"x", judged=True)
    path_jail.replace_below(home, "plain", b"x")
    assert sorted(p.name for p in home.iterdir() if p.is_file()) == [".bashrc", "plain"]


@pytest.mark.parametrize("edit", [{"search": "old", "replace": "new"},
                                  {"search": "olld", "replace": "new"}], ids=["edit", "rewrite"])
@pytest.mark.parametrize("answer", ["Access denied: outside your own data", "❌ Not saved: x"])
def test_edit_file_passes_a_refused_write_on(chat, monkeypatch, answer, edit):
    """MUTATION: only a refusal that opens with a cross or "Error" counts, at either of the two
    writes - red."""
    from vaf.tools import filesystem
    chat.folder.mkdir()
    (chat.folder / "t.txt").write_bytes(b"old")
    monkeypatch.setattr(filesystem.WriteFileTool, "run", lambda self, **_k: answer)
    assert filesystem.EditFileTool().run(path=str(chat.folder / "t.txt"), edits=[edit]) == answer


@pytest.mark.parametrize("swapped", [False, True], ids=["stays", "replaced"])
def test_windows_tries_again_and_asks_for_the_folder_each_time(tmp_path, monkeypatch, swapped):
    """Another program holds the file for two attempts. MUTATION, one each - red: no
    `_retry_sharing_violation`; the folder asked for once, before the attempts."""
    from vaf.core import secure_store
    monkeypatch.setattr(path_jail, "_DIR_FD", False)
    monkeypatch.setattr(secure_store, "_on_windows", lambda: True)
    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(lambda _s: None))
    chat = _chat(tmp_path, monkeypatch)
    chat.folder.mkdir()
    for folder in (chat.folder, chat.other):
        (folder / "n.txt").write_bytes(b"old")
    real, tried, before = os.replace, [], {}

    def held(src, dst, **kwargs):
        tried.append(src)
        if len(tried) < 3:
            if swapped and len(tried) == 2:
                (chat.other / os.path.basename(src)).write_bytes(b"theirs")
                chat.folder.rename(chat.folder.with_name("moved"))
                _link(chat.folder, chat.other)
                before.update(_tree(chat.other))
            raise PermissionError(13, "in use")
        return real(src, dst, **kwargs)
    monkeypatch.setattr(path_jail.os, "replace", held)
    if swapped:
        with pytest.raises(PathEscape):
            path_jail.replace_below(chat.folder, "n.txt", b"new", new_mode=0o600)
        assert len(tried) == 2 and _tree(chat.other) == before
    else:
        path_jail.replace_below(chat.folder, "n.txt", b"new", new_mode=0o600)
        assert len(tried) == 3 and _tree(chat.folder) == {"n.txt": b"new"}


def test_windows_names_are_held_to_windows_rules(chat, monkeypatch):
    """A drive or a backslash in a name leads elsewhere there and is a name like any other on the
    other systems. MUTATION: one of the two rules for every system in
    `_entry_name` - red."""
    from vaf.core import secure_store
    chat.folder.mkdir()
    if os.name != "nt":
        for name in ("A: Plan.md", "a\\b.md", "A: Plan/x.md", "a\\b/x.md"):
            for lane in ("write_file", "save"):
                (chat.folder / name).unlink(missing_ok=True)
                assert _said_saved(_call(lane, chat.folder / name))
                assert (chat.folder / name).read_bytes() == b"new"
    before = _tree(chat.folder)
    monkeypatch.setattr(secure_store, "_on_windows", lambda: True)
    for name in ("A:x.md", "a\\c.md"):
        with pytest.raises(PathEscape, match="is not a name"):
            path_jail.replace_below(chat.folder, name, b"new")
        with pytest.raises(PathEscape, match="is not a name"):
            path_jail.folder_below(chat.folder, (name,), create=True)
    assert _tree(chat.folder) == before


def test_the_place_is_spelled_as_the_disk_spells_it(chat, monkeypatch):
    """On macOS the kernel names a folder as the disk does, ``os.path.realpath`` as it was typed.
    The route judges and returns the disk's spelling. MUTATION: ``os.path.realpath`` in
    `place_for_write` - red."""
    from vaf.harness import web_server as ws
    typed, disk = chat.docs / "site", chat.docs / "SITE"
    typed.mkdir()
    real = path_jail.real_folder
    monkeypatch.setattr(path_jail, "real_folder", lambda p: (
        str(disk) if str(p) == str(typed) else real(p)))
    judged, may = [], ws._may_have_file
    monkeypatch.setattr(ws, "_may_have_file", lambda target, *a, **k: (
        judged.append(str(target)), may(target, *a, **k))[1])
    request = SimpleNamespace(state=SimpleNamespace(user={
        "user_id": "7", "username": "alice", "role": "admin", "user_scope_id": ALICE}))
    try:
        found = ws._allowed_file_path(str(typed / "a.txt"), request, mode="write",
                                      must_exist=False)
    except ws.HTTPException as e:       # a volume that keeps the two spellings apart
        found = e.status_code
    assert judged[-1] == str(disk / "a.txt")
    assert found in (disk / "a.txt", 403)


@pytest.mark.parametrize("documents", [True, False], ids=["there", "refused too"])
def test_a_desktop_that_takes_no_files_gives_way_to_documents(chat, monkeypatch, documents):
    """MUTATION: no second `_put` in `WriteFileTool.run` - red."""
    from vaf.tools import filesystem
    desktop, real = chat.docs.with_name("Desktop"), path_jail.replace_below
    desktop.mkdir()

    def refused(folder, *args, **kwargs):
        if Path(folder) == desktop or not documents:
            raise PermissionError(13, "Permission denied")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(filesystem, "replace_below", refused)
    said = _put_by_write_file(desktop / "n.txt", "admin", None)
    assert ("saved to Documents instead" in said) is documents, said
    assert documents or said.startswith("❌ ")
    assert (chat.docs / "n.txt").exists() is documents and not list(desktop.iterdir())


@pytest.mark.parametrize("output", [".vaf/output", "Documents/.git/output"])
def test_the_folder_a_loose_file_goes_to_is_judged(chat, monkeypatch, output):
    """The output folder lies in VAF's own state when no other can be made. MUTATION: no
    `is_safe_path` in `WriteFileTool._put` - red."""
    from vaf.core.platform import Platform
    state = chat.docs.parent / output
    monkeypatch.setattr(Platform, "get_vaf_output_dir", staticmethod(lambda: state))
    said = _put_by_write_file(chat.docs.parent / "project" / "n.txt", "admin", None)
    assert said.startswith("❌ ") and not state.exists(), said


def test_write_file_touches_the_disk_through_one_function():
    """MUTATION: ``os.remove`` of the old file back in `WriteFileTool.run` - red."""
    from vaf.tools.filesystem import WriteFileTool
    tree = ast.parse(textwrap.dedent(inspect.getsource(WriteFileTool)))
    called = {getattr(n.func, "id", getattr(n.func, "attr", ""))
              for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert "replace_below" in called
    assert not called & {"mkstemp", "move", "remove", "unlink", "makedirs", "mkdir", "rename",
                         "open", "fdopen", "write_bytes", "write_text"}


def _random_place(rnd, root):
    """A tree of folders and links below ``root`` and one path into it, never out of it."""
    folders = [root]
    for number in range(rnd.randint(2, 7)):
        folder = rnd.choice(folders) / f"d{number}"
        folder.mkdir()
        folders.append(folder)
    for number in range(rnd.randint(0, 5)):
        link = rnd.choice(folders) / f"l{number}"
        _link(link, rnd.choice(folders + [root / "gone", link]))
    names = ["..", ".", "", "new", *(f"d{n}" for n in range(7)), *(f"l{n}" for n in range(5))]
    while True:
        parts = [rnd.choice(names) for _ in range(rnd.randint(1, 6))]
        path = "/".join([str(rnd.choice(folders)), *parts, "file.txt"])
        if Path(os.path.abspath(path)).is_relative_to(root):
            return path


def _fuzz_places(base, cases, seed):
    """``(accepted, mismatches)``: an accepted write is exactly where ``os.path.realpath`` of the
    folder says, and nothing else in the tree changes; a refused one changes nothing, and a folder
    that is there is not refused."""
    rnd, accepted, wrong, last = random.Random(seed), 0, [], None
    for case in range(cases):
        if last is not None:
            shutil.rmtree(last)             # thousands of trees would use up the volume's inodes
        root = Path(os.path.realpath(base)) / f"c{case}" / "w"
        root.mkdir(parents=True)
        last = root.parent
        path = _random_place(rnd, root)
        lexical = os.path.abspath(path)
        lands = os.path.join(os.path.realpath(os.path.dirname(lexical)), "file.txt")
        before = _tree(root.parent)
        try:
            folder, name = path_jail.place_for_write(path)
            path_jail.replace_below(folder, name, b"new", create=True, new_mode=0o600)
        except (OSError, PathEscape):
            if _tree(root.parent) != before:
                wrong.append((case, "a refusal changed the tree", path))
            if os.path.isdir(os.path.dirname(lands)):
                wrong.append((case, "a folder that is there was refused", path))
            continue
        accepted += 1
        after = _tree(root.parent)
        added = {root.parent / k for k in after.keys() - before.keys()}
        ways = {Path(lands), *Path(lands).parents}
        if (os.path.join(folder, name) != lands or Path(lands).read_bytes() != b"new"
                or not added <= ways or any(after[k] != v for k, v in before.items())):
            wrong.append((case, "another place", path))
    return accepted, wrong


def test_the_place_is_where_the_disk_says(chat, tmp_path):
    """300 seeded trees, against ``os.path.realpath``. MUTATION: the folder as it is typed in
    `place_for_write` - red."""
    accepted, wrong = _fuzz_places(tmp_path / "fuzz", 300, 927)
    assert wrong == [] and accepted > 100
