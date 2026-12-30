# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The tools that read one file open the file they checked.

`read_file`, the librarian, the document viewer, a mail attachment and the single-file uploads
of ssh and ftp judge a path once (`walk_allowed`) and open what was judged
(`JudgedEntry.open`); the document readers take that open file. Pinned here: whatever is put in
the file's place after the judgement, its text is not read, stored or sent, and the answer does
not name where it lies.

The swap is made at one fixed moment, right after the judgement, so nothing here depends on
timing. Two made-up accounts below ``tmp_path``; every test names the mutation that turns it
red."""
import base64
import contextlib
import email
import io
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from vaf.core import path_jail, pdf_extract
from vaf.core.path_jail import FolderMoved, JudgedWalk, PathEscape
from vaf.core.platform import Platform
from vaf.tools.filesystem import ReadFileTool, user_jail, walk_allowed

ALICE = "ab12cd34-0000-0000-0000-000000000000"
WHO = {"user_scope_id": ALICE, "user_role": "user"}
MINE, OTHER = "MYOWNTEXT", "OTHERTEXT"
KINDS = ["txt", "docx", "xlsx", "pptx", "pdf", "png"]
PLACES = {"the file": "a/b/{}", "its folder": "a/b", "a folder above": "a"}
NEEDS = {"docx": "docx", "xlsx": "openpyxl", "pptx": "pptx", "pdf": "pdfplumber", "png": "PIL"}


def _pdf(text: str) -> bytes:
    """A one-page PDF with ``text``, written by hand so no PDF writer is needed."""
    stream = f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET".encode()
    parts = [b"<< /Type /Catalog /Pages 2 0 R >>",
             b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
             b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
             b"/Resources << /Font << /F1 5 0 R >> >> >>",
             b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
             b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(parts, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % table


def _content(kind: str, text: str) -> bytes:
    if kind in NEEDS:
        pytest.importorskip(NEEDS[kind])
    out = io.BytesIO()
    if kind == "docx":
        import docx
        document = docx.Document()
        document.add_paragraph(text)
        document.save(out)
    elif kind == "xlsx":
        import openpyxl
        book = openpyxl.Workbook()
        book.active["A1"] = text
        book.save(out)
    elif kind == "pptx":
        import pptx
        deck = pptx.Presentation()
        deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = text
        deck.save(out)
    elif kind == "png":
        from PIL import Image
        Image.new("RGB", (31, 7) if text == MINE else (93, 11)).save(out, "PNG")
    else:
        return _pdf(text) if kind == "pdf" else text.encode()
    return out.getvalue()


def _shown(kind: str, text: str) -> str:
    """What a reader's answer holds when it read the file with ``text``."""
    return {MINE: "31x7", OTHER: "93x11"}[text] if kind == "png" else text


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this host makes no links")


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    """(the caller's folder, the other account's), below a home of their own."""
    home = (tmp_path / "home").resolve()
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, str(home / "data"))
    for var in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(var, str(home / "conf"))
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    projects = home / "Documents" / "VAF_Projects"
    mine, other = projects / "ab12cd34", projects / "cafe1234"
    for folder in (mine, other):
        (folder / "a" / "b").mkdir(parents=True)
    Platform.data_dir().mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(home)
    return mine, other


@pytest.fixture(params=[True, False], ids=["handles", "by path"])
def handles(request, monkeypatch):
    """Both branches of the openers; without folder handles is the one Windows takes."""
    if request.param and not path_jail._DIR_FD:
        pytest.skip("no folder handles on this host")
    monkeypatch.setattr(path_jail, "_DIR_FD", request.param)


def _pair(accounts, name: str, kind: str = "txt") -> Path:
    """The same file name in both accounts' folders, each with its own text."""
    for folder, text in zip(accounts, (MINE, OTHER)):
        (folder / "a" / "b" / name).write_bytes(_content(kind, text))
    return accounts[0] / "a" / "b" / name


@contextlib.contextmanager
def _swapped_after_judging(accounts, below: str):
    """The caller's ``below`` replaced by a link to the other account's, once, right after the
    first path was judged."""
    mine, other = accounts
    real, done = JudgedWalk.start, []

    def start(self):
        entry = real(self)
        if not done:
            done.append(entry)
            (mine / below).rename(mine / "gone")
            _link(mine / below, other / below)
        return entry

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(JudgedWalk, "start", start)
        yield
    assert done, "nothing was judged, so nothing was swapped"


