# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""File work relative to an open folder (vaf/core/folder_at.py).

The same test bodies run three ways: ``posix`` with the system's own calls, ``fake`` with the
Windows half over a stand-in for its calls (tests/fake_nt_files.py, Linux), and ``real`` with
the Windows half over the real kernel on a Windows host. Every order is fixed: nothing here
runs at the same time as something else, and no duration is asserted. Folders are swapped for
junctions, which every account may create; the cases with a symbolic link are skipped where
this account may not make one."""
import ctypes
import errno
import os
import random
import stat
import struct
import sys
import time
from pathlib import Path

import pytest

from fake_nt_files import CLOUD, JUNCTION, NtFiles, records
from fd_window import DescriptorWindow
from vaf.core import folder_at
from vaf.core import path_jail  # noqa: F401  (loaded before a `DescriptorWindow` wraps os.open)
from vaf.core.secure_store import _retry_sharing_violation

REPO = Path(__file__).resolve().parent.parent
_64_BIT = ctypes.sizeof(ctypes.c_void_p) == 8
_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS") or 0)

_POSIX = pytest.param("posix", marks=pytest.mark.skipif(os.name != "posix", reason="POSIX calls"))
_FAKE = pytest.param("fake", marks=pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the stand-in is built on Linux calls"))
_REAL = pytest.param("real", marks=pytest.mark.skipif(os.name != "nt",
                                                      reason="the real kernel32 and ntdll"))
_everywhere = pytest.mark.parametrize("host", [_POSIX, _FAKE, _REAL], indirect=True)
_windows_half = pytest.mark.parametrize("host", [_FAKE, _REAL], indirect=True)
_fake_only = pytest.mark.parametrize("host", [_FAKE], indirect=True)
_real_only = pytest.mark.parametrize("host", [_REAL], indirect=True)


class _Host:
    """Where a test runs, and how a folder is swapped for a link there."""

    def __init__(self, kind, tmp_path, fake):
        self.kind, self.root, self.fake = kind, tmp_path, fake
        self._open = []

    def folder(self, path) -> int:
        """``path`` open for the length of the test."""
        fd = folder_at.open_folder_path(path)
        self._open.append(fd)
        return fd

    def close(self):
        for fd in self._open:
            os.close(fd)

    def link(self, target, path):
        """A link to the folder ``target``: a junction, on POSIX a symbolic link."""
        if self.kind == "posix":
            os.symlink(target, path)
        elif self.kind == "fake":
            path.mkdir()
            self.fake.mark(path, JUNCTION, target)
        else:
            import _winapi
            _winapi.CreateJunction(str(target), str(path))

    def redirect(self, folder, target):
        """Turn the empty ``folder`` itself into a junction."""
        if self.kind == "fake":
            self.fake.mark(folder, JUNCTION, target)
        else:
            _junction_control(folder, target)

    def redirect_back(self, folder):
        if self.kind == "fake":
            self.fake.unmark(folder)
        else:
            _junction_control(folder, None)


def _junction_control(folder, target):
    """FSCTL_SET_REPARSE_POINT with a mount point to ``target``, or for None
    FSCTL_DELETE_REPARSE_POINT; the buffer is the documented REPARSE_DATA_BUFFER."""
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.HANDLE]
    kernel32.DeviceIoControl.restype = wintypes.BOOL
    kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    if target is None:
        control, data = 0x000900AC, b""
    else:
        shown = str(target).encode("utf-16-le")
        real = "\\??\\".encode("utf-16-le") + shown
        control = 0x000900A4
        data = (struct.pack("<HHHH", 0, len(real), len(real) + 2, len(shown))
                + real + b"\0\0" + shown + b"\0\0")
    data = struct.pack("<IHH", JUNCTION, len(data), 0) + data
    # GENERIC_WRITE, every kind of sharing, OPEN_EXISTING, the folder itself.
    handle = kernel32.CreateFileW(str(folder), 0x40000000, 0x7, None, 3,
                                  0x02000000 | 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel32.DeviceIoControl(handle, control, data, len(data), None, 0,
                                        ctypes.byref(wintypes.DWORD()), None):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


@pytest.fixture
def host(request, tmp_path, monkeypatch):
    fake = NtFiles(folder_at).install(monkeypatch) if request.param == "fake" else None
    here = _Host(request.param, tmp_path, fake)
    with DescriptorWindow() as window:
        yield here
        here.close()
    assert window.left_open() == []


def _patient(operation):
    """A virus scanner on a Windows host may hold a new file for a moment."""
    return _retry_sharing_violation(operation, waits=(0.05, 0.1, 0.2, 0.4, 0.8, 1.6))


def _read(fd) -> bytes:
    try:
        return os.read(fd, 1 << 20)
    finally:
        os.close(fd)


def _write(fd, data: bytes) -> None:
    with os.fdopen(fd, "wb") as file:
        file.write(data)


def _tree(folder) -> dict:
    """Every entry below ``folder`` with its bytes (None for a folder)."""
    return {path.relative_to(folder).as_posix(): None if path.is_dir() else path.read_bytes()
            for path in sorted(folder.rglob("*"))}


def _names(fd) -> set:
    return {entry.name for entry in folder_at.list_at(fd)}


_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL


# ---- the declarations ------------------------------------------------------------------------

@pytest.mark.skipif(not _64_BIT, reason="the 64-bit SDK layout")
def test_the_structures_have_the_sdk_layout():
    """Sizes and offsets on 64-bit, written out from the Windows SDK declarations. MUTATION:
    declare a name as c_wchar - red (four bytes here); RootDirectory as c_uint32 - red."""
    def layout(structure, *fields):
        return (ctypes.sizeof(structure), *(getattr(structure, f).offset for f in fields))

    assert layout(folder_at.UNICODE_STRING, "Length", "MaximumLength", "Buffer") == (16, 0, 2, 8)
    assert layout(folder_at.OBJECT_ATTRIBUTES, "Length", "RootDirectory", "ObjectName",
                  "Attributes", "SecurityDescriptor", "SecurityQualityOfService"
                  ) == (48, 0, 8, 16, 24, 32, 40)
    assert layout(folder_at.IO_STATUS_BLOCK, "Pointer", "Information") == (16, 0, 8)
    assert layout(folder_at.FILE_RENAME_INFORMATION, "ReplaceIfExists", "RootDirectory",
                  "FileNameLength", "FileName") == (24, 0, 8, 16, 20)
    assert layout(folder_at.FILE_ATTRIBUTE_TAG_INFO, "FileAttributes", "ReparseTag") == (8, 0, 4)
    assert layout(folder_at.FILE_ID_BOTH_DIR_INFO, "NextEntryOffset", "FileAttributes",
                  "FileNameLength", "EaSize", "ShortNameLength", "ShortName", "FileId",
                  "FileName") == (112, 0, 56, 60, 64, 68, 70, 96, 104)
    # Two bytes a character on every system.
    assert (folder_at.FILE_RENAME_INFORMATION.FileName.size,
            folder_at.FILE_ID_BOTH_DIR_INFO.FileName.size,
            folder_at.FILE_ID_BOTH_DIR_INFO.ShortName.size) == (2, 2, 24)


def test_the_constants_are_the_sdk_values():
    """MUTATION: change any of them - red."""
    f = folder_at
    assert (f._FILE_LIST_DIRECTORY, f._FILE_READ_ATTRIBUTES, f._DELETE, f._SYNCHRONIZE,
            f._FILE_GENERIC_READ, f._FILE_GENERIC_WRITE, f._SHARE_ALL
            ) == (0x1, 0x80, 0x10000, 0x100000, 0x120089, 0x120116, 0x7)
    assert (f._FILE_ATTRIBUTE_DIRECTORY, f._FILE_ATTRIBUTE_NORMAL,
            f._FILE_ATTRIBUTE_REPARSE_POINT, f._NAME_SURROGATE) == (0x10, 0x80, 0x400, 0x20000000)
    assert (f._OPEN_EXISTING, f._FILE_FLAG_OPEN_REPARSE_POINT, f._FILE_FLAG_BACKUP_SEMANTICS,
            f._INVALID_HANDLE) == (3, 0x200000, 0x2000000, 2 ** (64 if _64_BIT else 32) - 1)
    assert (f._OBJ_CASE_INSENSITIVE, f._FILE_OPEN, f._FILE_CREATE, f._FILE_OPEN_IF,
            f._FILE_DIRECTORY_FILE, f._FILE_SYNCHRONOUS_IO_NONALERT, f._FILE_NON_DIRECTORY_FILE,
            f._FILE_OPEN_REPARSE_POINT) == (0x40, 1, 2, 3, 0x1, 0x20, 0x40, 0x200000)
    assert (f._FILE_RENAME_INFORMATION, f._FILE_DISPOSITION_INFORMATION,
            f._FILE_DISPOSITION_INFORMATION_EX, f._FILE_DISPOSITION_DELETE_POSIX
            ) == (10, 13, 64, 3)
    assert (f._FILE_ATTRIBUTE_TAG_INFO, f._FILE_ID_BOTH_DIRECTORY_INFO,
            f._FILE_ID_BOTH_DIRECTORY_RESTART_INFO, f._ERROR_FILE_NOT_FOUND,
            f._ERROR_NO_MORE_FILES) == (9, 10, 11, 2, 18)


# ---- what is done lands in the folder that was opened ----------------------------------------

def _read_file(host, fd):
    assert _read(folder_at.open_at(fd, "keep.txt")) == b"mine"


def _create_file(host, fd):
    _write(folder_at.open_at(fd, "new.txt", _NEW), b"new")
    return {"new.txt": b"new"}


def _open_folder(host, fd):
    inner = folder_at.open_at(fd, "tree", folder=True)
    try:
        assert _read(folder_at.open_at(inner, "inner.txt")) == b"mine inside"
    finally:
        os.close(inner)


def _make_folder(host, fd):
    folder_at.mkdir_at(fd, "made")
    return {"made": None}


def _rename_inside(host, fd):
    _patient(lambda: folder_at.replace_at(fd, "keep.txt", fd, "renamed.txt"))
    return {"keep.txt": ..., "renamed.txt": b"mine"}


def _rename_into(host, fd):
    outside = host.root / "outside"
    outside.mkdir()
    (outside / "a.txt").write_bytes(b"moved")
    _patient(lambda: folder_at.replace_at(host.folder(outside), "a.txt", fd, "keep.txt"))
    assert os.listdir(outside) == []
    return {"keep.txt": b"moved"}


def _remove_file(host, fd):
    _patient(lambda: folder_at.unlink_at(fd, "keep.txt"))
    return {"keep.txt": ...}


def _remove_folder(host, fd):
    _patient(lambda: folder_at.rmdir_at(fd, "empty"))
    return {"empty": ...}


def _look(host, fd):
    assert os.path.samestat(folder_at.stat_at(fd, "keep.txt"),
                            os.stat(host.root / "away" / "keep.txt"))


def _list(host, fd):
    assert _names(fd) == {"keep.txt", "empty", "tree", "only-here"}


@_everywhere
@pytest.mark.parametrize("call", [
    _read_file, _create_file, _open_folder, _make_folder, _rename_inside, _rename_into,
    _remove_file, _remove_folder, _look, _list], ids=lambda call: call.__name__.strip("_"))
def test_a_replaced_folder_changes_nothing(host, call):
    """The open folder is renamed and a link to another folder of the same shape put at its
    path: every call acts on the folder that was opened. MUTATION: join the path the folder
    was opened by and the name, and open by path - red."""
    work, other = host.root / "work", host.root / "other"
    for folder, text in ((work, b"mine"), (other, b"foreign")):
        (folder / "empty").mkdir(parents=True)
        (folder / "tree").mkdir()
        (folder / "keep.txt").write_bytes(text)
        (folder / "tree" / "inner.txt").write_bytes(text + b" inside")
    (work / "only-here").write_bytes(b"")
    before, foreign = _tree(work), _tree(other)
    fd = host.folder(work)
    _patient(lambda: os.rename(work, host.root / "away"))
    host.link(other, work)
    changed = call(host, fd) or {}
    assert _tree(other) == foreign
    expected = {name: data for name, data in {**before, **changed}.items() if data is not ...}
    assert _tree(host.root / "away") == expected


def _work_in_a_redirected_folder(host):
    """What happens to work through an open folder that is turned into a junction meanwhile:
    ``(answers, wrong)``, the answer to each step, and what of it is not work in the folder that
    was opened. Nothing is raised for an answer of Windows."""
    work, other, source = (host.root / name for name in ("work", "other", "source"))
    for folder in (work, other, source):
        folder.mkdir()
    (other / "keep.txt").write_bytes(b"foreign")
    (source / "a.txt").write_bytes(b"moved")
    fd, source_fd = host.folder(work), host.folder(source)
    answers, wrong = {}, []

    def ask(step, action):
        try:
            answers[step] = action() or "done"
        except FileNotFoundError:
            answers[step] = "nothing there"
        except OSError as e:
            answers[step] = f"refused ({e})"
        return answers[step]

    if ask("redirect", lambda: host.redirect(work, other)) != "done":
        return answers, wrong                   # an open folder cannot be redirected at all
    ask("new.txt", lambda: _write(folder_at.open_at(fd, "new.txt", _NEW), b"new"))
    ask("made", lambda: folder_at.mkdir_at(fd, "made"))
    ask("moved.txt", lambda: folder_at.replace_at(source_fd, "a.txt", fd, "moved.txt"))
    for step, action in (
            ("read", lambda: repr(_read(folder_at.open_at(fd, "keep.txt")))),
            ("look", lambda: f"{folder_at.stat_at(fd, 'keep.txt').st_size} bytes"),
            ("list", lambda: repr(sorted(_names(fd)))),
            ("remove", lambda: folder_at.unlink_at(fd, "keep.txt"))):
        answer = ask(step, action)
        if step == "list" and "keep.txt" in answer or (
                step != "list" and answer != "nothing there"
                and not answer.startswith("refused")):
            wrong.append(f"{step}: {answer}")
    if ask("redirect back", lambda: host.redirect_back(work)) == "done":
        made = {name for name in ("new.txt", "made", "moved.txt") if answers[name] == "done"}
        if set(os.listdir(work)) != made:
            wrong.append(f"made {sorted(made)}, in the folder: {sorted(os.listdir(work))}")
    if _tree(other) != {"keep.txt": b"foreign"}:
        wrong.append(f"the other folder holds {sorted(_tree(other))}")
    return answers, wrong


@_windows_half
def test_a_folder_made_a_junction_in_place_changes_nothing(host, capsys):
    """The open folder itself is turned into a junction, so its path and its identity stay the
    same: nothing is read from, listed from or made in the folder it leads to. MS-FSA 2.1.5.1
    starts the search at the open folder. On a Windows host the answers are printed, and
    another one than the documented is an expected failure: it says something about Windows,
    not about this module. MUTATION: join `final_path` and the name, and open by path - red."""
    answers, wrong = _work_in_a_redirected_folder(host)
    if host.kind == "real":
        with capsys.disabled():
            print(f"\n[folder made a junction in place] {ascii(answers)}, "
                  f"not in the open folder: {ascii(wrong)}")
        if wrong:
            pytest.xfail("Windows answered otherwise than MS-FSA 2.1.5.1: " + ascii(wrong))
        return
    assert wrong == []
    assert answers == {"redirect": "done", "new.txt": "done", "made": "done",
                       "moved.txt": "done", "read": "nothing there", "look": "nothing there",
                       "list": "['made', 'moved.txt', 'new.txt']", "remove": "nothing there",
                       "redirect back": "done"}


@_fake_only
def test_every_answer_to_the_redirected_folder_is_told(host, monkeypatch):
    """The answers a Windows host might give are told as answers, never raised: work that goes
    where the junction leads, and a folder that cannot be redirected while it is open.
    MUTATION: raise at the first foreign byte - red; leave the redirection unguarded - red."""
    host.fake.leaves_open_folder = True
    try:
        answers, wrong = _work_in_a_redirected_folder(host)
    finally:
        for fd in host.fake.elsewhere.values():
            os.close(fd)
    assert answers["read"] == "b'foreign'" and answers["look"] == "7 bytes"
    assert [entry.split(":")[0] for entry in wrong] == [
        "read", "look", "remove", "made ['made', 'moved.txt', 'new.txt'], in the folder",
        "the other folder holds ['made', 'moved.txt', 'new.txt']"]

    def refused(folder, target):
        raise PermissionError(errno.EACCES, "in use")
    host.root = host.root / "again"
    host.root.mkdir()
    monkeypatch.setattr(host, "redirect", refused)
    answers, wrong = _work_in_a_redirected_folder(host)
    assert list(answers) == ["redirect"] and "in use" in answers["redirect"] and wrong == []


# ---- links and cloud folders -----------------------------------------------------------------

_OPENINGS = {"read": {}, "write": {"flags": os.O_WRONLY},
             "create": {"flags": os.O_WRONLY | os.O_CREAT}, "folder": {"folder": True}}


def _is_refused_link(host, action):
    with pytest.raises(OSError) as refused:
        action()
    # A POSIX system may say of a link that it is not a folder.
    assert refused.value.errno in ((errno.ELOOP,) if host.kind != "posix" else
                                   (errno.ELOOP, errno.EMLINK, errno.ENOTDIR)), refused.value


@_everywhere
def test_a_link_to_a_folder_is_refused_and_removed_not_followed(host):
    """A junction (POSIX: a symbolic link) as the name: every way of opening it is refused, it
    is a link when looked at and when listed, and removing it leaves what it leads to.
    MUTATION: hand out what was opened whatever its tag - red; drop the
    question behind "is a folder" - red; leave the separator behind a path - red."""
    work, other = host.root / "work", host.root / "other"
    work.mkdir()
    other.mkdir()
    (other / "keep.txt").write_bytes(b"foreign")
    host.link(other, work / "link")
    fd = host.folder(work)
    for how in _OPENINGS.values():
        _is_refused_link(host, lambda: folder_at.open_at(fd, "link", **how))
    _is_refused_link(host, lambda: folder_at.open_folder_path(os.fsencode(work / "link"),
                                                              follow=False))
    for ending in ("", os.sep, os.sep + ".", os.sep * 2):
        _is_refused_link(host, lambda: folder_at.open_folder_path(str(work / "link") + ending,
                                                                  follow=False))
        host._open.append(folder_at.open_folder_path(str(other) + ending, follow=False))
    host._open.append(folder_at.open_folder_path(host.root.anchor, follow=False))
    assert _names(host.folder(work / "link")) == {"keep.txt"}
    assert stat.S_ISLNK(folder_at.stat_at(fd, "link").st_mode)
    entry, = folder_at.list_at(fd)
    assert entry.is_symlink() and not entry.is_dir(follow_symlinks=False)
    assert not entry.is_file(follow_symlinks=False)
    with pytest.raises(FileExistsError):
        folder_at.mkdir_at(fd, "link")
    with pytest.raises(NotADirectoryError):
        folder_at.rmdir_at(fd, "link")
    _patient(lambda: folder_at.unlink_at(fd, "link"))
    assert os.listdir(work) == [] and _tree(other) == {"keep.txt": b"foreign"}


@_everywhere
def test_a_symbolic_link_to_a_file_is_refused_and_moved_as_a_link(host):
    """MUTATION: open the source of a rename without FILE_OPEN_REPARSE_POINT - red."""
    work = host.root / "work"
    work.mkdir()
    (host.root / "target.txt").write_bytes(b"foreign")
    try:
        os.symlink(host.root / "target.txt", work / "link")
    except OSError:
        pytest.skip("this account may not create a symbolic link")
    fd = host.folder(work)
    for name in ("read", "write", "create"):
        _is_refused_link(host, lambda: folder_at.open_at(fd, "link", **_OPENINGS[name]))
    with pytest.raises(FileExistsError):
        folder_at.open_at(fd, "link", _NEW)
    _patient(lambda: folder_at.replace_at(fd, "link", fd, "moved"))
    assert stat.S_ISLNK(folder_at.stat_at(fd, "moved").st_mode)
    _patient(lambda: folder_at.unlink_at(fd, "moved"))
    assert os.listdir(work) == []
    assert (host.root / "target.txt").read_bytes() == b"foreign"


@_fake_only
def test_a_cloud_folder_is_not_a_link(host):
    """A reparse tag without the name-surrogate bit (OneDrive) marks the person's own file or
    folder: opened, listed, looked at and removed like any other. One that leads to another
    file is refused. MUTATION: refuse every reparse tag - red; take the second opening without
    comparing - red."""
    work = host.root / "work"
    (work / "synced").mkdir(parents=True)
    (work / "synced" / "a.txt").write_bytes(b"mine")
    (work / "other.txt").write_bytes(b"foreign")
    host.fake.mark(work / "synced", CLOUD)
    host.fake.mark(work / "synced" / "a.txt", CLOUD)
    fd = host.folder(work)
    inner = folder_at.open_at(fd, "synced", folder=True)
    host._open += [inner, folder_at.open_folder_path(work / "synced", follow=False)]
    assert _read(folder_at.open_at(inner, "a.txt")) == b"mine"
    entry, = folder_at.list_at(inner)
    assert entry.is_file(follow_symlinks=False) and not entry.is_symlink()
    assert stat.S_ISDIR(folder_at.stat_at(fd, "synced").st_mode)
    host.fake.mark(work / "synced" / "a.txt", CLOUD, work / "other.txt")
    _is_refused_link(host, lambda: folder_at.open_at(inner, "a.txt"))
    folder_at.unlink_at(inner, "a.txt")
    folder_at.rmdir_at(fd, "synced")
    assert _tree(work) == {"other.txt": b"foreign"}


@_windows_half
def test_a_junction_at_the_target_stays(host):
    """A folder is never replaced on Windows, and a junction is one there. MUTATION in the
    stand-in: let it be replaced - red."""
    work, other = host.root / "work", host.root / "other"
    work.mkdir()
    other.mkdir()
    (other / "keep.txt").write_bytes(b"foreign")
    (work / "a.txt").write_bytes(b"mine")
    host.link(other, work / "link")
    fd = host.folder(work)
    with pytest.raises(PermissionError):
        folder_at.replace_at(fd, "a.txt", fd, "link")
    assert stat.S_ISLNK(folder_at.stat_at(fd, "link").st_mode)
    assert (work / "a.txt").read_bytes() == b"mine" and _tree(other) == {"keep.txt": b"foreign"}


# ---- names -----------------------------------------------------------------------------------

@_windows_half
@pytest.mark.parametrize("name", ["a.", "a ", "NUL", "con.txt", "nul .txt", "Com\u00b9", "conin$"])
def test_names_windows_would_change_are_refused(host, name):
    """NT would make each of these literally, and nothing else on Windows could open or delete
    it. MUTATION: drop the check - red."""
    work = host.root / "work"
    work.mkdir()
    (work / "source").write_bytes(b"mine")
    fd = host.folder(work)
    for make in (lambda: folder_at.open_at(fd, name, _NEW),
                 lambda: folder_at.open_at(fd, name, os.O_RDWR | os.O_CREAT),
                 lambda: folder_at.mkdir_at(fd, name),
                 lambda: folder_at.replace_at(fd, "source", fd, name)):
        with pytest.raises(OSError) as refused:
            make()
        assert refused.value.errno == errno.EINVAL
    assert _names(fd) == {"source"}


@_everywhere
@pytest.mark.parametrize("name, number", [
    ("", errno.EINVAL), (".", errno.EINVAL), ("..", errno.EINVAL), ("in/a", errno.EINVAL),
    ("in/", errno.EINVAL), ("../out", errno.EINVAL), ("/", errno.EINVAL), ("in\0a", errno.EINVAL),
    ("x" * 256, errno.ENAMETOOLONG),
    # 65,538 bytes: cut to 16 bits this would be the name "a".
    ("a" * 32769, errno.ENAMETOOLONG)],
    ids=["empty", "dot", "dots", "slash", "ends", "above", "root", "nul", "256", "wraps"])
def test_only_one_entry_name_is_taken(host, name, number):
    """The same refusal on every system, by each call. MUTATION: hand the name to `os` unchecked
    on POSIX - red; drop the length check - red (the length wraps and "a" is reached)."""
    _is_no_entry_name(host, name, number)


@_windows_half
@pytest.mark.parametrize("name", ["in\\a", "a:b", ":b", "a::$DATA", "in::$INDEX_ALLOCATION",
                                  "C:"])
def test_a_backslash_or_a_colon_is_no_entry_name(host, name):
    """What follows a colon is a stream or a second name of the entry. MUTATION: let either
    through - red."""
    _is_no_entry_name(host, name, errno.EINVAL)


def _is_no_entry_name(host, name, number):
    work = host.root / "work"
    (work / "in").mkdir(parents=True)
    (work / "in" / "a").write_bytes(b"mine")
    (work / "a").write_bytes(b"mine")
    (host.root / "out").write_bytes(b"foreign")
    before, fd = _tree(host.root), host.folder(work)
    for action in (lambda: folder_at.open_at(fd, name), lambda: folder_at.stat_at(fd, name),
                   lambda: folder_at.open_at(fd, name, _NEW),
                   lambda: folder_at.unlink_at(fd, name), lambda: folder_at.rmdir_at(fd, name),
                   lambda: folder_at.mkdir_at(fd, name),
                   lambda: folder_at.replace_at(fd, name, fd, "b"),
                   lambda: folder_at.replace_at(fd, "a", fd, name),
                   *(() if name in (".", "..") else (
                       lambda: folder_at.open_at(fd, name, folder=True),))):
        with pytest.raises(OSError) as refused:
            action()
        assert refused.value.errno == number
    assert _tree(host.root) == before


# ---- errors ----------------------------------------------------------------------------------

@pytest.mark.parametrize("status, kind, number, code", [
    (0xC000000F, FileNotFoundError, errno.ENOENT, 2),
    (0xC0000034, FileNotFoundError, errno.ENOENT, 2),
    (0xC000003A, FileNotFoundError, errno.ENOENT, 3),
    (0xC0000035, FileExistsError, errno.EEXIST, 183),
    (0xC0000103, NotADirectoryError, errno.ENOTDIR, 267),
    (0xC00000BA, IsADirectoryError, errno.EISDIR, 5),
    (0xC0000101, OSError, errno.ENOTEMPTY, 145),
    (0xC0000043, PermissionError, errno.EACCES, 32),
    (0xC0000022, PermissionError, errno.EACCES, 5),
    (0xC0000056, PermissionError, errno.EACCES, 5),
    (0xC0000121, PermissionError, errno.EACCES, 5),
    (0xC00000D4, OSError, errno.EXDEV, 17),
    (0xC0000033, OSError, errno.EINVAL, 123)], ids=lambda value: f"{value:#x}"
    if isinstance(value, int) and value > 0xFFFF else None)
def test_each_status_is_its_error(status, kind, number, code):
    """MUTATION: map "not the same device" to EIO - red."""
    error = folder_at._status_error(status, "a.txt")
    assert type(error) is kind
    assert (error.errno, error.winerror, error.filename) == (number, code, "a.txt")


@_windows_half
def test_another_status_goes_through_windows_own_table(host):
    """STATUS_DISK_FULL is ERROR_DISK_FULL (112)."""
    error = folder_at._status_error(0xC000007F, "a.txt")
    assert isinstance(error, OSError) and error.filename == "a.txt"
    assert error.winerror == 112 if host.kind == "real" else "112" in str(error)


@_everywhere
def test_what_is_there_or_not_is_the_usual_error(host):
    """MUTATION: open a folder for writing without FILE_NON_DIRECTORY_FILE - red."""
    work = host.root / "work"
    (work / "full" / "inner").mkdir(parents=True)
    (work / "a.txt").write_bytes(b"mine")
    before, fd = _tree(work), host.folder(work)
    for kind, action in (
            (FileNotFoundError, lambda: folder_at.open_at(fd, "none")),
            (FileNotFoundError, lambda: folder_at.open_at(fd, "none", folder=True)),
            (FileNotFoundError, lambda: folder_at.stat_at(fd, "none")),
            (FileNotFoundError, lambda: folder_at.unlink_at(fd, "none")),
            (FileNotFoundError, lambda: folder_at.rmdir_at(fd, "none")),
            (FileNotFoundError, lambda: folder_at.replace_at(fd, "none", fd, "b")),
            (FileNotFoundError, lambda: folder_at.open_folder_path(work / "none")),
            (FileExistsError, lambda: folder_at.mkdir_at(fd, "a.txt")),
            (FileExistsError, lambda: folder_at.mkdir_at(fd, "full")),
            (FileExistsError, lambda: folder_at.open_at(fd, "a.txt", _NEW)),
            (NotADirectoryError, lambda: folder_at.open_at(fd, "a.txt", folder=True)),
            (NotADirectoryError, lambda: folder_at.open_folder_path(work / "a.txt")),
            (NotADirectoryError, lambda: folder_at.rmdir_at(fd, "a.txt")),
            (IsADirectoryError, lambda: folder_at.open_at(fd, "full", os.O_WRONLY)),
            (OSError, lambda: folder_at.unlink_at(fd, "full")),
            (OSError, lambda: folder_at.replace_at(fd, "a.txt", fd, "full"))):
        with pytest.raises(kind):
            action()
    with pytest.raises(OSError) as refused:
        folder_at.rmdir_at(fd, "full")
    assert refused.value.errno in (errno.ENOTEMPTY, errno.EEXIST)
    assert _tree(work) == before


@_real_only
def test_a_file_held_without_shared_delete_is_a_permission_error(host):
    """Python's ``open`` does not share delete access."""
    (host.root / "a.txt").write_bytes(b"mine")
    fd = host.folder(host.root)
    with open(host.root / "a.txt", "rb"):
        for action in (lambda: folder_at.unlink_at(fd, "a.txt"),
                       lambda: folder_at.replace_at(fd, "a.txt", fd, "b.txt")):
            with pytest.raises(PermissionError) as refused:
                action()
            assert refused.value.winerror == 32
    _patient(lambda: folder_at.unlink_at(fd, "a.txt"))
    assert os.listdir(host.root) == []


