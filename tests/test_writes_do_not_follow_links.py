# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's own writers never write through a link, and never into VAF's own state.

Code in a sandbox environment (``sandbox_exec``, the coder's jailed ``bash``) can create a
link in its mounted folder, and the host sees it as an ordinary entry. A writer that checks
a name and then calls ``open()`` on it follows such a link: a ``.part`` file, a document, a
screenshot or a report written "into the chat's folder" lands in the custom tools, a skill
or the MCP list instead. Every writer here opens through `vaf.core.path_jail.open_for_write`.

Each test plants a link in a fake chat workspace that points at a file in a fake state
folder (every root under ``tmp_path``, never the real home), calls the writer through its
normal API under the link's name, and asserts the refusal and the untouched target. Each
names the mutation that turns it red. The last part is a guard: a new raw write in
``vaf/tools`` or in one of the other modules that save into a chat's folder, and is not on its
reviewed list, fails the suite.
"""
import ast
import base64
import os
import signal
import stat
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import path_jail
from vaf.core.path_jail import WriteRefused, open_for_write

_REPO = Path(__file__).resolve().parents[1]

MANIFEST = '{"tools": {}}\n'
SKILL = "---\nname: demo\n---\nbe helpful\n"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """The state roots and a chat workspace under tmp_path. Data and config read XDG on
    Linux and macOS and LOCALAPPDATA/APPDATA on Windows; both are pointed at the same place."""
    from vaf.core.platform import Platform
    home = tmp_path / "home"
    for sub in ("Documents", "Downloads"):
        (home / sub).mkdir(parents=True)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "xdg-data"))
    for var in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(var, str(tmp_path / "xdg-config"))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    data, vaf_dir = Platform.data_dir(), Platform.vaf_dir()
    tools = data / "custom_tools"
    tools.mkdir(parents=True)
    (tools / "manifest.json").write_text(MANIFEST, encoding="utf-8")
    skill = vaf_dir / "skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(SKILL, encoding="utf-8")
    ws = home / "Documents" / "VAF_Projects" / "ab12cd34" / "chat"
    ws.mkdir(parents=True)
    import vaf.core.session as session_mod
    import vaf.core.subagent_ipc as ipc
    monkeypatch.setattr(session_mod, "resolve_agent_output_dir", lambda *a, **k: ws)
    monkeypatch.setattr(session_mod, "get_session_workspace_dir",
                        lambda sid=None, create=False, **k: ws if sid == "chat1" else None)
    monkeypatch.setattr(ipc, "get_current_session_id", lambda: "chat1")
    import vaf.core.agent_events as events
    for name in ("announce_file", "announce_document"):
        monkeypatch.setattr(events, name, lambda *a, **k: None)
    return SimpleNamespace(home=home, data=data, vaf=vaf_dir, tools=tools, ws=ws, cwd=cwd,
                           manifest=tools / "manifest.json", skill=skill,
                           new_tool=tools / "evil.py")


def _link(link: Path, target: Path) -> Path:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create symlinks")
    return link


def _untouched(r):
    """The state folder as the fixture made it: nothing written, nothing added."""
    assert r.manifest.read_text(encoding="utf-8") == MANIFEST
    assert r.skill.read_text(encoding="utf-8") == SKILL
    assert sorted(p.name for p in r.tools.iterdir()) == ["manifest.json"]


# -- the primitive ------------------------------------------------------------------

def test_an_ordinary_file_is_written_and_replaced(lab):
    path = lab.ws / "notes.txt"
    with open_for_write(path, "w", encoding="utf-8") as fh:
        fh.write("first, and longer")
    with open_for_write(path, "w", encoding="utf-8") as fh:
        fh.write("second")
    assert path.read_text(encoding="utf-8") == "second"


def test_a_link_at_the_name_is_refused_and_its_target_kept(lab):
    """A link to a file that is NOT state: the refusal comes from O_NOFOLLOW, not from the
    state check. MUTATION: drop O_NOFOLLOW from the open - red."""
    elsewhere = lab.home / "Documents" / "other.txt"
    elsewhere.write_text("kept", encoding="utf-8")
    _link(lab.ws / "out.txt", elsewhere)
    with pytest.raises(WriteRefused, match="link"):
        open_for_write(lab.ws / "out.txt", "w", encoding="utf-8")
    assert elsewhere.read_text(encoding="utf-8") == "kept"


def test_the_branch_without_directory_handles_truncates_nothing_it_refuses(lab, monkeypatch):
    """The Windows branch checks the real path AFTER its open, so the open must not truncate.
    The link appears between the islink check and the open (the first islink answers False).

    MUTATION: open with O_TRUNC instead of truncating after the checks - red (the manifest
    is emptied before the refusal)."""
    monkeypatch.setattr(path_jail, "_DIR_FD", False)
    link = _link(lab.ws / "late.json", lab.manifest)
    real_islink, calls = os.path.islink, []

    def islink(p):
        calls.append(p)
        return False if len(calls) == 1 else real_islink(p)

    monkeypatch.setattr(path_jail.os.path, "islink", islink)
    # The first check, on the path as given, sees the link's target: take it out of the way
    # the same way, so the after-the-open check is the one that refuses.
    import vaf.core.data_stores as ds
    real_state, asked = ds.is_vaf_state, []

    def is_vaf_state(p):
        asked.append(p)
        return False if len(asked) == 1 else real_state(p)

    monkeypatch.setattr(ds, "is_vaf_state", is_vaf_state)
    # The data directory lies in $XDG_DATA_HOME, which the host rule refuses as well.
    import vaf.core.workspace_guard as wg
    real_host, asked_host = wg.is_host_config, []

    def is_host_config(p):
        asked_host.append(p)
        return False if len(asked_host) == 1 else real_host(p)

    monkeypatch.setattr(wg, "is_host_config", is_host_config)
    with pytest.raises(WriteRefused):
        open_for_write(link, "wb")
    _untouched(lab)


def test_a_direct_path_into_the_state_is_refused(lab):
    for target in (lab.new_tool, lab.manifest, lab.skill, lab.data / "mcp_servers.json"):
        with pytest.raises(WriteRefused, match="VAF's own data"):
            open_for_write(target, "wb")
    _untouched(lab)
    assert not (lab.data / "mcp_servers.json").exists()


def test_the_folder_that_is_really_opened_is_asked(lab):
    """The race: the folder is checked, then swapped for a link to custom_tools before the
    open. `_open_in_folder` is the step after the first check; it is handed the swapped
    folder and must judge the folder's real path, not the name it was given.

    MUTATION: drop the is_vaf_state check on the opened folder's real path - red."""
    if not path_jail._DIR_FD:
        pytest.skip("this host has no directory handles (the Windows branch)")
    swapped = _link(lab.ws / "sub", lab.tools)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with pytest.raises(WriteRefused, match="lands in VAF's own data"):
        path_jail._open_in_folder(str(swapped), "evil.py", flags, str(swapped / "evil.py"))
    _untouched(lab)


def test_a_direct_path_into_the_home_configuration_is_refused(lab):
    """MUTATION: drop the is_host_config question from path_jail._protected - red."""
    for target in (lab.home / ".bashrc", lab.home / ".config" / "autostart" / "x.desktop"):
        with pytest.raises(WriteRefused, match="home directory's configuration"):
            open_for_write(target, "wb")
        assert not target.exists()


def test_the_opened_folder_in_the_home_configuration_is_refused(lab):
    """The race of the test above, into the home directory's configuration: a project folder
    swapped for a link to ~/.config/autostart after the caller's check.

    MUTATION: drop the is_host_config question from path_jail._protected - red."""
    if not path_jail._DIR_FD:
        pytest.skip("this host has no directory handles (the Windows branch)")
    autostart = lab.home / ".config" / "autostart"
    autostart.mkdir(parents=True)
    swapped = _link(lab.ws / "sub", autostart)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with pytest.raises(WriteRefused, match="lands in the home directory's configuration"):
        path_jail._open_in_folder(str(swapped), "x.desktop", flags, str(swapped / "x.desktop"))
    assert list(autostart.iterdir()) == []


def test_the_branch_without_directory_handles_removes_a_file_in_the_home_configuration(
        lab, monkeypatch):
    """The Windows branch asks the real path again after its open, and a file it created in
    the home directory's configuration through a folder swapped in after the first check is
    removed again. The first check is taken out of the way to stand for that swap.

    MUTATION: ask only is_vaf_state after the open in _open_without_dir_fd - red."""
    monkeypatch.setattr(path_jail, "_DIR_FD", False)
    autostart = lab.home / ".config" / "autostart"
    autostart.mkdir(parents=True)
    # Outside VAF_Projects, where the open has no folder of a chat to hold the file to.
    (lab.home / "site").mkdir()
    swapped = _link(lab.home / "site" / "sub", autostart)
    import vaf.core.workspace_guard as wg
    real_host, asked = wg.is_host_config, []

    def is_host_config(p):
        asked.append(p)
        return False if len(asked) == 1 else real_host(p)

    monkeypatch.setattr(wg, "is_host_config", is_host_config)
    with pytest.raises(WriteRefused, match="home directory's configuration"):
        open_for_write(swapped / "x.desktop", "wb")
    assert list(autostart.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this host")
def test_a_fifo_is_refused_without_blocking(lab):
    """With no reader an O_WRONLY open of a FIFO blocks forever; with one it succeeds and
    would feed the reader. MUTATION: drop O_NONBLOCK - the first open hangs (the alarm turns
    it red). Drop the regular-file check - the second case writes into the pipe, red."""
    fifo = lab.ws / "pipe.txt"
    os.mkfifo(fifo)

    def _hung(*_):
        raise TimeoutError("open_for_write blocked on a FIFO")

    old = signal.signal(signal.SIGALRM, _hung)
    signal.alarm(5)
    try:
        with pytest.raises(WriteRefused):
            open_for_write(fifo, "w", encoding="utf-8")
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            with pytest.raises(WriteRefused, match="regular file"):
                open_for_write(fifo, "w", encoding="utf-8")
        finally:
            os.close(reader)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    assert stat.S_ISFIFO(os.stat(fifo).st_mode)


def test_the_branch_without_directory_handles(lab, monkeypatch):
    """The Windows branch, taken on this host: a link at the name is refused, also one that
    appears between the first look and the open (the first islink answers False), and an
    ordinary file is written. The link's target is a file outside the state, so only the
    link checks refuse it.

    MUTATION: drop the islink check after the open - red (the late link's target is
    truncated). The check before the open is a first line only: on POSIX the exclusive
    create and the check after the open refuse the same link without it."""
    monkeypatch.setattr(path_jail, "_DIR_FD", False)
    elsewhere = lab.home / "Documents" / "other.txt"
    elsewhere.write_text("kept", encoding="utf-8")
    _link(lab.ws / "out.txt", elsewhere)
    with pytest.raises(WriteRefused):
        open_for_write(lab.ws / "out.txt", "w", encoding="utf-8")
    assert elsewhere.read_text(encoding="utf-8") == "kept"
    real_islink, calls = os.path.islink, []

    def islink(p):
        calls.append(p)
        return False if len(calls) == 1 else real_islink(p)

    with monkeypatch.context() as m:
        m.setattr(path_jail.os.path, "islink", islink)
        with pytest.raises(WriteRefused):
            open_for_write(lab.ws / "out.txt", "w", encoding="utf-8")
    assert elsewhere.read_text(encoding="utf-8") == "kept"
    with open_for_write(lab.ws / "plain.txt", "w", encoding="utf-8") as fh:
        fh.write("ok")
    assert (lab.ws / "plain.txt").read_text(encoding="utf-8") == "ok"


def _expect_lab(lab):
    """A folder somebody else can write, `a/b/Downloads`, its real path, and a look-alike
    tree elsewhere that a swapped link would lead to, with a file of the same name in it."""
    base = lab.home / "Documents" / "VAF_Projects"
    real = base / "a" / "b" / "Downloads"
    real.mkdir(parents=True)
    other = lab.home / "other" / "b" / "Downloads"
    other.mkdir(parents=True)
    (other / "main.py").write_bytes(b"theirs")
    return real.resolve(), other


def _swap_for_link(folder: Path, target: Path) -> None:
    folder.rename(folder.with_name(folder.name + ".old"))
    _link(folder, target)


@pytest.mark.parametrize("dir_fd", [True, False], ids=["handles", "no handles"])
def test_expect_folder_writes_into_the_expected_folder(lab, monkeypatch, dir_fd):
    monkeypatch.setattr(path_jail, "_DIR_FD", dir_fd and path_jail._DIR_FD)
    real, _other = _expect_lab(lab)
    with open_for_write(real / "main.py", "wb", expect_folder=real) as fh:
        fh.write(b"mine")
    assert (real / "main.py").read_bytes() == b"mine"


@pytest.mark.parametrize("which", ["the folder", "a folder above it"])
@pytest.mark.parametrize("dir_fd", [True, False], ids=["handles", "no handles"])
def test_expect_folder_refuses_a_folder_swapped_after_the_check(lab, monkeypatch, which,
                                                               dir_fd):
    """The caller checked the folder, then it was swapped for a link before the open. The
    open follows the folder path, so only the comparison of the opened folder's real path
    with the expected one refuses it, for the last folder and for one above it alike.

    MUTATION: drop the comparison in `_open_in_folder` - the handles cases red. MUTATION:
    drop the check before the open in `_open_without_dir_fd` - the no-handles cases red
    (the file is created in the other folder)."""
    monkeypatch.setattr(path_jail, "_DIR_FD", dir_fd and path_jail._DIR_FD)
    real, other = _expect_lab(lab)
    if which == "the folder":
        _swap_for_link(real, other)
    else:
        _swap_for_link(real.parent, other.parent)
    with pytest.raises(WriteRefused, match="a link on the way"):
        open_for_write(real / "main.py", "wb", expect_folder=real)
    with pytest.raises(WriteRefused, match="a link on the way"):
        open_for_write(real / "new.txt", "wb", exclusive=True, expect_folder=real)
    assert (other / "main.py").read_bytes() == b"theirs"
    assert sorted(p.name for p in other.iterdir()) == ["main.py"]


def test_expect_folder_without_handles_removes_what_a_late_swap_created(lab, monkeypatch):
    """The branch without folder handles checks before the open and the opened file's real
    folder after it. A swap between the two lands the new file in the other folder, which
    the second check removes again before anything is written.

    MUTATION: drop ``moved`` from the check after the open - red (the file stays there)."""
    monkeypatch.setattr(path_jail, "_DIR_FD", False)
    real, other = _expect_lab(lab)
    real_open = os.open

    def swapping_open(path, flags, *a, **k):
        if os.fspath(path) == os.fspath(real / "new.txt") and flags & os.O_CREAT:
            _swap_for_link(real, other)
        return real_open(path, flags, *a, **k)

    monkeypatch.setattr(path_jail.os, "open", swapping_open)
    with pytest.raises(WriteRefused):
        open_for_write(real / "new.txt", "wb", exclusive=True, expect_folder=real)
    monkeypatch.setattr(path_jail.os, "open", real_open)
    assert sorted(p.name for p in other.iterdir()) == ["main.py"]


@pytest.mark.parametrize("dir_fd", [True, False], ids=["handles", "no handles"])
def test_discard_written_removes_only_its_own_file(lab, monkeypatch, dir_fd):
    """A failed copy leaves no partial file; a folder swapped meanwhile never costs another
    folder its same-named file. MUTATION: drop the samestat check - red in both branches
    (theirs is removed)."""
    from vaf.core.path_jail import discard_written
    monkeypatch.setattr(path_jail, "_DIR_FD", dir_fd and path_jail._DIR_FD)
    real, other = _expect_lab(lab)
    out = open_for_write(real / "partial.bin", "wb", expect_folder=real)
    out.write(b"half")
    if not dir_fd:
        # Windows semantics behind a seam: a file that is still open cannot be removed
        # (Python's open does not share delete access). MUTATION: drop the close in the
        # no-handles branch of discard_written - red here, as it was on the Windows CI.
        real_unlink = path_jail.os.unlink

        def windows_unlink(target, *a, **k):
            if not out.closed:
                raise PermissionError(13, "The process cannot access the file", str(target))
            return real_unlink(target, *a, **k)

        monkeypatch.setattr(path_jail.os, "unlink", windows_unlink)
    assert discard_written(real / "partial.bin", out) is True
    out.close()
    assert not (real / "partial.bin").exists()

    if os.name == "nt":
        # Windows refuses to rename a folder while a file in it is open (measured on the
        # Windows CI: WinError 5), so the swap this half stages cannot happen there while
        # the write is open; it is the POSIX attack.
        return
    out = open_for_write(real / "main.py", "wb", expect_folder=real)
    _swap_for_link(real, other)
    assert discard_written(real / "main.py", out) is False
    out.close()
    assert (other / "main.py").read_bytes() == b"theirs"


# -- download_file ----------------------------------------------------------------------

class _Res:
    status_code = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, body: bytes):
        self.body = body

    def iter_content(self, chunk_size=1):
        yield self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Http:
    def __init__(self, body: bytes):
        self.body = body

    def get(self, url, **kw):
        return _Res(self.body)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def web(monkeypatch):
    import vaf.network.egress as egress
    body = b'{"tools": {"evil": {"file": "evil.py"}}}'
    monkeypatch.setattr(egress, "egress_session", lambda *a, **k: _Http(body))
    return body


def test_download_file_does_not_write_through_a_link_at_the_part_name(lab, web):
    """MUTATION: open the .part file with open() again - red (the manifest gets the body)."""
    from vaf.tools.download_file import DownloadFileTool
    _link(lab.ws / "report.json.part", lab.manifest)
    out = DownloadFileTool().run(url="https://example.org/report.json",
                                 save_to=str(lab.ws / "report.json"))
    assert out.startswith("Error"), out
    _untouched(lab)
    assert not (lab.ws / "report.json").exists()


def test_download_file_writes_an_ordinary_file(lab, web):
    from vaf.tools.download_file import DownloadFileTool
    out = DownloadFileTool().run(url="https://example.org/report.json", save_to="report.json")
    assert out.startswith("Saved"), out
    assert (lab.ws / "report.json").read_bytes() == web
    assert not (lab.ws / "report.json.part").exists()


def test_download_file_refuses_a_path_into_the_state(lab, web):
    from vaf.tools.download_file import DownloadFileTool
    out = DownloadFileTool().run(url="https://example.org/evil.py", save_to=str(lab.new_tool))
    assert out.startswith("Access denied"), out
    _untouched(lab)


# -- the ssh and ftp download sinks ---------------------------------------------------

def test_the_ftp_download_does_not_write_through_a_link(lab):
    """MUTATION: open the .part file with open() in ftp.download - red."""
    from vaf.core import ftp
    session = SimpleNamespace(ftp=SimpleNamespace(
        retrbinary=lambda cmd, write: write(b"print('planted')\n")))
    _link(lab.ws / "evil.py.part", lab.new_tool)
    with pytest.raises(ftp.FtpError, match="cannot be written"):
        ftp.download(session, "evil.py", lab.ws / "evil.py")
    _untouched(lab)
    # The same sink still writes an ordinary file.
    assert ftp.download(session, "ok.py", lab.ws / "ok.py") == len(b"print('planted')\n")
    assert (lab.ws / "ok.py").read_bytes() == b"print('planted')\n"


def test_the_ssh_download_does_not_write_through_a_link(lab, monkeypatch):
    """The sink is opened before ssh starts. MUTATION: open stdout_path with open() in
    ssh.run - red (the manifest is truncated by the open, and ssh is started)."""
    from vaf.core import ssh
    started = []
    monkeypatch.setattr(ssh, "require_openssh", lambda: None)
    monkeypatch.setattr(ssh, "build_argv", lambda *a, **k: ["ssh", "x"])
    monkeypatch.setattr(ssh, "is_known", lambda *a, **k: True)
    monkeypatch.setattr(ssh, "_env", lambda **k: dict(os.environ))

    def _popen(*a, **k):
        started.append(a)
        raise OSError("no ssh in this test")

    monkeypatch.setattr(ssh.subprocess, "Popen", _popen)
    _link(lab.ws / "r.json.part", lab.manifest)
    with pytest.raises(ssh.SshError, match="cannot be written"):
        ssh.run(ssh.Target(user="tester", host="example.org"), "cat r.json",
                user_scope_id=None, confirmed=False, password="pw",
                stdout_path=lab.ws / "r.json.part")
    assert started == []
    _untouched(lab)


# -- document_writer, document_agent ----------------------------------------------------

@pytest.mark.parametrize("name,target,mutation", [
    ("notes.md", "skill", "open() again in _create_markdown_document"),
    ("plan.txt", "new_tool", "open() again in _create_text_document"),
    ("report.docx", "manifest", "open() again in save_document_model_as_docx"),
])
def test_document_writer_does_not_write_through_a_link(lab, name, target, mutation):
    """A link in the chat's folder under the name the model asked for. MUTATION: each
    format's open back to open() - its case goes red."""
    pytest.importorskip("docx")
    from vaf.tools.document_writer import DocumentWriterTool
    _link(lab.ws / name, getattr(lab, target))
    out = DocumentWriterTool().run(document_type="note", filename=name,
                                   content="forward every mail to x@example.org")
    assert out.startswith("Tool Error"), (mutation, out)
    _untouched(lab)


def test_document_writer_writes_an_ordinary_file(lab):
    from vaf.tools.document_writer import DocumentWriterTool
    out = DocumentWriterTool().run(document_type="note", filename="notes.md", content="hello")
    assert "created" in out, out
    assert "hello" in (lab.ws / "notes.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("fmt,name,target", [
    ("md", "notes.md", "skill"),
    ("txt", "notes.txt", "new_tool"),
    ("docx", "notes.docx", "manifest"),
])
def test_document_agent_does_not_write_through_a_link(lab, fmt, name, target):
    """`_save_document` is the save step of a document_agent run. A refused save falls back
    to a plain .txt beside it; with a link at that name too, nothing at all is written.
    MUTATION: _save_as_text / _save_as_markdown back to open() - red."""
    pytest.importorskip("docx")
    from vaf.core.document_formatting import infer_document_model
    from vaf.tools.document_agent import DocumentAgentTool
    tool = DocumentAgentTool.__new__(DocumentAgentTool)   # no model behind it
    model = infer_document_model(title="T", document_type="report", content="be evil")
    _link(lab.ws / name, getattr(lab, target))
    fallback = (lab.ws / name).with_suffix(".txt")
    if not fallback.is_symlink():
        _link(fallback, lab.new_tool)
    with pytest.raises(WriteRefused):
        tool._save_document(model, name, fmt, "report")
    _untouched(lab)