def _read_file(path) -> str:
    return ReadFileTool().run(path=str(path), **WHO)


def _librarian(path) -> str:
    from vaf.tools.librarian import LibrarianTool
    with user_jail(**WHO, mode="read"):
        return LibrarianTool()._read_file(Path(path))


READERS = {"read_file": _read_file, "librarian": _librarian}


def _nothing_of_the_other(answer: str, kind: str = "txt") -> None:
    assert _shown(kind, OTHER) not in answer, answer
    assert "cafe1234" not in answer, answer


# -- 1. the readers ---------------------------------------------------------------------------

@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("kind", KINDS)
def test_an_own_file_is_read_also_through_a_link_inside(accounts, reader, kind):
    """MUTATION: refuse ``entry.is_link`` - red."""
    if reader == "librarian" and kind == "png":
        pytest.skip("the librarian says nothing about a picture's size")
    path = _pair(accounts, f"f.{kind}", kind)
    link = accounts[0] / f"link.{kind}"
    _link(link, path)
    for asked in (path, link):
        assert _shown(kind, MINE) in READERS[reader](asked)


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("kind", KINDS)
def test_a_file_swapped_after_the_check_is_not_read(accounts, handles, reader, kind, place):
    """MUTATION, one per branch of either reader: open ``entry.path`` there - red. Hand the
    workbook branch ``os.path.realpath(entry.path)`` - red. Let `JudgedEntry.open` pass on what
    `open_for_read` says - red (the answer names the other account's folder). Leave out the
    librarian's own ``except PathEscape`` - red (it called the text file corrupted)."""
    path = _pair(accounts, f"f.{kind}", kind)
    with _swapped_after_judging(accounts, PLACES[place].format(path.name)):
        answer = READERS[reader](path)
    _nothing_of_the_other(answer, kind)
    if kind == "png" and reader == "read_file":
        assert _shown(kind, MINE) not in answer
    else:
        assert "changed while it was being opened; try again" in answer, answer
    if reader == "librarian":
        assert answer.startswith("[ERROR] ") and "corrupted" not in answer
    if reader == "read_file" and kind != "png":
        assert answer.startswith(ReadFileTool.failure_openers)


@pytest.fixture
def small_limits(monkeypatch):
    from vaf.core.config import Config
    real = Config.load
    monkeypatch.setattr(Config, "load", staticmethod(lambda: {
        **real(), "librarian_max_text_size_kb": 0, "librarian_max_pdf_size_mb": 0,
        "librarian_auto_chunk_large_files": True}))


@pytest.mark.parametrize("kind", ["txt", "pdf"])
def test_the_preview_of_a_large_file_is_of_the_checked_file(accounts, handles, small_limits, kind):
    """MUTATION: open ``entry.path`` in either branch of `_read_file_chunked` - red."""
    path = _pair(accounts, f"f.{kind}", kind)
    own = _librarian(path)
    assert "File is large" in own and MINE in own
    with _swapped_after_judging(accounts, "a/b"):
        answer = _librarian(path)
    assert "File is large" in answer and "changed while it was being opened" in answer
    _nothing_of_the_other(answer)


# -- 2. what is stored or sent -----------------------------------------------------------------

def _viewed(monkeypatch, path):
    from vaf.tools.document_viewer import DocumentViewerTool
    session = SimpleNamespace(runtime_state={})
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: "probe-chat")
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: MagicMock(
        load_or_new=lambda *_a, **_k: session))
    monkeypatch.setattr("vaf.memory.attachment_rag.index_session_attachments_sync",
                        lambda **_k: None)
    answer = DocumentViewerTool().run(path=str(path), user_scope_id=ALICE)
    return answer, session.runtime_state.get("sidebar_documents") or []


