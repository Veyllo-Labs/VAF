# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""File work relative to an open folder, by one entry name, on every system.

An open folder is a file descriptor. What is done through it reaches that folder, whatever is
at the folder's path by then. On POSIX each function is the ``os`` call with ``dir_fd``; Python
has none of that on Windows, where the same calls are made here through ``NtCreateFile`` and
``NtSetInformationFile`` with ``RootDirectory``. A descriptor from here is an ordinary one on
both: `os.fstat`, `os.dup`, `os.fdopen` and `os.close` work on it.

A name is one entry of the folder: an empty one, "." and "..", and one with a separator or a
NUL are ``EINVAL`` on every system. So is "." or ".." where no folder is asked for.

- `open_folder_path(path, follow=True)`: a folder by its path, where such work begins.
- `open_at(fd, name, flags, perm, folder)`: a file, or with ``folder`` a folder. A link as the
  name is ``ELOOP`` and never followed. "." opens the same folder again, ".." the one above it
  (on Windows by path, so the caller compares it with the folder it expects).
- `mkdir_at`, `stat_at` (a link answers for itself), `list_at`, `replace_at`, `unlink_at` (a
  file or a link), `rmdir_at` (an empty folder).
- `final_path(fd)`: the kernel's path of an open file or folder. Windows only; the other
  systems have their own answer in `vaf.core.path_jail`.

On Windows:

- A junction counts as a link everywhere here, like a symbolic link: both carry a reparse tag
  with the name-surrogate bit. Other tags (OneDrive, deduplication) mark the person's own files
  and folders. Those are opened once more in the ordinary way, so their content is there, and
  taken only when that is the same file.
- Everything is opened with all three kinds of sharing, so no other program is held up.
- A ":" is refused in every name: what follows it is a stream, or a second name of the same
  entry (``a::$DATA``). Streams, ``Zone.Identifier`` among them, are not reached from here.
- NT takes a name literally where the rest of Windows drops a trailing dot or space or opens a
  device. A name of that kind is refused when it would be created: Explorer could not delete
  the entry.
- An entry also answers to its short name (``LONGFI~1``), for making and replacing too. What a
  caller judges is the opened file, not the name it asked for.
- ``perm`` has no effect, and a read-only file cannot be removed or replaced, as with
  `os.unlink` and `os.replace`.
- NAMED BOUNDARY: the second opening of a file with a tag that is no link goes by its name and
  follows what is there by then. Another file is refused, but it was opened, on a server
  possibly.
- On a network drive the path is put together again on its way to the server, so there these
  calls promise what a call by path promises.