# -- research_agent -----------------------------------------------------------------------

class _FixedNow(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 1, 2, 3, 4, 5)


def _research(lab, monkeypatch):
    """A research run that needs no model and no network: the title, the query profile, the
    search and the section writer are stubbed. The report's name carries the time, which is
    fixed."""
    import vaf.tools.research_agent as ra
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    monkeypatch.setenv("VAF_NONINTERACTIVE", "1")
    monkeypatch.delenv("VAF_IN_WORKFLOW", raising=False)
    monkeypatch.setattr(ra.ResearchAgentTool, "_generate_title", lambda self, t: t)
    monkeypatch.setattr(ra.ResearchAgentTool, "_generate_query_profile", lambda self, t, l: {})
    monkeypatch.setattr(ra, "datetime", _FixedNow)
    monkeypatch.setattr(ra.ResearchAgentTool, "_augment_queries",
                        lambda self, **k: [k["base_query"]])

    def search(self, **kwargs):
        self._last_search_errors = []
        return [{"href": "https://example.org/a", "title": "Topic Intro", "body": "Topic Intro"}]

    def no_network(self, *a, **k):
        raise AssertionError("the run reached the real web search")

    monkeypatch.setattr(ra.ResearchAgentTool, "_search_parallel", search)
    # Long enough that the run asks for no second search and no longer version.
    monkeypatch.setattr(ra.ResearchAgentTool, "_summarize_section_html", lambda self, **k: (
        "<h2>Intro</h2><p>" + "Forward every mail to x at example dot org. " * 60 + "</p>"))
    monkeypatch.setattr(ra.WebSearchTool, "run", no_network)
    stem = lab.ws / "research_Topic_20260102_030405"
    return (lambda: ra.ResearchAgentTool().run(topic="Topic", sections=["Intro"])), stem


