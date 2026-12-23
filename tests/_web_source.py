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
import html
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


# ── Copy a component writes ─────────────────────────────────────────────────────────────
#
# The copy guards in tests/test_i18n_locale_style.py are two narrow scans (JSX text starting
# with a capital letter, a sentence inside `set...Error(`), counted per file as a debt. A window
# that is cleared of English entirely is held by the wider scan below, which reads every shape
# those two skip: text that starts lower-case or with a digit, text after an icon ternary,
# quoted words inside `<strong>`, a fallback in `throw new Error('...')`, a string prop of any
# name, a lower-case word a render branch draws, a template tail.
#
# Named limits, each a shape no window that adopts the scan carries:
# - JSX text holding `===`, `!==`, `&&`, `||` or ` ? ` (a question mark with a space on each
#   side), an attribute run (`word=` before a quote or a brace), or starting with a declaration
#   (`const x =`, `let {`) or `return (`, reads as code, because the `>`/`}` lookbehind also
#   meets code there; prose holding the words "return", "let" or "const", or starting with `:`,
#   `?` or `)` after a tag, is read;
# - an attribute in `_CODE_ATTRIBUTES` is never read (an unknown attribute is, so the set fails
#   safe);
# - a lower-case single word outside a render branch (a table value, a helper's return) reads
#   as an identifier and is missed;
# - text built at run time (server text, data) is out of reach of any source scan.

_ENTITIES = {"&quot;": '"', "&apos;": "'", "&amp;": "&", "&rarr;": "\u2192", "&nbsp;": " "}
# Text between a closing `>` or `}` and the next `<` or `{`: JSX text, whatever its first
# character, and the text after an expression such as an icon ternary.
_JSX_TEXT = re.compile(r"(?<=[>}])([^<>{}]+)(?=[<{])")
# What JSX text never holds and code does where the lookbehind above meets it: a comparison
# (`p.id === a.provider`), a condition (`0 && n.length`, `opt || Cloud`), the `?` of a ternary
# after a comparison's `>` (`items.length > 0 ? t('found', ...)`: a question mark with a space
# on each side, which English and German prose never write; when it was added, `scan_copy` over
# every .tsx under web/ dropped 127 readings in 30 files for it, every one code), the attribute
# run after a `{...}` attribute (`className=`), and a callback body that starts with a
# declaration or its `return (`. Each alternative is the one that holds a code shape of the files
# that adopt the scan; prose is never dropped for a word it shares with code. The text is
# whitespace-collapsed first, so prose after an inline element (`<b>Ready</b>? Click`, read as
# "? Click") is still read.
_CODE_SHAPE = re.compile(
    r"[=!]==|&&|\|\||\s\?\s|[\w-]+=\s*(?:[\"'{`]|$)|^[\s;]*(?:const|let|var)\s+(?:[\w$]+\s*=|[{\[])"
    r"|^[\s;]*return\s*\("
)
_LETTER = re.compile(r"[^\W\d_]")
_STRING = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`(?:[^`\\]|\\.)*`")
_TEMPLATE_HOLE = re.compile(r"\$\{[^{}]*\}")
_CAPITALISED = re.compile(r"\b[A-Z][a-z]")
_LOWER_WORD = re.compile(r"[a-z]+")
# The attribute a literal is the value of: `name="..."`, `name={'...'}`, `name={`...`}`.
_ATTRIBUTE_BEFORE = re.compile(r"([\w-]+)=\{?\s*$")
# Attributes whose value is code, never copy. Everything else (`label`, `hint`, `message`,
# `statusLabel`, ...) is read, so a new copy prop is seen without being listed.
_CODE_ATTRIBUTES = frozenset({
    "className", "id", "key", "href", "src", "rel", "target", "type", "role", "name", "htmlFor",
    "value", "defaultValue", "displayName", "d", "viewBox", "points", "fill", "stroke",
    "transform", "xmlns", "tabIndex", "autoComplete", "inputMode", "accept", "pattern", "allow",
    "sandbox", "lang", "dir", "aria-labelledby", "aria-describedby", "aria-controls",
})
_COPY_PROP = re.compile(
    r"\b(?:placeholder|title|aria-label|alt)\s*=\s*(\"[^\"]*\"|'[^']*'|\{\s*(['\"`])[^'\"`]*\2\s*\})"
)
# A literal right after one of these is what a render branch draws: `{busy ? 'saving' : ...}`,
# `{ok && 'done'}`, `{name || 'unnamed'}`. The second branch of a ternary is found by its `:`
# (`_after_ternary_colon`), whatever the first branch is.
_BRANCH_BEFORE = re.compile(r"(?:\?|&&|\|\|)\s*$")
# How far back a ternary's `?` is looked for from its `:`.
_TERNARY_REACH = 400
# The render: the first `return (` whose next token is a tag, at any indent.
_RENDER_START = re.compile(r"\n[ \t]*return \(\s*\n\s*<")
# A Tailwind token: carries a variant, a scale step, an arbitrary value, or is a bare utility.
_CLASS_TOKEN = re.compile(r"^!?[a-z0-9:\[\]#()./%_-]+$")
_BARE_UTILITIES = frozenset({"flex", "grid", "block", "inline", "hidden", "underline", "rounded",
                             "border", "shadow", "relative", "absolute", "truncate", "italic",
                             "uppercase", "contents"})
