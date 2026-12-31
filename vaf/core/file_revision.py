# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Saving a file the person edits never overwrites what changed on disk meanwhile.

WHY THIS EXISTS. The editors' save routes wrote whatever the browser sent. Measured: the
agent edits a file the person has open, the person saves, and the agent's change is gone with
nothing said; two tabs on one file overwrite each other the same way. A save now names the
revision it was edited from, and a file that is no longer at that revision is not written.

- `revision_of(path)`: the SHA-256 of the file's bytes, or None when there is no file, read in
  the folder that `path`, a REAL path, names (`PathEscape` when it is another one). Not the
  modification time: FAT keeps it to two seconds, network shares round it, and a copy can
  carry the old one, so two different contents could share a "revision".
- `write_if_revision(path, data, base)`: under a lock per path, compare `base` with the file
  as it is now and write only when they agree - atomically, keeping the file's mode (a
  document is not a secret, unlike the stores `secure_store` usually writes). `base=None`
  means "a new file": it is refused when one exists. Raises `RevisionConflict` with the
  current revision otherwise. `path` is the REAL path the caller judged
  (`path_jail.place_for_write`), and both the comparison and the write keep to that folder: one
  that was replaced meanwhile is refused (`PathEscape`, `WriteRefused`).
- `edit_copy_path(path)`: `<name> (bearbeitet)<ext>`, the ONE copy a lossy editor save goes
  to instead of the original (the web server's office routes decide when; see
  `office_loss_report` there).
- `workspace_copy_path(src, workspace)`: the same name in a chat's workspace, where the edit
  of a file that is not the chat's own goes (a chat attachment, another folder's file).

NAMED BOUNDARY: the lock is per process. Another process writing the same file (the agent's
own `write_file` in a sub-agent, a program of the person's) is caught by the comparison, not
kept out by the lock: between the check and the rename there is a window of one write.
"""
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Dict, Optional

EDIT_COPY_SUFFIX = " (bearbeitet)"

_locks_guard = threading.Lock()
_locks: Dict[str, threading.Lock] = {}


class RevisionConflict(Exception):
    """The file is no longer at the revision the save was edited from."""

    def __init__(self, current: Optional[str]):
        super().__init__("the file changed on disk since it was opened")
        self.current = current


def digest_of_handle(fh, max_bytes: Optional[int] = None) -> tuple:
    """``(SHA-256 hex, size)`` of an open binary handle's bytes from where it stands, read in
    1 MB pieces, so no copy of the file is held. With ``max_bytes`` at most one byte past it
    is read: a size over it means the file is larger (the caller refuses it)."""
    digest = hashlib.sha256()
    size = 0
    while True:
        want = 1 << 20 if max_bytes is None else min(1 << 20, max_bytes + 1 - size)
        if want <= 0:
            break
        chunk = fh.read(want)
        if not chunk:
            break
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def revision_of(path) -> Optional[str]:
    """The SHA-256 of the file's bytes, or None when there is no such file (a folder at the name
    is none). `path` is a REAL path: `PathEscape` when its folder is another one by now, or a
    link stands at the name, so an answer never speaks of a file somewhere else."""
    from vaf.core.path_jail import FolderMoved, PathEscape, open_for_read
    raw = os.path.abspath(os.fspath(path))
    try:
        with open_for_read(raw, expect_folder=os.path.dirname(raw)) as f:
            return digest_of_handle(f)[0]
    except FileNotFoundError:
        return None
    except FolderMoved:
        raise
    except PathEscape:
        if os.path.isdir(raw) and not os.path.islink(raw):
            return None
        raise


def _lock_for(path: Path) -> threading.Lock:
    key = str(Path(path).resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.Lock()
        return lock


def write_if_revision(path, data: bytes, base: Optional[str]) -> str:
    """Write `data` to `path` only while the file is still at `base` (None: no file yet).
    Returns the new revision; raises RevisionConflict with the current one otherwise.

    `path` is a REAL path (`path_jail.place_for_write`) that the caller judged by its own rule:
    whether something may be written there is not asked again here. Missing folders are made.
    `PathEscape` or `WriteRefused` when its folder is another one by now, or a link stands at
    the name; ``OSError`` as it is."""
    from vaf.core.path_jail import replace_below
    raw = os.path.abspath(os.fspath(path))
    folder, name = os.path.split(raw)
    with _lock_for(Path(raw)):
        current = revision_of(raw)
        if (base or None) != current:
            raise RevisionConflict(current)
        replace_below(folder, name, data, create=True, new_mode=0o644, judged=True)
    return hashlib.sha256(data).hexdigest()


def edit_copy_path(path) -> Path:
    """Where a lossy save of `path` goes: `<name> (bearbeitet)<ext>` beside it. Only a lossy
    file is asked: the copy the editor wrote holds nothing it cannot write again, so it is
    saved in place from then on and no second copy appears."""
    target = Path(path)
    return target.with_name(f"{target.stem}{EDIT_COPY_SUFFIX}{target.suffix}")


def workspace_copy_path(src, workspace) -> Path:
    """Where the edit of ``src`` goes when ``src`` is not the chat's own file (an
    attachment, a file of another folder): `edit_copy_path`'s name, in ``workspace``. The
    agent's spreadsheet tool and the grid editor both name it here, so either lane finds
    the copy the other made instead of making a second one."""
    return Path(workspace) / edit_copy_path(Path(src).name).name
