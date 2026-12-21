# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The shared web-source scanner (tests/_web_source.py) and the guard that keeps it shared.

The static web pins search web scripts with their comments blanked. These tests hold the one
scanner that does it to the TypeScript parser: on a case table, on every web script, and on
seeded random programs built from labelled fragments (code or comment), so the expected output
is known without node. With node and web/node_modules/typescript installed the same programs,
a list of hard shapes and the whole tree also go through the parser itself, for both scanner
modes where the parser gives the ranges (skipped otherwise, as in
tests/test_tool_card_i18n_web.py).

``VAF_FUZZ_DRAWS`` (default 300) and ``VAF_FUZZ_SEED`` (default 709) size a larger run outside
the suite.

The last test refuses, anywhere under tests/, the call shapes a hand-rolled comment stripper
had (named in `_stripper_shapes`, with what is out of its reach): each one measured so far hid
real code, which is why the scanner exists."""
import ast
import json
import os
import random
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
from _web_source import (
    BUILD_DIRS,
    REPO,
    SCRIPT_SUFFIXES,
    WEB,
    blank_js_literals,
    strip_js_comments,
    web_scripts,
)

_TS = WEB / "node_modules" / "typescript"
_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
_SEED = int(os.environ.get("VAF_FUZZ_SEED", "709"))


_LINE_TERMINATORS = "\n\r\u2028\u2029"


def _blank(text: str) -> str:
    return "".join(ch if ch in _LINE_TERMINATORS else " " for ch in text)


def test_the_module_exports_and_suffixes():
    """MUTATION: drop ".cts" (or ".mts") from SCRIPT_SUFFIXES - red."""
    assert WEB == REPO / "web"
    assert {".mts", ".cts"} <= set(SCRIPT_SUFFIXES)
    assert set(SCRIPT_SUFFIXES) == {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"}
    assert BUILD_DIRS == {"node_modules", ".next", "out"}


# (source, what strip_js_comments must return)
_STRIP_CASES = [
    # a `//` inside a string starts no comment: the load after it is code
    ('const note = " // "; import("html2pdf.js");', 'const note = " // "; import("html2pdf.js");'),
    ("const a = 'image/*'; f(x); /* end */", "const a = 'image/*'; f(x); " + _blank("/* end */")),
    ("const u = 'http://a/b'; const t = `https://x/${p}//y/*`;",
     "const u = 'http://a/b'; const t = `https://x/${p}//y/*`;"),
    ("const r = /\\/\\/|\\/\\*/g; const q = /['\"`]/; const s = /[/*]/;",
     "const r = /\\/\\/|\\/\\*/g; const q = /['\"`]/; const s = /[/*]/;"),
    ("x = /a/; // c", "x = /a/; " + _blank("// c")),
    ("const t = `a${ /* c */ b }c`;", "const t = `a${ " + _blank("/* c */") + " b }c`;"),
    ("const t = `a${ { k: `in${x}` } }/*`; /* c */",
     "const t = `a${ { k: `in${x}` } }/*`; " + _blank("/* c */")),
    ("f(x); // c", "f(x); " + _blank("// c")),
    ("const s = 'it\\'s // no' + x; // c", "const s = 'it\\'s // no' + x; " + _blank("// c")),
    ("const h = a / b; // c", "const h = a / b; " + _blank("// c")),
    ("v = a /* c */ / b /* d */;", "v = a " + _blank("/* c */") + " / b " + _blank("/* d */") + ";"),
    ("v = a // c\n/ b; // d", "v = a " + _blank("// c") + "\n/ b; " + _blank("// d")),
    ("function f(s) { return /\\/\\//.test(s); } // c",
     "function f(s) { return /\\/\\//.test(s); } " + _blank("// c")),
    ("/* a\n * b\n */\nx;", _blank("/* a\n * b\n */") + "\nx;"),
    ("x; /* open", "x; " + _blank("/* open")),
    # JSX: `{a}/{b}` is text, and `</` closes a tag; neither starts a regex
    ("const el = <p>{a}/{b} {/* c */}</p>;", "const el = <p>{a}/{b} {" + _blank("/* c */") + "}</p>;"),
    ("const el = <div><a>t</a> {/* c */}</div>;", "const el = <div><a>t</a> {" + _blank("/* c */") + "}</div>;"),
    ('const el = <a title="x // y" data-z=\'/* w */\' />; // c',
     'const el = <a title="x // y" data-z=\'/* w */\' />; ' + _blank("// c")),
    # a postfix `!` (non-null) or `++` and a keyword-named member are operands: a division follows
    ("const r = n! / 2 + '/'; const u = 'http://x'; doThing(); // c",
     "const r = n! / 2 + '/'; const u = 'http://x'; doThing(); " + _blank("// c")),
    ("let i = 0; i++ / 2 + '/'; doThing(); // c", "let i = 0; i++ / 2 + '/'; doThing(); " + _blank("// c")),
    ("const n = obj.return / 2; // setChatScroll()", "const n = obj.return / 2; " + _blank("// setChatScroll()")),
    ("const q = obj.of / 2 + '/'; doThing(); // c", "const q = obj.of / 2 + '/'; doThing(); " + _blank("// c")),
    # ... while a prefix `!`, a `!` on the next line and `default` start a regex
    ("const t = !/[//]/.test(x) + '/'; // c", "const t = !/[//]/.test(x) + '/'; " + _blank("// c")),
    ("x = a\n!/[//]/.test(s); // c", "x = a\n!/[//]/.test(s); " + _blank("// c")),
    # repeated or after a literal, `!` is still the non-null assertion; a Unicode space is a space
    ("const r = obj.x!! / 2 + '/'; doThing(); // c", "const r = obj.x!! / 2 + '/'; doThing(); " + _blank("// c")),
    ("const r = 'a'! / 2 + '/'; doThing(); // c", "const r = 'a'! / 2 + '/'; doThing(); " + _blank("// c")),
    # a spread before a keyword is no member access; a private name is no keyword
    ("const c = [...typeof /[//]/]; doThing(); // c", "const c = [...typeof /[//]/]; doThing(); " + _blank("// c")),
    ("const n = this.#default / 2 + '/'; doThing(); // c",
     "const n = this.#default / 2 + '/'; doThing(); " + _blank("// c")),
    ("function f(s) { return\u3000/[//]/.test(s); } // c",
     "function f(s) { return\u3000/[//]/.test(s); } " + _blank("// c")),
    ("export default /[/*]/; run(); // c", "export default /[/*]/; run(); " + _blank("// c")),
    # every line terminator ends a line comment
    ("// c\u2028doThing();", _blank("// c") + "\u2028doThing();"),
    ("// c\u2029doThing();", _blank("// c") + "\u2029doThing();"),
    ("// c\rdoThing();", _blank("// c") + "\rdoThing();"),
    ("/* a\u2028b */ x;", _blank("/* a\u2028b */") + " x;"),
]


@pytest.mark.parametrize(("src", "expected"), _STRIP_CASES)
def test_strip_cases(src, expected):
    """MUTATION, each red: the string branch skipped (`elif c in "'\\""` to `elif False`); `}`
    back in the regex preceders (the `{a}/{b}` row); the `</` rule dropped (the `</a>` row);
    the `!`, `++` or member-name rule dropped, a run of `!` or a literal's closing quote no
    longer an operand end, Unicode spaces out of the whitespace, or `default` taken out of the
    keywords (their rows); a line comment ended at LF only (the U+2028, U+2029 and CR rows)."""
    assert strip_js_comments(src) == expected


@pytest.mark.parametrize(("src", "expected"), [
    ("const s = 'abc' + \"d//e\"; // c", "const s = '   ' + \"    \"; " + _blank("// c")),
    ("const t = `a${x}b${ `c` }`;", "const t = ` ${x} ${ ` ` }`;"),
    ("const r = /ab+c/g.test(s);", "const r = /    /g.test(s);"),
    ("a / b / c", "a / b / c"),
    ("export default /[/*]/; run();", "export default /    /; run();"),
    # code in `${}` stays code, also in a nested template, and every line end stays
    ("const t = `a${ `b${config.tts}` }c\nd`;", "const t = ` ${ ` ${config.tts}` } \n `;"),
    ("const s = 'a\\\nb' + x;", "const s = '  \n ' + x;"),
])
def test_blank_literals_cases(src, expected):
    """MUTATION, each red: blank nothing in the string branch; `default` out of the keywords; the
    `${` branch of the template scan dropped (the nested template is blanked whole)."""
    assert blank_js_literals(src) == expected


# ------------------------------------------------------------------ labelled random programs

_NOISE = ["//", "/*", "*/", "'", '"', "`", "\\", "${", "}", "{", "/", "*", " ", "x", "\u00e9",
          "\U0001F600", "http://a", "image/*"]
_REGEX_PARTS = ["a", "\\/", "[/]", "[//*]", "\\d+", "'", '"', "`", "x*", "[\\]/]", "\\\\", "(?:b|c)"]
_JSX_TEXT = ["t", "x y", "{a}/{b}", "{v}", "Hello, world"]
# Every line terminator ends a line comment; LF the most often.
_LINE_ENDS = ["\n", "\n", "\n", "\r\n", "\r", "\u2028", "\u2029"]


def _noise(rng) -> str:
    return "".join(rng.choice(_NOISE) for _ in range(rng.randint(0, 6)))


def _code(text: str) -> list[tuple[str, bool]]:
    return [(text, False)]


def _comment(rng, line_ok: bool = True) -> list[tuple[str, bool]]:
    if line_ok and rng.random() < 0.5:
        return [(" ", False), ("// " + _noise(rng), True), (rng.choice(_LINE_ENDS), False)]
    return [(" ", False), ("/* " + _noise(rng).replace("*/", "* /") + " */", True), (" ", False)]


def _string(rng) -> str:
    q = rng.choice("'\"")
    body = _noise(rng).replace("\\", "\\\\").replace(q, "\\" + q)
    if rng.random() < 0.3:
        body += rng.choice(["\\n", "\\u00e9", "\\x41", "\\\\"])
    return q + body + q


def _template(rng, depth: int) -> list[tuple[str, bool]]:
    def text() -> str:
        return _noise(rng).replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")

    parts = _code("`" + text())
    for _ in range(rng.randint(0, 2)):
        parts += _code("${")
        if rng.random() < 0.3:
            parts += _comment(rng, line_ok=False)
        parts += _expr(rng, depth + 1) + _code("}" + text())
    return parts + _code("`")


def _regex(rng) -> str:
    body = "".join(rng.choice(_REGEX_PARTS) for _ in range(rng.randint(1, 4)))
    return "/" + body + "/" + rng.choice(["", "g", "gi"])


def _expr(rng, depth: int = 0) -> list[tuple[str, bool]]:
    k = rng.randint(0, 10 if depth < 3 else 5)
    if k == 0:
        return _code(_string(rng))
    if k == 1:
        return _code(rng.choice(["a / b / 2", "(a) / (b)", "arr[0] / 3", "2 / 3", "x.y / z", "n! / 2",
                                 "a[0]! / 3", "i++ / 2", "i-- / 2", "obj.of / 2", "obj.do / 2",
                                 "obj?.default / 2", "!x / 2", "x!! / 2", "'a'! / 2", "arr[0]!++ / 2",
                                 "a\u3000/ 2", "typeof\u2003/a/"]))
    if k == 2:
        return _code("a") + _comment(rng, line_ok=False) + _code("/ b")
    if k == 3:
        return _code(str(rng.randint(0, 99)))
    if k == 4:
        return _code(_regex(rng))
    if k == 5:
        return _template(rng, depth)
    if k == 6:
        return _code("{ a: ") + _expr(rng, depth + 1) + _code(", b: { c: 1 } }")
    if k == 7:
        return _code("f(") + _expr(rng, depth + 1) + _code(", " + _regex(rng) + ")")
    if k == 8:
        return _code("x ? " + _regex(rng) + " : ") + _expr(rng, depth + 1)
    if k == 9:
        return _code("[" + _regex(rng) + ", ") + _expr(rng, depth + 1) + _code("]")
    return _code("!" + _regex(rng) + ".test(s) && ") + _expr(rng, depth + 1)


def _jsx(rng, depth: int = 0) -> list[tuple[str, bool]]:
    tag = rng.choice(["div", "p", "span"])
    quote = rng.choice("'\"")
    attr = "".join(rng.choice(["//", "/*", "*/", "x", " ", "{", "http://a"]) for _ in range(rng.randint(0, 4)))
    parts = _code(f"<{tag} title={quote}{attr}{quote}>")
    for _ in range(rng.randint(0, 3)):
        k = rng.randint(0, 3 if depth < 2 else 2)
        if k == 0:
            parts += _code(rng.choice(_JSX_TEXT))
        elif k == 1:
            parts += _code("{") + _comment(rng, line_ok=False) + _code("}")
        elif k == 2:
            parts += _code("{") + _expr(rng, 2) + _code("}")
        else:
            parts += _jsx(rng, depth + 1)
    return parts + _code(f"</{tag}>")


def _stmt(rng, i: int, tsx: bool) -> list[tuple[str, bool]]:
    k = rng.randint(0, 7 if tsx else 6)
    if k == 0:
        return _code(f"const v{i} = ") + _expr(rng) + _code(";")
    if k == 1:
        return _comment(rng)
    if k == 2:
        return _code(f"function g{i}(s) {{ return {_regex(rng)}.test(s); }}")
    if k == 3:
        return _code(f"const t{i} = typeof ") + _expr(rng) + _code(f" === 'string' && {_regex(rng)}.test(x);")
    if k == 4:
        return _code("v = a") + _comment(rng) + _code("/ b;")
    if k == 5:
        return _code(f"const w{i} = ") + _expr(rng) + _code(";") + _comment(rng)
    if k == 6:
        return _code("if (a) { b(") + _expr(rng) + _code("); }")
    return _code(f"const el{i} = (") + _jsx(rng) + _code(");")


def _program(rng, tsx: bool) -> list[tuple[str, bool]]:
    parts: list[tuple[str, bool]] = []
    for i in range(rng.randint(1, 8)):
        parts += _stmt(rng, i, tsx) + _code("\n")
    return parts


def _draws() -> list[tuple[str, str, str, set[tuple[int, int]]]]:
    """(kind, program, expected strip, comment ranges as code-point offsets) per draw."""
    rng = random.Random(_SEED)
    out = []
    for _ in range(_DRAWS):
        tsx = rng.random() < 0.4
        parts = _program(rng, tsx)
        src, expected, ranges, at = [], [], set(), 0
        for text, is_comment in parts:
            src.append(text)
            expected.append(_blank(text) if is_comment else text)
            if is_comment:
                ranges.add((at, at + len(text)))
            at += len(text)
        out.append(("tsx" if tsx else "ts", "".join(src), "".join(expected), ranges))
    return out


def _assert_invariants(src: str, got: str) -> None:
    assert len(got) == len(src)
    for a, b in zip(src, got):
        assert a == b or (b == " " and a not in _LINE_TERMINATORS), (a, b)
    assert strip_js_comments(got) == got, "not idempotent"


def test_strip_invariants_fuzz():
    """Seeded labelled programs: the strip equals the input with exactly the comment fragments
    blanked, keeps length and newlines, changes characters only to spaces and is idempotent;
    a character soup of the lexer's own characters keeps the same invariants. MUTATION, each
    red: the escape skip dropped (`if c == "\\\\"` to `if False` in the string or template
    branch); `template_stack.append(depth)` dropped."""
    bad = []
    for kind, src, expected, _ in _draws():
        got = strip_js_comments(src)
        _assert_invariants(src, got)
        if got != expected:
            bad.append((kind, src, expected, got))
    assert not bad, f"{len(bad)} of {_DRAWS} draws differ, the first: {bad[0]!r}"
    rng = random.Random(_SEED)
    soup = "/*'\"`\\${}\n ()=a<>[]"
    for _ in range(_DRAWS):
        src = "".join(rng.choice(soup) for _ in range(rng.randint(0, 80)))
        _assert_invariants(src, strip_js_comments(src))
        assert len(blank_js_literals(src)) == len(src)


# ------------------------------------------------------------------ the TypeScript parser

_RANGES_SCRIPT = r"""
const path = require('path');
const req = require('module').createRequire(path.join(process.argv[1], 'package.json'));
const ts = req('typescript');
const SK = ts.SyntaxKind;
const kinds = {ts: ts.ScriptKind.TS, tsx: ts.ScriptKind.TSX, js: ts.ScriptKind.JS, jsx: ts.ScriptKind.JSX,
               mjs: ts.ScriptKind.JS, cjs: ts.ScriptKind.JS, mts: ts.ScriptKind.TS, cts: ts.ScriptKind.TS};
