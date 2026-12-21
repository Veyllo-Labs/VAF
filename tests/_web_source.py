# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The web scripts and their code, as the static web pins read them.

web/ has no test runner of its own, so many tests pin a component by searching its source text.
Such a pin must neither be satisfied nor broken by the comment that explains it, so it searches
the code with the comments taken out. That used to be fourteen hand-rolled regex and line
filters, and measured against the TypeScript parser's comment ranges over every web script, each
of them hid real code somewhere: a ``//`` inside a string ended the line (``" // "``,
``'http://a'``), the ``/*`` of ``'image/*'`` paired with a distant ``*/`` and removed everything
between, or a code line that only starts like a comment (``*/ x``, ``* 2``) was dropped whole.
The best of them, a regex that starts a comment only after whitespace, still hid code in 65 of
167 files and ran quadratic on a run of unterminated `` /*``.

This module is the one scanner, a small lexer that knows strings, template literals with nested
``${}`` code, regex literals and both comment forms:

- ``strip_js_comments`` blanks every comment, ``blank_js_literals`` also blanks the contents of
  string, template-text and regex literals (code inside ``${}`` stays). Both turn a blanked
  character into a space and keep every newline, so the output has the input's length, offsets
  and line numbers. ``strip_js_comments`` is idempotent.
- Each character is visited a constant number of times. The one look-back, which tells a regex
  literal from a division, walks only the whitespace and the single word right before that
  ``/``, so the cost is linear in the input on every shape.
- ``tests/test_web_source_strip.py`` holds ``strip_js_comments`` equal to the TypeScript
  parser's comment ranges on every web script and on seeded random programs.

Named lexical boundaries, none of which occurs under web/ today (the corpus test turns red the
day one does, naming the file and line):

(a) JSX text is lexed as code, so a ``//``, a ``/*`` or an unpaired quote in JSX text is
    misread. ``</`` (a closing tag) is the one JSX shape handled: it never starts a regex.
(b) A regex literal right after ``)`` or ``}`` (``if (x) /re/.test(s)``) is read as a division.
(c) A division right after a postfix ``++`` or ``--`` is read as a regex literal.
"""
import os
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "web"

# Every script suffix the web build can bundle.
SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
# Build output and installed packages: pruned, never walked.
BUILD_DIRS = frozenset({"node_modules", ".next", "out"})

# A `/` starts a regex literal after one of these, after a keyword below, or at the start of the
# text; after anything else it is a division. `)`, `]` and `}` are not here: after them a `/` is
# a division, or JSX text in `{a}/{b}` (boundary (b) above).
_REGEX_PRECEDERS = frozenset("(,=:[!&|?{;+-*%<>~^")
_REGEX_KEYWORDS = frozenset((
    "return", "typeof", "case", "in", "of", "void", "delete", "throw",
    "instanceof", "new", "yield", "await", "else", "do",
))
_WHITESPACE = " \t\r\n"


def web_scripts(root: Path = WEB) -> Iterator[tuple[Path, str]]:
    """Every script under `root` the web build can bundle, as (path, text with LF line ends).

    Directories and file names are walked in sorted order, so the output is stable."""
    for parent, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in BUILD_DIRS)  # pruned, not walked and filtered
        for name in sorted(files):
            path = Path(parent) / name
            if path.suffix in SCRIPT_SUFFIXES:
                yield path, path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")


def strip_js_comments(src: str) -> str:
    """`src` with every `//` and `/* */` comment blanked to spaces, newlines kept.

    Strings, template text, code in `${}` and regex literals stay as they are. A slice of a file
    must begin in code: one that begins inside a comment or a literal is read wrongly, so strip
    the whole file first and slice after."""
    return _scan(src, blank_literals=False)


def blank_js_literals(src: str) -> str:
    """`src` with its comments AND the contents of its string, template-text and regex literals
    blanked to spaces; the quotes, the slashes and the code inside `${}` stay."""
    return _scan(src, blank_literals=True)


def _scan(src: str, *, blank_literals: bool) -> str:
    out = list(src)
    n = len(src)
    i = 0
    # Each entry is the brace depth at which a template's `${` was opened.
    template_stack: list[int] = []
    depth = 0

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    def literal(a: int, b: int) -> None:
        if blank_literals:
            blank(a, b)

    def starts_regex(pos: int) -> bool:
        if pos > 0 and src[pos - 1] == "<":
            return False  # `</tag>`: a JSX closing tag, never a regex literal
        k = pos - 1
        # `out`, not `src`: a comment before the `/` is blank by now and counts as whitespace.
        while k >= 0 and out[k] in _WHITESPACE:
            k -= 1
        if k < 0:
            return True
        if out[k].isalnum() or out[k] in "_$":
            j = k
            while j >= 0 and (out[j].isalnum() or out[j] in "_$"):
                j -= 1
            return src[j + 1:k + 1] in _REGEX_KEYWORDS
        return out[k] in _REGEX_PRECEDERS

    def scan_template(pos: int) -> int:
        """Scan a template body from `pos` (after the backtick or a `}`) up to `${` or its end."""
        k = pos
        while k < n:
            c = src[k]
            if c == "\\":
                k += 2
                continue
            if c == "`":
                literal(pos, k)
                return k + 1
            if c == "$" and k + 1 < n and src[k + 1] == "{":
                literal(pos, k)
                template_stack.append(depth)
                return k + 2
            k += 1
        literal(pos, n)
        return n

    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c in "'\"":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            literal(i + 1, min(j, n))
            i = j + 1
        elif c == "`":
            i = scan_template(i + 1)
        elif c == "/" and starts_regex(i):
            j = i + 1
            in_class = False
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    break
                j += 1
            literal(i + 1, min(j, n))
            i = j + 1
        elif c == "{":
            depth += 1
            i += 1
        elif c == "}":
            if template_stack and template_stack[-1] == depth:
                template_stack.pop()
                i = scan_template(i + 1)
            else:
                depth -= 1
                i += 1
        else:
            i += 1
    return "".join(out)