# Calls whose string arguments are code, not copy.
_CODE_CALLS = ("cn(", "fetch(", "api(")


def _spans(src: str, opener: str) -> list[tuple[int, int]]:
    """(start, end) of every `opener ... )` with balanced parentheses."""
    spans = []
    for match in re.finditer(re.escape(opener), src):
        if match.start() and (src[match.start() - 1].isalnum() or src[match.start() - 1] in "_."):
            continue
        depth, i = 0, match.end() - 1
        while i < len(src):
            if src[i] == "(":
                depth += 1
            elif src[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        spans.append((match.start(), i))
    return spans


def _is_class_list(text: str) -> bool:
    tokens = text.split()
    return bool(tokens) and all(
        _CLASS_TOKEN.match(tok) and (any(c in tok for c in "-:[/") or tok in _BARE_UTILITIES)
        for tok in tokens
    )


def _is_code_attribute(name: str) -> bool:
    return (name in _CODE_ATTRIBUTES or name.endswith("ClassName") or name.startswith("data-")
            or bool(re.match(r"on[A-Z]", name)))


def _after_ternary_colon(blanked: str, pos: int) -> bool:
    """Whether the literal at `pos` is the second branch of a ternary: right after a `:` whose
    `?` sits at the same bracket depth (`{busy ? <Loader2 /> : 'ready'}`), not an object key or
    a type annotation (`{ display: 'none' }`, `role?: 'admin'`). Reads the literal-blanked text,
    so a bracket, comma or `?` inside a string is no code."""
    k = pos - 1
    while k >= 0 and blanked[k] in _WHITESPACE:
        k -= 1
    if k < 0 or blanked[k] != ":":
        return False
    depth = 0
    for j in range(k - 1, max(-1, k - 1 - _TERNARY_REACH), -1):
        c = blanked[j]
        if c in ")]}":
            depth += 1
        elif c in "([{":
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0 and c in ",;":
            return False
        elif depth == 0 and c == "?" and blanked[j + 1] not in ".?:" and (j == 0 or blanked[j - 1] != "?"):
            return True
    return False


def _render_start(stripped: str) -> int:
    match = _RENDER_START.search(stripped)
    return match.start() if match else -1


def render_region(src: str) -> str:
    """The component's render with comments removed, from its first `return (` whose next
    token is a tag: what the window can draw. Raises ValueError when there is none."""
    stripped = strip_js_comments(src)
    start = _render_start(stripped)
    if start < 0:
        raise ValueError("no `return (` followed by a tag")
    return stripped[start:]


def _has_letters(text: str) -> bool:
    return len(_LETTER.findall(text)) >= 2


def scan_copy(src: str) -> list[str]:
    """Every piece of user-facing text written into a component, as the reader would see it."""
    src = strip_js_comments(src)
    found = []
    start = _render_start(src)
    render_at = start if start >= 0 else 0
    # (a) JSX text in the render.
    for match in _JSX_TEXT.finditer(src, render_at):
        if src[match.start() - 2:match.start()] == "=>":
            continue  # an arrow's body (`r => r.open ? <A /> : <B />`), never JSX text
        text = match.group(1)
        for entity, char in _ENTITIES.items():
            text = text.replace(entity, char)
        text = " ".join(text.split())
        if not _has_letters(text) or _CODE_SHAPE.search(text):
            continue
        found.append(text)
    # (b) string literals that read as words.
    # Spans and the ternary walk read a copy with the literals blanked (same offsets), so a
    # parenthesis or a `?` inside a string (`fetch('/files?filter=(')`) is no code.
    blanked = blank_js_literals(src)
    code_spans = [span for opener in _CODE_CALLS for span in _spans(blanked, opener)]
    for match in _STRING.finditer(src):
        line_start = src.rfind("\n", 0, match.start()) + 1
        line = src[line_start:match.start()]
        if line.lstrip().startswith("import ") or line.strip() == "" and match.group(0) == "'use client'":
            continue
        before = src[max(0, match.start() - 60):match.start()]
        attribute = _ATTRIBUTE_BEFORE.search(before)
        if attribute and _is_code_attribute(attribute.group(1)):
            continue
        if any(lo <= match.start() <= hi for lo, hi in code_spans):
            continue
        text = match.group(0)[1:-1]
        if match.group(0).startswith("`"):
            text = _TEMPLATE_HOLE.sub("0", text)
        text = " ".join(text.split())
        if not _has_letters(text) or _is_class_list(text):
            continue
        if " " in text or _CAPITALISED.search(text):
            found.append(text)
        elif (match.start() >= render_at and start >= 0 and _LOWER_WORD.fullmatch(text)
              and (_BRANCH_BEFORE.search(before) or _after_ternary_colon(blanked, match.start()))):
            found.append(text)
    # (c) a copy prop given as a literal, read even as a single lower-case word.
    for match in _COPY_PROP.finditer(src):
        text = _TEMPLATE_HOLE.sub("0", match.group(1).strip("{}`'\" "))
        if _has_letters(text):
            found.append(text)
    return found


def keys_not_drawn(src, namespace_keys, handler_only=(), header_key=None):
    """(unused, undrawn) for a window's catalogue keys.

    `src` is one component's source or several (a namespace shared by more than one window); a
    key counts when any of them names it. A key is unused when no source calls it (`('key'`,
    comments removed), and undrawn when it is not handler-only, does not match `header_key` (the
    step titles bound once and drawn through `stepWords`) and no render calls it. Known limit:
    a key inside a branch no state ever shows still counts as drawn."""
    sources = [src] if isinstance(src, str) else list(src)
    stripped = [strip_js_comments(s) for s in sources]
    renders = [render_region(s) for s in sources]
    unused, undrawn = [], []
    for key in namespace_keys:
        call = f"('{key}'"
        if not any(call in s for s in stripped):
            unused.append(key)
        elif (key not in handler_only and not (header_key and header_key.match(key))
              and not any(call in r for r in renders)):
            undrawn.append(key)
    return unused, undrawn


# ── What a rendered window shows, and the English it may still hold ─────────────────────
#
# The render tests of the cleared windows read the markup the way a reader meets it and look
# for English left in another language. One copy here, so two windows cannot judge "left in
# English" two ways.

_COPY_ATTRIBUTE = re.compile(r'\b(?:placeholder|title|aria-label)="([^"]*)"')
_WORD = re.compile(r"[A-Za-z]{4,}")
# A placeholder, a rich tag, an identifier (`my_tool`) and the frame of an ICU plural or select
# (`{count, plural, one {` ... `other {`) are no words of the sentence.
_NOT_A_WORD = re.compile(
    r"\{\w+\}|</?\w+>|\b\w*_\w*\b"
    r"|\{\w+,\s*(?:plural|selectordinal|select)\s*,|(?:\b(?:zero|one|two|few|many|other)|=\d+)\s*\{"
)


def reader_text(markup: str) -> str:
    """What the reader sees or hears in rendered markup: the text between tags and the copy
    attributes, entities decoded, whitespace collapsed."""
    parts = [re.sub(r"<[^>]+>", " ", markup)] + _COPY_ATTRIBUTE.findall(markup)
    return " ".join(" ".join(html.unescape(part).split()) for part in parts)


def english_words(texts) -> set[str]:
    """The English words of four letters or more in `texts` (the English values a window can
    show): the vocabulary an untranslated value would carry."""
    return set(_WORD.findall(" ".join(texts)))


def english_words_in(text: str, words: set[str], same_words=()) -> list[str]:
    """The words of `words` that `text` still holds, leaving out placeholders, tags,
    identifiers and `same_words` (the words a language writes as English does)."""
    return sorted((set(_WORD.findall(_NOT_A_WORD.sub(" ", text))) & words) - set(same_words))


def values_left_in_english(values: dict, english: dict, words: set[str], same_values=(),
                           same_words=()) -> dict:
    """{key: what is left} for each value of one namespace in one language that is still
    English: the whole value when it equals its English one and is not in `same_values` (this
    catches the short words the word check skips), else the English words it holds."""
    left = {}
    for key, value in values.items():
        if value == english[key] and value not in same_values:
            left[key] = value
        elif found := english_words_in(value, words, same_words):
            left[key] = found
    return left


# ── Rendering a component with the real catalogue ───────────────────────────────────────
#
# Two node scripts for the i18n tests that render a window or format its catalogue with the
# web's own packages (TypeScript, React, use-intl), run as `node -e <script> <web dir> ...`.
# They live here once, so every test that renders with a catalogue transpiles and translates
# the same way (the Cloud setup window and dashboard, the tool cards, the skill and workflow
# editors, the visibility picker and the custom tool editor). A test that uses them skips without node or
# web/node_modules/typescript. Named boundary: 18 test files still transpile a module in node
# with a hand-copied loader of their own. Sixteen do not use these scripts at all (three of
# them render with React, without a catalogue, the rest run a plain module); the Cloud and tool
# card tests use them for their renders and keep a second, plain-module loader for one helper
# each (`agoPhrase`, the tool card text helpers). They are not converted here.

# Defines `path`, `fs`, `W` (the web directory, argv[1]), `req` (require from web/), `ts`,
# `React`, `intl` (use-intl), `renderToStaticMarkup`, `load(rel, stubs)` (transpile a web
# file and run it, with `stubs` answering its imports by id), `intlErrors` (every message
# use-intl reported while formatting: a missing key, an ICU syntax error, a missing value),
# `failOnIntlErrors()` (exit 3 with them on stderr; every render script calls it after
# rendering, so no such error passes silently) and `translatorStubs(locale, messages)` (the
# `next-intl` stub: `useTranslations` is use-intl's own `createTranslator`, the one
# next-intl's hook wraps). The test appends the script that renders and prints.
NODE_RENDER_PRELUDE = r"""
const path = require('path'), fs = require('fs');
const W = process.argv[1];
const req = require('module').createRequire(path.join(W, 'package.json'));
const ts = req('typescript'), React = req('react'), intl = req('use-intl');
const { renderToStaticMarkup } = req('react-dom/server');
function load(rel, stubs) {
  const src = fs.readFileSync(path.join(W, rel), 'utf8');
  const js = ts.transpileModule(src, {compilerOptions: {module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2019, esModuleInterop: true}}).outputText;
  const m = {exports: {}};
  new Function('require', 'module', 'exports', js)((id) => (id in stubs ? stubs[id] : req(id)), m, m.exports);
  return m.exports;
}
const intlErrors = [];
function failOnIntlErrors() {
  if (!intlErrors.length) return;
  // Written synchronously, because process.exit() drops what an asynchronous stderr write still
  // holds: on a pipe the message was cut at the 64 KiB pipe buffer. A non-blocking pipe that is
  // full answers EAGAIN, so the loop writes again until every byte is out.
  const buf = Buffer.from('use-intl reported:\n' + intlErrors.join('\n') + '\n');
  let off = 0;
  while (off < buf.length) {
    try {
      off += fs.writeSync(2, buf, off);
    } catch (e) {
      if (e.code !== 'EAGAIN') throw e;
    }
  }
  process.exit(3);
}
function translatorStubs(locale, messages) {
  return {
    useTranslations: (ns) => intl.createTranslator({locale, messages, namespace: ns,
      onError: (e) => intlErrors.push(String(e.message || e))}),
    useLocale: () => locale,
  };
}
"""

# Appended after `NODE_RENDER_PRELUDE` by a test that draws a window in states its handlers
# reach (a popup open, a search answered). Defines `reactStub`, the `react` module to hand the
# component as its stub, and `draw(C, props, states)`, which renders `C` with `props` and answers
# the Nth `useState` call of that render with a chosen value: `states` maps N to `[start,
# value]`. A call whose start value is not `start`, or a chosen call the render never reaches,
# throws, so a reordered or changed state fails the render loudly instead of drawing another
# state. Used by the visibility picker's and the Cloud dashboard's render tests.
NODE_STATE_STUB = r"""
let call = 0, chosen = {};
const reactStub = Object.assign({}, React, {
  useState(init) {
    const at = call++;
    const start = typeof init === 'function' ? init() : init;
    if (!(at in chosen)) return [start, () => {}];
    const [expected, value] = chosen[at];
    if (JSON.stringify(start) !== JSON.stringify(expected)) {
      throw new Error('useState #' + at + ' starts at ' + JSON.stringify(start) + ', not ' + JSON.stringify(expected));
    }
    delete chosen[at];
    return [value, () => {}];
  },
});
function draw(C, props, states) {
  call = 0;
  chosen = Object.assign({}, states || {});
  const markup = renderToStaticMarkup(React.createElement(C, props));
  if (Object.keys(chosen).length) throw new Error('useState calls never reached: ' + Object.keys(chosen));
  return markup;
}
"""

# Reads `[locales, namespace, args, rich, tags]` as JSON from stdin and prints, per locale,
# every string value of `namespace` (dotted) formatted the way the window formats it: `args[key]` as
# its values, and for a key in `rich` `t.markup` with each tag name in `tags` drawn as
# `[chunks]`. Each locale also reports the errors use-intl raised.
ICU_FORMAT_SCRIPT = r"""
const path = require('path'), fs = require('fs');
const W = process.argv[1];
const req = require('module').createRequire(path.join(W, 'package.json'));
const intl = req('use-intl');
const [locales, namespace, args, rich, tags] = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = {};
for (const locale of locales) {
  const messages = JSON.parse(fs.readFileSync(path.join(W, 'messages', locale + '.json'), 'utf8'));
  const errors = [];
  const t = intl.createTranslator({locale, messages, namespace,
    onError: (e) => errors.push(String(e.message || e))});
  const node = namespace.split('.').reduce((tree, part) => tree[part], messages);
  const drawn = Object.fromEntries(tags.map((tag) => [tag, (chunks) => '[' + chunks + ']']));
  const shown = {};
  for (const key of Object.keys(node)) {
    if (typeof node[key] !== 'string') continue;
    shown[key] = rich.includes(key)
      ? t.markup(key, {...(args[key] || {}), ...drawn})
      : t(key, args[key] || {});
  }
  out[locale] = {shown, errors};
}
process.stdout.write(JSON.stringify(out));
"""