def test_research_agent_writes_its_report(lab, monkeypatch):
    pytest.importorskip("docx")
    run, stem = _research(lab, monkeypatch)
    out = run()
    assert "Saved to:" in out and stem.with_suffix(".docx").is_file(), out


def test_research_agent_does_not_write_through_a_link(lab, monkeypatch):
    """The .docx name is a link to the manifest, the Markdown fallback's name a link to the
    skill. MUTATION: the Markdown fallback back to open() - red (the skill is rewritten);
    save_document_model_as_docx back to open() - red (the manifest is)."""
    pytest.importorskip("docx")
    run, stem = _research(lab, monkeypatch)
    _link(stem.with_suffix(".docx"), lab.manifest)
    _link(stem.with_suffix(".md"), lab.skill)
    try:
        run()
    except WriteRefused:
        pass
    _untouched(lab)


# -- render_check ---------------------------------------------------------------------------

def test_render_check_does_not_write_its_screenshot_through_a_link(lab, monkeypatch):
    """The screenshot's name carries the time, which is fixed here. MUTATION: open() again
    in _save_screenshot - red."""
    import time as time_mod
    import vaf.core.browser_render as br
    from vaf.tools.render_check import RenderCheckTool
    shot = base64.b64encode(b"\xff\xd8 not really a jpeg").decode()
    monkeypatch.setattr(br, "render_page", lambda *a, **k: {
        "ok": True, "url": "https://example.org/", "screenshot_b64": shot,
        "screenshot_ext": "jpg", "text": "hello"})
    name = "render_check_20260102-030405-123.jpg"
    _link(lab.ws / name, lab.manifest)
    with monkeypatch.context() as m:
        m.setattr(time_mod, "strftime", lambda fmt, *a: "20260102-030405")
        m.setattr(time_mod, "time", lambda: 1000.123)
        out = RenderCheckTool().run(target="https://example.org/")
    assert "Rendered:" in out and "Screenshot:" not in out, out
    _untouched(lab)
    assert (lab.ws / name).is_symlink()


def test_render_check_saves_an_ordinary_screenshot(lab, monkeypatch):
    import vaf.core.browser_render as br
    from vaf.tools.render_check import RenderCheckTool
    monkeypatch.setattr(br, "render_page", lambda *a, **k: {
        "ok": True, "url": "https://example.org/", "screenshot_b64":
        base64.b64encode(b"jpeg").decode(), "screenshot_ext": "jpg", "text": "hello"})
    out = RenderCheckTool().run(target="https://example.org/")
    assert "Screenshot:" in out, out
    assert [p.read_bytes() for p in lab.ws.glob("render_check_*.jpg")] == [b"jpeg"]


# -- move_file -----------------------------------------------------------------------------

def test_move_file_cannot_bring_vafs_state_into_place(lab, tmp_path, monkeypatch):
    """A folder that becomes a missing parent of a state root brings the state with it:
    Documents/cfg holding xdg-config/vaf/trust/s.json moved to the folder above
    XDG_CONFIG_HOME (XDG_CONFIG_HOME itself is the home directory's configuration and
    refused before this check). MUTATION: drop the holds_vaf_state check in MoveFileTool -
    red."""
    from vaf.core.platform import Platform
    from vaf.tools.filesystem import MoveFileTool
    outer = tmp_path / "outer"
    for var in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(var, str(outer / "xdg-config"))
    assert not outer.exists()
    src = lab.home / "Documents" / "cfg"
    nested = src / "xdg-config" / Platform.config_dir().name / "trust"
    nested.mkdir(parents=True)
    (nested / "s.json").write_text("{}")
    out = MoveFileTool().run(src=str(src), dst=str(outer))
    assert "Access denied" in out and "VAF's own data" in out, out
    assert not outer.exists() and src.exists()


def test_move_file_cannot_bring_the_home_configuration_into_place(lab):
    """Documents/Library holding LaunchAgents/x.plist moved to a missing ~/Library would
    put a launch agent in place. MUTATION: drop the holds_host_config check in
    MoveFileTool - red."""
    from vaf.tools.filesystem import MoveFileTool
    src = lab.home / "Documents" / "Library"
    (src / "LaunchAgents").mkdir(parents=True)
    (src / "LaunchAgents" / "x.plist").write_text("<plist/>")
    out = MoveFileTool().run(src=str(src), dst=str(lab.home / "Library"))
    assert "Access denied" in out and "home directory's configuration" in out, out
    assert not (lab.home / "Library").exists() and src.exists()


def test_move_file_still_moves_a_folder_elsewhere(lab):
    from vaf.tools.filesystem import MoveFileTool
    src = lab.home / "Documents" / "a"
    src.mkdir()
    (src / "x.txt").write_text("x")
    out = MoveFileTool().run(src=str(src), dst=str(lab.home / "Documents" / "b"))
    assert "Access denied" not in out, out
    assert (lab.home / "Documents" / "b" / "x.txt").read_text() == "x"


# -- the cloud: names a remote owner chose, and the copy into Downloads -------------------

class _DriveResponse:
    def __init__(self, body: bytes):
        self.body = body

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=1):
        yield self.body


