# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A file on its way out: the open file, with the name the receiver sees.

VAF's senders (Telegram, Discord, WhatsApp, the Veyllo App) and the copy into a cloud folder
send what was judged and opened once. An `OutgoingFile` carries that open file from the place
that decided about it to the one that reads it, also through a queue, so nobody opens the path
again. A sender's ``file_path`` takes one of these or a plain path; a path is opened when the
sender is called and is the caller's decision, not judged here.

Whoever gets one from `OutgoingFile.of` or `OutgoingFile.judged` closes it, best with ``with``.
The file itself closes with the last of its holders, so a queue takes its own hold and
everybody else is done when their call returns. A hold keeps the file open, it is no second
place to read from: whoever handed the file to a queue does not read it any more, `size`
included.

NAMED BOUNDARY, the facade: not on ``vaf/__init__.py``. A tool of an application judges with
``vaf.walk_allowed(path).start()`` and hands ``entry.open()`` to its own client. VAF's
messenger senders are engine modules, so what they take is one too.
NAMED BOUNDARY, Windows: a file that is open here cannot be renamed or deleted by anybody until
it is sent (Python's ``open`` does not share that right), nor replaced by an atomic save
(``os.replace`` onto it), which then fails.
NAMED BOUNDARY, the size: `refusal_for` measures the open file. One its owner enlarges between
that and the upload goes out larger where the sender streams it (Telegram, Discord), and the
platform then refuses it; WhatsApp's copy and the Veyllo App's read stop at their limit.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import BinaryIO, Optional

from vaf.core import channels
from vaf.core.path_jail import JudgedEntry, JudgedWalk

_BLOCK = 1024 * 1024


#: What whoever sends a file is told to do when it cannot go out.
SENDER_STEP = "Send a smaller file or a link to it."
#: What the agent is told about a document whose arrival nobody confirmed.
UNCONFIRMED_STEP = "Nobody confirmed it. Send it again only if the user says it did not arrive."


class ArrivalUnknown(Exception):
    """A document or a text was sent and no answer came: it may have arrived. Not a failure, a
    second send could deliver it twice."""

    def __init__(self):
        super().__init__(UNCONFIRMED_STEP)


class PartlySent(Exception):
    """A long text went out in parts and broke off: the first ones arrived. ``arrived`` is the
    beginning of the text up to the end of the last part the platform confirmed, ``until`` its
    last words, so that only the rest is sent again. ``unclear``: the next part was sent and
    nobody confirmed it, so it may have arrived too. ``str()`` is the reason."""

    def __init__(self, arrived: str, reason: str, unclear: bool = False):
        super().__init__(reason)
        self.arrived = arrived
        self.until = " ".join(arrived.split())[-60:]
        self.unclear = unclear


class OutgoingFile:
    """An open binary file (it must be seekable) and ``name``, what the receiver sees."""

    def __init__(self, fh: BinaryIO, name: str):
        self._fh = fh
        self.name = os.path.basename(name)
        self._holders = 1
        self._lock = threading.Lock()

    @classmethod
    def judged(cls, entry: JudgedEntry) -> Optional["OutgoingFile"]:
        """The file that was judged, opened; None when the entry is no file. `PathEscape` when
        another one lies there by now, ``OSError`` when it cannot be read."""
        return cls(entry.open(), entry.name) if entry.is_file else None

    @classmethod
    def of(cls, value) -> Optional["OutgoingFile"]:
        """What a sender does with its ``file_path`` first: a hold on ``value`` when it is an
        `OutgoingFile`, the file at a path opened now, None for nothing and for a path without
        a file. Raises like `judged`."""
        if not value:
            return None
        if isinstance(value, cls):
            with value._lock:
                value._holders += 1
            return value
        return cls.judged(JudgedWalk(value, lambda _path: "").start())

    @property
    def size(self) -> int:
        return self._fh.seek(0, os.SEEK_END)

    def refusal_for(self, channel: str) -> str:
        """Why this file cannot go out over ``channel`` (a name of `vaf.core.channels`) and what
        to do, "" when it can. The one place that judges a file's size for a messenger. It judges
        the size now: a file that grows until it is read goes out larger."""
        reason = self.limit_reason(channel)
        if not reason:
            return ""
        return f"{reason} {SENDER_STEP if channels.CHANNEL_FILE_LIMITS.get(channel) else 'Send a link to it.'}"

    def limit_reason(self, channel: str) -> str:
        """`refusal_for` without the sender's next step, for a reader who is not the sender."""
        limit, label = channels.CHANNEL_FILE_LIMITS.get(channel, 0), channels.channel_label(channel)
        if channel == "veyllo_app":
            label = f"the {label}"
        if not limit:
            return f"VAF sends no files over {label}."
        if self.size <= limit:
            return ""
        mib = 1024 * 1024
        shown = f"{limit // 1000 // 1000} MB" if limit % mib else f"{limit // mib} MiB"
        return f"The document is larger than {shown}, the most VAF sends over {label}."

    def from_start(self) -> BinaryIO:
        """The open file at its first byte, for whoever reads it next."""
        self._fh.seek(0)
        return self._fh

    def close(self) -> None:
        with self._lock:
            self._holders -= 1
            last = self._holders == 0
        if last:
            self._fh.close()

    def __enter__(self) -> "OutgoingFile":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __str__(self) -> str:
        return self.name

    def private_copy(self, folder: Path, limit: int) -> Path:
        """A copy for a program that needs a path: ``folder/<random>/<name>``, readable by this
        user only. ``ValueError`` for a file over ``limit`` bytes, also when it grows past it
        while it is copied. Nothing of an unfinished copy stays."""
        if self.size > limit:
            raise ValueError(f"the file is larger than {limit} bytes")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        own = tempfile.mkdtemp(dir=folder)
        try:
            copy = Path(own, self.name)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            source, left = self.from_start(), limit
            with os.fdopen(os.open(copy, flags, 0o600), "wb") as out:
                while block := source.read(_BLOCK):
                    left -= len(block)
                    if left < 0:
                        raise ValueError(f"the file is larger than {limit} bytes")
                    out.write(block)
            return copy
        except BaseException:
            shutil.rmtree(own, ignore_errors=True)
            raise