const items = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = items.map(([kind, text]) => {
  const sf = ts.createSourceFile('x.' + kind, text, ts.ScriptTarget.Latest, true, kinds[kind]);
  const seen = new Map();
  const jsxText = [];
  const literals = [];
  const add = (rs) => { for (const r of rs || []) seen.set(r.pos, r.end); };
  const visit = (node) => {
    const k = node.kind;
    if (k === SK.JsxText) jsxText.push([node.pos, node.end]);
    // The contents of a literal: between the quotes, between a template's backtick or `}` and
    // its `${` or backtick, between a regex's slashes (its flags are code).
    const s = node.getStart(sf), e = node.getEnd();
    if (k === SK.StringLiteral || k === SK.NoSubstitutionTemplateLiteral || k === SK.TemplateTail) literals.push([s + 1, e - 1]);
    else if (k === SK.TemplateHead || k === SK.TemplateMiddle) literals.push([s + 1, e - 2]);
    else if (k === SK.RegularExpressionLiteral) literals.push([s + 1, s + node.getText(sf).lastIndexOf('/')]);
    add(ts.getLeadingCommentRanges(text, node.getFullStart()));
    add(ts.getTrailingCommentRanges(text, node.getEnd()));
    for (const child of node.getChildren(sf)) visit(child);
  };
  visit(sf);
  // A `//` in JSX text is text, though the trivia scan reports it as a comment.
  const comments = [...seen.entries()].filter(([a]) => !jsxText.some(([p, e]) => a >= p && a < e));
  return {comments, literals, diags: sf.parseDiagnostics.length};
});
process.stdout.write(JSON.stringify(out));
"""


class _Parsed(NamedTuple):
    comments: set[tuple[int, int]]
    literals: set[tuple[int, int]]  # literal contents, as blank_js_literals blanks them
    diags: int


def _parser_ranges(items: list[tuple[str, str]]) -> list[_Parsed]:
    """The parser's comment and literal ranges (code-point offsets) and its diagnostic count."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    raw = subprocess.run(["node", "-e", _RANGES_SCRIPT, str(WEB)], input=json.dumps(items),
                         capture_output=True, text=True, check=True, encoding="utf-8").stdout
    result = []
    for (_, text), entry in zip(items, json.loads(raw)):
        cp = {}
        unit = 0
        for i, ch in enumerate(text):
            cp[unit] = i
            unit += 2 if ord(ch) > 0xFFFF else 1
        cp[unit] = len(text)
        result.append(_Parsed({(cp[a], cp[b]) for a, b in entry["comments"]},
                              {(cp[a], cp[b]) for a, b in entry["literals"]}, entry["diags"]))
    return result