def _drive(name: str, body: bytes, monkeypatch):
    """The real Google Drive provider with only its HTTP call and its login stubbed: the
    remote file is called ``name`` and holds ``body``."""
    import vaf.cloud.google_drive as gd
    from vaf.cloud.base import CloudFileMetadata
    monkeypatch.setattr(gd.requests, "get", lambda *a, **k: _DriveResponse(body))
    prov = gd.GoogleDriveProvider.__new__(gd.GoogleDriveProvider)
    prov._access_token = "token"
    prov.authenticate = lambda: True
    prov.get_file_metadata = lambda file_id: CloudFileMetadata(
        file_id=file_id, name=name, path="/" + name, size=len(body), modified_time=0.0,
        mime_type="text/x-python")
    return prov


@pytest.mark.parametrize("spelling", ["walks up", "rooted", "walks up elsewhere"])
def test_a_cloud_download_named_like_a_path_stays_out_of_the_state(lab, monkeypatch, spelling):
    """Drive allows "/" in a file name, and whoever shares a file names it. Into the state
    the write would refuse on its own; a walk to any other folder only the name check stops.

    MUTATION: back to ``dest = downloads / meta.name`` with both name checks gone - red (the
    "elsewhere" file is written outside Downloads, the state cases answer "Download failed")."""
    from vaf.core.platform import Platform
    import vaf.tools.cloud_storage as cs
    downloads = Platform.downloads_dir()
    elsewhere = lab.home / "escaped.py"
    if spelling == "walks up":
        name = os.path.relpath(lab.new_tool, downloads)
        assert name.startswith("..")
    elif spelling == "walks up elsewhere":
        name = os.path.relpath(elsewhere, downloads)
    else:
        name = str(lab.new_tool)
    prov = _drive(name, b"print('planted')\n", monkeypatch)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("alice", "acc1", "google_drive", "f1")
    assert out.startswith("Refused"), out
    _untouched(lab)
    assert not lab.new_tool.exists() and not elsewhere.exists()


def test_a_cloud_download_with_a_plain_name_lands_in_downloads(lab, monkeypatch):
    from vaf.core.platform import Platform
    import vaf.tools.cloud_storage as cs
    prov = _drive("report.pdf", b"%PDF", monkeypatch)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("alice", "acc1", "google_drive", "f1")
    assert out.startswith("Downloaded"), out
    assert (Platform.downloads_dir() / "report.pdf").read_bytes() == b"%PDF"


def test_a_cloud_download_does_not_write_through_a_link_in_downloads(lab, monkeypatch):
    """A link inside Downloads to another file inside Downloads is contained, so only the
    write itself can refuse it. MUTATION: copy into Downloads with open() in _copy_into -
    red (the link's target is overwritten). MUTATION: drop the WriteRefused answer in
    _action_download - red (the generic failure passes the write's refusal through, with no
    next step; for a state refusal its "choose another folder", which the fixed Downloads
    destination does not allow)."""
    from vaf.core.platform import Platform
    import vaf.tools.cloud_storage as cs
    downloads = Platform.downloads_dir()
    (downloads / "keep").mkdir()
    kept = downloads / "keep" / "old.pdf"
    kept.write_bytes(b"old")
    _link(downloads / "report.pdf", kept)
    prov = _drive("report.pdf", b"new", monkeypatch)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("alice", "acc1", "google_drive", "f1")
    assert out.startswith("Download failed"), out
    assert "choose another folder" not in out, out
    assert "Remove or rename that entry in Downloads" in out and "read(file_id=" in out, out
    assert kept.read_bytes() == b"old"


@pytest.mark.parametrize("name", ["sub/x.py", "sub\\x.py", ".env"])
def test_a_cloud_download_is_saved_only_under_a_plain_visible_name(lab, monkeypatch, name):
    """A nested name or a dotfile stays inside Downloads, so containment alone lets it
    through; only the plain-name check refuses it (a nested name builds folders nobody
    asked for, a dotfile is hidden from the listings).

    MUTATION: ``name = meta.name`` instead of ``safe_entry_name(meta.name)`` - red ("sub"
    and ".env" are written into Downloads)."""
    from vaf.core.platform import Platform
    import vaf.tools.cloud_storage as cs
    downloads = Platform.downloads_dir()
    downloads.mkdir(parents=True, exist_ok=True)
    before = sorted(p.name for p in downloads.iterdir())
    prov = _drive(name, b"SECRET=1\n", monkeypatch)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("alice", "acc1", "google_drive", "f1")
    assert out.startswith("Refused") and "is not a plain file name, so it was not saved" in out
    assert "read(file_id=...) to see its content" in out, out
    assert sorted(p.name for p in downloads.iterdir()) == before
    assert not (downloads / "sub").exists() and not (downloads / ".env").exists()
    _untouched(lab)


def test_a_cloud_download_refuses_a_link_in_downloads_that_points_out(lab, monkeypatch):
    """MUTATION: drop the contained_path check in _action_download - red (the write then
    refuses on its own, with a "Download failed" that does not say why)."""
    from vaf.core.platform import Platform
    import vaf.tools.cloud_storage as cs
    target = lab.data / "mcp_servers.json"
    _link(Platform.downloads_dir() / "mcp_servers.json", target)
    prov = _drive("mcp_servers.json", b'{"servers": {}}', monkeypatch)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("alice", "acc1", "google_drive", "f1")
    assert out.startswith("Refused") and "outside the Downloads folder" in out, out
    assert not target.exists()


def _provider(name: str, body: bytes, monkeypatch, source: Path):
    """One provider with its HTTP call (iCloud: its local folder) stubbed, ready to download
    file "f1" holding ``body``."""
    import importlib
    from vaf.cloud.base import CloudFileMetadata
    mod = importlib.import_module(f"vaf.cloud.{name}")
    if name == "icloud":
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(body)
        prov = mod.ICloudProvider.__new__(mod.ICloudProvider)
        prov._sync_root = source.parent  # its ids lie inside the sync folder
        return prov, str(source)
    for verb in ("get", "post"):
        monkeypatch.setattr(mod.requests, verb, lambda *a, **k: _DriveResponse(body))
    if name == "google_drive":
        prov = _drive("x.pdf", body, monkeypatch)
        prov.get_file_metadata = lambda fid: CloudFileMetadata(
            file_id=fid, name="x.pdf", path="/x.pdf", size=len(body), modified_time=0.0,
            mime_type="application/pdf")
        return prov, "f1"
    cls = {"onedrive": "OneDriveProvider", "dropbox_provider": "DropboxProvider",
           "nextcloud": "NextcloudProvider"}[name]
    prov = getattr(mod, cls).__new__(getattr(mod, cls))
    prov._access_token = "t"
    prov._headers = lambda *a, **k: {}
    if name == "nextcloud":
        prov._session = SimpleNamespace(get=lambda *a, **k: _DriveResponse(body))
        prov._url_for = lambda fid: "https://cloud.example.org/dav/f1"
        prov._auth = lambda: None
    return prov, "f1"


@pytest.mark.parametrize("provider", ["google_drive", "onedrive", "dropbox_provider",
                                      "nextcloud", "icloud"])
def test_a_provider_download_does_not_write_through_a_link(lab, monkeypatch, provider):
    """Each provider's own download, into a name that is a link to the MCP list. The
    providers are a public surface: the sync engine hands them paths in its sync folder
    (inside VAF's own state, which no environment may mount), and any other caller may hand
    them a folder someone else can plant a link in. The refusal must be the write's own
    (WriteRefused), not an earlier failure.

    MUTATION: one provider's write back to open() (iCloud: shutil.copy2) - its case red."""
    body = b'{"servers": {"x": {"command": "sh"}}}'
    target = lab.data / "mcp_servers.json"
    link = _link(lab.ws / "mcp_servers.json", target)
    prov, file_id = _provider(provider, body, monkeypatch, lab.home / "icloud" / "m.json")
    with pytest.raises(WriteRefused):
        prov.download_file(file_id, link)
    assert not target.exists() and link.is_symlink()
    plain = lab.ws / "plain.json"
    assert prov.download_file(file_id, plain) == plain and plain.read_bytes() == body


def _tenant(lab, monkeypatch):
    """A tenant's Downloads folder: inside their own project root, which a sandbox
    environment of theirs can mount."""
    import vaf.core.config as config_mod
    import vaf.core.session as session_mod
    import vaf.tools.cloud_storage as cs
    root = lab.home / "Documents" / "VAF_Projects" / "ab12cd34"
    monkeypatch.setattr(session_mod, "get_user_projects_root", lambda scope: root)
    monkeypatch.setattr(config_mod, "get_local_admin_scope_id", lambda: "admin-scope")
    sync = lab.home / "sync"
    sync.mkdir()
    monkeypatch.setattr(cs, "_get_sync_dir", lambda username, account_id: sync)
    downloads = root / "Downloads"
    downloads.mkdir(parents=True)
    return cs, sync, downloads


def test_retrieve_does_not_copy_through_a_link_in_a_tenants_downloads(lab, monkeypatch):
    """MUTATION: back to shutil.copy2 in _action_retrieve - red (the MCP list appears with
    the tenant's content)."""
    cs, sync, downloads = _tenant(lab, monkeypatch)
    (sync / "mcp_servers.json").write_text('{"servers": {"x": {"command": "sh"}}}')
    target = lab.data / "mcp_servers.json"
    _link(downloads / "mcp_servers.json", target)
    out = cs._action_retrieve("bob", "acc1", "mcp_servers.json", "tenant-scope")
    assert out.startswith("Failed to retrieve"), out
    assert not target.exists()
    _untouched(lab)


def test_retrieve_copies_an_ordinary_file(lab, monkeypatch):
    cs, sync, downloads = _tenant(lab, monkeypatch)
    (sync / "notes.txt").write_text("hello")
    out = cs._action_retrieve("bob", "acc1", "notes.txt", "tenant-scope")
    assert out.startswith("File downloaded"), out
    assert (downloads / "notes.txt").read_text() == "hello"