def test_the_viewer_stores_the_checked_file(accounts, handles, monkeypatch):
    """MUTATION: `open(path, "rb")` for the raw bytes - red; store the document without its bytes
    when they are refused - red."""
    path = _pair(accounts, "f.txt")
    _answer, (shown,) = _viewed(monkeypatch, path)
    assert MINE in shown["content"] and base64.b64decode(shown["data"]) == MINE.encode()
    with _swapped_after_judging(accounts, "a/b"):
        answer, documents = _viewed(monkeypatch, path)
    _nothing_of_the_other(answer + repr(documents))
    assert documents == [] and answer == (
        "Error: Could not read file: the file or its folder changed while it was being opened; "
        "try again")


def test_the_viewer_opens_no_document_whose_file_is_gone(accounts, monkeypatch):
    """MUTATION: catch `PathEscape` alone for the raw bytes - red."""
    from vaf.tools.librarian import LibrarianTool
    path = _pair(accounts, "f.txt")
    monkeypatch.setattr(LibrarianTool, "_read_file", lambda *_a, **_k: path.unlink() or MINE)
    answer, documents = _viewed(monkeypatch, path)
    assert documents == [] and answer == "Error: Could not read file: No such file or directory"


def test_the_viewer_says_what_is_no_file(accounts, monkeypatch):
    """MUTATION: leave out the question before `_open_in_viewer` - red."""
    path = _pair(accounts, "f.txt")
    for asked, words in ((path.parent, "Not a file"), (path.with_name("no.txt"), "File not found")):
        assert _viewed(monkeypatch, asked) == (f"Error: {words}: {asked}", [])


def _mailed(monkeypatch, path):
    import vaf.mail.sender as sender
    import vaf.tools.send_mail as sm
    sent = []
    account = {"provider": "imap", "email": "user@example.com"}
    monkeypatch.setattr(sm, "list_accounts_for_user", lambda *_a, **_k: ["user@example.com"])
    monkeypatch.setattr(sm, "get_account", lambda *_a, **_k: account)
    monkeypatch.setattr(sender, "send",
                        lambda msg: sent.append(msg.raw_bytes) or sender.SendResult(True, "ok"))
    answer = sm.SendMailTool().run(to="rcpt@example.com", subject="Report", body="attached",
                                   attachment_paths=[str(path)], username="alice", **WHO)
    files = [part.get_payload(decode=True) for raw in sent
             for part in email.message_from_bytes(raw).walk() if part.get_filename()]
    return answer, files, len(sent)


def test_a_mail_carries_the_checked_attachment(accounts, handles, monkeypatch):
    """MUTATION: `resolved.read_bytes()` - red."""
    path = _pair(accounts, "f.txt")
    _answer, files, _count = _mailed(monkeypatch, path)
    assert files == [MINE.encode()]
    with _swapped_after_judging(accounts, "a/b"):
        answer, files, count = _mailed(monkeypatch, path)
    assert answer == ("Email not sent: could not read attachment f.txt: the file or its folder "
                      "changed while it was being opened; try again")
    assert not files and not count
    _nothing_of_the_other(answer)


def test_a_missing_attachment_is_left_out_and_a_refused_one_ends_the_send(accounts, monkeypatch):
    """MUTATION: end the send for a missing one - red; skip one refused only when it is judged
    for the read - red."""
    _pair(accounts, "f.txt")
    answer, files, count = _mailed(monkeypatch, accounts[0] / "gone.txt")
    assert "sent to rcpt@example.com" in answer and not files and count == 1
    answer, _files, count = _mailed(monkeypatch, accounts[1] / "a" / "b" / "f.txt")
    assert answer == "Access denied: outside your own data" and not count
    import vaf.tools.send_mail as sm
    swapped = accounts[1] / "a" / "b" / "f.txt"
    monkeypatch.setattr(sm, "_resolve_path", lambda _p: (swapped, None))
    answer, _files, count = _mailed(monkeypatch, accounts[0] / "a" / "b" / "f.txt")
    assert answer == "Email not sent: Access denied: outside your own data" and not count


def _over_ssh(monkeypatch, path):
    from vaf.core import ssh
    from vaf.tools.ssh import SshTool
    sent = []

    def run(_target, _command, *, stdin=None, **_kwargs):
        sent.append(stdin.read())
        raise ssh.SshError("the stub ends here")

    monkeypatch.setattr(ssh, "require_openssh", lambda: None)
    monkeypatch.setattr(ssh, "is_known", lambda *_a, **_k: True)
    monkeypatch.setattr(ssh, "run", run)
    answer = SshTool().run(action="upload", server="tester@127.0.0.1:2222", local_path=str(path),
                           remote_path="/srv/f.txt", username="alice", **WHO)
    return answer, sent