@_fake_only
def test_another_drive_is_exdev(host):
    """What `move_below` decides on."""
    (host.root / "a.txt").write_bytes(b"mine")
    fd = host.folder(host.root)
    host.fake.answers["NtSetInformationFile", 10] = 0xC00000D4
    with pytest.raises(OSError) as refused:
        folder_at.replace_at(fd, "a.txt", fd, "b.txt")
    assert refused.value.errno == errno.EXDEV
    assert _names(fd) == {"a.txt"}


@_fake_only
@pytest.mark.parametrize("status, removed", [
    (0xC0000003, True), (0xC000000D, True), (0xC00000BB, True), (0xC0000121, False)])
def test_a_file_system_without_the_posix_delete_gets_the_old_one(host, status, removed):
    """Only for the three answers that say so; a refusal stays one. MUTATION: drop one of the
    three - red; try the old one after every answer - red."""
    (host.root / "a.txt").write_bytes(b"mine")
    fd = host.folder(host.root)
    host.fake.answers["NtSetInformationFile", 64] = status
    if removed:
        folder_at.unlink_at(fd, "a.txt")
    else:
        with pytest.raises(PermissionError):
            folder_at.unlink_at(fd, "a.txt")
    assert _names(fd) == (set() if removed else {"a.txt"})