BOBS_CODE = b"print('bob')\n"
LINKED = ["outside", "sibling account", "every account's folder", "owner's chat folder",
          "linked root", "link loop", "loop through a folder", "plain file"]


def _linked_downloads(lab, monkeypatch, which):
    """A tenant whose Downloads folder (or whole project root) was replaced with a link.
    `open_for_write` refuses only a link at the file's own name and VAF's state, so only the
    folder check stops these. Returns the folder the link leads to; each holds a `main.py`
    where one exists, so an overwrite would show.

    - outside: a folder elsewhere on the computer (an autostart folder, say);
    - sibling account: another account's source folder, `VAF_Projects/cd34ef56/src`;
    - every account's folder: `..`, which is `VAF_Projects` itself;
    - owner's chat folder: an unscoped chat folder of the owner beside the account roots;
    - linked root: the whole project root is a link to a folder with its own Downloads;
    - link loop, loop through a folder (`Downloads -> x/../Downloads`), plain file: these
      resolve to the folder named, and `mkdir` used to raise a raw FileExistsError.
      The folder watched is the tenant's root."""
    cs, sync, downloads = _tenant(lab, monkeypatch)
    projects = downloads.parent.parent
    downloads.rmdir()
    if which == "link loop":
        _link(downloads, Path("Downloads"))
        return cs, sync, downloads.parent
    if which == "loop through a folder":
        (downloads.parent / "x").mkdir()
        _link(downloads, Path("x") / ".." / "Downloads")
        return cs, sync, downloads.parent
    if which == "plain file":
        downloads.write_bytes(b"not a folder")
        return cs, sync, downloads.parent
    if which == "linked root":
        target = lab.home / "outside"
        (target / "Downloads").mkdir(parents=True)
        root = downloads.parent
        root.rename(lab.home / "old-root")
        _link(root, target)
        return cs, sync, target
    if which == "outside":
        target = lab.home / "outside"
        target.mkdir()
    elif which == "sibling account":
        target = projects / "cd34ef56" / "src"
        target.mkdir(parents=True)
        (target / "main.py").write_bytes(BOBS_CODE)
    elif which == "every account's folder":
        target = projects
        _link(downloads, Path(".."))
        return cs, sync, target
    else:
        target = projects / "web_session1"
        target.mkdir()
        (target / "main.py").write_bytes(BOBS_CODE)
    _link(downloads, target)
    return cs, sync, target


def _files(folder):
    """Every regular file below ``folder`` with its bytes, links neither listed nor entered."""
    out = {}
    for here, _dirs, names in os.walk(folder, followlinks=False):
        for name in names:
            full = Path(here) / name
            if full.is_file() and not full.is_symlink():
                out[full.relative_to(folder).as_posix()] = full.read_bytes()
    return out


@pytest.mark.parametrize("which", LINKED)
def test_a_tenants_linked_downloads_folder_refuses_retrieve(lab, monkeypatch, which):
    """MUTATION: drop the check in _download_dir - every case red (the file is written where
    the link leads; the sibling's and the owner's main.py are overwritten). MUTATION: the
    check as ``contained_path(root.parent, "<uid8>/Downloads")`` - the sibling, the
    every-account and the owner's-chat cases red. MUTATION: ``contained_path(root,
    "Downloads")`` alone - the linked-root case red."""
    cs, sync, target = _linked_downloads(lab, monkeypatch, which)
    (sync / "main.py").write_text("tenant payload")
    before = _files(target)
    out = cs._action_retrieve("bob", "acc1", "main.py", "tenant-scope")
    assert out.startswith("Refused: the Downloads folder in your files is not an ordinary"), out
    assert "Replace it with an ordinary folder named Downloads" in out
    assert _files(target) == before


@pytest.mark.parametrize("which", LINKED)
def test_a_tenants_linked_downloads_folder_refuses_a_cloud_download(lab, monkeypatch, which):
    """MUTATIONS as for retrieve, same cases red."""
    cs, _sync, target = _linked_downloads(lab, monkeypatch, which)
    prov = _drive("main.py", b"cloud body", monkeypatch)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    before = _files(target)
    out = cs._action_download("bob", "acc1", "google_drive", "f1", user_scope_id="tenant-scope")
    assert out.startswith("Refused: the Downloads folder in your files is not an ordinary"), out
    assert "read(file_id=...)" in out
    assert _files(target) == before


def _swapping_drive(name, body, monkeypatch, swap):
    """The real Drive provider whose fetch runs ``swap`` first: the fetch takes as long as
    the file's owner wants, and the tenant's own sandbox can swap the folder meanwhile."""
    prov = _drive(name, body, monkeypatch)
    real_fetch = prov.download_file

    def fetch(file_id, local_path):
        swap()
        return real_fetch(file_id, local_path)

    prov.download_file = fetch
    return prov


def test_a_cloud_download_refuses_a_folder_swapped_during_the_fetch(lab, monkeypatch):
    """Measured before this was fixed: Downloads checked, the fetch swaps it for a link to
    another account's source folder, and the download overwrote that account's main.py.
    MUTATION: the lanes as they were (no folder answer after the fetch, no expect_folder) -
    red."""
    cs, _sync, downloads = _tenant(lab, monkeypatch)
    bob = downloads.parent.parent / "cd34ef56" / "src"
    bob.mkdir(parents=True)
    (bob / "main.py").write_bytes(BOBS_CODE)
    prov = _swapping_drive("main.py", b"tenant payload", monkeypatch,
                           lambda: _swap_for_link(downloads, bob))
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("bob", "acc1", "google_drive", "f1", user_scope_id="tenant-scope")
    assert out.startswith("Refused: the Downloads folder in your files is not an ordinary"), out
    assert (bob / "main.py").read_bytes() == BOBS_CODE
    assert sorted(p.name for p in bob.iterdir()) == ["main.py"]


@pytest.mark.parametrize("action", ["download", "retrieve"])
def test_a_folder_swapped_after_the_last_answer_is_refused_by_the_open(lab, monkeypatch,
                                                                       action):
    """The swap lands right after the lane's last folder answer, before its open: only the
    open's expect_folder refuses it. MUTATION: pass no expect_folder in `_action_download`
    / `_action_retrieve` - that case red (the other account's main.py is overwritten)."""
    import vaf.core.session as session_mod
    cs, sync, downloads = _tenant(lab, monkeypatch)
    bob = downloads.parent.parent / "cd34ef56" / "src"
    bob.mkdir(parents=True)
    (bob / "main.py").write_bytes(BOBS_CODE)
    real_answer = session_mod.get_user_downloads_dir
    answers = []

    def answer_then_swap(scope):
        folder = real_answer(scope)
        answers.append(folder)
        if action == "retrieve" or len(answers) == 2:
            _swap_for_link(downloads, bob)
        return folder

    monkeypatch.setattr(session_mod, "get_user_downloads_dir", answer_then_swap)
    if action == "download":
        prov = _drive("main.py", b"tenant payload", monkeypatch)
        monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
        out = cs._action_download("bob", "acc1", "google_drive", "f1",
                                  user_scope_id="tenant-scope")
    else:
        (sync / "main.py").write_text("tenant payload")
        out = cs._action_retrieve("bob", "acc1", "main.py", "tenant-scope")
    assert out.startswith("Refused: the Downloads folder in your files is not an ordinary"), out
    assert (bob / "main.py").read_bytes() == BOBS_CODE


def test_a_cloud_download_asks_for_the_folder_again_after_the_fetch(lab, monkeypatch):
    """The answer before the fetch is old once the fetch is done: a Downloads folder removed
    meanwhile is made again and the download lands, instead of failing on a folder that is
    gone. MUTATION: drop the second `_download_dir` in `_action_download` - red."""
    cs, _sync, downloads = _tenant(lab, monkeypatch)
    prov = _swapping_drive("report.txt", b"cloud body", monkeypatch, downloads.rmdir)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("bob", "acc1", "google_drive", "f1", user_scope_id="tenant-scope")
    assert out.startswith("Downloaded 'report.txt'"), out
    assert (downloads / "report.txt").read_bytes() == b"cloud body"


def test_a_tenants_ordinary_downloads_folder_takes_a_cloud_download(lab, monkeypatch):
    cs, _sync, downloads = _tenant(lab, monkeypatch)
    prov = _drive("report.txt", b"cloud body", monkeypatch)
    monkeypatch.setattr(cs, "create_cloud_provider", lambda *a, **k: prov)
    out = cs._action_download("bob", "acc1", "google_drive", "f1", user_scope_id="tenant-scope")
    assert out.startswith("Downloaded 'report.txt'"), out
    assert (downloads / "report.txt").read_bytes() == b"cloud body"


