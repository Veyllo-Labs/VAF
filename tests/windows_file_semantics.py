# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Windows file semantics on any OS, for the files under one folder.

POSIX lets a file be renamed, replaced or deleted while another handle has it open. Windows
does not: a handle opened by Python's `open()` does not grant FILE_SHARE_DELETE, so while it is
open MoveFileEx (`os.replace`, `os.rename`) and DeleteFile (`os.unlink`) are refused with
"Access is denied". And a rename is not one step there: MoveFileEx opens the source by name,
with DELETE access, and then renames the file by that handle, wherever the file is by then.
Code that is right on Linux and macOS can therefore lose writes or files on Windows, and no
local run shows it. `install(monkeypatch, root)` makes it show.

What the seam does, for paths under `root` only (every other path passes through untouched,
so a background thread another test left running is not affected):

- `open()` (`builtins.open`, `io.open`, so `Path.open` and `Path.read_text` too) returns a
  handle that is counted until it is closed; it is refused while a rename holds the file.
- `os.replace` is refused while the source or the destination is open. The new file is then
  still held by MoveFileEx's handle for a moment: with `settle` given, `settle(dst)` runs in
  that moment (a sleep, or an Event), and an `open()` of the destination is refused meanwhile.
  That is how a reader that takes no lock meets a writer it never sees.
- `os.unlink`/`os.remove` is refused while the file is open. During a rename's hold it succeeds
  and dooms that rename, which then fails, as a rename by handle of a deleted file does.
- `os.rename` refuses an open source, holds the file, calls `pause(src)` (a seeded sleep for a
  fuzz, an Event for a deterministic test), then renames the file under its CURRENT name (an
  overlapping rename may have moved it meanwhile; the held file moves with it), and raises
  `FileExistsError` for an existing destination as Windows does.

Every refusal raises `PermissionError(13, "Access is denied")` and is counted in `refusals`.
On Python 3.10 pathlib binds `os.rename`, `os.replace`, `os.unlink` and `io.open` into
`pathlib._NormalAccessor` when it is imported; the seam patches those attributes too.

What it does not model: descriptors from `os.open` (`tempfile.mkstemp` and the exclusive
create), C extensions that open files themselves (sqlite), directories, ACLs and the read-only
attribute. It is a model of Windows, not Windows: it proves a path survives the refusals, the
Windows CI job proves the model right.
"""
import builtins
import errno
import io
import os
import pathlib
import threading

ACCESS_DENIED = (13, "Access is denied")


class _Handle:
    """A file object that tells the seam when it is closed."""

    def __init__(self, seam, key, f):
        self._seam = seam
        self._key = key
        self._f = f
        self._open = True

    def _release(self):
        if self.__dict__.get("_open"):
            self._open = False
            self._seam._closed(self._key)

    def close(self):
        try:
            self._f.close()
        finally:
            self._release()

    def __enter__(self):
        self._f.__enter__()
        return self

    def __exit__(self, *exc):
        try:
            return self._f.__exit__(*exc)
        finally:
            self._release()

    def __iter__(self):
        return iter(self._f)

    def __next__(self):
        return next(self._f)

    def __getattr__(self, name):
        if name in ("_f", "_seam", "_key", "_open"):
            raise AttributeError(name)
        return getattr(self._f, name)

    def __del__(self):
        try:
            self._release()
        except Exception:
            pass


class _Hold:
    """MoveFileEx's DELETE handle on the source between its open and its rename."""

    def __init__(self, key):
        self.key = key
        self.doomed = False