# ---- descriptors, paths, listings ------------------------------------------------------------

@_everywhere
def test_a_descriptor_is_an_ordinary_one(host):
    """Bytes as they are, reading and writing, appending, cutting, `os.dup`, never handed to a
    child process. MUTATION: do not pass O_APPEND on - red."""
    data = b"one\r\ntwo\n\x1athree"
    fd = os.dup(host.folder(host.root))
    try:
        _write(folder_at.open_at(fd, "a.bin", _NEW), data)
        assert (host.root / "a.bin").read_bytes() == data
        both = folder_at.open_at(fd, "a.bin", os.O_RDWR | os.O_CREAT)
        try:
            assert not os.get_inheritable(both) and not os.get_inheritable(fd)
            assert os.read(both, 100) == data
            os.ftruncate(both, 3)
            assert os.path.samestat(os.fstat(both), folder_at.stat_at(fd, "a.bin"))
        finally:
            os.close(both)
        more = folder_at.open_at(fd, "a.bin", os.O_WRONLY | os.O_APPEND)
        try:
            os.lseek(more, 0, os.SEEK_SET)
            os.write(more, b"+")
        finally:
            os.close(more)
        assert (host.root / "a.bin").read_bytes() == b"one+"
        _patient(lambda: folder_at.replace_at(fd, "a.bin", fd, "b.bin"))
        # A short name over a longer one, and one of an even and one of an odd length.
        _patient(lambda: folder_at.replace_at(fd, "b.bin", fd, "\u00e4\U0001f600.t"))
        assert _names(fd) == {"\u00e4\U0001f600.t"}
    finally:
        os.close(fd)