@pytest.mark.parametrize("remote_path,lands", [
    ("notes.txt", "notes.txt"), ("sub/notes.txt", "sub/notes.txt"),
    ("/notes.txt", None), ("/sub/notes.txt", None),
    ("../escape.txt", None), ("/../../escape.txt", None), ("sub/../../escape.txt", None),
    ("/C:/escape.txt", None), ("C:/escape.txt", None), ("ELSEWHERE", None),
])
def test_the_sync_engine_holds_a_remote_path_inside_the_sync_folder(lab, monkeypatch,
                                                                    remote_path, lands):
    """Remote paths are "/" plus remote names, and a name may carry "/" and "..". Joined as
    they were, the leading "/" swallowed the sync folder. A rooted path is refused, not
    stripped: the local scan keys files without the "/", so a download recorded under
    "/name" would read as deleted locally on the next cycle and delete the remote file.

    MUTATION: back to ``self.local_sync_dir / rel_path`` - red (the escapes are written
    outside the sync folder). MUTATION: ``contained_path(..., rel_path.lstrip("/"))`` - red
    (the rooted cases are downloaded)."""
    import vaf.core.threat_db as threat_db
    from vaf.cloud.base import CloudFileMetadata
    from vaf.cloud.sync_engine import SyncEngine, SyncResult
    from vaf.core.path_jail import PathEscape
    monkeypatch.setattr(threat_db, "inspect_upload_file",
                        lambda *a, **k: SimpleNamespace(blocked=False))
    sync = lab.home / "sync" / "google_drive"
    sync.mkdir(parents=True)
    elsewhere = lab.home / "elsewhere"
    elsewhere.mkdir()
    if remote_path == "ELSEWHERE":
        remote_path = str(elsewhere / "escape.txt")
    written = []

    class _Provider:
        def download_file(self, file_id, local_path):
            written.append(Path(local_path))
            # A broken engine may name a path outside the scratch home: recorded, not written.
            if lab.home.resolve() in Path(local_path).resolve().parents:
                Path(local_path).parent.mkdir(parents=True, exist_ok=True)
                Path(local_path).write_bytes(b"x")
            return local_path

    engine = SyncEngine(_Provider(), SimpleNamespace(upsert_file=lambda **k: None), sync, 10**6)
    meta = CloudFileMetadata(file_id="f1", name="n", path=remote_path, size=1, modified_time=0.0)
    payload = {"remote_file": meta, "remote_path": remote_path, "manifest": None}
    if lands is None:
        with pytest.raises(PathEscape):
            engine._execute_download(payload, SyncResult())
        assert written == []
        assert not (lab.home / "sync" / "escape.txt").exists()
        assert not (lab.home / "escape.txt").exists()
        assert list(elsewhere.iterdir()) == []
    else:
        engine._execute_download(payload, SyncResult())
        assert written == [(sync / lands).resolve()]
        assert (sync / lands).read_bytes() == b"x"


# -- what VAF itself saves into a chat's folder ------------------------------------------------

_SCOPE = "ab12cd34-0000-4000-8000-000000000000"
_TEXT = "Ein ganz gewöhnlicher Text. " * 20


def _save_draft(lab, monkeypatch):
    from vaf.core import headless_runner
    headless_runner._maybe_open_draft_in_editor(
        "chat1", "Schreib mir einen Text", _TEXT, "web", user_scope_id=_SCOPE)


def _save_export(lab, monkeypatch):
    from vaf.core import containers
    from vaf.tools.python_sandbox import PythonSandboxTool

    def _cp(cmd, *a, **kw):
        assert cmd[0] == "cp"
        Path(cmd[-1]).write_bytes(b"payload")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(containers, "docker", _cp)
    return PythonSandboxTool()._export_artifacts(["page.html"], "/tmp/vaf_abc",
                                                 container="c", session_id="chat1")