def _parser_blank(text: str, ranges: set[tuple[int, int]]) -> str:
    out = list(text)
    for a, b in ranges:
        for k in range(a, b):
            if out[k] not in _LINE_TERMINATORS:
                out[k] = " "
    return "".join(out)


def _first_difference(a: str, b: str) -> str:
    for n, (x, y) in enumerate(zip(a.split("\n"), b.split("\n")), 1):
        if x != y:
            return f"line {n}:\n  parser: {x.strip()[:160]}\n  strip:  {y.strip()[:160]}"
    return "length"


def test_strip_matches_typescript_on_every_web_script():
    """MUTATION, each red: `}` back in the regex preceders (red at SubAgentWindow.tsx); the
    regex keyword list emptied."""
    scripts = [(path, text) for path, text in web_scripts()]
    assert len(scripts) > 100, "the walk found almost nothing"
    parsed = _parser_ranges([(path.suffix[1:], text) for path, text in scripts])
    bad = []
    for (path, text), parsed_file in zip(scripts, parsed):
        rel = path.relative_to(REPO).as_posix()
        assert parsed_file.diags == 0, f"{rel} does not parse: the oracle would be wrong"
        got, want = strip_js_comments(text), _parser_blank(text, parsed_file.comments)
        if got != want:
            bad.append(f"{rel} {_first_difference(want, got)}")
    assert not bad, "the strip differs from the TypeScript parser:\n" + "\n".join(bad)


