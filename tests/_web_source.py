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
  string, template-text and regex literals (code inside ``${}`` stays, also in a nested
  template). Both turn a blanked character into a space and keep every line terminator (LF, CR,
  U+2028, U+2029, each of which ends a line comment), so the output has the input's length,
  offsets and line numbers. ``strip_js_comments`` is idempotent.
- A ``/`` is a regex literal or a division by what precedes it: an operator, an opening bracket
  or a keyword that an expression follows starts a regex; a name, a number, ``)``, ``]``,
  ``}``, a keyword used as a member or private name (``obj.of / 2``, ``this.#default / 2``),
  TypeScript's non-null ``n!`` (also repeated, ``x!!``, and after a literal, ``'a'!``) and a
  postfix ``i++`` end an operand, so a division follows; after a spread (``[...typeof /re/]``)
  the keyword is one. Whitespace is what the TypeScript scanner skips, Unicode spaces included.
  ``</`` (a closing tag) never starts a regex.
- Each character is visited a constant number of times. The look-backs that tell a regex
  literal from a division walk only the whitespace and the single word or operator right before
  that ``/``, so the cost is linear in the input on every shape.
- ``tests/test_web_source_strip.py`` holds ``strip_js_comments`` equal to the TypeScript
  parser's comment ranges on every web script, on hard shapes and on seeded random programs,
  and ``blank_js_literals`` equal to its comment and literal ranges on web/app/page.tsx (its
  one caller's file), on the same shapes and programs.

Named lexical boundaries. None of them changes what ``strip_js_comments`` reads in any web
script today (the corpus test turns red the day one does, naming the file and line).
``blank_js_literals`` meets (a) in six web files today, through a quote or a ``/`` in JSX text;
web/app/page.tsx, the one file its caller reads, is not among them and is held to the parser.
``_BOUNDARY_SHAPES`` in the test holds one shape each, so a boundary that stops being one is
noticed:

(a) JSX text is lexed as code, so a ``//``, a ``/*``, an unpaired quote or a ``/`` right after
    the opening tag in JSX text is misread (``<p>see http://x</p>`` hides what follows on the
    line, ``<p>accepts image/*</p>`` up to the next ``*/``).
(b) A regex literal right after ``)`` or ``}`` (``if (x) /re/.test(s)``), or after a prefix
    ``!`` there (``if (x) !/re/.test(s)``), is read as a division.
(c) A variable named like a keyword an expression follows (``of``, ``await``, ``yield``, all
    legal names in some contexts) right before a division is read as the keyword, so the
    division is read as a regex literal.
"""
import os
import re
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
# a division, or JSX text in `{a}/{b}` (boundary (b) above). A postfix `!` (TypeScript's non-null
# assertion) and a postfix `++` or `--` are told apart from the prefix forms in `starts_regex`.
_REGEX_PRECEDERS = frozenset("(,=:[!&|?{;+-*%<>~^")
# The keywords an expression can follow. Right after a `.` the same word is a member name.
_REGEX_KEYWORDS = frozenset((
    "return", "typeof", "case", "in", "of", "void", "delete", "throw",
    "instanceof", "new", "yield", "await", "else", "do", "default",
))
# ECMAScript's four line terminators: each one ends a line comment and a regex literal, and a
# blanked span keeps every one of them, so line numbers stay true.
_LINE_TERMINATORS = "\n\r\u2028\u2029"
_LINE_END = re.compile("[\n\r\u2028\u2029]")
# The whitespace the TypeScript scanner skips between tokens: the ASCII ones, NBSP, NEL, the
# byte-order mark and the Unicode space separators (U+1680, U+2000 to U+200B, U+202F, U+205F,
# U+3000).
_WHITESPACE = frozenset(" \t\v\f\xa0\x85\ufeff\u1680\u202f\u205f\u3000" + _LINE_TERMINATORS
                        + "".join(chr(c) for c in range(0x2000, 0x200C)))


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
            if out[k] not in _LINE_TERMINATORS:
                out[k] = " "

    def literal(a: int, b: int) -> None:
        if blank_literals:
            blank(a, b)

    def is_word(ch: str) -> bool:
        return ch.isalnum() or ch in "_$"

    def before(k: int) -> int:
        """The last position at or before `k` that is not whitespace, or -1. Reads `out`, not
        `src`: a comment there is blank by now and counts as whitespace."""
        while k >= 0 and out[k] in _WHITESPACE:
            k -= 1
        return k

    def keyword_ends_at(k: int) -> bool:
        """Whether the word ending at `k` is a keyword an expression can follow."""
        j = k
        while j >= 0 and is_word(out[j]):
            j -= 1
        if src[j + 1:k + 1] not in _REGEX_KEYWORDS:
            return False
        if j >= 0 and out[j] == "#":
            return False  # `this.#default / 2`: a private name, not the keyword
        p = before(j)
        if p >= 2 and out[p - 2:p + 1] == [".", ".", "."]:
            return True  # `[...typeof /re/]`: a spread, the keyword follows it
        return not (p >= 0 and out[p] == ".")  # `obj.of / 2`: a member name, not the keyword

    def ends_an_operand(k: int, op: int) -> bool:
        """Whether position `k` ends an operand that the postfix operator starting at `op` (no
        line terminator between them) applies to: a name, a `)`, a `]`, a literal's closing
        quote or backtick, or another postfix `!` on one of these (`x!! / 2`)."""
        while True:
            if k < 0 or any(out[x] in _LINE_TERMINATORS for x in range(k + 1, op)):
                return False
            if out[k] != "!":
                break
            k, op = before(k - 1), k
        if out[k] in ")]'\"`":
            return True
        return is_word(out[k]) and not keyword_ends_at(k)

    def starts_regex(pos: int) -> bool:
        if pos > 0 and src[pos - 1] == "<":
            return False  # `</tag>`: a JSX closing tag, never a regex literal
        k = before(pos - 1)
        if k < 0:
            return True
        if is_word(out[k]):
            return keyword_ends_at(k)
        if out[k] == "!":
            # `n! / 2` is TypeScript's non-null assertion; `!/re/.test(s)` is a negation.
            # In code a quote or backtick right before the `!` can only close a literal.
            return not ends_an_operand(before(k - 1), k)
        if out[k] in "+-" and k > 0 and out[k - 1] == out[k]:
            # `i++ / 2` is a postfix increment; after a prefix `++` no `/` can follow.
            return not ends_an_operand(before(k - 2), k - 1)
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
            m = _LINE_END.search(src, i)
            j = m.start() if m else n
            blank(i, j)
            i = j
        elif c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c in "'\"":
            # Only LF and CR end a string unterminated; U+2028 and U+2029 are string content.
            j = i + 1
            while j < n and src[j] != c and src[j] not in "\n\r":
                if src[j] == "\\":
                    j += 3 if src.startswith("\r\n", j + 1) else 2  # an escape or a line continuation
                else:
                    j += 1
            literal(i + 1, min(j, n))
            i = j + 1
        elif c == "`":
            i = scan_template(i + 1)
        elif c == "/" and starts_regex(i):
            j = i + 1
            in_class = False
            while j < n and src[j] not in _LINE_TERMINATORS:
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