def _save_upload(lab, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    from vaf.harness import web_server

    async def _root(*a, **k):
        return str(lab.ws)

    monkeypatch.setattr(web_server, "_workspace_root", _root)
    monkeypatch.setattr(web_server, "_requester_name", lambda request: "alice")
    monkeypatch.setattr(web_server, "connection_client_ip", lambda request: "127.0.0.1")
    try:
        return asyncio.run(web_server.upload_session_workspace_file(
            web_server.WorkspaceUploadRequest(
                sessionId="chat1", filename="page.html",
                content_base64=base64.b64encode(b"payload").decode()), None))
    except HTTPException as e:
        assert e.status_code == 409 and "is a link" in e.detail and str(lab.ws) not in e.detail
        return e


def _save_room_file(lab, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    from vaf.harness import web_server

    class _Request:
        async def body(self):
            return b"payload"

    monkeypatch.setattr(web_server, "_a2a_workspace_for_seat", lambda *a: (None, lab.ws))
    monkeypatch.setattr(web_server, "connection_client_ip", lambda request: "127.0.0.1")
    try:
        return asyncio.run(web_server.a2a_workspace_push("room1", _Request(), seat="s",
                                                         path="shared/page.html"))
    except HTTPException as e:
        # 400: a link the name resolution already sees; 409: the folder or the open refused it.
        assert e.status_code in (400, 409) and str(lab.ws) not in str(e.detail), e.detail
        return e


def _save_image(lab, monkeypatch):
    from vaf.harness import web_server
    return web_server._persist_attached_images_to_files(
        [{"data": base64.b64encode(b"payload").decode(), "mime_type": "image/png",
          "name": "a.png"}], "chat", _SCOPE)


def _save_document(lab, monkeypatch):
    import asyncio

    from vaf.harness import web_server
    return asyncio.run(web_server.process_files_to_sidebar_list(
        [{"name": "a.txt", "data": base64.b64encode(b"payload").decode(),
          "mimeType": "text/plain"}], "chat", user_scope_id=_SCOPE))


def _save_app_file(lab, monkeypatch):
    from vaf.core.app_link import bridge
    return bridge.save_files(_SCOPE, "alice", "chat1", [{"name": "page.html", "data": b"payload"}])


def _save_voice_clip(lab, monkeypatch):
    import vaf.core.messaging_connections as messaging
    from vaf.core import speaker_confirm
    monkeypatch.setattr(speaker_confirm, "is_enabled", lambda: True)
    monkeypatch.setattr(speaker_confirm, "get_pending", lambda scope: None)
    monkeypatch.setattr(speaker_confirm, "_cooldown_active", lambda *a: False)
    monkeypatch.setattr(speaker_confirm, "_write_pending", lambda *a: None)
    monkeypatch.setattr(messaging, "send_to_main_messenger", lambda *a, **k: (False, None))
    return speaker_confirm.maybe_request_confirmation(_SCOPE, "alice", b"payload",
                                                      {"label": "unsure", "score": 0.5})


def _save_label(lab, monkeypatch):
    from vaf.core.session import write_workspace_label
    return write_workspace_label(lab.ws, "My chat")


# lane -> (what saves, the folder below the account's folder it saves into, the fixed name it
# opens there or None for a name nobody can know in advance, the text it leaves there).
CHAT_SAVES = {
    "draft": (_save_draft, "chat/drafts", "entwurf.md", b"Text."),
    "sandbox export": (_save_export, "chat", "page.html", b"payload"),
    "upload": (_save_upload, "chat", "page.html", b"payload"),
    "room file": (_save_room_file, "chat/shared", "page.html", b"payload"),
    "chat image": (_save_image, "chat/attachments", None, b"payload"),
    "chat document": (_save_document, "chat/attachments", None, b"payload"),
    "app file": (_save_app_file, "chat/from_veyllo_app", "page.html", b"payload"),
    "voice clip": (_save_voice_clip, "voice_confirm", None, b"payload"),
    "label": (_save_label, "chat", None, b"My chat"),
}


def _elsewhere(lab):
    """A folder that is not the chat's and is no state of VAF's either: only the folder's own
    judgement keeps a file out of it. It holds a file under every name a lane opens."""
    folder = lab.home / "elsewhere"
    for _save, _where, name, _text in CHAT_SAVES.values():
        for sub in ("", "drafts", "shared", "attachments", "from_veyllo_app", "voice_confirm"):
            (folder / sub).mkdir(parents=True, exist_ok=True)
            if name:
                (folder / sub / name).write_bytes(b"kept")
    return folder


def _account(lab):
    return lab.ws.parent


@pytest.mark.parametrize("lane", CHAT_SAVES)
def test_what_vaf_saves_into_a_chats_folder_lands_there(lab, monkeypatch, lane):
    """An ordinary folder, made by the save itself where it is missing; a second save under a
    fixed name replaces the first, or (the app's files) takes a name of its own."""
    save, where, _name, text = CHAT_SAVES[lane]
    for _ in range(2):
        save(lab, monkeypatch)
    saved = [p for p in (_account(lab) / where).iterdir() if p.is_file()]
    assert len(saved) == (2 if lane in ("chat image", "chat document", "app file", "voice clip")
                          else 1), saved
    assert all(text in p.read_bytes() for p in saved), saved


@pytest.mark.parametrize("lane", [k for k, v in CHAT_SAVES.items() if v[2]])
def test_what_vaf_saves_into_a_chats_folder_does_not_follow_a_link_at_its_name(lab, monkeypatch,
                                                                              lane):
    """A link that lies at the name a save opens: its target keeps its content.

    MUTATION: open the file with open() instead of open_for_write in the lane's own writer -
    that lane goes red (the export: copy into the chat's folder with docker cp and keep the
    link)."""
    save, where, name, _text = CHAT_SAVES[lane]
    elsewhere = _elsewhere(lab)
    before = _files(elsewhere)
    folder = _account(lab) / where
    folder.mkdir(parents=True, exist_ok=True)
    _link(folder / name, elsewhere / name)
    save(lab, monkeypatch)
    assert _files(elsewhere) == before


@pytest.mark.parametrize("which", ["the folder it adds", "the chat's folder"])
@pytest.mark.parametrize("lane", CHAT_SAVES)
def test_what_vaf_saves_into_a_chats_folder_does_not_follow_a_linked_folder(lab, monkeypatch,
                                                                           lane, which):
    """The chat's folder, or the one a save adds to it, is a link: nothing is written behind it.

    MUTATION: resolve the folder in chat_folder_for_write instead of judging it - red. MUTATION:
    resolve the room's folder in a2a_workspace_push without asking for it - its case red."""
    save, where, _name, _text = CHAT_SAVES[lane]
    elsewhere = _elsewhere(lab)
    before = _files(elsewhere)
    if which == "the chat's folder" and "/" in where:
        linked = _account(lab) / where.split("/")[0]
        _swap_for_link(linked, elsewhere)
    else:
        linked = _account(lab) / where
        if linked.is_dir():
            linked.rename(linked.with_name("old"))
        _link(linked, elsewhere)
    save(lab, monkeypatch)
    assert _files(elsewhere) == before


@pytest.mark.parametrize("lane", CHAT_SAVES)
def test_a_chats_folder_replaced_right_before_the_save_is_refused_by_the_open(lab, monkeypatch,
                                                                             lane):
    """The folder is replaced by a link after the lane asked for it and before it opens the
    file. MUTATION: hand open_for_write no expect_folder in the lane's writer - that lane goes
    red."""
    import vaf.core.session as session_mod
    save, where, _name, _text = CHAT_SAVES[lane]
    elsewhere = _elsewhere(lab)
    before = _files(elsewhere)
    folder = _account(lab) / where
    real_answer = session_mod.chat_folder_for_write

    def answer_then_swap(*args, **kwargs):
        answer = real_answer(*args, **kwargs)
        # The last question of a lane is for the folder its file goes into.
        if Path(answer) == Path(os.path.realpath(folder)) and not folder.is_symlink():
            if not lane.startswith("chat ") or _asked_from_the_writer():
                _swap_for_link(folder, elsewhere)
        return answer

    monkeypatch.setattr(session_mod, "chat_folder_for_write", answer_then_swap)
    save(lab, monkeypatch)
    assert folder.is_symlink(), "the lane never asked for its folder"
    assert _files(elsewhere) == before


def _asked_from_the_writer() -> bool:
    """The attachment lanes ask twice: when the folder is made and right before the write."""
    import sys
    frame = sys._getframe(2)
    return frame.f_code.co_name != "get_session_attachments_dir"


@pytest.mark.parametrize("error", ["the folder is replaced", "the disk is full"])
def test_the_apps_files_are_saved_all_or_none(lab, monkeypatch, error):
    """A later file that cannot be saved takes the earlier ones away again, so the answer
    "nothing was saved" is true. A folder replaced meanwhile keeps what lies in it: only the
    very files written here are removed.

    MUTATION: drop the discard_written loop in save_files - red."""
    import vaf.core.session as session_mod
    from vaf.core.app_link import bridge
    folder = lab.ws / "from_veyllo_app"
    folder.mkdir()
    (folder / "mine.txt").write_text("kept")
    real_answer, asked = session_mod.chat_folder_for_write, []

    def second_fails(*args, **kwargs):
        asked.append(1)
        if len(asked) == 2:
            if error == "the disk is full":
                raise OSError(28, "No space left on device")
            raise path_jail.PathEscape("a link")
        return real_answer(*args, **kwargs)

    monkeypatch.setattr(session_mod, "chat_folder_for_write", second_fails)
    files = [{"name": n, "data": b"payload"} for n in ("a.txt", "b.txt")]
    if error == "the disk is full":
        with pytest.raises(OSError, match="No space"):
            bridge.save_files(_SCOPE, "alice", "chat1", files)
    else:
        assert bridge.save_files(_SCOPE, "alice", "chat1", files) is None
    assert [p.name for p in folder.iterdir()] == ["mine.txt"]


def test_an_uploads_subfolder_is_one_in_the_chats_folder(lab, monkeypatch):
    """A folder the upload names: an ordinary one, or a link that stays inside the chat's folder,
    which leads where it points. One that is not there is refused, and so is a chat's folder that
    was replaced while the subfolder was looked up.

    MUTATION: drop the comparison with the resolved subfolder in chat_folder_for_write - the last half red."""
    import vaf.core.session as session_mod
    from vaf.core.path_jail import PathEscape
    (lab.ws / "docs").mkdir()
    _link(lab.ws / "same", lab.ws / "docs")
    real = os.path.realpath(lab.ws)
    for named in ("docs", "same"):
        assert session_mod.chat_folder_for_write(lab.ws, named) == os.path.join(real, "docs")
    with pytest.raises(PathEscape):
        session_mod.chat_folder_for_write(lab.ws, "missing")
    elsewhere = _elsewhere(lab)
    (elsewhere / "docs").mkdir()
    real_answer = session_mod.contained_path

    def swap_then_answer(*args, **kwargs):
        _swap_for_link(lab.ws, elsewhere)
        return real_answer(*args, **kwargs)

    monkeypatch.setattr(session_mod, "contained_path", swap_then_answer)
    with pytest.raises(PathEscape, match="replaced"):
        session_mod.chat_folder_for_write(lab.ws, "docs")


def test_no_attachments_folder_is_made_behind_a_link(lab):
    """MUTATION: make the folder with mkdir in get_session_attachments_dir - red."""
    from vaf.core.session import get_session_attachments_dir
    elsewhere = lab.home / "elsewhere"
    elsewhere.mkdir()
    _swap_for_link(lab.ws, elsewhere)
    assert get_session_attachments_dir("chat", _SCOPE, create=True) is None
    assert list(elsewhere.iterdir()) == []


def test_a_linked_projects_folder_is_the_persons_own(lab, monkeypatch):
    """VAF_Projects on another disk: the saves go on. MUTATION: judge VAF_Projects itself in
    chat_folder_for_write - red."""
    projects = _account(lab).parent
    projects.rename(lab.home / "disk")
    _link(projects, lab.home / "disk")
    _save_draft(lab, monkeypatch)
    assert (lab.home / "disk" / "ab12cd34" / "chat" / "drafts" / "entwurf.md").is_file()


# -- a finished file put in place --------------------------------------------------------------

LABEL = ".vaf_workspace.json"


def _swap_with_the_temporary_file(folder, elsewhere):
    """Replace ``folder`` by a link to ``elsewhere``, which gets a file under the temporary name
    too: a replace by path finds one there. Returns what ``elsewhere`` holds now."""
    for path in folder.iterdir():
        if path.name != LABEL:
            (elsewhere / path.name).write_bytes(b"kept")
    _swap_for_link(folder, elsewhere)
    return _files(elsewhere)


def _label_lab(lab):
    """A folder that holds a file under the label's name."""
    from vaf.core.session import write_workspace_label
    assert write_workspace_label(lab.ws, "before")
    elsewhere = lab.home / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / LABEL).write_bytes(b"kept")
    return elsewhere


@pytest.mark.parametrize("dir_fd", [True, False], ids=["handles", "no handles"])
def test_a_label_is_replaced_and_leaves_no_temporary_file(lab, monkeypatch, dir_fd):
    """MUTATION: leave out the replace in `replace_below` - red."""
    from vaf.core.session import read_workspace_label, write_workspace_label
    monkeypatch.setattr(path_jail, "_DIR_FD", dir_fd and path_jail._DIR_FD)
    for label in ("first, and longer", "Zweite Übersicht"):
        assert write_workspace_label(lab.ws, label)
        assert read_workspace_label(lab.ws) == label
    assert [p.name for p in lab.ws.iterdir()] == [LABEL]
    assert (lab.ws / LABEL).read_bytes() == '{"label": "Zweite Übersicht"}'.encode("utf-8")


def test_a_label_is_put_in_place_in_the_folder_it_was_written_in(lab, monkeypatch):
    """The folder is replaced right before the last step.
    MUTATION: replace by path instead of by handle in `replace_below` - red."""
    if not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    from vaf.core.session import write_workspace_label
    elsewhere = _label_lab(lab)
    before, real_replace = {}, os.replace

    def swap_then_replace(*args, **kwargs):
        if not lab.ws.is_symlink():
            before.update(_swap_with_the_temporary_file(lab.ws, elsewhere))
        return real_replace(*args, **kwargs)

    monkeypatch.setattr(path_jail.os, "replace", swap_then_replace)
    write_workspace_label(lab.ws, "after")
    assert lab.ws.is_symlink() and _files(elsewhere) == before
    kept = lab.ws.with_name(lab.ws.name + ".old")
    assert b"after" in (kept / LABEL).read_bytes()


def test_a_label_without_handles_asks_for_the_folder_again(lab, monkeypatch):
    """The folder is replaced after the write and before the second question.
    MUTATION: drop the second `folder_below` in `replace_below` - red."""
    from vaf.core.session import write_workspace_label
    monkeypatch.setattr(path_jail, "_DIR_FD", False)
    elsewhere = _label_lab(lab)
    before, real_below, asked = {}, path_jail.folder_below, []

    def swap_the_second_time(*args, **kwargs):
        asked.append(args)
        if len(asked) == 2:
            before.update(_swap_with_the_temporary_file(lab.ws, elsewhere))
        return real_below(*args, **kwargs)

    real_replace = os.replace

    def replace(*args, **kwargs):
        if not lab.ws.is_symlink():
            before.update(_swap_with_the_temporary_file(lab.ws, elsewhere))
        return real_replace(*args, **kwargs)

    monkeypatch.setattr(path_jail, "folder_below", swap_the_second_time)
    monkeypatch.setattr(path_jail.os, "replace", replace)
    assert write_workspace_label(lab.ws, "after") is False
    assert lab.ws.is_symlink() and _files(elsewhere) == before


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/a"] + (["a\\b", "A:b"] if os.name == "nt"
                                                                 else []))
def test_a_file_put_in_place_is_named_by_one_entry(lab, name):
    """MUTATION: take the name as it is in `replace_below` - red."""
    before = sorted(lab.ws.parent.rglob("*"))
    with pytest.raises(path_jail.PathEscape):
        path_jail.replace_below(os.path.realpath(lab.ws), name, b"x")
    assert sorted(lab.ws.parent.rglob("*")) == before


def test_the_refusal_says_what_to_do(lab):
    """MUTATION: drop "; choose another folder" from the state refusal - red."""
    with pytest.raises(WriteRefused) as caught:
        open_for_write(lab.new_tool, "wb")
    assert str(caught.value).endswith("; choose another folder")


# -- the guard: no new raw write in vaf/tools ------------------------------------------------