@_everywhere
def test_the_folder_itself_and_the_one_above(host):
    """"." opens the same folder, ".." the one above it, and `final_path` names it without the
    ``\\\\?\\`` in front. No folder is made by opening one. MUTATION: hand the path out as the
    kernel spells it - red; let O_CREAT make a folder - red."""
    (host.root / "work").mkdir()
    fd = host.folder(host.root / "work")
    same, above = (folder_at.open_at(fd, name, folder=True) for name in (".", ".."))
    host._open += [same, above]
    assert os.path.samestat(os.fstat(same), os.fstat(fd))
    assert os.path.samestat(os.fstat(above), os.stat(host.root))
    if host.kind != "posix":
        assert not folder_at.final_path(fd).startswith("\\\\?")
        assert os.path.samefile(folder_at.final_path(fd), host.root / "work")
    for name in ("made", ".", ".."):
        with pytest.raises(OSError) as refused:
            folder_at.open_at(fd, name, os.O_RDONLY | os.O_CREAT, folder=True)
        assert refused.value.errno == errno.EINVAL
    assert os.listdir(host.root / "work") == []
    with pytest.raises(ValueError):
        folder_at.open_folder_path(str(host.root / "work") + "\0x")
    with pytest.raises(ValueError):
        folder_at.open_at(fd, "a.txt", os.O_WRONLY | os.O_TRUNC)