# Shapes that hid code in an earlier version of the scanner, each read as the parser reads it.
_HARD_SHAPES = [
    ("ts", "const r = n! / 2 + '/'; const u = 'http://x'; doThing(); // c"),
    ("ts", "const r = a[0]! / 2 + '/'; doThing(); // c"),
    ("ts", "const r = (a)! / 2 + '/'; doThing(); // c"),
    ("ts", "const t = !/re/.test(x) + '/'; // c"),
    ("ts", "function f(x) { return !/a\\/b/.test(x); } // c"),
    ("ts", "x = a\n!/re/.test(s); // c"),
    ("ts", "const q = obj.of / 2 + '/'; doThing(); // c"),
    ("ts", "const q = obj.in / 2 + '/'; doThing(); // c"),
    ("ts", "const q = obj.do / 2 + '/'; doThing(); // c"),
    ("ts", "const q = obj.new / 2 + '/'; doThing(); // c"),
    ("ts", "const n = obj.return / 2; // setChatScroll()"),
    ("ts", "const q = obj?.default / 2 + '/'; // c"),
    ("ts", "const q = obj. typeof / 2 + '/'; // c"),
    ("ts", "// c\u2028doThing();"),
    ("ts", "// c\u2029doThing();"),
    ("ts", "// c\rdoThing();"),
    ("ts", "/* a\u2028b */ x; // c"),
    ("ts", "export default /[/*]/; run(); // c"),
    ("ts", "let i = 0; i++ / 2 + '/'; doThing(); // c"),
    ("ts", "let i = 0; i-- / 2 + '/'; doThing(); // c"),
    ("ts", "let i = 0; const z = - --i; const y = /a/; // c"),
    ("ts", "const s = 'a\u2028b'; doThing(); // c"),
    ("ts", "const s = 'a\\\r\nb' + '/'; // c"),
    ("ts", "const t = `a${ `b${config.tts_auto_speak}` }c\nd`; // c"),
    ("ts", "const r = /a/g / 2; // c"),
    ("ts", "x = y\u2028/ 2 / 3; // c"),
    ("ts", "function f(s) { return\u3000/[//]/.test(s); } doThing(); // c"),
    ("ts", "function f(s) { return\u2003/[//]/.test(s); } doThing(); // c"),
    ("ts", "function f(s) { return\x85/[//]/.test(s); } doThing(); // c"),
    ("ts", "const r = a\u2003/ 2 + '/'; doThing(); // c"),
    ("ts", "const r = obj.x!! / 2 + '/'; doThing(); // c"),
    ("ts", "const r = 'a'! / 2 + '/'; doThing(); // c"),
    ("ts", "const r = `a`! / 2 + '/'; doThing(); // c"),
    ("ts", "const r = arr[i]!++ / 2 + '/'; doThing(); // c"),
    ("ts", "const r = !!/[//]/.test(x); doThing(); // c"),
    ("ts", "const chars = [...typeof /[//]/]; doThing(); // c"),
    ("ts", "const chars = [... typeof /[//]/]; doThing(); // c"),
    ("ts", "class C { #default = 4; f() { const n = this.#default / 2 + '/'; doThing(); } } // c"),
    ("ts", "class C { #default = 4; f() { const n = this.#default! / 2 + '/'; doThing(); } } // c"),
    ("ts", "class C { #of = 4; f() { const n = this.#of / 2 + '/'; doThing(); } } // c"),
]
# The named boundaries of tests/_web_source.py, one shape each: the scanner still differs from
# the parser on these. A row that starts to match means the boundary is gone: drop it from the
# module docstring and from here.
_BOUNDARY_SHAPES = [
    ("a", "tsx", "const el = <p>see http://x</p>; doThing(); // c"),
    ("a", "tsx", "const el = <p>accepts image/*</p>; doThing(); /* c */"),
    ("b", "ts", "if (x) /[//]/.test(s); doThing(); // c"),
    ("b", "ts", "if (a) !/[//]/.test(s); doThing(); // c"),
    ("c", "ts", "const of = 4; const h = of / 2 + '/'; doThing(); // c"),
]