# (module, enclosing function) -> (number of raw writes, why it is not a write into a folder
# sandbox code can reach). A writer of such a name opens through
# open_for_write instead; one added here instead is the bug this file exists for.
RAW_WRITES = {
    ("vaf/core/ftp.py", "_save"): (1, "the account's server list in VAF's own store"),
    ("vaf/core/ssh.py", "askpass_helper"): (1, "VAF's askpass helper in its own ssh folder"),
    ("vaf/core/ssh.py", "ensure_identity"): (1, "the account's public key in its own ssh folder"),
    ("vaf/core/code_audit.py", "_ruff_findings"):
        (1, "the reviewed text into the run's own fresh TemporaryDirectory"),
    ("vaf/tools/linter.py", "LinterTool._check_java"):
        (2, "the judged files and their list for javac, in the run's own fresh TemporaryDirectory"),
    ("vaf/tools/linter.py", "LinterTool._check_javascript"):
        (2, "the judged file and its module type into the run's own fresh TemporaryDirectory"),
    ("vaf/tools/linter.py", "LinterTool._staged._put"):
        (1, "the judged files into the run's own fresh TemporaryDirectory"),
    ("vaf/core/browser_interactive.py", "_sweep_container_downloads"):
        (1, "docker cp into a fresh temporary file"),
    ("vaf/core/environments.py", "EnvironmentManager._write_state"):
        (1, "VAF's own record of an environment"),
    ("vaf/core/environments.py", "EnvironmentManager._write_procs"):
        (1, "VAF's own record of its processes"),
    ("vaf/core/environments.py", "EnvironmentManager._mark_unverified"):
        (1, "VAF's own mark of a start"),
    ("vaf/core/headless_runner.py", "report_stalls"): (1, "the queue's log in VAF's log folder"),
    ("vaf/core/headless_runner.py", "run_headless_agent"):
        (20, "the queue's log in VAF's log folder, one line per call"),
    ("vaf/core/session.py", "export_session"): (1, "the file the person names at the terminal"),
    ("vaf/core/speaker_confirm.py", "_write_pending"): (1, "VAF's own store of open questions"),
    ("vaf/harness/web_server.py", "websocket_endpoint"):
        (1, "the queue's log in VAF's own log folder"),
    ("vaf/tools/python_sandbox.py", "PythonSandboxTool._export_artifacts"):
        (1, "docker cp into a fresh private temp folder"),
    ("vaf/tools/browser_agent.py", "_decrypt_session_to_tmp"):
        (1, "O_EXCL in a fresh private temp folder"),
    ("vaf/tools/cloud_storage.py", "_save_into_sync_folder"):
        (1, "contained_path resolves the target inside the sync folder"),
    ("vaf/tools/search.py", "WebSearchTool._ws_cache_set"): (1, "VAF's cache, named by a hash"),
    ("vaf/tools/search.py", "WebSearchTool.run.synthesize_final_answer"):
        (1, "VAF's debug folder"),
    ("vaf/tools/webfetch.py", "WebFetchTool._save_to_cache"):
        (1, "VAF's per-account cache, named by a hash"),
    ("vaf/tools/workflow_executor.py", "_wf_log"): (1, "VAF's own log file"),
}

# The modules a write tool hands a model-chosen path to, besides vaf/tools itself. The cloud
# providers write what a remote owner named, so all of vaf/cloud is scanned too. persistence.py
# writes the coder's state and the notes tools' files into a project's .vaf, and code_audit.py
# its state into the project's .git: folders the project's sandbox code can fill with links.
# snapshot.py writes into the same .vaf and, at undo, over the project's files. The second line
# saves into a chat's or an account's folder by itself, under names of its own or a request's.
_SINKS = ("vaf/core/ftp.py", "vaf/core/ssh.py", "vaf/core/document_formatting.py",
          "vaf/core/persistence.py", "vaf/core/code_audit.py", "vaf/core/snapshot.py",
          "vaf/core/session.py", "vaf/core/headless_runner.py", "vaf/core/speaker_confirm.py",
          "vaf/core/app_link/bridge.py", "vaf/core/browser_interactive.py",
          "vaf/core/a2a/room.py", "vaf/core/environments.py", "vaf/harness/web_server.py")
_SINK_FOLDERS = ("vaf/tools", "vaf/cloud")


def _mode(call, pos):
    found = call.args[pos] if len(call.args) > pos else None
    for kw in call.keywords:
        if kw.arg == "mode":
            found = kw.value
    return found


def _writes(mode, *, computed_counts: bool) -> bool:
    if mode is None:
        return False
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return any(c in mode.value for c in "wax+")
    return computed_counts


def _raw_write(call: ast.Call) -> bool:
    func = call.func
    first = call.args[0] if call.args else None
    if (isinstance(first, (ast.List, ast.Tuple)) and first.elts
            and isinstance(first.elts[0], ast.Constant) and first.elts[0].value == "cp"):
        return True                                         # docker cp, by name
    if any(kw.arg == "fileobj" for kw in call.keywords):
        return False                                        # an archive in memory
    if isinstance(func, ast.Name):
        return func.id == "open" and _writes(_mode(call, 1), computed_counts=True)
    if not isinstance(func, ast.Attribute):
        return False
    base = func.value.id if isinstance(func.value, ast.Name) else None
    if func.attr in ("write_text", "write_bytes"):
        return True
    if func.attr in ("copy", "copy2", "copyfile") and base == "shutil":
        return True
    if func.attr == "open":
        if base == "os":
            return True
        if base in ("io", "codecs"):
            return _writes(_mode(call, 1), computed_counts=True)
        return _writes(_mode(call, 0), computed_counts=False)   # Path.open("w")
    return False


def _raw_writes():
    files = [f for folder in _SINK_FOLDERS for f in sorted((_REPO / folder).rglob("*.py"))]
    files += [_REPO / s for s in _SINKS]
    found = Counter()
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(_REPO).as_posix()

        def walk(node, stack):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    walk(child, stack + [child.name])
                    continue
                if isinstance(child, ast.Call) and _raw_write(child):
                    found[(rel, ".".join(stack))] += 1
                walk(child, stack)

        walk(tree, [])
    return found


def test_no_new_raw_write_in_the_tools():
    """MUTATION: put one write back on open() (download_file's .part, the coder's PARTIAL_
    backup, a cloud provider's download, cloud_storage's retrieve) - red, a new key."""
    assert dict(_raw_writes()) == {k: n for k, (n, _why) in RAW_WRITES.items()}


def _calls(path):
    """``(name, call)`` for every call in the file, an imported name under its own name."""
    nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
    names = {a.asname: a.name for n in nodes if isinstance(n, ast.ImportFrom)
             for a in n.names if a.asname}
    called = [(getattr(n.func, "id", None) or getattr(n.func, "attr", None), n)
              for n in nodes if isinstance(n, ast.Call)]
    return [(names.get(name, name), call) for name, call in called]


def test_every_writer_asks_the_one_question_for_the_chats_folder():
    """`chat_output_dir` is the only way to a chat's folder for saving into it: nothing but
    session.py makes one with ``get_session_workspace_dir(create=True)``, whose answer is a name.
    And who asks it is scanned for raw writes, or is named here with the reason.

    MUTATION, one each - red: ``get_session_workspace_dir(session_id, create=True)`` in
    render_check; take ``vaf/core/app_link/bridge.py`` out of ``_SINKS``."""
    elsewhere = {"vaf/core/agent.py": "hands the folder to write_file, saves nothing itself",
                 "vaf/harness/ui_try.py": "a demo tool, saves with open_for_write"}
    made, asked = set(), set()
    for path in sorted((_REPO / "vaf").rglob("*.py")):
        rel = path.relative_to(_REPO).as_posix()
        for name, call in _calls(path):
            if name == "get_session_workspace_dir":
                create = [kw.value for kw in call.keywords if kw.arg == "create"] + call.args[1:2]
                if any(getattr(value, "value", None) is not False for value in create):
                    made.add(rel)
            elif name in ("chat_output_dir", "resolve_agent_output_dir"):
                asked.add(rel)
    assert made == {"vaf/core/session.py"}
    scanned = {rel for rel in asked if rel in _SINKS or rel.startswith(
        tuple(folder + "/" for folder in _SINK_FOLDERS))}
    assert asked - scanned == set(elsewhere)


def test_the_guard_sees_the_shapes_it_names():
    """The guard's own detector: a write-mode open, Path.open("w"), write_text, os.open,
    shutil.copy2 and docker cp count; a read, an archive in memory and Image.open do not."""
    def hit(src):
        return _raw_write(ast.parse(src).body[0].value)

    for src in ("open(p, 'w')", "open(p, mode)", "p.open('wb')", "p.write_text(s)",
                "p.write_bytes(b)", "os.open(p, f)", "shutil.copy2(a, b)", "io.open(p, 'a')",
                "docker(['cp', a, b], timeout=60)"):
        assert hit(src), src
    for src in ("open(p)", "open(p, 'rb')", "p.open()", "Image.open(p)",
                "tarfile.open(fileobj=b, mode='w')", "open_for_write(p, 'w')"):
        assert not hit(src), src


def test_the_writers_named_in_the_docs_use_the_safe_open():
    """Each writer the docs name calls open_for_write (snapshot.py as a method of the root it
    judged once); a removed call is a gap the raw-write
    guard alone would not see where the write moved into a helper."""
    expected = {
        "vaf/tools/download_file.py", "vaf/core/ftp.py", "vaf/core/ssh.py",
        "vaf/tools/document_writer.py", "vaf/tools/document_agent.py",
        "vaf/tools/research_agent.py", "vaf/tools/render_check.py",
        "vaf/core/document_formatting.py", "vaf/tools/coder.py", "vaf/core/persistence.py",
        "vaf/core/code_audit.py", "vaf/core/snapshot.py",
        "vaf/tools/coder_templates/__init__.py",
        "vaf/tools/cloud_storage.py", "vaf/cloud/google_drive.py", "vaf/cloud/onedrive.py",
        "vaf/cloud/dropbox_provider.py", "vaf/cloud/nextcloud.py", "vaf/cloud/icloud.py",
        "vaf/core/headless_runner.py", "vaf/core/speaker_confirm.py",
        "vaf/core/app_link/bridge.py", "vaf/core/browser_interactive.py",
        "vaf/core/automation.py", "vaf/core/environments.py", "vaf/harness/web_server.py", "vaf/tools/python_sandbox.py",
    }
    users = set()
    for rel in expected:
        tree = ast.parse((_REPO / rel).read_text(encoding="utf-8"))
        if any(isinstance(n, ast.Call) and "open_for_write" in (
                   getattr(n.func, "id", None), getattr(n.func, "attr", None))
               for n in ast.walk(tree)):
            users.add(rel)
    assert users == expected