class WindowsFileSemantics:
    def __init__(self, root, pause=None, settle=None):
        self.root = self._key(root)
        self.pause = pause or (lambda src: None)
        self.settle = settle
        self.refusals = 0
        self.opened = 0
        self._lock = threading.Lock()
        self._handles = {}
        self._holds = []
        self._real = {
            "open": builtins.open,
            "replace": os.replace,
            "rename": os.rename,
            "unlink": os.unlink,
        }

    @staticmethod
    def _key(path):
        return os.path.normcase(os.path.abspath(os.fsdecode(os.fspath(path))))

    def _ours(self, path):
        if isinstance(path, int):
            return None
        try:
            key = self._key(path)
        except TypeError:
            return None
        return key if key == self.root or key.startswith(self.root + os.sep) else None

    def _refuse(self, path):
        self.refusals += 1
        return PermissionError(*ACCESS_DENIED, os.fsdecode(os.fspath(path)))

    def _held(self, key):
        return any(h.key == key for h in self._holds)

    def _closed(self, key):
        with self._lock:
            left = self._handles.get(key, 0) - 1
            if left > 0:
                self._handles[key] = left
            else:
                self._handles.pop(key, None)

    # -- the patched calls --------------------------------------------------------------------

    def open(self, file, *args, **kwargs):
        key = self._ours(file)
        if key is None:
            return self._real["open"](file, *args, **kwargs)
        with self._lock:
            if self._held(key):
                raise self._refuse(file)
            f = self._real["open"](file, *args, **kwargs)
            self._handles[key] = self._handles.get(key, 0) + 1
            self.opened += 1
        return _Handle(self, key, f)

    def replace(self, src, dst, *args, **kwargs):
        skey, dkey = self._ours(src), self._ours(dst)
        if skey is None and dkey is None:
            return self._real["replace"](src, dst, *args, **kwargs)
        with self._lock:
            for key, path in ((skey, src), (dkey, dst)):
                if key is not None and (self._handles.get(key) or self._held(key)):
                    raise self._refuse(path)
            self._real["replace"](src, dst, *args, **kwargs)
            if self.settle is None or dkey is None:
                return
            hold = _Hold(dkey)
            self._holds.append(hold)
        try:
            self.settle(os.fsdecode(os.fspath(dst)))
        finally:
            with self._lock:
                self._holds.remove(hold)

    def unlink(self, path, *args, **kwargs):
        key = self._ours(path)
        if key is None:
            return self._real["unlink"](path, *args, **kwargs)
        with self._lock:
            if self._handles.get(key):
                raise self._refuse(path)
            self._real["unlink"](path, *args, **kwargs)
            for hold in self._holds:
                if hold.key == key:
                    hold.doomed = True

    def rename(self, src, dst, *args, **kwargs):
        skey, dkey = self._ours(src), self._ours(dst)
        if skey is None and dkey is None:
            return self._real["rename"](src, dst, *args, **kwargs)
        with self._lock:
            if self._handles.get(skey):
                raise self._refuse(src)
            if not os.path.lexists(src):
                raise FileNotFoundError(2, "The system cannot find the file specified", os.fsdecode(os.fspath(src)))
            hold = _Hold(skey)
            self._holds.append(hold)
        try:
            self.pause(os.fsdecode(os.fspath(src)))
        except BaseException:
            with self._lock:
                self._holds.remove(hold)
            raise
        with self._lock:
            self._holds.remove(hold)
            if hold.doomed:
                raise self._refuse(src)
            if os.path.lexists(dst):
                raise FileExistsError(183, "Cannot create a file when that file already exists",
                                      os.fsdecode(os.fspath(dst)))
            self._real["rename"](hold.key, dst, *args, **kwargs)
            moved = self._key(dst)
            for other in self._holds:
                if other.key == hold.key:
                    other.key = moved


def install(monkeypatch, root, pause=None, settle=None):
    """Install the seam for the files under `root` until the test ends; returns it."""
    seam = WindowsFileSemantics(root, pause, settle)
    monkeypatch.setattr(builtins, "open", seam.open)
    monkeypatch.setattr(io, "open", seam.open)
    monkeypatch.setattr(os, "replace", seam.replace)
    monkeypatch.setattr(os, "rename", seam.rename)
    monkeypatch.setattr(os, "unlink", seam.unlink)
    monkeypatch.setattr(os, "remove", seam.unlink)
    accessor = getattr(pathlib, "_NormalAccessor", None)
    if accessor is not None:
        # Python 3.10: class attributes, so plain functions would be bound as methods.
        for name, fn in (("open", seam.open), ("replace", seam.replace),
                         ("rename", seam.rename), ("unlink", seam.unlink)):
            if name in vars(accessor):
                monkeypatch.setattr(accessor, name, staticmethod(fn))
    return seam


def folders_replace_files(monkeypatch):
    """A folder renamed by path, as Windows answers it. `os.replace` puts it in the place of a
    file and the file is gone, where rename(2) says ENOTDIR; `os.rename` refuses whatever is
    there, but for the entry itself (another case of its name). Not for calls with a folder
    handle, which Windows does not have."""
    if os.name == "nt":
        return
    real, real_rename = os.replace, os.rename

    def rename(src, dst, **handles):
        if (not any(fd is not None for fd in handles.values()) and os.path.lexists(dst)
                and not os.path.samestat(os.lstat(src), os.lstat(dst))):
            raise FileExistsError(errno.EEXIST, "Cannot create a file when that file already exists",
                                  os.fsdecode(os.fspath(src)), 183, os.fsdecode(os.fspath(dst)))
        return real_rename(src, dst, **handles)

    def replace(src, dst, **handles):
        if (not any(fd is not None for fd in handles.values()) and os.path.isdir(src) and not os.path.islink(src)
                and os.path.lexists(dst) and (os.path.islink(dst) or not os.path.isdir(dst))):
            os.unlink(dst)
        return real(src, dst, **handles)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "rename", rename)


