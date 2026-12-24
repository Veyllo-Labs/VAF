# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Project Context Loader (VAF.md)

Inspired by Gemini CLI's "context files" concept (e.g. GEMINI.md).
This module finds and loads a project-local context file that provides
stable instructions for the agent across sessions.

Rules:
- OS-independent path handling (Path)
- Safe size limits to avoid context blowups
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional


DEFAULT_CONTEXT_FILENAMES = (
    "VAF.md",
    # Hidden folder variant (nice for repos)
    str(Path(".vaf") / "VAF.md"),
)


@dataclass(frozen=True)
class ProjectContext:
    path: Path
    content: str
    truncated: bool = False


def _own_file(folder: Path, name: str, on_skipped=None) -> Optional[Path]:
    """The real path of ``name`` in ``folder`` (itself a real path), or None when there is no
    such file or its text is not this folder's own.

    The text goes into the prompt, and a project's files are often somebody else's work. So a
    link is followed only to a file inside the same folder that the file tools may read
    (`is_safe_path`): one that leads out of the folder, over a linked ``.vaf`` too, is
    treated as no file. ``on_skipped(folder, name, why)`` hears of such a link: where the link
    lies and why in words, never where it leads, and the same whether or not anything is there."""
    def skipped(why: str) -> None:
        if on_skipped is not None:
            on_skipped(folder, name, why)
    candidate = os.path.join(folder, name)
    try:
        real = os.path.realpath(candidate)
        if folder not in Path(real).parents:
            return skipped("it is a link that leads out of its folder")
        if os.path.normcase(real) != os.path.normcase(candidate):
            from vaf.tools.filesystem import is_safe_path
            if not is_safe_path(real, read_only=True)[0]:
                return skipped("it is a link to a file that VAF keeps out of the prompt, such "
                               "as .env or a key file")
        return Path(real) if os.path.isfile(real) else None
    except (OSError, ValueError):
        return None


def _find(start_dir: Path, filenames: tuple[str, ...], stop_at: Optional[Path],
          on_skipped=None) -> Optional[tuple[Path, Path]]:
    """(the file as named, its real path) of the nearest context file, or None."""
    cur = start_dir.resolve()
    ceiling = stop_at.resolve() if stop_at is not None else None
    if ceiling is not None and cur != ceiling and ceiling not in cur.parents:
        return None

    # Walk upwards until the ceiling or the filesystem root
    while True:
        for name in filenames:
            real = _own_file(cur, name, on_skipped)
            if real is not None:
                return cur / name, real

        if cur.parent == cur or cur == ceiling:
            return None
        cur = cur.parent


def find_project_context_file(start_dir: Path, filenames: tuple[str, ...] = DEFAULT_CONTEXT_FILENAMES,
                              *, stop_at: Optional[Path] = None) -> Optional[Path]:
    """
    Search upwards from start_dir for a VAF context file.
    Returns the first match found, preferring nearest parent. A link out of the folder it
    lies in is no match (`_own_file`), and the search goes on.

    `stop_at` is the highest folder searched: a chat's project inside a person's own tree
    must not pick up a VAF.md above it, which belongs to someone else (the owner's home, the
    shared projects root). Without it the walk goes to the filesystem root, which is right
    for a terminal started in the person's own directory.
    """
    found = _find(start_dir, filenames, stop_at)
    return found[0] if found else None


def load_project_context(start_dir: Path, max_chars: int = 12_000,
                         *, stop_at: Optional[Path] = None,
                         on_skipped: Optional[Callable[[Path, str, str], None]] = None
                         ) -> Optional[ProjectContext]:
    """
    Load context from VAF.md if present (searching upwards, never above `stop_at`).
    Content is truncated to max_chars to avoid context overflow. `on_skipped(folder, name,
    why)` is called for a link that is not followed (`_own_file`).
    """
    found = _find(start_dir, DEFAULT_CONTEXT_FILENAMES, stop_at, on_skipped)
    if not found:
        return None
    path, real = found

    # Opened without following a link, in the very folder that was judged: a file or a folder
    # swapped for a link since then is refused.
    from vaf.core.path_jail import open_for_read
    try:
        with open_for_read(real, expect_folder=real.parent) as fh:
            text = fh.read().decode("utf-8", errors="replace").strip()
    except Exception:
        return None

    if not text:
        return None

    if len(text) > max_chars:
        return ProjectContext(path=path, content=text[:max_chars] + "\n\n[... truncated ...]", truncated=True)

    return ProjectContext(path=path, content=text, truncated=False)