def test_both_scanners_match_typescript_on_hard_shapes():
    """MUTATION, each red: the non-null `!` rule, the postfix `++` rule or the member-name rule
    dropped; `default` taken out of the keywords; a line comment or a blank ended at LF only."""
    parsed = _parser_ranges(_HARD_SHAPES + [(kind, src) for _, kind, src in _BOUNDARY_SHAPES])
    bad = []
    for (kind, src), shape in zip(_HARD_SHAPES, parsed):
        assert shape.diags == 0, src
        if strip_js_comments(src) != _parser_blank(src, shape.comments):
            bad.append(("strip", src))
        if blank_js_literals(src) != _parser_blank(src, shape.comments | shape.literals):
            bad.append(("blank_js_literals", src))
    assert not bad, bad
    for (boundary, _, src), shape in zip(_BOUNDARY_SHAPES, parsed[len(_HARD_SHAPES):]):
        assert shape.diags == 0, src
        assert strip_js_comments(src) != _parser_blank(src, shape.comments), (
            f"boundary ({boundary}) is read right now: drop it from the docstring and here: {src!r}")


def test_blank_literals_matches_typescript_on_the_page():
    """blank_js_literals' one caller (tests/test_ws_frame_handler_live_state.py) reads
    web/app/page.tsx: there it equals the parser's comment and literal blanking. MUTATION:
    `)` in the regex preceders (a division read as a regex blanks code) - red."""
    page = WEB / "app" / "page.tsx"
    text = page.read_bytes().decode("utf-8").replace("\r\n", "\n")
    (parsed,) = _parser_ranges([("tsx", text)])
    assert parsed.diags == 0
    want = _parser_blank(text, parsed.comments | parsed.literals)
    got = blank_js_literals(text)
    assert got == want, _first_difference(want, got)