Every call goes through `_ntdll`, `_kernel32`, `_crt` and `_last_error`, which the tests replace
to run the Windows half elsewhere. The structures are laid out as the Windows SDK declares them
on 64-bit, with names as UTF-16 bytes: ``c_wchar`` has two bytes on Windows and four elsewhere.
"""
from __future__ import annotations

import ctypes
import errno
import functools
import operator
import os
import stat
import struct
from typing import List, Optional, Tuple

__all__ = ["final_path", "list_at", "mkdir_at", "open_at", "open_folder_path", "replace_at",
           "rmdir_at", "stat_at", "unlink_at"]

# Asked at call time, so a test can take the Windows half on another system.
_WINDOWS = os.name == "nt"

# Access rights (winnt.h).
_FILE_LIST_DIRECTORY = 0x0001
_FILE_READ_ATTRIBUTES = 0x0080
_DELETE = 0x00010000
_SYNCHRONIZE = 0x00100000
_FILE_GENERIC_READ = 0x00120089
_FILE_GENERIC_WRITE = 0x00120116
_SHARE_ALL = 0x7                                # read, write, delete
_FILE_ATTRIBUTE_DIRECTORY = 0x0010
_FILE_ATTRIBUTE_NORMAL = 0x0080
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_NAME_SURROGATE = 0x20000000                    # the bit IsReparseTagNameSurrogate asks for
# CreateFileW.
_OPEN_EXISTING = 3
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000        # what lets it open a folder
_INVALID_HANDLE = ctypes.c_void_p(-1).value
# NtCreateFile (winternl.h, wdm.h).
_OBJ_CASE_INSENSITIVE = 0x40
_FILE_OPEN, _FILE_CREATE, _FILE_OPEN_IF = 1, 2, 3
_FILE_DIRECTORY_FILE = 0x00000001
_FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
_FILE_NON_DIRECTORY_FILE = 0x00000040
_FILE_OPEN_REPARSE_POINT = 0x00200000
# NtSetInformationFile (FILE_INFORMATION_CLASS).
_FILE_RENAME_INFORMATION = 10
_FILE_DISPOSITION_INFORMATION = 13
_FILE_DISPOSITION_INFORMATION_EX = 64
_FILE_DISPOSITION_DELETE_POSIX = 0x1 | 0x2      # delete, and the name is gone at once
# GetFileInformationByHandleEx (FILE_INFO_BY_HANDLE_CLASS).
_FILE_ATTRIBUTE_TAG_INFO = 9
_FILE_ID_BOTH_DIRECTORY_INFO = 10
_FILE_ID_BOTH_DIRECTORY_RESTART_INFO = 11
_ERROR_FILE_NOT_FOUND = 2
_ERROR_NO_MORE_FILES = 18

_NAME_UNITS_MAX = 255
_PATH_UNITS_MAX = 259                           # MAX_PATH without the end mark
_LISTING_BYTES = 64 * 1024

# What a refusal is as an ``OSError``: NTSTATUS to errno and Win32 code. Whatever is not here
# goes through RtlNtStatusToDosError and Python's own table.
_STATUS = {
    0xC000000F: (errno.ENOENT, 2),              # STATUS_NO_SUCH_FILE
    0xC0000022: (errno.EACCES, 5),              # STATUS_ACCESS_DENIED
    0xC0000033: (errno.EINVAL, 123),            # STATUS_OBJECT_NAME_INVALID
    0xC0000034: (errno.ENOENT, 2),              # STATUS_OBJECT_NAME_NOT_FOUND
    0xC0000035: (errno.EEXIST, 183),            # STATUS_OBJECT_NAME_COLLISION
    0xC000003A: (errno.ENOENT, 3),              # STATUS_OBJECT_PATH_NOT_FOUND
    0xC0000043: (errno.EACCES, 32),             # STATUS_SHARING_VIOLATION
    0xC0000056: (errno.EACCES, 5),              # STATUS_DELETE_PENDING
    0xC00000BA: (errno.EISDIR, 5),              # STATUS_FILE_IS_A_DIRECTORY
    0xC00000D4: (errno.EXDEV, 17),              # STATUS_NOT_SAME_DEVICE
    0xC0000101: (errno.ENOTEMPTY, 145),         # STATUS_DIRECTORY_NOT_EMPTY
    0xC0000103: (errno.ENOTDIR, 267),           # STATUS_NOT_A_DIRECTORY
    0xC0000121: (errno.EACCES, 5),              # STATUS_CANNOT_DELETE
}
# What a file system without the POSIX delete answers to it: STATUS_INVALID_INFO_CLASS,
# STATUS_INVALID_PARAMETER, STATUS_NOT_SUPPORTED.
_NO_POSIX_DELETE = frozenset((0xC0000003, 0xC000000D, 0xC00000BB))


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_uint16), ("MaximumLength", ctypes.c_uint16),
                ("Buffer", ctypes.c_void_p)]


class OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_uint32), ("RootDirectory", ctypes.c_void_p),
                ("ObjectName", ctypes.POINTER(UNICODE_STRING)), ("Attributes", ctypes.c_uint32),
                ("SecurityDescriptor", ctypes.c_void_p),
                ("SecurityQualityOfService", ctypes.c_void_p)]


class IO_STATUS_BLOCK(ctypes.Structure):
    # The first member is a union of the status and a pointer.
    _fields_ = [("Pointer", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


class FILE_RENAME_INFORMATION(ctypes.Structure):
    # The first member is a union with a 32-bit field; the name goes on past the structure.
    _fields_ = [("ReplaceIfExists", ctypes.c_uint8), ("RootDirectory", ctypes.c_void_p),
                ("FileNameLength", ctypes.c_uint32), ("FileName", ctypes.c_uint16 * 1)]


class FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
    _fields_ = [("FileAttributes", ctypes.c_uint32), ("ReparseTag", ctypes.c_uint32)]


class FILE_ID_BOTH_DIR_INFO(ctypes.Structure):
    _fields_ = [("NextEntryOffset", ctypes.c_uint32), ("FileIndex", ctypes.c_uint32),
                ("CreationTime", ctypes.c_int64), ("LastAccessTime", ctypes.c_int64),
                ("LastWriteTime", ctypes.c_int64), ("ChangeTime", ctypes.c_int64),
                ("EndOfFile", ctypes.c_int64), ("AllocationSize", ctypes.c_int64),
                ("FileAttributes", ctypes.c_uint32), ("FileNameLength", ctypes.c_uint32),
                ("EaSize", ctypes.c_uint32), ("ShortNameLength", ctypes.c_int8),
                ("ShortName", ctypes.c_uint16 * 12), ("FileId", ctypes.c_int64),
                ("FileName", ctypes.c_uint16 * 1)]


# Result and arguments of every function used. Undeclared, ctypes passes and returns a 32-bit
# int, which cuts a handle or a pointer in two.
_HANDLE, _DWORD = ctypes.c_void_p, ctypes.c_uint32
_NTDLL = {
    "NtCreateFile": (_DWORD, (
        ctypes.POINTER(ctypes.c_void_p), _DWORD, ctypes.POINTER(OBJECT_ATTRIBUTES),
        ctypes.POINTER(IO_STATUS_BLOCK), ctypes.c_void_p, _DWORD, _DWORD, _DWORD, _DWORD,
        ctypes.c_void_p, _DWORD)),
    "NtSetInformationFile": (_DWORD, (
        _HANDLE, ctypes.POINTER(IO_STATUS_BLOCK), ctypes.c_void_p, _DWORD, ctypes.c_int)),
    "RtlNtStatusToDosError": (_DWORD, (_DWORD,)),
}
_KERNEL32 = {
    "CreateFileW": (_HANDLE, (
        ctypes.c_wchar_p, _DWORD, _DWORD, ctypes.c_void_p, _DWORD, _DWORD, _HANDLE)),
    "CloseHandle": (ctypes.c_int, (_HANDLE,)),
    "GetFileInformationByHandleEx": (ctypes.c_int, (
        _HANDLE, ctypes.c_int, ctypes.c_void_p, _DWORD)),
    "GetFinalPathNameByHandleW": (_DWORD, (_HANDLE, ctypes.c_void_p, _DWORD, _DWORD)),
}


def _declared(library, functions: dict):
    for name, (result, arguments) in functions.items():
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return library


@functools.lru_cache(maxsize=None)
def _ntdll():
    # An instance of its own: declarations on `ctypes.windll` are shared by the whole process.
    return _declared(ctypes.WinDLL("ntdll"), _NTDLL)


@functools.lru_cache(maxsize=None)
def _kernel32():
    return _declared(ctypes.WinDLL("kernel32", use_last_error=True), _KERNEL32)


def _crt():
    import msvcrt
    return msvcrt


def _last_error() -> int:
    return ctypes.get_last_error()


# ---- errors and names ------------------------------------------------------------------------

def _refusal(number: int, name, code: int = 0) -> OSError:
    """The ``OSError`` of ``number``, with the Win32 ``code`` beside it."""
    error = OSError(number, os.strerror(number), name)
    if code:
        error.winerror = code
    return error


def _win32_error(code: int, name) -> OSError:
    for number, known in _STATUS.values():
        if known == code and number != errno.EISDIR:
            return _refusal(number, name, code)
    # On Windows the fourth argument decides the errno, by Python's own table.
    return OSError(errno.EINVAL, f"Windows error {code}", name, code)


def _status_error(status: int, name) -> OSError:
    if status in _STATUS:
        number, code = _STATUS[status]
        return _refusal(number, name, code)
    return _win32_error(_ntdll().RtlNtStatusToDosError(status), name)


def _entry_name(name: str) -> str:
    """``name`` when it is one entry of a folder on this system, and not a way out of it."""
    if name in ("", ".", "..") or any(
            ch in name for ch in ("\\/:\0" if _WINDOWS else "/\0")):
        raise _refusal(errno.EINVAL, name)
    return name


def _changed_by_win32(name: str) -> bool:
    """Whether a path with this part means another entry, or a device, to everything on Windows
    but NT itself and a path that begins with ``\\\\?\\``."""
    from vaf.core.path_jail import _WINDOWS_DEVICES
    return name[-1:] in (".", " ") or (
        name.split(".", 1)[0].rstrip(" ").casefold() in _WINDOWS_DEVICES)


def _name_bytes(name: str, *, creating: bool = False) -> bytes:
    """``name`` as the kernel takes it, or an ``OSError`` for what is not one entry's name."""
    raw = _entry_name(name).encode("utf-16-le", "surrogatepass")
    # A UNICODE_STRING counts its bytes in 16 bits: a name beyond them would come out as another.
    if len(raw) > 2 * _NAME_UNITS_MAX:
        raise _refusal(errno.ENAMETOOLONG, name)
    if creating and _changed_by_win32(name):
        raise _refusal(errno.EINVAL, name)
    return raw


