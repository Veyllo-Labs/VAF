# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The shared web-source scanner (tests/_web_source.py) and the guard that keeps it shared.

The static web pins search web scripts with their comments blanked. These tests hold the one
scanner that does it to the TypeScript parser: on a case table, on every web script, and on
seeded random programs built from labelled fragments (code or comment), so the expected output
is known without node. With node and web/node_modules/typescript installed the same programs
and the whole tree also go through the parser itself (skipped otherwise, as in
tests/test_tool_card_i18n_web.py).

``VAF_FUZZ_DRAWS`` (default 300) and ``VAF_FUZZ_SEED`` (default 709) size a larger run outside
the suite.

The last test refuses a new hand-rolled comment stripper anywhere in tests/: each one measured
so far hid real code, which is why the scanner exists."""
import ast
import json
import os
import random
import shutil
import subprocess
from pathlib import Path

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


def _blank(text: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in text)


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
]


@pytest.mark.parametrize(("src", "expected"), _STRIP_CASES)
def test_strip_cases(src, expected):
    """MUTATION, each red: the string branch skipped (`elif c in "'\\""` to `elif False`); `}`
    back in the regex preceders (the `{a}/{b}` row); the `</` rule dropped (the `</a>` row)."""
    assert strip_js_comments(src) == expected


@pytest.mark.parametrize(("src", "expected"), [
    ("const s = 'abc' + \"d//e\"; // c", "const s = '   ' + \"    \"; " + _blank("// c")),
    ("const t = `a${x}b${ `c` }`;", "const t = ` ${x} ${ ` ` }`;"),
    ("const r = /ab+c/g.test(s);", "const r = /    /g.test(s);"),
    ("a / b / c", "a / b / c"),
])
def test_blank_literals_cases(src, expected):
    """MUTATION: blank nothing in the string branch - red."""
    assert blank_js_literals(src) == expected


# ------------------------------------------------------------------ labelled random programs

_NOISE = ["//", "/*", "*/", "'", '"', "`", "\\", "${", "}", "{", "/", "*", " ", "x", "\u00e9",
          "\U0001F600", "http://a", "image/*"]
_REGEX_PARTS = ["a", "\\/", "[/]", "[//*]", "\\d+", "'", '"', "`", "x*", "[\\]/]", "\\\\", "(?:b|c)"]
_JSX_TEXT = ["t", "x y", "{a}/{b}", "{v}", "Hello, world"]


def _noise(rng) -> str:
    return "".join(rng.choice(_NOISE) for _ in range(rng.randint(0, 6)))


def _code(text: str) -> list[tuple[str, bool]]:
    return [(text, False)]


def _comment(rng, line_ok: bool = True) -> list[tuple[str, bool]]:
    if line_ok and rng.random() < 0.5:
        return [(" ", False), ("// " + _noise(rng), True), ("\n", False)]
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
        return _code(rng.choice(["a / b / 2", "(a) / (b)", "arr[0] / 3", "2 / 3", "x.y / z"]))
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
        assert a == b or (b == " " and a != "\n"), (a, b)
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
const kinds = {ts: ts.ScriptKind.TS, tsx: ts.ScriptKind.TSX, js: ts.ScriptKind.JS, jsx: ts.ScriptKind.JSX,
               mjs: ts.ScriptKind.JS, cjs: ts.ScriptKind.JS, mts: ts.ScriptKind.TS, cts: ts.ScriptKind.TS};
const items = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = items.map(([kind, text]) => {
  const sf = ts.createSourceFile('x.' + kind, text, ts.ScriptTarget.Latest, true, kinds[kind]);
  const seen = new Map();
  const jsxText = [];
  const add = (rs) => { for (const r of rs || []) seen.set(r.pos, r.end); };
  const visit = (node) => {
    if (node.kind === ts.SyntaxKind.JsxText) jsxText.push([node.pos, node.end]);
    add(ts.getLeadingCommentRanges(text, node.getFullStart()));
    add(ts.getTrailingCommentRanges(text, node.getEnd()));
    for (const child of node.getChildren(sf)) visit(child);
  };
  visit(sf);
  // A `//` in JSX text is text, though the trivia scan reports it as a comment.
  const ranges = [...seen.entries()].filter(([a]) => !jsxText.some(([p, e]) => a >= p && a < e));
  return {ranges, diags: sf.parseDiagnostics.length};
});
process.stdout.write(JSON.stringify(out));
"""