def folders_in_use_stay(monkeypatch):
    """`os.rename` of a folder is refused while this process has a file below it open, whoever
    opened it and however (`os.open` too), as on Windows. Needs /proc/self/fd; False without it,
    and where the system answers so itself."""
    if os.name == "nt" or not os.path.isdir("/proc/self/fd"):
        return False
    real = os.rename

    def open_below(folder):
        for fd in range(4096):                  # which file, not how many: a free number has none
            try:
                target = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:
                continue
            if target.startswith(folder + os.sep) and os.path.isfile(target):
                return True
        return False

    def rename(src, dst, **handles):
        if os.path.isdir(src) and not os.path.islink(src) and open_below(os.path.realpath(src)):
            raise PermissionError(*ACCESS_DENIED, os.fsdecode(os.fspath(src)))
        return real(src, dst, **handles)
    monkeypatch.setattr(os, "rename", rename)
    accessor = getattr(pathlib, "_NormalAccessor", None)
    if accessor is not None and "rename" in vars(accessor):    # Python 3.10
        monkeypatch.setattr(accessor, "rename", staticmethod(rename))
    return True


def hold_until_the_first_retry(monkeypatch, target):
    """A reader thread that keeps `target` open until the calling thread's first retry sleep
    (`secure_store.time.sleep`), which releases it and waits until it is closed. Other threads
    sleep for real. Returns the thread."""
    from fake_clock import only_on_thread
    from vaf.core import secure_store
    opened, release, closed = threading.Event(), threading.Event(), threading.Event()

    def reader():
        with open(target, "rb"):
            opened.set()
            release.wait(10)
        closed.set()

    def first_retry(_s):
        release.set()
        assert closed.wait(10)

    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(first_retry))
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    assert opened.wait(10)
    return t


def write_until_the_first_retry(monkeypatch, root, target, write):
    """The seam under `root`, with `write()` running on a thread of its own and standing in the
    last moment of its replace of `target` (`settle`) when this returns: an `open()` of the
    target is refused. The calling thread's first retry sleep lets the writer finish. Returns
    (seam, writer)."""
    from fake_clock import only_on_thread
    from vaf.core import secure_store
    settling, release = threading.Event(), threading.Event()
    wanted = WindowsFileSemantics._key(target)

    def settle(dst):
        if WindowsFileSemantics._key(dst) == wanted and not settling.is_set():
            settling.set()
            release.wait(5)

    seam = install(monkeypatch, root, settle=settle)
    writer = threading.Thread(target=write, daemon=True)

    def first_retry(_s):
        release.set()
        writer.join(10)

    monkeypatch.setattr(secure_store.time, "sleep", only_on_thread(first_retry))
    writer.start()
    assert settling.wait(10)
    return seam, writer


def retry_like_windows(monkeypatch):
    """The store writer's retry as it runs on Windows (`secure_store._on_windows`), with the
    machine key pinned to the file backend so nothing reaches for the OS keyring."""
    from vaf.core import secure_store
    monkeypatch.setattr(secure_store, "_on_windows", lambda: True)
    monkeypatch.setattr(secure_store, "_default_kek_backend", lambda: "file")


def refuse_reads(monkeypatch, *targets, error=ACCESS_DENIED):
    """`targets` cannot be opened for reading, by any thread, until `clear()` of the returned
    set: another program holds them, or this account may not read them. A replace still goes
    through, as it does once such a holder lets go between a read and the write after it.
    `error`: (errno, text) of the refusal; another errno is a failure of any system, such as no
    free file handle."""
    refused = {WindowsFileSemantics._key(t) for t in targets}
    real = builtins.open

    def refusing(file, mode="r", *args, **kwargs):
        if (not isinstance(file, int) and str(mode).startswith("r")
                and WindowsFileSemantics._key(file) in refused):
            raise OSError(*error, os.fsdecode(os.fspath(file)))
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", refusing)
    monkeypatch.setattr(io, "open", refusing)
    accessor = getattr(pathlib, "_NormalAccessor", None)
    if accessor is not None and "open" in vars(accessor):      # Python 3.10
        monkeypatch.setattr(accessor, "open", staticmethod(refusing))
    return refused