# ---- the calls -------------------------------------------------------------------------------

def _nt_open(fd: int, name: str, raw: bytes, access: int, options: int,
             disposition: int = _FILE_OPEN) -> int:
    """A handle of the entry ``name`` (``raw`` in bytes; empty: the folder itself) in ``fd``."""
    text = ctypes.create_string_buffer(raw, len(raw) + 2)
    spelled = UNICODE_STRING(len(raw), len(raw) + 2, ctypes.addressof(text))
    wanted = OBJECT_ATTRIBUTES(
        ctypes.sizeof(OBJECT_ATTRIBUTES), _crt().get_osfhandle(fd), ctypes.pointer(spelled),
        _OBJ_CASE_INSENSITIVE, None, None)
    handle = ctypes.c_void_p()
    status = _ntdll().NtCreateFile(
        ctypes.byref(handle), access | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
        ctypes.byref(wanted), ctypes.byref(IO_STATUS_BLOCK()), None, _FILE_ATTRIBUTE_NORMAL,
        _SHARE_ALL, disposition, options | _FILE_SYNCHRONOUS_IO_NONALERT, None, 0)
    if status:
        raise _status_error(status, name)
    return handle.value


def _path_open(path: str, access: int, flags: int) -> int:
    if "\0" in path:                            # ctypes would end the path there
        raise ValueError("embedded null character")
    handle = _kernel32().CreateFileW(path, access, _SHARE_ALL, None, _OPEN_EXISTING,
                                     _FILE_FLAG_BACKUP_SEMANTICS | flags, None)
    if handle in (None, _INVALID_HANDLE):
        raise _win32_error(_last_error(), path)
    return handle


