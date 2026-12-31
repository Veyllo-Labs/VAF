# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Which attached document is which, in the list a chat keeps (``sidebar_documents``).

Every entry has an ``id``, fixed for its lifetime in the chat. A name does not identify a
document (two folders hold a ``report.docx`` each), a place in the list changes, and a digest
of the bytes needs the bytes, which a browser no longer has after a reload. So whoever changes
the list names the documents it means, and one the chat already has is kept as it is stored.

Five writers use this: the server's ``set_sidebar_documents``, the documents that come with a
chat message, the report viewer, and the tools ``document_viewer`` and ``cloud_storage``.

NAMED BOUNDARY: internal, not on the ``vaf`` facade. The facade has no attachment list, all
five writers are in this tree, and no application built on VAF writes one. What such an
application or another interface sees are the messages, which carry the ``id``.

Pure functions over the entries, no storage and no server.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Optional

__all__ = ["Match", "as_stored", "document_id", "match", "with_ids"]

# What an id a client proposes may look like. Anything else counts as none.
_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


def _valid(value: Any) -> str:
    """``value`` when it is an id, else ``""``."""
    return value if isinstance(value, str) and _ID.fullmatch(value) else ""


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts).encode("ascii")).hexdigest()[:32]


def document_id(source: str = "") -> str:
    """The id of a new document. With a ``source`` (a file's real path, a file in a cloud) the
    same one every time, so the same file opened again is the same document; the source cannot
    be read from it. Without one, a random id."""
    return f"src-{_digest(source)}" if source else uuid.uuid4().hex


def with_ids(documents: Any) -> list:
    """Copies of the entries a chat has stored, each with an id of its own. One stored before
    documents had ids gets it from its name, path and preview digest, and from its number among
    exact twins: the same on every load, so reading a chat writes nothing."""
    entries = [dict(doc) for doc in documents or () if isinstance(doc, dict)]
    taken: set = set()
    for entry in entries:
        entry["id"] = own = "" if _valid(entry.get("id")) in taken else _valid(entry.get("id"))
        if own:
            taken.add(own)
    twins: dict = defaultdict(int)
    for entry in entries:
        if entry["id"]:
            continue
        what = tuple(str(entry.get(key) or "") for key in ("name", "path", "previewSha256"))
        while not entry["id"] or entry["id"] in taken:
            entry["id"] = f"old-{_digest(*what, twins[what])}"
            twins[what] += 1
        taken.add(entry["id"])
    return entries


def as_stored(entry: dict) -> dict:
    """An entry as a chat stores it: without the file's bytes, which can be 10-25 MB in the
    chat's file, and without ``kept``, which says something about one answer only. A ``kept``
    entry that has bytes keeps them: they could not be saved as a file
    (`session.attachments_on_disk`), so the chat has the only copy."""
    left_out = ("kept",) if entry.get("kept") else ("data", "kept")
    return {key: value for key, value in entry.items() if key not in left_out}


@dataclass(frozen=True)
class Match:
    """What one sent entry means. ``kept``: the stored entry it names, to be left as it is.
    Else ``new_id``: a new document with that id. Neither: it is gone from the chat."""
    kept: Optional[dict] = None
    new_id: str = ""


def match(sent: list, stored: list) -> list:
    """One `Match` for each entry of ``sent``, a list a client sent, against ``stored`` (from
    `with_ids`), in order:

    1. An id the chat has: that document, whatever else the entry says, its ``data`` included.
    2. No id and no ``data``: the next document of that name. This is how a client that knows
       no ids names one it was given.
    3. ``data``, also an empty string (an empty file): a new document, with the sent id when
       it is well formed and free.
    4. Anything else names a document the chat no longer has. It is dropped, never stored
       empty.

    No stored document is used twice. One pass over both lists."""
    by_id = {entry["id"]: entry for entry in stored}
    of_name: dict = defaultdict(list)
    for entry in reversed(stored):
        of_name[_name(entry)].append(entry)
    used: set = set()
    issued: set = set()
    result = []
    for entry in sent:
        if not isinstance(entry, dict):
            result.append(Match())
            continue
        own, data = _valid(entry.get("id")), entry.get("data")
        kept = by_id.get(own) if own not in used else None
        if kept is None and not own and data is None:
            waiting = of_name[_name(entry)]
            while waiting and kept is None:
                candidate = waiting.pop()
                kept = candidate if candidate["id"] not in used else None
        if kept is not None:
            used.add(kept["id"])
            result.append(Match(kept=kept))
        elif isinstance(data, str):
            new_id = own if own and own not in by_id and own not in issued else document_id()
            issued.add(new_id)
            result.append(Match(new_id=new_id))
        else:
            result.append(Match())
    return result


def _name(entry: dict) -> str:
    name = entry.get("name")
    return name if isinstance(name, str) else ""
