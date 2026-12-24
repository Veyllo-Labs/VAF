# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""``@path`` in a message a person typed at a terminal: the file's text goes to the agent.

The one home of that expansion, in two halves. `read_at_files` reads the files the tokens name,
in the terminal's own process and folder. `inline_at_files` puts the contents in place of the
tokens. A terminal that runs the agent itself does both; one attached to VAF's service reads
the files and sends their contents beside the message, and the service's runner puts them in
for the agent's turn, so the stored chat holds what the person typed.

Only for text a person typed into a prompt box: it reads any file the terminal's user may read.
A timer's text, which the model writes, is never expanded. NAMED BOUNDARY: not on the public
facade, because it is an affordance of VAF's prompt box, not of the agent.

Stdlib only.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

__all__ = ["AT_FILE_RE", "AT_FILES_LIMIT", "check_at_files", "inline_at_files", "inlined_size",
           "read_at_files", "without_file_blocks"]

# The optional drive-letter group is what makes a Windows absolute path work: without it
# "@C:\\Users\\me\\note.txt" matched only "C", because the colon is not in the character class.
# A single letter before the colon is required, so an ordinary "@name:value" still captures
# just "name".
AT_FILE_RE = re.compile(r"@((?:[A-Za-z]:)?[\w\./\\-]+)")

# The most characters one attached message may come to with its files in it. A message can name
# one file many times, so a small frame can stand for a very large text.
AT_FILES_LIMIT = 16 * 1024 * 1024


_OPENS, _CLOSES = "--- FILE: ", "\n----------------"
_OPENING_LINE = re.compile("^" + _OPENS, re.MULTILINE)
_CLOSING_LINE = re.compile("^" + _CLOSES.strip() + "$", re.MULTILINE)


def _block(path: str, content: str) -> str:
    return f"\n\n{_OPENS}{path} ---\n{content}{_CLOSES}\n"


def without_file_blocks(text: str) -> str:
    """A message without the texts of the files put into it: the person's words before,
    between and after them, joined by blanks. A message that holds no block comes back as it is.

    A block starts at a line that begins with its head and ends at the LAST closing line before
    the next head (or before the end of the message), because a file can hold a closing line
    itself. Without a closing line it goes up to the next head. The head inside a line of
    ordinary text cuts nothing. The text alone does not say everything:

    - A file that holds a line beginning with a head reads as two blocks. All of it still goes,
      unless it also holds a closing line above that head: then the text between those two lines
      stays, as if a person had typed it between two files.
    - Words typed below the last file go too when a line of 16 dashes follows them.

    NAMED BOUNDARY: this is the block of `inline_at_files` and of a file a client sends with a
    chat message (`process_uploaded_files`). Other lanes put a document into the message under
    marks of their own, and their text is not cut: an attachment of the document panel, which
    is how VAF's own page sends a document (``[Attachment 1]``,
    vaf/core/headless_runner.py), a document sent over Telegram or Discord
    (``--- Document content ---``, the two bridges) and the document open in the editor
    (``--- CURRENT DOCUMENT (Editor)``, vaf/harness/web_server.py). None but the last of them
    marks where its text ends, so cutting them needs such a mark from the builder first."""
    heads = [match.start() for match in _OPENING_LINE.finditer(text)]
    if not heads:
        return text
    words = [text[:heads[0]]]
    for head, end in zip(heads, heads[1:] + [len(text)]):
        closing = None
        for closing in _CLOSING_LINE.finditer(text, head, end):
            pass
        if closing:
            words.append(text[closing.end():end])
    return " ".join(part.strip() for part in words if part.strip())


def read_at_files(text: str, on_error: Optional[Callable[[str], None]] = None) -> Dict[str, str]:
    """``{path as typed: content}`` for every ``@path`` in ``text`` that names a readable UTF-8
    file, relative paths read against the process's folder. A file that cannot be read is
    left out and told to ``on_error`` as one sentence; its token then stays in the message."""
    contents: Dict[str, str] = {}
    if "@" not in text:
        return contents
    for path in dict.fromkeys(AT_FILE_RE.findall(text)):
        try:
            with open(path, "r", encoding="utf-8") as f:
                contents[path] = f.read()
        except Exception as exc:
            if on_error is not None:
                on_error(f"Failed to attach {path}: {exc}")
    return contents


def inline_at_files(text: str, contents: Optional[Mapping[str, str]]) -> str:
    """``text`` with every ``@path`` whose content is given replaced by the file's block. Any
    other token stays as typed, and a content no token names appears nowhere."""
    if not contents:
        return text
    return AT_FILE_RE.sub(
        lambda m: _block(m.group(1), contents[m.group(1)]) if m.group(1) in contents
        else m.group(0), text)


def _measure(text: str, contents: Mapping[str, str], limit: Optional[int] = None
             ) -> Tuple[int, set]:
    """(the characters `inline_at_files` would return, the paths a token names), in one pass
    that builds nothing and ends as soon as ``limit`` is passed."""
    size, named = len(text), set()
    for match in (AT_FILE_RE.finditer(text) if contents else ()):
        if limit is not None and size > limit:
            break
        path = match.group(1)
        if path in contents:
            named.add(path)
            size += len(_block(path, "")) + len(contents[path]) - len(path) - 1     # the "@"
    return size, named


def inlined_size(text: str, contents: Optional[Mapping[str, str]]) -> int:
    """How many characters `inline_at_files` would return, without building them."""
    return _measure(text, contents or {})[0]


def check_at_files(value: Any, text: str) -> Tuple[Dict[str, str], str]:
    """``(contents, "")`` for the ``atFiles`` a client sent with ``text``, or ``({}, why not)``.

    ``value`` is a list of ``{"path", "content"}`` with the paths as typed. Only what a token
    of ``text`` names is kept, so nothing reaches the agent that the stored message does not
    show, and a message that would grow past `AT_FILES_LIMIT` is refused before it is built.
    The text is read once, and not at all when no file came or it is too long already: the
    caller is a server's event loop."""
    if not isinstance(value, list) or not all(
            isinstance(item, dict) and isinstance(item.get("path"), str)
            and isinstance(item.get("content"), str) for item in value):
        return {}, "atFiles is a list of {path, content}, both text"
    contents = {item["path"]: item["content"] for item in value}
    if not contents:
        return {}, ""
    size, named = (_measure(text, contents, AT_FILES_LIMIT) if len(text) <= AT_FILES_LIMIT
                   else (len(text), set()))
    if size > AT_FILES_LIMIT:
        return {}, (f"The message with its files is too large: more than {AT_FILES_LIMIT:,} "
                    "characters")
    return {path: contents[path] for path in named}, ""