def _descriptor(handle: int, flags: int = 0) -> int:
    """The file descriptor that owns ``handle`` from now on."""
    try:
        return _crt().open_osfhandle(handle, flags | getattr(os, "O_NOINHERIT", 0))
    except BaseException:
        _kernel32().CloseHandle(handle)
        raise


def _kind(fd: int, name) -> Tuple[int, int]:
    """The attributes of an open file or folder, and its reparse tag (0 without one)."""
    info = FILE_ATTRIBUTE_TAG_INFO()
    if not _kernel32().GetFileInformationByHandleEx(
            _crt().get_osfhandle(fd), _FILE_ATTRIBUTE_TAG_INFO, ctypes.byref(info),
            ctypes.sizeof(info)):
        raise _win32_error(_last_error(), name)
    reparse = info.FileAttributes & _FILE_ATTRIBUTE_REPARSE_POINT
    return info.FileAttributes, info.ReparseTag if reparse else 0


def _without_links(opened: int, again, flags: int, name) -> int:
    """A descriptor of what the handle ``opened`` found without following anything: refused for
    a link. ``again`` opens the entry the ordinary way, for a tag that is none."""
    fd = _descriptor(opened, flags)
    try:
        _attributes, tag = _kind(fd, name)
        if tag & _NAME_SURROGATE:
            raise _refusal(errno.ELOOP, name)
        if not tag:
            return fd
        content = _descriptor(again(), flags)
        try:
            if not os.path.samestat(os.fstat(fd), os.fstat(content)):
                raise _refusal(errno.ELOOP, name)
        except BaseException:
            os.close(content)
            raise
    except BaseException:
        os.close(fd)
        raise
    os.close(fd)
    return content