def test_strip_matches_typescript_fuzz():
    """The labelled programs through the parser: its comment ranges equal the labels (so the
    generator is right), the strip equals the parser's comment blanking and blank_js_literals
    its comment and literal blanking. At most 10 % of the draws may be discarded for a parse
    error, so the generator cannot degrade silently."""
    draws = _draws()
    parsed = _parser_ranges([(kind, src) for kind, src, _, _ in draws])
    discarded = 0
    bad = []
    for (kind, src, _, labels), parsed_draw in zip(draws, parsed):
        if parsed_draw.diags:
            discarded += 1
            continue
        assert parsed_draw.comments == labels, f"the generator mislabels a {kind} program:\n{src}"
        if strip_js_comments(src) != _parser_blank(src, parsed_draw.comments):
            bad.append(("strip", src))
        if blank_js_literals(src) != _parser_blank(src, parsed_draw.comments | parsed_draw.literals):
            bad.append(("blank_js_literals", src))
    assert discarded < _DRAWS / 10, f"{discarded} of {_DRAWS} draws do not parse"
    assert not bad, f"{len(bad)} differences in {_DRAWS} draws, the first in {bad[0][0]}:\n{bad[0][1]}"


# ------------------------------------------------------------------ the walk and the cost

def test_web_scripts_walks_and_prunes(tmp_path):
    """MUTATION, each red: `out` removed from BUILD_DIRS; the CRLF replace dropped."""
    files = {
        "a.mts": "a", "b.cts": "b", "c.css": "c", "sub/d.tsx": "d\r\ne", "sub/e.jsx": "e",
        "node_modules/x.ts": "x", "sub/.next/y.ts": "y", "out/z.js": "z", "sub/out/w.js": "w",
        "f.js": "f", "g.mjs": "g", "h.cjs": "h", "i.ts": "i", "README.md": "r",
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    got = [(path.relative_to(tmp_path).as_posix(), text) for path, text in web_scripts(tmp_path)]
    assert got == [
        ("a.mts", "a"), ("b.cts", "b"), ("f.js", "f"), ("g.mjs", "g"), ("h.cjs", "h"), ("i.ts", "i"),
        ("sub/d.tsx", "d\ne"), ("sub/e.jsx", "e"),
    ]


_ADVERSARIAL = (" /*", "'", "`${", "/", "a/", "( /", "=/[", "{", "}", "abcdefghij /", "\\",
                "x! /", "i++ /", "o.of /", "!", "+", "\u2028// ", "a!!!!!!!! /", "'a'! /", "\u3000 /")


@pytest.mark.parametrize("shape", _ADVERSARIAL)
def test_strip_cost_is_linear(shape):
    """Pinned by growth: 60 KB of each shape costs at most 8x of 15 KB (linear is 4x, quadratic
    16x), timed by process time. Measured: under 0.05 s for 60 KB of the worst shape, `a/`.
    MUTATION: the old whitespace-anchored `/* */` regex instead - quadratic on ` /*`, red."""
    from command_cost import best_cpu_time, cpu_clock_step

    def text(size):
        return (shape * (size // len(shape) + 1))[:size]

    def scan(src):
        return lambda: (strip_js_comments(src), blank_js_literals(src))
    short = max(best_cpu_time(scan(text(15_000))), 4 * cpu_clock_step())
    long = best_cpu_time(scan(text(60_000)), bound=8 * short)
    assert long <= 8 * short, (short, long)


# ------------------------------------------------------------------ copy number fifteen

# What a test may still hold of the three stripper shapes, with the reason: the count per file
# is exact, so a new one anywhere is red until it is either the shared scanner or a reason here.
_ALLOWED_STRIPPER_SHAPES = {
    # CSS has only /* */ comments and a grammar of its own: the one stylesheet under web/ equals
    # a string-aware strip under this regex (measured).
    "tests/test_monaco_served_locally.py": 1,
    "tests/test_model_roles_web_static.py": 1,
    "tests/test_chat_autoscroll_guard.py": 1,
    # Not comment strippers: one asserts a line starts with a comment, one reads the text after
    # the last `//` of a slice, one refuses a protocol-relative URL.
    "tests/test_chat_scroll_anchor_web.py": 1,
    "tests/test_voice_call_queue.py": 1,
    "tests/test_markdown_images_web.py": 1,
}


# A pattern that names a slash next to a star or another slash: `//`, `/\*` or `/[*]`, or an
# escaped slash `\/`.
_SLASH_MARKERS = ("//", "/\\*", "/[*]", "\\/")
# String methods that cut a text at a `//`.
_CUTTERS = frozenset({"split", "rsplit", "partition", "rpartition", "find", "rfind", "index", "rindex"})


def _strings(node: ast.AST, consts: dict[str, list[str]]) -> list[str]:
    """The string literals inside `node`, and those of every module-level name it reads."""
    found = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            found.append(sub.value)
        elif isinstance(sub, ast.Name) and sub.id in consts:
            found.extend(consts[sub.id])
    return found


def _stripper_shapes(tree: ast.Module) -> int:
    """The calls in `tree` that cut or rewrite a text at a slash, as a hand-rolled JS comment
    stripper does:

    - a regex substitution whose pattern holds one of `_SLASH_MARKERS`: `re.sub`/`re.subn`
      under any name the module is imported as, a `sub` imported from `re`, or `.sub` on a
      compiled pattern; the pattern read from the call, from the `re.compile` it was built
      by, or from a module-level constant;
    - a string method of `_CUTTERS` whose first argument is `"//"`;
    - a one-argument `.startswith("//")` or `.startswith((..., "//", ...))`.

    Out of its reach: a pattern built at run time from pieces (`"/" + "/"`), a constant that is
    not at module level, a loop over the characters. It is a ratchet against the shapes the
    hand copies had, not a proof that no test strips comments."""
    re_names, sub_names, consts = set(), set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            re_names.update(alias.asname or alias.name for alias in node.names if alias.name == "re")
        elif isinstance(node, ast.ImportFrom) and node.module == "re":
            sub_names.update(alias.asname or alias.name for alias in node.names
                             if alias.name in ("sub", "subn"))
    for stmt in tree.body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else (
            [stmt.target] if isinstance(stmt, ast.AnnAssign) and stmt.value is not None else [])
        for target in targets:
            if isinstance(target, ast.Name):
                consts[target.id] = _strings(stmt.value, {})
    found = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func, args = node.func, node.args
        pattern = None
        if isinstance(func, ast.Name) and func.id in sub_names and args:
            pattern = args[0]
        elif isinstance(func, ast.Attribute) and func.attr in ("sub", "subn"):
            on_module = isinstance(func.value, ast.Name) and func.value.id in re_names
            pattern = (args[0] if args else None) if on_module else func.value
        if pattern is not None:
            if any(marker in text for text in _strings(pattern, consts) for marker in _SLASH_MARKERS):
                found += 1
            continue
        if not (isinstance(func, ast.Attribute) and args):
            continue
        first = args[0]
        if func.attr in _CUTTERS and isinstance(first, ast.Constant) and first.value == "//":
            found += 1
        elif func.attr == "startswith" and len(args) == 1:
            items = first.elts if isinstance(first, ast.Tuple) else [first]
            if any(isinstance(item, ast.Constant) and item.value == "//" for item in items):
                found += 1
    return found


def test_no_test_hand_rolls_a_js_comment_stripper():
    """Every .py under tests/, subdirectories included, against the exact allowlist. MUTATION,
    each red: `line.split("//", 1)[0]`, `src.partition("//")`, `re.compile(r"/\\*.*?\\*/").sub`,
    a module constant `P = r"/[*].*?[*]/"` used as `re.sub(P, ...)`, `from re import sub` with
    `sub(r"\\/\\/.*", ...)`, or `import re as R` with `R.sub(r"//.*", ...)` added to a test
    file; an allowlisted CSS line removed (its exact count no longer matches)."""
    here = Path(__file__).resolve()
    found = {}
    for path in sorted((REPO / "tests").rglob("*.py")):
        if path.name == "_web_source.py" or path.resolve() == here:
            continue
        text = path.read_bytes().decode("utf-8")
        if not any(marker in text for marker in ("//", "/\\", "\\/", "/[*]")):
            continue  # no shape can occur; parsing only the rest keeps this fast
        n = _stripper_shapes(ast.parse(text, filename=str(path)))
        if n:
            found[path.relative_to(REPO).as_posix()] = n
    assert found == _ALLOWED_STRIPPER_SHAPES, (
        "a test cuts or rewrites a text at a slash (the shape of a hand-rolled JS comment "
        "stripper): use strip_js_comments from tests/_web_source.py, or name the reason in "
        f"_ALLOWED_STRIPPER_SHAPES: {found}")