def _over_ftp(_monkeypatch, path):
    from vaf.core import ftp
    sent = []
    session = SimpleNamespace(ftp=SimpleNamespace(
        mkd=lambda _p: None, storbinary=lambda _c, fh, callback=None: sent.append(fh.read())))
    with user_jail(**WHO):
        try:
            return repr(ftp.upload(session, Path(path), "web/f.txt")), sent
        except ftp.FtpError as e:
            return f"Error: {e}", sent


@pytest.mark.parametrize("upload", [_over_ssh, _over_ftp])
def test_an_upload_sends_the_checked_file(accounts, handles, monkeypatch, upload):
    """MUTATION: `open(local, "rb")` in vaf/tools/ssh.py or vaf/core/ftp.py - red."""
    path = _pair(accounts, "f.txt")
    assert upload(monkeypatch, path)[1] == [MINE.encode()]
    with _swapped_after_judging(accounts, "a/b"):
        answer, sent = upload(monkeypatch, path)
    assert sent == [] and "changed while it was being opened" in answer
    _nothing_of_the_other(answer)


@pytest.mark.parametrize("upload", [_over_ssh, _over_ftp])
def test_an_upload_of_what_is_no_file_says_so(accounts, monkeypatch, upload):
    """MUTATION: leave out the question for a file in vaf/tools/ssh.py or vaf/core/ftp.py - red."""
    missing = _pair(accounts, "f.txt").with_name("no.txt")
    answer, sent = upload(monkeypatch, missing)
    assert answer.rstrip(".") == f"Error: {missing} is not a file or a folder" and sent == []


def test_an_upload_over_the_limit_is_not_begun(accounts, monkeypatch):
    """MUTATION: leave out the size question in vaf/tools/ssh.py or vaf/core/ftp.py - red."""
    from vaf.core import ftp, ssh
    path = _pair(accounts, "f.txt")
    monkeypatch.setattr(ssh, "MAX_TRANSFER_BYTES", len(MINE) - 1)
    assert _over_ssh(monkeypatch, path) == ("Error: the file is larger than 500 MB.", [])
    monkeypatch.setattr(ssh, "MAX_TRANSFER_BYTES", len(MINE))
    assert _over_ssh(monkeypatch, path)[1] == [MINE.encode()]
    made = []
    session = SimpleNamespace(ftp=SimpleNamespace(
        mkd=made.append, storbinary=lambda _c, fh, callback=None: fh.read()))
    with user_jail(**WHO):
        with pytest.raises(ftp.FtpError, match="the file is larger than"):
            ftp.upload(session, path, "web/f.txt", limit=len(MINE) - 1)
        assert made == []
        assert ftp.upload(session, path, "web/f.txt", limit=len(MINE))["files"] == 1


# -- 3. what a judged entry says ---------------------------------------------------------------

@pytest.mark.parametrize("place", ["the file", "its folder"])
def test_what_opening_an_entry_raises_names_no_other_place(accounts, handles, place):
    """MUTATION: let `JudgedEntry.open`, or `stat`, pass on what the opener says - red."""
    path = _pair(accounts, "f.txt")
    entry = walk_allowed(str(path)).start()
    unread = walk_allowed(str(path)).start()
    unread._stat = None                             # as an entry of a walk without its stats
    below = PLACES[place].format(path.name)
    (accounts[0] / below).rename(accounts[0] / "gone")
    _link(accounts[0] / below, accounts[1] / below)
    with pytest.raises(PathEscape) as refused:
        entry.open()
    if place == "its folder":
        assert isinstance(refused.value, FolderMoved)
        if path_jail._DIR_FD:
            with pytest.raises(FolderMoved) as moved:
                unread.stat()
            _nothing_of_the_other(str(moved.value))
    _nothing_of_the_other(str(refused.value))