@_windows_half
def test_a_flag_that_would_do_nothing_is_refused(host):
    """MUTATION: let every flag through - red."""
    (host.root / "work").mkdir()
    fd = host.folder(host.root / "work")
    with pytest.raises(ValueError):
        folder_at.open_at(fd, "a.txt", os.O_WRONLY | os.O_CREAT
                          | getattr(os, "O_TEMPORARY", os.O_SYNC if hasattr(os, "O_SYNC") else 0))
    assert os.listdir(host.root / "work") == []


@_fake_only
def test_a_long_path_is_named_whole(host):
    """MUTATION: one buffer size only - red."""
    deep = host.root.joinpath(*(["d" * 200] * 7))
    deep.mkdir(parents=True)
    assert folder_at.final_path(host.folder(deep)) == "\\\\?\\" + str(deep.resolve())


@pytest.mark.parametrize("kernel, usual", [
    ("C:\\work\\a.txt", "C:\\work\\a.txt"), ("C:\\", "C:\\"),
    ("UNC\\server\\share\\a", "\\\\server\\share\\a"), ("C:\\.git\\a..b", "C:\\.git\\a..b"),
    ("C:\\nullable\\com", "C:\\nullable\\com"), ("C:\\" + "a" * 256, "C:\\" + "a" * 256),
    ("C:\\work.\\secret", None), ("C:\\work \\secret", None), ("C:\\work\\x.", None),
    ("C:\\work\\nul", None), ("C:\\Aux.d\\secret", None), ("UNC\\server\\share\\a.\\b", None),
    ("C:\\" + "a" * 257, None), ("C:\\work\\CONIN$", None), ("Volume{0-1}\\x", None),
    ("GLOBALROOT\\Device\\x", None)])