def _parser_ranges(items: list[tuple[str, str]]) -> list[tuple[set[tuple[int, int]], int]]:
    """The parser's comment ranges (code-point offsets) and its diagnostic count per text."""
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
        result.append(({(cp[a], cp[b]) for a, b in entry["ranges"]}, entry["diags"]))
    return result


def _parser_blank(text: str, ranges: set[tuple[int, int]]) -> str:
    out = list(text)
    for a, b in ranges:
        for k in range(a, b):
            if out[k] != "\n":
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
    for (path, text), (ranges, diags) in zip(scripts, parsed):
        rel = path.relative_to(REPO).as_posix()
        assert diags == 0, f"{rel} does not parse: the oracle would be wrong"
        got = strip_js_comments(text)
        if got != _parser_blank(text, ranges):
            bad.append(f"{rel} {_first_difference(_parser_blank(text, ranges), got)}")
    assert not bad, "the strip differs from the TypeScript parser:\n" + "\n".join(bad)


def test_strip_matches_typescript_fuzz():
    """The labelled programs through the parser: its comment ranges equal the labels (so the
    generator is right), and the strip equals the parser's blanking. At most 10 % of the draws
    may be discarded for a parse error, so the generator cannot degrade silently."""
    draws = _draws()
    parsed = _parser_ranges([(kind, src) for kind, src, _, _ in draws])
    discarded = 0
    bad = []
    for (kind, src, _, labels), (ranges, diags) in zip(draws, parsed):
        if diags:
            discarded += 1
            continue
        assert ranges == labels, f"the generator mislabels a {kind} program:\n{src}"
        if strip_js_comments(src) != _parser_blank(src, ranges):
            bad.append(src)
    assert discarded < _DRAWS / 10, f"{discarded} of {_DRAWS} draws do not parse"
    assert not bad, f"{len(bad)} of {_DRAWS} draws differ, the first:\n{bad[0]}"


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


_ADVERSARIAL = (" /*", "'", "`${", "/", "a/", "( /", "=/[", "{", "}", "abcdefghij /", "\\")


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


def _stripper_shapes(tree: ast.AST) -> int:
    """`re.sub(<pattern with // or /\\*>, ...)`, `.split("//", ...)` and a one-argument
    `.startswith("//")` or `.startswith((..., "//", ...))`."""
    found = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
            continue
        name, first = node.func.attr, node.args[0]
        consts = [first] if not isinstance(first, ast.Tuple) else list(first.elts)
        texts = [c.value for c in consts if isinstance(c, ast.Constant) and isinstance(c.value, str)]
        is_re = isinstance(node.func.value, ast.Name) and node.func.value.id == "re"
        if name == "sub" and is_re and any("//" in t or "/\\*" in t for t in texts):
            found += 1
        elif name == "split" and isinstance(first, ast.Constant) and first.value == "//":
            found += 1
        elif name == "startswith" and len(node.args) == 1 and "//" in texts:
            found += 1
    return found


def test_no_test_hand_rolls_a_js_comment_stripper():
    """MUTATION, each red: `line.split("//", 1)[0]` added to any test file; an allowlisted CSS
    line removed (its exact count no longer matches)."""
    here = Path(__file__).resolve()
    found = {}
    for path in sorted((REPO / "tests").glob("*.py")):
        if path.name == "_web_source.py" or path.resolve() == here:
            continue
        text = path.read_bytes().decode("utf-8")
        if "//" not in text and "/\\" not in text:
            continue  # no shape can occur (a block comment is spelled /\* or /\\*); keeps this fast
        n = _stripper_shapes(ast.parse(text, filename=str(path)))
        if n:
            found[path.relative_to(REPO).as_posix()] = n
    assert found == _ALLOWED_STRIPPER_SHAPES, (
        "a test strips JS comments by hand: use strip_js_comments from tests/_web_source.py "
        f"(or name the reason in _ALLOWED_STRIPPER_SHAPES): {found}")