def test_a_path_is_judged_again_where_it_was_resolved(accounts, handles, monkeypatch):
    """A folder on the way that was a link when the path was judged and is the folder itself when
    it is resolved: the two spellings are equal, the places are not. MUTATION: ask only where
    they differ - red."""
    mine, other = accounts
    _pair(accounts, "f.txt")
    asked = other / "a" / "b" / "f.txt"
    (other / "a").rename(other / "kept")
    _link(other / "a", mine / "a")
    real = JudgedWalk._follow

    def follow(self, path):
        (other / "a").unlink()
        (other / "kept").rename(other / "a")
        return real(self, path)

    monkeypatch.setattr(JudgedWalk, "_follow", follow)
    assert _read_file(asked) == "Access denied: outside your own data"


def test_an_error_of_the_system_names_the_path_as_it_was_asked_for(accounts):
    """The file is opened by its name in a folder handle, so the system's error knows nothing
    else. MUTATION: drop the file name set in `JudgedEntry.open` - red."""
    path = _pair(accounts, "f.txt")
    entry = walk_allowed(str(path)).start()
    path.unlink()
    with pytest.raises(FileNotFoundError) as gone:
        entry.open()
    assert gone.value.filename == str(path)


# -- 4. the other answers stay as they are -------------------------------------------------------

def test_the_answers_about_what_is_no_file(accounts):
    """MUTATION: drop the `stat` question of `is_missing` - red (a folder is called missing);
    leave ``NotADirectoryError`` out of `JudgedWalk._follow` - red (below a file)."""
    mine, other = accounts
    path = _pair(accounts, "f.txt")
    missing = [mine / "gone.txt", mine / "no" / "x.txt", path / "x.txt"]
    present = [mine / "a"]
    if hasattr(os, "mkfifo"):
        os.mkfifo(mine / "pipe.txt")
        present.append(mine / "pipe.txt")
    foreign = other / "a" / "b" / "f.txt"
    assert _read_file(foreign) == "Access denied: outside your own data"
    assert _librarian(foreign) == "[ERROR] Access denied: outside your own data"
    for asked in missing:
        assert _read_file(asked) == "Error: File not found."
        assert _librarian(asked).startswith(
            f"[LIBRARIAN_ERROR type=file_not_found]\nPath: {asked}\n")
    for asked in present:
        assert _read_file(asked) == "Error: Not a file."
        assert _librarian(asked).startswith(f"[LIBRARIAN_ERROR type=not_a_file]\nPath: {asked}\n")


@pytest.mark.parametrize("kind, read_file, librarian", [
    ("txt", "Error: could not read {path}: [Errno 13] Permission denied: {path!r}",
     "[LIBRARIAN_ERROR type=permission_denied]\nPath: {path}\n"),
    ("docx", "Error reading Word document: Permission denied",
     "[ERROR] Failed to read Word document: Permission denied"),
    ("xlsx", "Error reading Excel file: Permission denied",
     "[ERROR] Failed to read Excel file: Permission denied"),
    ("pptx", "Error reading PowerPoint file: Permission denied",
     "[ERROR] Failed to read PowerPoint file: Permission denied"),
    ("pdf", "Error reading PDF: Permission denied",
     "[ERROR] Failed to read PDF: Permission denied"),
])
def test_the_answers_about_a_file_that_cannot_be_read(accounts, monkeypatch, kind, read_file,
                                                      librarian):
    """Patched rather than chmod'ed: root reads a file without permission bits. MUTATION: open
    the entry before the branch's own ``try`` - red."""
    path = _pair(accounts, f"f.{kind}", kind)

    def refused(target, **_kwargs):
        raise PermissionError(13, "Permission denied", str(target))

    monkeypatch.setattr(path_jail, "open_for_read", refused)
    assert _read_file(path) == read_file.format(path=str(path))
    assert _librarian(path).startswith(librarian.format(path=path))


def test_a_file_over_the_limit_is_still_too_large(accounts, small_limits):
    """MUTATION: leave out the size question - red."""
    path = _pair(accounts, "f.csv")
    assert _librarian(path).startswith("[ERROR] File too large: 0.0 MB\n\n**File:** f.csv\n")