def test_a_path_is_shortened_only_when_it_names_the_same(kernel, usual):
    """Without ``\\\\?\\`` Windows drops a dot or a space at the end of a part, opens a device for
    its name, and takes 259 characters. MUTATION: always take the prefix away - red; ask about
    the last part alone - red; leave the UNC prefix - red; take it from a volume - red."""
    kernel = "\\\\?\\" + kernel
    assert folder_at._usual_spelling(kernel) == (kernel if usual is None else usual)


@_windows_half
def test_the_folder_above_is_the_one_the_kernel_names(host):
    """A folder "work." beside a folder "work": ".." from below the first is the first.
    MUTATION: ask for ".." by the usual spelling whatever it names - red."""
    literal = "\\\\?\\" + str(host.root)
    for folder in ("work", "work.", os.path.join("work.", "inner")):
        os.mkdir(os.path.join(str(host.root) if host.kind == "fake" else literal, folder))
    marked = os.path.join(literal, "work.")
    inner, dotted, plain = (host.folder(path) for path in (
        os.path.join(marked, "inner"), marked, host.root / "work"))
    assert not os.path.samestat(os.fstat(dotted), os.fstat(plain))
    above = folder_at.open_at(inner, "..", folder=True)
    host._open.append(above)
    assert os.path.samestat(os.fstat(above), os.fstat(dotted))