def _to_the_entry(path: str) -> str:
    """``path`` without what follows its last name: "link/" and "link/." are what a link leads
    to, not the link."""
    drive, rest = os.path.splitdrive(path)
    ends = "\\/" if _WINDOWS else "/"
    while rest[-1:] and (rest[-1] in ends or (rest[-1] == "." and rest[-2:-1] in tuple(ends))):
        if len(rest) == 1:                      # the root itself
            break
        rest = rest[:-1]
    return drive + rest


def open_folder_path(path, follow: bool = True) -> int:
    """The folder at ``path``, open. Without ``follow`` a link as its last part is ``ELOOP``
    (``ENOTDIR`` on some systems), also when a separator follows it; an entry that is no folder
    is ``ENOTDIR``."""
    path = os.fspath(path) if follow else _to_the_entry(os.fsdecode(path))
    if not _WINDOWS:
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
                       | (0 if follow else os.O_NOFOLLOW))
    access = _FILE_LIST_DIRECTORY | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
    if follow:
        fd = _descriptor(_path_open(path, access, 0))
    else:
        fd = _without_links(_path_open(path, access, _FILE_FLAG_OPEN_REPARSE_POINT),
                            lambda: _path_open(path, access, 0), 0, path)
    try:
        if not _kind(fd, path)[0] & _FILE_ATTRIBUTE_DIRECTORY:
            raise _refusal(errno.ENOTDIR, path, 267)
    except BaseException:
        os.close(fd)
        raise
    return fd


# What `open_at` carries out on Windows, or what holds for every descriptor it hands out there.
_WINDOWS_FLAGS = functools.reduce(operator.or_, (getattr(os, flag, 0) for flag in (
    "O_WRONLY", "O_RDWR", "O_CREAT", "O_EXCL", "O_APPEND", "O_BINARY", "O_NOINHERIT",
    "O_CLOEXEC", "O_NOFOLLOW")))