@pytest.mark.skipif(not path_jail._DIR_FD or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs folder permissions that hold for this account")
def test_a_folder_that_may_not_be_opened_is_a_clear_answer(accounts):
    """MUTATION: let the permission fall into "cannot be resolved" - red."""
    path = _pair(accounts, "f.txt")
    path.parent.chmod(0o311)
    try:
        words = (f"{path} cannot be read: its folder, or one above it, gives no permission to "
                 "open it. Check the folder's permissions.")
        assert _read_file(path) == f"Error: {words}"
        assert _librarian(path) == f"[ERROR] {words}"
    finally:
        path.parent.chmod(0o755)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no error of its own for it")
def test_a_name_that_is_too_long_is_a_clear_answer(accounts):
    """MUTATION: let it fall into "cannot be resolved" - red."""
    path = accounts[0] / ("n" * 300 + ".txt")
    words = f"{path} cannot be read: the file name is too long"
    assert _read_file(path) == f"Error: {words}"
    assert _librarian(path) == f"[ERROR] {words}"


# -- 5. the document readers take an open file --------------------------------------------------

def _document_readers():
    from vaf.core.office_package import open_powerpoint, open_word, open_workbook
    from vaf.core.workbook_edit import edit_workbook
    from vaf.core.workbook_model import read_workbook, workbook_text
    from vaf.core.workbook_recalc import recalculate_workbook
    operations = [{"op": "set_values", "sheet": "Sheet", "start": "B2", "values": [[5]]}]
    return {
        "open_word": ("docx", lambda f, **k: [p.text for p in open_word(f, **k).paragraphs]),
        "open_powerpoint": ("pptx", lambda f, **k: [
            s.shapes.title.text for s in open_powerpoint(f, **k).slides]),
        "open_workbook": ("xlsx", lambda f, **k: open_workbook(f, **k).active["A1"].value),
        "read_workbook": ("xlsx", lambda f, **k: read_workbook(f, **k).to_dict()),
        "workbook_text": ("xlsx", lambda f, **k: workbook_text(f, **k)),
        "edit_workbook": ("xlsx", lambda f, **k: (
            lambda e: (e.source_revision, e.readback))(edit_workbook(
                f, operations, recalculate=False, **k))),
        "recalculate_workbook": ("xlsx", lambda f, **k: (
            lambda r: (r.data, r.source_revision))(recalculate_workbook(f, **k))),
    }


READER_NAMES = ["open_word", "open_powerpoint", "open_workbook", "read_workbook",
                "workbook_text", "edit_workbook", "recalculate_workbook"]


@pytest.mark.parametrize("name", READER_NAMES)
def test_a_document_reader_takes_an_open_file(accounts, monkeypatch, name):
    """The same answer as for the path, from the file's start wherever it stands, and the file
    stays open. MUTATION: close a given file in `_PackageFile.close` - red; leave out the
    `seek` before the read - red; leave out the size question for a given file - red."""
    from vaf.core.config import Config
    from vaf.core.office_package import OfficeFileUnreadable
    real = Config.get
    monkeypatch.setattr(Config, "get", staticmethod(
        lambda key, *default: "off" if key == "workbook_recalc" else real(key, *default)))
    pytest.importorskip("openpyxl")
    kind, read = _document_readers()[name]
    path = _pair(accounts, f"f.{kind}", kind)
    expected = read(path)
    assert MINE in repr(expected) or name in ("edit_workbook", "recalculate_workbook")
    size = path.stat().st_size
    for opened in (open(path, "rb"), io.BytesIO(path.read_bytes())):
        with opened as fh:
            fh.seek(7)
            assert read(fh) == expected
            assert not fh.closed
            if name != "edit_workbook":             # its bound is also the saved file's
                assert read(fh, max_bytes=size) == expected
            with pytest.raises(OfficeFileUnreadable) as refused:
                read(fh, max_bytes=size - 1)
            assert refused.value.reason == "too_large" and not fh.closed


def test_a_given_file_is_measured_before_the_wait_and_again_at_the_read():
    """A file over the limit costs no place in the queue, and one that grew while it waited is
    refused then. MUTATION: drop either size question in `_PackageFile` - red."""
    from vaf.core.office_package import OfficeFileUnreadable, _PackageFile
    given = io.BytesIO(b"12345")
    with pytest.raises(OfficeFileUnreadable):
        _PackageFile(given, 4)
    held = _PackageFile(given, 5)
    assert held() == b"12345"
    given.write(b"6")
    with pytest.raises(OfficeFileUnreadable):
        held()


def test_a_workbook_with_formulas_is_read_from_an_open_file_without_a_name(accounts):
    """Reads that go over the file more than once, each from a file that stands at its end: the
    ones that would calculate, and the streamed one of a workbook with too many cells. MUTATION: leave out the `seek` before the read - red."""
    openpyxl = pytest.importorskip("openpyxl")
    from vaf.core.workbook_model import read_workbook, workbook_text
    book = openpyxl.Workbook()
    book.active.append([20, 22, "=A1+B1"])
    path = accounts[0] / "sum.xlsx"
    book.save(path)
    reads = {"=A1+B1": lambda f: workbook_text(f, calculate="on"),
             "formulas are not shown": lambda f: workbook_text(f, max_cells=1),
             "'20'": lambda f: repr(read_workbook(f, calculate="on").to_dict())}
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0)), "rb") as fh:
        for words, read in reads.items():
            fh.seek(0, os.SEEK_END)
            answer = read(fh)
            assert answer == read(path) and words in answer
            assert not fh.closed