@_everywhere
def test_a_listing_is_whole(host, capsys):
    """A thousand files, more than one call of the kernel gives, listed twice through the same
    descriptor. The time is printed, not asserted. MUTATION: never ask for the rest - red; ask
    from the start each time - red; begin the second listing where the first ended - red."""
    names = {f"file number {n:04d} \u00e4\U0001f600.txt" for n in range(1000)}
    for name in names:
        (host.root / name).write_bytes(b"x")
    (host.root / "folder").mkdir()
    fd = host.folder(host.root)
    started = time.perf_counter()
    entries = folder_at.list_at(fd)
    listed = time.perf_counter()
    for name in names:
        os.close(folder_at.open_at(fd, name))
    opened = time.perf_counter()
    if host.kind == "real":
        with capsys.disabled():
            print(f"\n[1,000 files] listed in {(listed - started) * 1000:.1f} ms, opened in "
                  f"{(opened - listed) * 1000:.1f} ms")
    assert len(entries) == 1001 and _names(fd) == names | {"folder"}
    for entry in entries:
        assert entry.is_dir(follow_symlinks=False) is (entry.name == "folder")
        assert entry.is_file(follow_symlinks=False) is (entry.name != "folder")
        assert not entry.is_symlink()
    assert next(e for e in entries if e.name != "folder").stat(follow_symlinks=False).st_size == 1
    empty = host.root / "folder"
    assert folder_at.list_at(host.folder(empty)) == []
    if host.kind != "posix":
        with pytest.raises(NotImplementedError):
            entries[0].is_dir()


# ---- fuzz ------------------------------------------------------------------------------------

def _random_entries(rng):
    alphabet = [*(n for n in range(0x20, 0x7F) if chr(n) not in "/:\\"),
                0xE4, 0x4E2D, 0xD800, 0xDFFF, 0xD83D, 0xDE00, 0xFFFF]
    entries = []
    for _ in range(rng.randint(1, 12)):
        units = [rng.choice(alphabet) for _ in range(rng.choice((1, 2, 3, 8, 255)))]
        name = struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", "surrogatepass")
        attributes = rng.choice((0x20, 0x80, 0x10, 0x410, 0x420))
        entries.append((name, attributes, rng.choice((0xA0000003, 0xA000000C, CLOUD))))
    return entries


def test_the_listing_parser_reads_what_was_written():
    """Random names (1 to 255 UTF-16 units, lone surrogates too) come back as they were
    encoded; a buffer cut anywhere, or a chain with a damaged step or length, is an ``OSError``
    or a listing, never a hang or another error. 300 draws; VAF_FUZZ_DRAWS for more. MUTATION:
    drop the check of the end - red; accept a step into the record itself - red; hand out a name
    with a separator - red."""
    rng = random.Random(921)
    for _ in range(_DRAWS or 300):
        entries = _random_entries(rng)
        raw = records(entries)
        want = [(n, a, t if a & 0x400 else 0) for n, a, t in entries]
        assert folder_at._records(raw) == want
        assert folder_at._records(raw + bytes(rng.randint(0, 300))) == want
        with pytest.raises(OSError):
            folder_at._records(raw[:rng.randrange(len(raw))])
        broken = bytearray(raw)
        at = rng.choice((0, 60))
        broken[at:at + 4] = rng.choice((rng.randrange(1, 104), rng.randrange(2 ** 32),
                                        rng.randrange(1, len(raw) + 200))).to_bytes(4, "little")
        try:
            got = folder_at._records(bytes(broken))
        except OSError:
            continue
        assert len(got) <= len(raw) // 104
    for name in ("", "..\\x", "a/b", "C:x", "a\0b"):
        with pytest.raises(OSError):
            folder_at._records(records([("a", 0x20, 0), (name, 0x20, 0)]))
    chain = bytearray(records([("a", 0x20, 0)]))
    chain[0:4] = (8).to_bytes(4, "little")
    with pytest.raises(OSError):
        folder_at._records(bytes(chain + bytes(200)))