def open_at(fd: int, name: str, flags: int = os.O_RDONLY, perm: int = 0o666,
            folder: bool = False) -> int:
    """The entry ``name`` of the folder ``fd``, open; with ``folder`` it must be one. ``flags``
    are those of `os.open`; ``O_CREAT`` makes a missing file with ``perm``, never a folder
    (`mkdir_at`). ``O_TRUNC`` is a ``ValueError``: `os.ftruncate` does it, after the checks. So
    is, on Windows, a flag this does not carry out there (``O_TEMPORARY``, ``O_TEXT``)."""
    if flags & os.O_TRUNC:
        raise ValueError("open_at does not truncate; os.ftruncate does, after the checks")
    if folder and flags & os.O_CREAT:
        raise _refusal(errno.EINVAL, name)
    if not (folder and name in (".", "..")):
        _entry_name(name)
    if not _WINDOWS:
        return os.open(name, flags | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
                       | (os.O_DIRECTORY if folder else 0), perm, dir_fd=fd)
    if flags & ~_WINDOWS_FLAGS:
        raise ValueError(f"open_at does not carry out the flags {flags & ~_WINDOWS_FLAGS:#x}")
    if name == "..":
        return open_folder_path(os.path.dirname(_kernel_path(fd)), follow=False)
    creating = bool(flags & os.O_CREAT)
    raw = b"" if name == "." else _name_bytes(name, creating=creating)
    writing = flags & (os.O_WRONLY | os.O_RDWR)
    access = (_FILE_GENERIC_WRITE if writing else 0) | (
        0 if writing == os.O_WRONLY else _FILE_GENERIC_READ)
    options = _FILE_DIRECTORY_FILE if folder else (
        _FILE_NON_DIRECTORY_FILE if writing or creating else 0)
    disposition = _FILE_OPEN if not creating else (
        _FILE_CREATE if flags & os.O_EXCL else _FILE_OPEN_IF)
    try:
        opened = _nt_open(fd, name, raw, access, options | _FILE_OPEN_REPARSE_POINT, disposition)
    except IsADirectoryError:
        if stat.S_ISLNK(stat_at(fd, name).st_mode):
            raise _refusal(errno.ELOOP, name) from None
        raise
    return _without_links(opened, lambda: _nt_open(fd, name, raw, access, options),
                          flags & os.O_APPEND, name)


def mkdir_at(fd: int, name: str, perm: int = 0o777) -> None:
    """Make the folder ``name`` in ``fd``; whatever is there already is a ``FileExistsError``."""
    if not _WINDOWS:
        os.mkdir(_entry_name(name), perm, dir_fd=fd)
        return
    _kernel32().CloseHandle(_nt_open(
        fd, name, _name_bytes(name, creating=True), _FILE_LIST_DIRECTORY,
        _FILE_DIRECTORY_FILE | _FILE_OPEN_REPARSE_POINT, _FILE_CREATE))


def stat_at(fd: int, name: str) -> os.stat_result:
    """What the entry ``name`` of ``fd`` is; a link (on Windows a junction too) is ``S_IFLNK``."""
    if not _WINDOWS:
        return os.stat(_entry_name(name), dir_fd=fd, follow_symlinks=False)
    entry = _descriptor(_nt_open(fd, name, _name_bytes(name), 0, _FILE_OPEN_REPARSE_POINT))
    try:
        info, (_attributes, tag) = os.fstat(entry), _kind(entry, name)
    finally:
        os.close(entry)
    if not tag & _NAME_SURROGATE:
        return info
    kind, (values, more) = info.__reduce__()
    return kind((stat.S_IFLNK | stat.S_IMODE(info.st_mode), *values[1:]), more)


class _Entry:
    """One entry of `list_at` on Windows, with what `os.DirEntry` answers without following."""

    __slots__ = ("name", "_fd", "_attributes", "_tag")

    def __init__(self, fd: int, name: str, attributes: int, tag: int):
        self.name, self._fd, self._attributes, self._tag = name, fd, attributes, tag

    def _asked(self, follow_symlinks: bool) -> None:
        if follow_symlinks:
            raise NotImplementedError("an entry of list_at answers for itself, never for the "
                                      "target of a link: follow_symlinks=False")

    def is_symlink(self) -> bool:
        return bool(self._tag & _NAME_SURROGATE)

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        self._asked(follow_symlinks)
        return bool(self._attributes & _FILE_ATTRIBUTE_DIRECTORY) and not self.is_symlink()

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        self._asked(follow_symlinks)
        return not self._attributes & _FILE_ATTRIBUTE_DIRECTORY and not self.is_symlink()

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        self._asked(follow_symlinks)
        return stat_at(self._fd, self.name)


