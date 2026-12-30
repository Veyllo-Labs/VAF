# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every tool that saves into the chat's folder saves only where that folder's name says.

One table of the tools, each called the way a run calls it, with the caller's own write jail.
An ordinary folder takes the file. With a link in the place of the chat's or the account's
folder nothing changes behind it, for a user and for an administrator, and the same holds for a
folder that is replaced after the tool asked for it."""
import base64
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import path_jail
from vaf.core import session as session_mod
from vaf.core.path_jail import PathEscape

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
BY_PATH = ("edit_spreadsheet", "write_file", "ssh")


@pytest.mark.parametrize("tool", [t for t in WRITERS if t not in BY_PATH])
def test_a_folder_replaced_after_the_question_takes_nothing(chat, monkeypatch, tool):
    """An administrator's run, which no write jail bounds. MUTATION: no question about the own
    folder in `open_for_write` - red."""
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
