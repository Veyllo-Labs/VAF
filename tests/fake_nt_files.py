# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A stand-in for the Windows calls behind vaf/core/folder_at.py, for Linux.

`NtFiles` answers `_ntdll`, `_kernel32`, `_crt` and `_last_error`. It is called through real
ctypes functions with the module's own declarations, reads the real structures from memory and
carries them out with Linux calls relative to a folder. What Windows would refuse or do wrong
silently is an error here: a missing right, share mode or flag, a handle cut to 32 bits, a name
of more than one part.

A handle is a number above 32 bits over a Linux descriptor, so closing the descriptor closes
the handle, as with Windows' C runtime. A reparse point is a note on a folder's or file's
identity (`mark`), so a folder can become a junction while it is open; a symbolic link is one
of its own. ``answers`` forces the status of a call: ``(function, information class): status``.
``leaves_open_folder`` makes work relative to a folder that became a junction go where the
junction leads, the answer Windows is documented not to give.

A path without ``\\\\?\\`` in front loses the dots and spaces at the end of each part, as in
Win32."""
import ctypes
import errno
import os
import stat

SYMLINK, JUNCTION, CLOUD = 0xA000000C, 0xA0000003, 0x9000101A
_BASE = 0x7_0000_0000
_DIRECTORY, _REPARSE = 0x10, 0x400

_STATUS = {errno.ENOENT: 0xC0000034, errno.EEXIST: 0xC0000035, errno.ENOTDIR: 0xC0000103,
           errno.EISDIR: 0xC00000BA, errno.ENOTEMPTY: 0xC0000101, errno.EACCES: 0xC0000022,
           errno.EPERM: 0xC0000022, errno.EXDEV: 0xC00000D4, errno.ENAMETOOLONG: 0xC0000033,
           errno.EINVAL: 0xC0000022}
_WIN32 = {errno.ENOENT: 2, errno.EACCES: 5, errno.ENOTDIR: 3}


class _Library:
    pass


class NtFiles:
    def __init__(self, module):
        self.module = module
        self.marks = {}             # (device, inode): (tag, target path or None)
        self.opened = {}            # descriptor: (identity, rights, folder's descriptor, name)
        self.listed = {}            # descriptor: records still to hand out
        self.answers = {}
        self.leaves_open_folder = False
        self.elsewhere = {}         # target path: descriptor, for `leaves_open_folder`
        self.calls = []
        self._error, self._raised = 0, None
        self.listing_bytes = None   # what one listing call fills at most
        self.libraries = [self._library(module._NTDLL), self._library(module._KERNEL32)]

    def install(self, monkeypatch):
        module = self.module
        monkeypatch.setattr(module, "_WINDOWS", True)
        monkeypatch.setattr(module, "_ntdll", lambda: self.libraries[0])
        monkeypatch.setattr(module, "_kernel32", lambda: self.libraries[1])
        monkeypatch.setattr(module, "_crt", lambda: self)
        monkeypatch.setattr(module, "_last_error", lambda: self._error)
        return self

    def _library(self, functions):
        library = _Library()
        for name, (result, arguments) in functions.items():
            setattr(library, name, self._through_ctypes(name, result, arguments))
        return library

    def _through_ctypes(self, name, result, arguments):
        def called(*args):
            # An exception cannot pass a C callback: kept, and raised behind the call.
            try:
                self.calls.append(name)
                return getattr(self, name)(*args)
            except BaseException as e:
                self._raised = e
                return 0
        function = ctypes.CFUNCTYPE(result, *arguments)(called)

        def call(*args):
            answer = function(*args)
            raised, self._raised = self._raised, None
            if raised is not None:
                raise raised
            return answer
        return call

    # -- msvcrt ----------------------------------------------------------------------------

    def open_osfhandle(self, handle, flags):
        fd = self._fd(handle)
        if flags & os.O_APPEND:
            import fcntl
            now = fcntl.fcntl(fd, fcntl.F_GETFL)
            if not now & os.O_PATH:             # a link, open for itself, takes no flag
                fcntl.fcntl(fd, fcntl.F_SETFL, now | os.O_APPEND)
        return fd

    def get_osfhandle(self, fd):
        os.fstat(fd)
        return _BASE + fd

    def _fd(self, handle):
        assert handle is not None and handle >= _BASE, f"not a whole handle: {handle}"
        os.fstat(handle - _BASE)
        return handle - _BASE

    def _root(self, handle):
        """The folder a call is relative to."""
        fd = self._fd(handle)
        info = os.fstat(fd)
        assert stat.S_ISDIR(info.st_mode)
        marked = self._marked(info)
        if not (self.leaves_open_folder and marked and marked[1]):
            return fd
        if marked[1] not in self.elsewhere:
            self.elsewhere[marked[1]] = os.open(marked[1], os.O_RDONLY)
        return self.elsewhere[marked[1]]

    # -- reparse points --------------------------------------------------------------------

    def mark(self, path, tag, target=None):
        info = os.lstat(path)
        self.marks[info.st_dev, info.st_ino] = (tag, target and os.fspath(target))

    def unmark(self, path):
        info = os.lstat(path)
        del self.marks[info.st_dev, info.st_ino]

    def _marked(self, info):
        """Tag and target of an entry, or None."""
        if stat.S_ISLNK(info.st_mode):
            return SYMLINK, None
        return self.marks.get((info.st_dev, info.st_ino))

    def _kind(self, info, target_is_folder=False):
        marked = self._marked(info)
        folder = stat.S_ISDIR(info.st_mode) or target_is_folder
        return ((_DIRECTORY if folder else 0x80) | (_REPARSE if marked else 0),
                marked[0] if marked else 0)

    # -- opening ---------------------------------------------------------------------------

    def _open(self, parent, name, rights, follow):
        """The descriptor for one entry: its own, or with ``follow`` where it leads."""
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        marked = self._marked(info)
        if follow and marked and marked[1] is not None:
            return self._open(None, marked[1], rights, True)
        if stat.S_ISLNK(info.st_mode) and not follow:
            mode = os.O_PATH | os.O_NOFOLLOW
        elif stat.S_ISDIR(info.st_mode):
            mode = os.O_RDONLY if rights & 0x1 else os.O_PATH
        elif rights & 0x6:
            mode = os.O_RDWR if rights & 0x1 else os.O_WRONLY
        else:
            mode = os.O_RDONLY if rights & 0x1 else os.O_PATH
        fd = os.open(name, mode, dir_fd=parent)
        self.listed.pop(fd, None)
        self.opened[fd] = (os.fstat(fd), rights, parent, name)
        return fd

    def _facts(self, handle):
        """Descriptor, rights, folder and name of a handle; one `os.dup` made has the rights of
        its original."""
        import fcntl
        fd = self._fd(handle)
        info, *facts = self.opened.get(fd, (None,))
        if info is None or not os.path.samestat(info, os.fstat(fd)):
            facts = [0x80 if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_PATH else 0x81, None, None]
        return (fd, *facts)

    def CreateFileW(self, path, rights, share, security, disposition, flags, template):
        assert (share, security, disposition, template) == (0x7, None, 3, None)
        assert flags & ~0x00200000 == 0x02000000 and rights & 0x100080 == 0x100080
        here, literal = "/", path.startswith("\\\\?\\")
        parts = [part for part in os.path.abspath(path[4:] if literal else path).split("/")
                 if part]
        if not literal:
            parts = [part.rstrip(". ") for part in parts]
        try:
            for part in parts[:-1]:             # a junction on the way leads elsewhere
                here = os.path.join(here, part)
                marked = self._marked(os.lstat(here))
                if marked and marked[1]:
                    here = marked[1]
            return _BASE + self._open(None, os.path.join(here, *parts[-1:]), rights,
                                      not flags & 0x00200000)
        except OSError as e:
            self._error = _WIN32[e.errno]
            return ctypes.c_void_p(-1).value

    def NtCreateFile(self, handle, rights, wanted, block, size, attributes, share, disposition,
                     options, extended, extended_size):
        wanted = wanted.contents
        assert wanted.Length == 48 and wanted.Attributes == 0x40
        assert not wanted.SecurityDescriptor and not wanted.SecurityQualityOfService
        assert block and (size, attributes, share) == (None, 0x80, 0x7)
        assert (extended, extended_size) == (None, 0)
        assert rights & 0x100000 and options & 0x20, "synchronous I/O needs SYNCHRONIZE"
        assert rights & 0x80, "os.fstat needs FILE_READ_ATTRIBUTES"
        assert not options & ~0x200061 and options & 0x41 != 0x41
        spelled = wanted.ObjectName.contents
        assert spelled.MaximumLength >= spelled.Length and spelled.Length % 2 == 0
        name = ctypes.string_at(spelled.Buffer, spelled.Length).decode("utf-16-le",
                                                                      "surrogatepass")
        assert "\\" not in name and "/" not in name
        root = self._root(wanted.RootDirectory)
        follow = not options & 0x200000
        assert not follow or disposition == 1, "a link must not decide where a file is made"
        forced = self.answers.get(("NtCreateFile", None))
        if forced:
            return forced
        try:
            handle[0] = _BASE + self._nt_open(root, name, rights, disposition, options, follow)
        except OSError as e:
            return _STATUS[e.errno]
        return 0

    def _nt_open(self, root, name, rights, disposition, options, follow):
        try:
            info = os.stat(name or ".", dir_fd=root, follow_symlinks=False)
        except FileNotFoundError:
            if disposition == 1:
                raise
            if options & 0x1:
                os.mkdir(name, dir_fd=root)
            else:
                os.close(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600,
                                 dir_fd=root))
        else:
            if disposition == 2:
                raise FileExistsError(errno.EEXIST, name)
            folder = stat.S_ISDIR(info.st_mode) or (
                stat.S_ISLNK(info.st_mode) and self._leads_to_folder(root, name))
            if options & 0x1 and not folder:
                raise NotADirectoryError(errno.ENOTDIR, name)
            if options & 0x40 and folder:
                raise IsADirectoryError(errno.EISDIR, name)
        return self._open(root, name or ".", rights, follow)

    @staticmethod
    def _leads_to_folder(root, name):
        try:
            return stat.S_ISDIR(os.stat(name, dir_fd=root).st_mode)
        except OSError:
            return False

    def CloseHandle(self, handle):
        os.close(self._fd(handle))
        return 1

    # -- asking ----------------------------------------------------------------------------

    def GetFinalPathNameByHandleW(self, handle, buffer, units, flags):
        assert flags == 0
        raw = ("\\\\?\\" + os.readlink(f"/proc/self/fd/{self._fd(handle)}")).encode("utf-16-le")
        if len(raw) // 2 + 1 > units:
            return len(raw) // 2 + 1
        ctypes.memmove(buffer, raw + b"\0\0", len(raw) + 2)
        return len(raw) // 2

    def GetFileInformationByHandleEx(self, handle, asked, buffer, size):
        fd, rights, parent, name = self._facts(handle)
        if asked == 9:
            assert size == 8 and rights & 0x80
            info = os.fstat(fd)
            ctypes.memmove(buffer, b"".join(n.to_bytes(4, "little") for n in self._kind(info)), 8)
            return 1
        assert asked in (10, 11) and rights & 0x1, "listing needs FILE_LIST_DIRECTORY"
        assert buffer % 8 == 0
        if asked == 11:
            names = [".", "..", *sorted(os.listdir(fd))]
            self.listed[fd] = [(n, *self._listed(fd, n)) for n in names]
        left = self.listed[fd]
        if not left:
            self._error = 18
            return 0
        raw, count = b"", 1
        while count <= len(left):
            longer = records(left[:count])
            if len(longer) > min(size, self.listing_bytes or size) and raw:
                break
            raw, count = longer, count + 1
        del left[:count - 1]
        ctypes.memmove(buffer, raw, len(raw))
        return 1

    def _listed(self, fd, name):
        return self._kind(os.stat(name, dir_fd=fd, follow_symlinks=False),
                          self._leads_to_folder(fd, name))

    # -- changing --------------------------------------------------------------------------

    def NtSetInformationFile(self, handle, block, buffer, size, asked):
        fd, rights, parent, name = self._facts(handle)
        assert block and rights & 0x10000, "renaming and deleting need DELETE"
        forced = self.answers.get(("NtSetInformationFile", asked))
        if forced:
            return forced
        assert os.path.samestat(os.fstat(fd), os.stat(name, dir_fd=parent, follow_symlinks=False))
        try:
            if asked == 10:
                self._rename(parent, name, buffer, size)
            else:
                data = ctypes.string_at(buffer, size)
                assert (asked, data) in ((64, b"\3\0\0\0"), (13, b"\1"))
                folder = stat.S_ISDIR(os.fstat(fd).st_mode)
                (os.rmdir if folder else os.unlink)(name, dir_fd=parent)
        except OSError as e:
            return _STATUS[e.errno]
        return 0

    def _rename(self, parent, name, buffer, size):
        raw = ctypes.string_at(buffer, size)
        root = self._root(int.from_bytes(raw[8:16], "little"))
        length = int.from_bytes(raw[16:20], "little")
        assert raw[0] == 1 and size >= 24 + length
        to_name = raw[20:20 + length].decode("utf-16-le", "surrogatepass")
        assert to_name and "\\" not in to_name and "/" not in to_name
        try:
            there = os.stat(to_name, dir_fd=root, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            mine = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if (stat.S_ISDIR(there.st_mode) or self._leads_to_folder(root, to_name)
                    ) and not os.path.samestat(there, mine):
                raise PermissionError(errno.EACCES, to_name)    # a folder is never replaced
        os.replace(name, to_name, src_dir_fd=parent, dst_dir_fd=root)

    def RtlNtStatusToDosError(self, status):
        return {0xC000007F: 112}[status]                        # STATUS_DISK_FULL


def records(entries) -> bytes:
    """A directory listing as Windows lays it out (FILE_ID_BOTH_DIR_INFO, 64-bit), from
    ``(name, attributes, reparse tag)``. Written from the documented offsets, not from the
    module's own structure."""
    out = b""
    for at, (name, attributes, tag) in enumerate(entries):
        raw = name.encode("utf-16-le", "surrogatepass")
        record = bytearray(104) + raw
        record[56:60] = attributes.to_bytes(4, "little")
        record[60:64] = len(raw).to_bytes(4, "little")
        record[64:68] = tag.to_bytes(4, "little")
        if at + 1 < len(entries):
            record += bytes(-len(record) % 8)
            record[0:4] = len(record).to_bytes(4, "little")
        out += record
    return out
