# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The descriptors a block of code opened itself and left open.

A test that counts the whole process's descriptors (``/proc/self/fd`` before and after)
judges every thread and every finalizer of the run, not the code under test: a thread an
earlier test left behind, or a garbage collection inside the window, closes or opens a
descriptor of its own, and the count moves (live incident: ``assert 34 == 35`` on a CI
runner, one descriptor FEWER after the block, while the code under test leaked none).

`DescriptorWindow` judges ownership instead. For its block, ``os.open``, ``os.pipe``,
``os.pipe2`` (where present) and ``os.dup`` are wrappers that call the original and record
each descriptor they return, with its ``os.fstat`` identity ``(st_dev, st_ino)``, when the
calling thread is not foreign: foreign are the threads that were alive when the window
opened, except the one that opened it. A thread started inside the window counts as the
block's own. `left_open` reports a recorded descriptor only while that number is still
open AND still the recorded object, so a number closed by the block and reused by another
thread for something else is not reported.

Named boundaries:
- Descriptors made without those four functions (the builtin ``open()``, ``socket``,
  ``os.dup2``, a C extension's own) are not seen.
- The swap is process-wide for the window, like `command_cost.measure_check`'s: a foreign
  thread is told apart by its id, not by isolation.
- ``os.open in os.supports_dir_fd`` is False while the wrapper is installed. Safe for
  ``vaf/``: each such membership test there is evaluated at import (``path_jail._DIR_FD``,
  ``persistence._MKDIR_DIR_FD``) or tests ``os.mkdir`` (``code_audit``).
- A number reused for the same object by a foreign thread (both opened the same folder)
  reads as still open: an extra report, never a missed one.
"""
import os
import threading

_WRAPPED = ("open", "pipe", "pipe2", "dup")


class DescriptorWindow:
    """``with DescriptorWindow() as window: ...`` then ``assert window.left_open() == []``."""

    def __init__(self):
        self._recorded = {}
        self._originals = {}
        self._foreign = frozenset()
        self._lock = threading.Lock()

    def _record(self, fds) -> None:
        if threading.get_ident() in self._foreign:
            return
        for fd in fds:
            try:
                st = os.fstat(fd)
            except OSError:
                continue
            with self._lock:
                self._recorded[fd] = (st.st_dev, st.st_ino)

    def _wrap(self, name, original):
        if name in ("pipe", "pipe2"):
            def wrapper(*args, **kwargs):
                pair = original(*args, **kwargs)
                self._record(pair)
                return pair
        else:
            def wrapper(*args, **kwargs):
                fd = original(*args, **kwargs)
                self._record((fd,))
                return fd
        wrapper.__wrapped__ = original
        return wrapper

    def __enter__(self):
        here = threading.get_ident()
        self._foreign = frozenset(t.ident for t in threading.enumerate()
                                  if t.ident is not None and t.ident != here)
        for name in _WRAPPED:
            original = getattr(os, name, None)
            if original is not None:
                self._originals[name] = original
        try:
            for name, original in self._originals.items():
                setattr(os, name, self._wrap(name, original))
        except BaseException:
            self._restore()
            raise
        return self

    def _restore(self) -> None:
        for name, original in self._originals.items():
            setattr(os, name, original)

    def __exit__(self, *exc):
        self._restore()
        return False

    @property
    def recorded(self) -> int:
        """How many distinct descriptor numbers the block opened (for a failure message)."""
        return len(self._recorded)

    def left_open(self) -> list:
        """``(fd, what it names)`` for every descriptor the block opened and left open, still
        the object it opened; the name is the ``/proc/self/fd`` link where there is one."""
        left = []
        with self._lock:
            recorded = sorted(self._recorded.items())
        for fd, identity in recorded:
            try:
                st = os.fstat(fd)
            except OSError:
                continue
            if (st.st_dev, st.st_ino) != identity:
                continue
            try:
                target = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:
                target = ""
            left.append((fd, target))
        return left