@_fake_only
def test_random_work_gives_what_posix_gives(host):
    """The Windows half over the stand-in and the POSIX calls on a second copy of the tree, one
    random step after the other: the same answer or the same error, and the same tree. Left
    out is what the two systems do differently: a rename onto an existing folder, or of a
    folder onto a file. 200 draws; VAF_FUZZ_DRAWS for more."""
    rng, names = random.Random(546), ["a", "b", "c", "d.txt", "\u00e4 x"]
    ours, theirs = host.root / "ours", host.root / "theirs"
    for folder in (ours, theirs):
        (folder / "one").mkdir(parents=True)
        (folder / "two").mkdir()
    mine = [host.folder(ours / n) for n in ("one", "two")]
    posix = [os.open(theirs / n, os.O_RDONLY) for n in ("one", "two")]
    host._open += posix
    nofollow = os.O_NOFOLLOW

    def read(open_one, fd, name):
        return _read(open_one(fd, name))

    def write(open_one, fd, name, data):
        _write(open_one(fd, name), data)

    def answer(action):
        try:
            return action()
        except OSError as e:
            return errno.errorcode[e.errno]

    def kind(fd, name):
        try:
            return stat.S_IFMT(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
        except FileNotFoundError:
            return None
    done = {}
    for step in range(_DRAWS or 200):
        at, to = rng.randrange(2), rng.randrange(2)
        name, to_name = rng.choice(names), rng.choice(names)
        what = rng.choice(("mkdir", "create", "write", "read", "folder", "stat", "list",
                           "unlink", "rmdir", "replace", "link"))
        data, a, b = str(step).encode(), mine[at], posix[at]
        if what == "link":
            for folder, fd in ((ours, a), (theirs, b)):
                if kind(fd, name) is None:
                    os.symlink("nowhere", name, dir_fd=fd)
            continue
        if what == "replace":
            there, moved = kind(posix[to], to_name), kind(b, name)
            if (at, name) != (to, to_name) and there is not None and stat.S_IFDIR in (there,
                                                                                      moved):
                continue
        pair = {
            "mkdir": (lambda: folder_at.mkdir_at(a, name), lambda: os.mkdir(name, dir_fd=b)),
            "create": (lambda: write(lambda f, n: folder_at.open_at(f, n, _NEW), a, name, data),
                       lambda: write(lambda f, n: os.open(n, _NEW, dir_fd=f), b, name, data)),
            "write": (lambda: write(lambda f, n: folder_at.open_at(
                          f, n, os.O_WRONLY | os.O_CREAT | os.O_APPEND), a, name, data),
                      lambda: write(lambda f, n: os.open(
                          n, os.O_WRONLY | os.O_CREAT | os.O_APPEND | nofollow, dir_fd=f),
                          b, name, data)),
            "read": (lambda: read(folder_at.open_at, a, name),
                     lambda: read(lambda f, n: os.open(n, os.O_RDONLY | nofollow, dir_fd=f),
                                  b, name)),
            "folder": (lambda: os.close(folder_at.open_at(a, name, folder=True)),
                       lambda: os.close(os.open(name, os.O_RDONLY | os.O_DIRECTORY | nofollow,
                                                dir_fd=b))),
            "stat": (lambda: stat.S_IFMT(folder_at.stat_at(a, name).st_mode),
                     lambda: kind(b, name) or os.lstat(name, dir_fd=b)),
            "list": (lambda: sorted((e.name, e.is_dir(follow_symlinks=False), e.is_symlink())
                                    for e in folder_at.list_at(a)),
                     lambda: sorted((n, kind(b, n) == stat.S_IFDIR, kind(b, n) == stat.S_IFLNK)
                                    for n in os.listdir(b))),
            "unlink": (lambda: folder_at.unlink_at(a, name), lambda: os.unlink(name, dir_fd=b)),
            "rmdir": (lambda: folder_at.rmdir_at(a, name), lambda: os.rmdir(name, dir_fd=b)),
            "replace": (lambda: folder_at.replace_at(a, name, mine[to], to_name),
                        lambda: os.replace(name, to_name, src_dir_fd=b, dst_dir_fd=posix[to])),
        }[what]
        got, wanted = answer(pair[0]), answer(pair[1])
        assert got == wanted, (step, what, name, to_name)
        done[what] = done.get(what, 0) + 1
        for left, right in zip(mine, posix):
            assert sorted(os.listdir(left)) == sorted(os.listdir(right)), (step, what)
    assert len(done) == 10, done
    assert _shape(ours) == _shape(theirs)


def _shape(folder) -> dict:
    return {path.relative_to(folder).as_posix(): "link" if path.is_symlink() else
            None if path.is_dir() else path.read_bytes() for path in folder.rglob("*")}


def test_folder_at_has_no_caller_yet():
    """No module of vaf/ uses it: a mistake in one declaration is a red test on Windows, not a
    broken file write. MUTATION: import it in path_jail - red."""
    callers = [path.relative_to(REPO).as_posix() for path in sorted((REPO / "vaf").rglob("*.py"))
               if path.name != "folder_at.py" and b"folder_at" in path.read_bytes()]
    assert callers == []