def _records(raw) -> List[Tuple[str, int, int]]:
    """Name, attributes and reparse tag of each record of a directory listing. A chain that
    does not go forward inside ``raw``, or a name no entry can have, is an ``OSError``: the file
    system made it, and that can be a network server's."""
    entry, found, at = FILE_ID_BOTH_DIR_INFO, [], 0
    first = entry.FileName.offset
    while True:
        if at + first > len(raw):
            raise _refusal(errno.EIO, None)
        following, = struct.unpack_from("<I", raw, at)
        attributes, length, tag = struct.unpack_from("<III", raw, at + entry.FileAttributes.offset)
        end = first + length
        if length % 2 or at + end > len(raw) or 0 < following < end:
            raise _refusal(errno.EIO, None)
        name = bytes(raw[at + first:at + end]).decode("utf-16-le", "surrogatepass")
        if name not in (".", "..") and (not name or any(ch in name for ch in "\\/:\0")):
            raise _refusal(errno.EIO, None)
        found.append((name, attributes,
                      tag if attributes & _FILE_ATTRIBUTE_REPARSE_POINT else 0))
        if not following:
            return found
        at += following


def list_at(fd: int) -> list:
    """The entries of the open folder ``fd``, in no order, without "." and "..". Each has
    ``name``, ``is_symlink()`` and, with ``follow_symlinks=False``, ``is_dir``, ``is_file`` and
    ``stat``; ``stat`` needs ``fd`` still open."""
    if not _WINDOWS:
        with os.scandir(fd) as entries:
            return list(entries)
    buffer = (ctypes.c_uint64 * (_LISTING_BYTES // 8))()        # a record starts at 8 bytes
    found, asked = [], _FILE_ID_BOTH_DIRECTORY_RESTART_INFO
    while _kernel32().GetFileInformationByHandleEx(
            _crt().get_osfhandle(fd), asked, ctypes.byref(buffer), _LISTING_BYTES):
        asked = _FILE_ID_BOTH_DIRECTORY_INFO
        found += [_Entry(fd, *record) for record in _records(bytes(buffer))
                  if record[0] not in (".", "..")]
    code = _last_error()
    # The root of a FAT drive has no "." entry; empty, it answers the first question with "none".
    if code != _ERROR_NO_MORE_FILES and not (
            code == _ERROR_FILE_NOT_FOUND and asked == _FILE_ID_BOTH_DIRECTORY_RESTART_INFO):
        raise _win32_error(code, None)
    return found


def _set_information(handle: int, asked: int, info, size: Optional[int] = None) -> int:
    return _ntdll().NtSetInformationFile(
        handle, ctypes.byref(IO_STATUS_BLOCK()), ctypes.byref(info),
        ctypes.sizeof(info) if size is None else size, asked)


def replace_at(fd: int, name: str, to_fd: int, to_name: str) -> None:
    """Rename ``name`` in ``fd`` to ``to_name`` in ``to_fd``, replacing a file or a link to a file
    there. Another file system is ``EXDEV``. A link is renamed, never followed. On Windows a
    link to a folder counts as a folder at the target, a junction above all: it stays, and the
    answer is a ``PermissionError``."""
    if not _WINDOWS:
        os.replace(_entry_name(name), _entry_name(to_name), src_dir_fd=fd, dst_dir_fd=to_fd)
        return
    target = _name_bytes(to_name, creating=True)
    start = FILE_RENAME_INFORMATION.FileName.offset
    # Documented size: the whole structure and the name's bytes on top.
    buffer = (ctypes.c_uint64 * (
        (ctypes.sizeof(FILE_RENAME_INFORMATION) + len(target) + 7) // 8))()
    info = FILE_RENAME_INFORMATION.from_buffer(buffer)
    info.ReplaceIfExists = 1
    info.RootDirectory = _crt().get_osfhandle(to_fd)
    info.FileNameLength = len(target)
    ctypes.memmove(ctypes.addressof(buffer) + start, target, len(target))
    handle = _nt_open(fd, name, _name_bytes(name), _DELETE, _FILE_OPEN_REPARSE_POINT)
    try:
        status = _set_information(handle, _FILE_RENAME_INFORMATION, buffer,
                                  ctypes.sizeof(FILE_RENAME_INFORMATION) + len(target))
    finally:
        _kernel32().CloseHandle(handle)
    if status:
        raise _status_error(status, name)


def _delete(fd: int, name: str, folder: bool) -> None:
    entry = _descriptor(_nt_open(fd, name, _name_bytes(name), _DELETE,
                                 _FILE_OPEN_REPARSE_POINT))
    try:
        attributes, tag = _kind(entry, name)
        is_folder = attributes & _FILE_ATTRIBUTE_DIRECTORY and not tag & _NAME_SURROGATE
        if folder and not is_folder:
            raise _refusal(errno.ENOTDIR, name, 267)
        if is_folder and not folder:
            raise _refusal(errno.EISDIR, name, 5)
        handle = _crt().get_osfhandle(entry)
        status = _set_information(handle, _FILE_DISPOSITION_INFORMATION_EX,
                                  ctypes.c_uint32(_FILE_DISPOSITION_DELETE_POSIX))
        if status in _NO_POSIX_DELETE:
            status = _set_information(handle, _FILE_DISPOSITION_INFORMATION, ctypes.c_uint8(1))
        if status:
            raise _status_error(status, name)
    finally:
        os.close(entry)


def unlink_at(fd: int, name: str) -> None:
    """Remove the file or link ``name`` of ``fd``, never what a link leads to. A folder is an
    ``OSError``; on Windows a junction is a link."""
    if not _WINDOWS:
        os.unlink(_entry_name(name), dir_fd=fd)
    else:
        _delete(fd, name, folder=False)


def rmdir_at(fd: int, name: str) -> None:
    """Remove the empty folder ``name`` of ``fd``; a link is ``ENOTDIR``."""
    if not _WINDOWS:
        os.rmdir(_entry_name(name), dir_fd=fd)
    else:
        _delete(fd, name, folder=True)


def _kernel_path(fd: int) -> str:
    """The path of an open file or folder with ``\\\\?\\`` in front, taken literally by Windows."""
    handle, units = _crt().get_osfhandle(fd), 1024
    while True:
        buffer = ctypes.create_string_buffer(2 * units)
        needed = _kernel32().GetFinalPathNameByHandleW(handle, buffer, units, 0)
        if not needed:
            raise _win32_error(_last_error(), None)
        if needed < units:                      # otherwise the size it needs, with the end mark
            return buffer.raw[:2 * needed].decode("utf-16-le", "surrogatepass")
        units = needed + 1


def _usual_spelling(path: str) -> str:
    """A kernel path as it is usually written, or unchanged where that would name another entry
    or a device, or be longer than Windows takes without the prefix."""
    if path.startswith("\\\\?\\UNC\\"):
        usual = "\\\\" + path[8:]
    elif (path.startswith("\\\\?\\")        # what a volume without a drive letter is called stays
          and not path[4:].casefold().startswith(("volume{", "globalroot\\"))):
        usual = path[4:]
    else:
        return path
    if (len(usual.encode("utf-16-le", "surrogatepass")) > 2 * _PATH_UNITS_MAX
            or any(_changed_by_win32(part) for part in usual.split("\\") if part)):
        return path
    return usual


def final_path(fd: int) -> str:
    """The path of an open file or folder as Windows names it now, no link on the way and no
    short name: in the usual spelling (``C:\\...``, ``\\\\server\\share\\...``), or with ``\\\\?\\``
    in front where only that names the same file (a part that ends in a dot or a space, a
    device's name, over 259 characters). An ``OSError`` where Windows has none, for a volume
    without a drive letter for example."""
    if not _WINDOWS:
        raise NotImplementedError("final_path is the Windows half of path_jail._fd_path")
    return _usual_spelling(_kernel_path(fd))