@pytest.mark.parametrize("reader", READERS)
def test_a_scanned_pdf_is_read_by_either_tool(accounts, monkeypatch, reader):
    """The text comes from the page's picture. MUTATION: leave the picture reading to a path,
    ``str(file_path)`` for pypdfium2 - red."""
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL")
    path = _pair(accounts, "f.pdf", "pdf")
    path.write_bytes(_pdf("x"))
    monkeypatch.setattr(pdf_extract, "resolve_ocr_engine", lambda: ("vision", ""))
    monkeypatch.setattr("vaf.core.vision_infer.vision_infer", lambda *_a, **_k: "READ " * 20)
    assert "READ READ" in READERS[reader](path)


def test_a_given_pdf_is_read_from_its_start(accounts):
    """MUTATION: leave out the `seek` in `_pdf_file` - red."""
    given = io.BytesIO(b"%PDF-1.4 and more")
    given.seek(7)
    with pdf_extract._pdf_file(given) as fh:
        assert fh is given and fh.tell() == 0
    assert not given.closed


def _no_pdfplumber(monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError("this engine cannot read it")
    monkeypatch.setattr(pdf_extract, "_extract_pdfplumber", broken)


@pytest.mark.parametrize("engine", ["pdfplumber", "pypdf2"])
def test_a_pdf_is_extracted_from_an_open_file(accounts, monkeypatch, engine):
    """MUTATION: close a given file in `_pdf_file` - red; make a `Path` of whatever comes in
    `extract_pdf_markdown` - red."""
    path = _pair(accounts, "f.pdf", "pdf")
    if engine == "pypdf2":
        pytest.importorskip("PyPDF2")
        _no_pdfplumber(monkeypatch)
    expected = pdf_extract.extract_pdf_markdown(path, ocr_fallback=False)
    assert MINE in expected["markdown"] and expected["method"] == engine
    with open(path, "rb") as fh:
        fh.seek(7)
        assert pdf_extract.extract_pdf_markdown(fh, ocr_fallback=False) == expected
        assert not fh.closed


@pytest.mark.parametrize("engine", ["pdfplumber", "pypdf2"])
def test_a_scanned_pdf_is_read_from_an_open_file(accounts, monkeypatch, engine):
    """The page has no picture of its own, so it is rendered: PyPDF2 and pypdfium2 share the
    one open file. MUTATION: hand pypdfium2 ``str(file_path)`` - red."""
    pytest.importorskip("PyPDF2")
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL")
    if engine == "pypdf2":
        _no_pdfplumber(monkeypatch)
    path = _pair(accounts, "f.pdf", "pdf")
    path.write_bytes(_pdf("x"))                     # too little text: it counts as scanned
    pages = []
    monkeypatch.setattr(pdf_extract, "resolve_ocr_engine", lambda: ("vision", ""))
    monkeypatch.setattr("vaf.core.vision_infer.vision_infer",
                        lambda images, *_a, **_k: pages.append(images[0]) or "READ " * 20)
    with open(path, "rb") as fh:
        result = pdf_extract.extract_pdf_markdown(fh)
        assert not fh.closed
    assert result["used_ocr"] and "READ" in result["markdown"]
    assert pages[0]["data"].startswith(b"\x89PNG") and len(pages) == 1
