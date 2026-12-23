# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The frames web/app/page.tsx rebuilds field by field, as the field guards read them.

Two halves of one contract written in two languages: a producer under vaf/ builds a frame's
payload, and page.tsx copies it key by key from `data`, typed by the generated `ServerFrame`
(web/lib/wsProtocol.ts), whose values are untyped. The type refuses a stray read; a dropped read
is seen only here, so a key a producer adds and the page does not carry is no error anywhere
else. The guards that pin both halves to the declared
payload fields (tests/test_live_view_wire_types.py for the live views,
tests/test_frame_payload_fields.py for the other frames) share this module:

- the page scanner: the one `data.type === '<kind>'` branch of a type in its reader (page.tsx,
  or the file ``READERS`` names), the `data.<field>` reads in its code (comments and string
  text are no reads) and the `data.<field>.<key>` reads of a nested object;
- the producer scan, ``frame_producers``: every site under vaf/ that builds a frame of a type,
  with the keys it builds, or the site's file and line when its keys cannot be read; the `**`
  spread of a builder the guard pins is followed into that builder's returns;
- the nested scan, ``nested_sources``, ``shape_builder_keys`` and ``shape_builder_sources``:
  which builder makes the value of a nested field (of a frame, or of a shape inside another
  shape), and the keys that builder returns;
- the element scan, ``function_reads`` and ``function_unreadable``: the reads of one function's
  parameter, for a helper the page hands each element of a list to (``historyMessage`` in
  web/components/chat/liveView.ts, which rebuilds one transcript element field by field).
"""
import ast
import functools
import re
from pathlib import Path

from vaf.harness.ws_protocol import ROUTING_KEYS

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "app" / "page.tsx"
# The types whose branch sits in another /ws listener than the page's: the live call's own
# listener reads its waiting place.
READERS = {"voice_call_wait": ROOT / "web" / "components" / "VoiceCallLayer.tsx"}


def reader(kind: str) -> Path:
    """The file whose listener holds the `<kind>` branch."""
    return READERS.get(kind, PAGE)


@functools.lru_cache(maxsize=1)
def _trees() -> tuple:
    """Every module under vaf/, parsed once for the scans."""
    return tuple((path, ast.parse(path.read_text(encoding="utf-8")))
                 for path in sorted((ROOT / "vaf").rglob("*.py")))


# Each tree's child -> parent map, built once: the trees are cached for the session, so their
# ids stay valid keys.
_PARENTS: dict = {}


def _parents(tree: ast.AST) -> dict:
    if id(tree) not in _PARENTS:
        _PARENTS[id(tree)] = {child: parent for parent in ast.walk(tree)
                              for child in ast.iter_child_nodes(parent)}
    return _PARENTS[id(tree)]


# ── the page ────────────────────────────────────────────────────────────────

def _page_branch(src: str, kind: str, name: str = "page.tsx") -> str:
    """The text of the `data.type === '<kind>'` branch, up to the next `data.type ===`. When the
    head occurs more than once (a type also named in a condition such as page.tsx's
    `crossSessionAllowed`), the branch is the one head that opens a block, `data.type ===
    '<kind>') {`, and that one must be unique."""
    head = f"data.type === '{kind}'"
    count = src.count(head)
    if count == 1:
        start = src.index(head) + len(head)
    else:
        opens = [match.end() for match in
                 re.finditer(re.escape(head) + r"\s*\)\s*\{", src)]
        if count == 0 or len(opens) != 1:
            raise AssertionError(
                f"{name} has {count} `{head}` heads and {len(opens)} of them open a branch "
                f"(`{head}) {{`), expected exactly one branch")
        start = opens[0]
    end = src.find("data.type ===", start)
    return src[start:end if end != -1 else len(src)]


def _branch_of(kind: str) -> str:
    path = reader(kind)
    return _page_branch(path.read_text(encoding="utf-8"), kind, path.name)


# An index into the frame, or into one of its fields, that a string literal follows: `data[`,
# `data?.[`, `data.<field>[`, `data.<field>?.[` and `data['<field>'][`, also after a spread's
# `...` (so the refusal of `...data['<field>']` can name the field). `data` is the object's
# name: the element scan reads a function's parameter by its own name.
@functools.lru_cache(maxsize=None)
def _index_open(name: str = "data") -> "re.Pattern":
    return re.compile(r"(?<![\w$])(?:(?<=\.\.\.)|(?<!\.))" + re.escape(name) + r"\s*"
                      r"(?:(?:\?\.|\.)\s*[A-Za-z_$][\w$]*\s*"
                      r"|(?:\?\.)?\[\s*(['\"`])[A-Za-z_$][\w$]*\1\s*\]\s*)?"
                      r"(?:\?\.)?\[\s*$")


_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")


def _code_text(src: str, name: str = "data") -> str:
    """The code of TypeScript text, without what only looks like a read: `//` and `/* */`
    comments are dropped, and so is the text of every string and template literal, so a field
    named in a comment, a log line or a label is no read. Kept: the expressions inside a
    template's `${...}`, which are code, and a string that is the identifier index of
    `data['x']` (or of `<name>['x']`), which is a read. Named boundary: a regular expression
    literal that holds a quote, `//` or `/*` is not recognised; the branches scanned here hold
    none.

    The stack holds one frame per open literal or template expression: ("code", depth) for
    code (depth counts the braces opened inside a `${`), ("str", quote) and ("tmpl", None)."""
    out, i, n = [], 0, len(src)
    stack = [("code", 0)]
    while i < n:
        mode, extra = stack[-1]
        ch = src[i]
        if mode == "code":
            if src.startswith("//", i):
                end = src.find("\n", i)
                i = n if end == -1 else end
            elif src.startswith("/*", i):
                end = src.find("*/", i + 2)
                i = n if end == -1 else end + 2
                out.append(" ")
            elif ch in "'\"":
                end, j = None, i + 1
                while j < n:
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == ch or src[j] == "\n":
                        end = j
                        break
                    j += 1
                end = n if end is None else end
                body = src[i + 1:end]
                keep = (bool(_index_open(name).search("".join(out[-40:])))
                        and _IDENTIFIER.fullmatch(body))
                out.append(ch + (body if keep else "") + ch)
                i = end + 1
            elif ch == "`":
                stack.append(("tmpl", None))
                out.append("`")
                i += 1
            elif ch == "{" and len(stack) > 1:
                stack[-1] = ("code", extra + 1)
                out.append(ch)
                i += 1
            elif ch == "}" and len(stack) > 1:
                if extra == 0:
                    stack.pop()          # back into the template's text
                else:
                    stack[-1] = ("code", extra - 1)
                out.append(ch)
                i += 1
            else:
                out.append(ch)
                i += 1
        else:  # template text: dropped, except the expressions inside it
            if ch == "\\":
                i += 2
            elif ch == "`":
                stack.pop()
                out.append("`")
                i += 1
            elif src.startswith("${", i):
                stack.append(("code", 0))
                out.append("${")
                i += 2
            else:
                i += 1
    return "".join(out)


# `data.x`, `data?.x`, `data['x']` and `data?.['x']`: every spelling of one field read.
@functools.lru_cache(maxsize=None)
def _read(name: str = "data") -> "re.Pattern":
    obj = re.escape(name)
    return re.compile(r"(?<![\w$.])" + obj + r"\s*(?:\?\.\s*|\.\s*)([A-Za-z_$][\w$]*)"
                      r"|(?<![\w$.])" + obj
                      + r"\s*(?:\?\.)?\[\s*(['\"`])([A-Za-z_$][\w$]*)\2\s*\]")


# A read whose field cannot be named: a computed index, a spread, a destructuring, and an alias
# of the frame (`const d = data`, `d = data`), whose reads `d.x` the scan would not follow. The
# alias's lookahead holds its own whitespace, so `data === x`, `data ? a : b` and `data\n.x`
# after an `=` are no alias (a greedy space before the lookahead would backtrack past it).
@functools.lru_cache(maxsize=None)
def _unreadable(name: str = "data") -> "re.Pattern":
    obj = re.escape(name)
    return re.compile(r"(?<![\w$.])" + obj
                      + r"\s*(?:\?\.)?\[(?!\s*['\"`][A-Za-z_$][\w$]*['\"`]\s*\])"
                      r"|\.\.\.\s*" + obj + r"\b|\}\s*=\s*" + obj + r"\b"
                      r"|(?<![\w$.])(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*(?::[^=;]+)?=\s*" + obj
                      + r"(?!\s*[\w$.?\[!=])"
                      r"|(?<![\w$.=!<>])[A-Za-z_$][\w$]*\s*=\s*" + obj + r"(?!\s*[\w$.?\[!=])")


def _reads_of(text: str, name: str = "data") -> set:
    return {match.group(1) or match.group(3)
            for match in _read(name).finditer(_code_text(text, name))}


def _unreadable_of(text: str, name: str = "data") -> list:
    return [match.group(0) for match in _unreadable(name).finditer(_code_text(text, name))]


def _function_text(path: Path, head: str) -> str:
    """The text of the one function or type of `path` that starts with `head`
    (`export function f(`, `export type T = {`), up to its first line that starts with `}`."""
    src = path.read_text(encoding="utf-8")
    assert src.count(head) == 1, (
        f"anchor lost: {path.name} has {src.count(head)} `{head}`, expected exactly one")
    start = src.index(head)
    end = src.find("\n}", start)
    assert end != -1, f"anchor lost: {path.name}'s `{head}` has no closing line"
    return src[start + len(head):end]


def function_reads(path: Path, head: str, param: str) -> set:
    """The fields the function starting at `head` reads of its parameter `param`: `<param>.x`,
    `<param>?.x` and `<param>['x']`, the page scanner's rules. The same named boundary as
    ``page_reads``: a cast, a non-null assertion and a helper the object is handed to are not
    seen, and can only ADD a read."""
    return _reads_of(_function_text(path, head), param)


def function_unreadable(path: Path, head: str, param: str) -> list:
    """The reads of `param` in the function starting at `head` whose field cannot be named: a
    computed index, a spread, a destructuring and an alias (``page_unreadable``'s rules)."""
    return _unreadable_of(_function_text(path, head), param)


# What a page branch may read beside the declared fields: the routing stamps of the web
# interface and the server (the registry's ROUTING_KEYS, which no declared set holds; a server's
# own frame that stamps one itself, `workflow_run_state`, is checked without it) and the page's
# own marker for a replayed frame.
PAGE_EXTRAS = ROUTING_KEYS | {"replay"}


def page_reads(kind: str) -> set:
    """The fields the `<kind>` branch of its reader (page.tsx, or ``READERS``) reads. An alias
    of the frame (`const d = data`) is refused as unreadable (``page_unreadable``). Named
    boundary: `(data as any).x`, `data!.x`, an alias through a cast or a non-null assertion
    (`const d = data as any`, `const d = data!`), an alias ended by a line break instead of a
    semicolon (`const d = data` with `d.x` on the next line: the alias check takes the next
    line's first character for part of the expression) and an alias with a fallback
    (`const d = data ?? {}`): none of these is
    refused, and their reads are not seen. Measured on web/app/page.tsx: of its 1573 `const`,
    `let` and `var` lines, 1248 end in a semicolon and the other 325 continue the expression on
    the next line (an open bracket or operator at the end, or an operator at the start of the
    next line), none is ended by a line break, and no `= data` ends a line or meets a `??`.
    `Object.keys(data)` and a helper the frame is handed to (`pick(data)`, `(d => d.x)(data)`)
    are not seen either. All of them can only ADD a read: the reads-only check misses it, and
    the forward check fails safe (a declared field read only that way counts as dropped)."""
    return _reads_of(_branch_of(kind))


def page_unreadable(kind: str) -> list:
    """The reads of the `<kind>` branch whose field cannot be named."""
    return _unreadable_of(_branch_of(kind))


def _nested(field: str, bounded: bool = True) -> str:
    """`data.<field>`, `data?.<field>`, `data['<field>']` and `data?.['<field>']`: the start of
    a read into a nested object. `bounded` asks that no identifier or dot comes before `data`;
    a spread (`...data.x`) has its dots right before it."""
    name = re.escape(field)
    quoted = "|".join(f"{quote}{name}{quote}" for quote in ("'", '"', "`"))
    return ((r"(?<![\w$.])" if bounded else r"\b") + r"data\s*(?:(?:\?\.|\.)\s*" + name
            + r"(?![\w$])|(?:\?\.)?\[\s*(?:" + quoted + r")\s*\])")


def _nested_reads_of(text: str, field: str) -> set:
    pattern = re.compile(_nested(field)
                         + r"\s*(?:(?:\?\.|\.)\s*([A-Za-z_$][\w$]*)"
                           r"|(?:\?\.)?\[\s*(['\"`])([A-Za-z_$][\w$]*)\2\s*\])")
    return {match.group(1) or match.group(3) for match in pattern.finditer(_code_text(text))}


# What may follow `data.<field>` when it is no alias: the rest of a read (`.x`, `?.x`, `[`),
# a test (`!==`, `===`, `==`) or a ternary's `?`. Not `??`: `const w = data.<field> ?? null`
# binds the object as surely as a plain `=`, and its reads `w.x` would not be seen.
_NOT_AN_ALIAS = r"(?!\s*(?:[\w$.\[!=]|\?(?!\?)))"


def _nested_unreadable_of(text: str, field: str) -> list:
    head = _nested(field)
    pattern = re.compile(
        head + r"\s*(?:\?\.)?\[(?!\s*['\"`][A-Za-z_$][\w$]*['\"`]\s*\])"
        r"|\.\.\.\s*" + _nested(field, bounded=False) + r"|\}\s*=\s*" + head
        + r"|(?<![\w$.])(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*(?::[^=;]+)?=\s*" + head
        + _NOT_AN_ALIAS
        + r"|(?<![\w$.=!<>])[A-Za-z_$][\w$]*\s*=\s*" + head + _NOT_AN_ALIAS)
    return [match.group(0) for match in pattern.finditer(_code_text(text))]


def page_nested_reads(kind: str, field: str) -> set:
    """The keys the `<kind>` branch reads of the nested object in `field`: `data.<field>.x`,
    `data.<field>?.x`, `data?.<field>.x`, `data['<field>'].x` and `data.<field>['x']`. The same
    named boundary as ``page_reads``, except the alias with a fallback, which is refused here
    (``page_nested_unreadable``): a cast or a non-null assertion (`(data.<field> as any).x`,
    `data.<field>!.x`, `data!.<field>.x`) and a helper the object is handed to are not seen. A
    read the scan cannot see can only ADD a read: the forward check fails safe, the reads-only
    check misses it."""
    return _nested_reads_of(_branch_of(kind), field)


def page_nested_unreadable(kind: str, field: str) -> list:
    """The reads of `field`'s nested object in the `<kind>` branch whose key cannot be named:
    a computed index, a spread, a destructuring and an alias (`const w = data.<field>`, also
    with a fallback, `?? null`), the shapes ``page_unreadable`` refuses for the frame itself."""
    return _nested_unreadable_of(_branch_of(kind), field)


# The declared fields a page branch does not read, each with the reason. A stale entry (a field
# the branch reads, or one no longer declared) fails tests/test_frame_payload_fields.py.
PAGE_UNREAD = {
    # The screenshot's ISO time: the page shows the frame and its URL, and nothing reads the
    # time (the live replay, vaf/harness/live_view.py, stores the event and reads only the
    # frame's size).
    "browser_frame_update": frozenset({"timestamp"}),
    # The window shows the model beside the status line, never the provider. Steps are keyed by
    # their own `id`, and the window follows the chat's feed, not a task id.
    "subagent_update": frozenset({"provider", "taskId"}),
    # The panel shows the run's outcome as a state; a failure's text reaches the chat through
    # the run's own result. The panel holds one run per page and the frame is routed by chat:
    # the web listener needs `workflowId` to send it at all (`_REQUIRED_FIELD`).
    "workflow_done": frozenset({"error", "workflowId"}),
    # The same routing reason: one run per page, the frame routed by chat.
    "workflow_output_stream": frozenset({"workflowId"}),
    # The waiting texts show the place and the estimate; nothing in web/ or vaf/cli shows how
    # long the request already waited. The field stays on the wire: a removal is a /ws break.
    "chat_wait": frozenset({"waited_ms"}),
    "stt_wait": frozenset({"waited_ms"}),
    "voice_call_wait": frozenset({"waited_ms"}),
    "document_preview_wait": frozenset({"waited_ms"}),
}


# ── the producers ───────────────────────────────────────────────────────────

# The in-place changes whose key the scan cannot read off the call: a later key must be stored
# as `<name>["<key>"] = ...`.
_KEY_WRITERS = frozenset({"update", "setdefault", "__setitem__", "__ior__"})


def _names_kind(node: ast.Dict, kind: str) -> bool:
    """`{"type": "<kind>", ...}`: the dict is a frame of that type."""
    return any(isinstance(key, ast.Constant) and key.value == "type"
               and isinstance(value, ast.Constant) and value.value == kind
               for key, value in zip(node.keys, node.values))


class _Reading:
    """What one scan collects while it reads literals: its problems, the pinned builders it may
    follow (`(file, name)`), the ones it did follow, the value of every key it read (`(where,
    file, key, value node)`), the builders being read right now (the cycle guard), and the
    proven spreads of `not_producers` (`(file, "**<name>")`) it met, in `excused`."""

    def __init__(self, builders: frozenset, not_producers: frozenset = frozenset()) -> None:
        self.builders = builders
        self.not_producers = not_producers
        self.excused: set = set()
        self.problems: list = []
        self.followed: set = set()
        self.values: list = []
        self.reading: list = []
        self.read: dict = {}


def _builder_call(node: ast.AST):
    """The plain name `node` calls, as `name(...)` or `await name(...)`, else None."""
    if isinstance(node, ast.Await):
        node = node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id
    return None


def _module_def(tree: ast.Module, rel: str, name: str, where: str, problems: list):
    """The one module-level `def <name>` of the file, or None with a problem. The builder's
    returns are what the guard reads, so the name must call exactly that def: no decorator
    (it could change the result where the scan does not look) and no other binding of the
    name anywhere in the file: an assignment, a `del`, an augmented assignment, a walrus, a
    `for` or `with` target, an import (also `import *`, which may bind any name), a class, a
    second def, a parameter, a `global`, an `except ... as` and a `match` capture (`case x`,
    `case ... as x`, `*x`, `**x`)."""
    defs = [node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == name]
    if len(defs) != 1 or defs[0] not in tree.body or isinstance(defs[0], ast.ClassDef):
        problems.append(f"{where}: {rel} has {len(defs)} definitions named {name}, expected "
                        "exactly one module-level `def` for the builder the guard follows")
        return None
    func = defs[0]
    if func.decorator_list:
        problems.append(f"{rel}:{func.lineno}: {name}, a builder the guard reads, is decorated "
                        f"({', '.join(ast.unparse(d) for d in func.decorator_list)}); a "
                        "decorator can change what it returns where the scan does not look. "
                        "Drop the decorator")
    rebound = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load):
            rebound.append(f"line {node.lineno}: {name} bound or deleted")
        elif isinstance(node, ast.arg) and node.arg == name:
            rebound.append(f"line {node.lineno}: parameter {name}")
        elif isinstance(node, ast.Global) and name in node.names:
            rebound.append(f"line {node.lineno}: global {name}")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            rebound += [f"line {node.lineno}: {ast.unparse(node)}" for alias in node.names
                        if alias.name == "*"
                        or (alias.asname or alias.name.split(".")[0]) == name]
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            rebound.append(f"line {node.lineno}: except ... as {name}")
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == name:
            rebound.append(f"line {node.lineno}: match capture {name}")
        elif isinstance(node, ast.MatchMapping) and node.rest == name:
            rebound.append(f"line {node.lineno}: match capture **{name}")
    if rebound:
        problems.append(f"{rel}: {name}, a builder the guard reads, is bound beside its def "
                        f"({'; '.join(rebound)}); a call of the name may then run something "
                        "else. Bind the name to the def alone")
    return func


def _own_returns(func: ast.AST) -> list:
    """The `return` statements of `func` itself, not of a function or class nested in it."""
    found, todo = [], list(ast.iter_child_nodes(func))
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Return):
            found.append(node)
        todo.extend(ast.iter_child_nodes(node))
    return sorted(found, key=lambda node: node.lineno)


def _builder_keys(rel: str, tree: ast.Module, parents: dict, name: str, where: str,
                  reading: _Reading) -> set:
    """The keys of a pinned builder: the union of its dict-literal returns, read by the same
    rules as a site (a spread in them is followed again). Any other return is a problem."""
    if (rel, name) in reading.read:
        return reading.read[(rel, name)]
    if (rel, name) in reading.reading:
        reading.problems.append(f"{where}: the builders {reading.reading} spread each other in "
                                "a cycle")
        return set()
    func = _module_def(tree, rel, name, where, reading.problems)
    if func is None:
        return set()
    reading.reading.append((rel, name))
    keys = set()
    for ret in _own_returns(func):
        at = f"{rel}:{ret.lineno}"
        if isinstance(ret.value, ast.Dict):
            keys |= _literal_keys(ret.value, at, reading, rel, tree, parents)
        else:
            reading.problems.append(
                f"{at}: {name}, a builder the guard follows, returns "
                f"{ast.unparse(ret.value) if ret.value is not None else 'nothing'}, not a dict "
                "literal; return the payload as a literal")
    reading.reading.pop()
    reading.followed.add((rel, name))
    reading.read[(rel, name)] = keys
    return keys


def _bound_builder(scope: ast.AST, var: str):
    """The builder a plain name is bound to in `scope`: exactly one `var = name(...)` (or
    `await name(...)`) and no other binding, store into or in-place change of `var`; else
    None."""
    bound, other = [], 0
    for node in ast.walk(scope):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == var
                and _builder_call(node.value)):
            bound.append(node)
        elif isinstance(node, ast.Name) and node.id == var and not isinstance(node.ctx, ast.Load):
            other += 1
        elif isinstance(node, ast.arg) and node.arg == var:
            other += 1
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
              and node.value.id == var and not isinstance(node.ctx, ast.Load)):
            other += 1
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in _KEY_WRITERS and isinstance(node.func.value, ast.Name)
              and node.func.value.id == var):
            other += 1
    # The one binding's own target is a store too.
    if len(bound) == 1 and other == 1:
        return _builder_call(bound[0].value)
    return None


def _literal_keys(node: ast.Dict, where: str, reading: _Reading, rel: str = "",
                  tree: ast.AST = None, parents: dict = None) -> set:
    keys = set()
    for key, value in zip(node.keys, node.values):
        if key is None:
            name = _builder_call(value)
            if name is None and isinstance(value, ast.Name) and tree is not None:
                name = _bound_builder(_scope_of(parents, node, tree), value.id)
            if name is not None and (rel, name) in reading.builders:
                keys |= _builder_keys(rel, tree, parents, name, f"{rel}:{value.lineno}", reading)
                continue
            if isinstance(value, ast.Name) and (rel, f"**{value.id}") in reading.not_producers:
                # A spread the guard's own anchor proves: it adds no key here.
                reading.excused.add((rel, f"**{value.id}"))
                continue
            reading.problems.append(
                f"{rel}:{value.lineno}: a ** spread in the payload ({ast.unparse(value)}); its "
                "keys cannot be read. Write each key into the literal, or spread a builder the "
                "guard follows (_SPREAD_BUILDERS in tests/test_frame_payload_fields.py) that "
                "returns its keys as a literal")
        elif not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            reading.problems.append(f"{where}: a payload key that is not a string literal "
                                    f"({ast.unparse(key)}); write the key as a string literal")
        else:
            keys.add(key.value)
            reading.values.append((f"{rel}:{value.lineno}", rel, key.value, value))
    keys.discard("type")
    return keys


def _stored_keys(scope: ast.AST, name: str, where: str, reading: _Reading, rel: str) -> set:
    """The keys stored later into the payload bound to `name` in `scope`: `name["k"] = ...`.
    A computed key, `name |= ...` and an in-place change that hides its key (`.update`,
    `.setdefault`) are problems."""
    keys, problems = set(), reading.problems
    for node in ast.walk(scope):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name) and node.target.id == name:
                problems.append(f"{where}: line {node.lineno} changes {name} in place "
                                f"({ast.unparse(node)}); store each key as {name}[\"<key>\"]")
            continue
        for target in targets:
            for sub in ast.walk(target):
                if (isinstance(sub, ast.Subscript) and isinstance(sub.ctx, ast.Store)
                        and isinstance(sub.value, ast.Name) and sub.value.id == name):
                    if isinstance(sub.slice, ast.Constant) and isinstance(sub.slice.value, str):
                        keys.add(sub.slice.value)
                        if sub is target and node.value is not None:
                            reading.values.append((f"{rel}:{node.lineno}", rel,
                                                   sub.slice.value, node.value))
                    else:
                        problems.append(f"{where}: line {node.lineno} stores a computed key "
                                        f"({ast.unparse(node)}); store each key as "
                                        f"{name}[\"<key>\"]")
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _KEY_WRITERS and isinstance(node.func.value, ast.Name)
                and node.func.value.id == name):
            problems.append(f"{where}: line {node.lineno} changes {name} in place "
                            f"({ast.unparse(node)}); store each key as {name}[\"<key>\"]")
    return keys


def _scope_of(parents: dict, node: ast.AST, tree: ast.AST) -> ast.AST:
    """The function `node` sits in, else the module."""
    up = parents.get(node)
    while up is not None:
        if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return up
        up = parents.get(up)
    return tree


def _callee(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return getattr(func, "id", "") or ast.unparse(func)


def _args(not_producers, files, builders) -> tuple:
    return (frozenset(not_producers), None if files is None else frozenset(files),
            frozenset(builders))


def producer_callees(kind: str, not_producers=frozenset(), files=None,
                     builders=frozenset()) -> frozenset:
    """The `(file, callee)` of every rule-(b) site of `kind` (a call that names the kind with a
    dict literal right after it), from the same scan as ``frame_producers``: the callables a
    payload reaches the port through, for a guard that pins them. The callee is the call's
    whole function expression as written (`publish`, `agent_events.publish`, `_push`), not
    only its last name, so `other.publish(...)` is not mistaken for the port."""
    return _scan(kind, *_args(not_producers, files, builders))[2]


def frame_producers(kind: str, not_producers=frozenset(), files=None, builders=frozenset()):
    """Every site under vaf/ (or only `files`, paths relative to the repo) that builds a frame
    of `kind`, as `(sites, excused)`: `sites` is a list of `("<file>:<line>", keys)`, `excused`
    the `(file, callee)` pairs of `not_producers` that were met. A site whose keys cannot be
    read is never returned: it raises (below).

    A site is (a) a dict literal holding `"type": "<kind>"`, its keys minus `type`; (b) a call
    with `"<kind>"` as a positional argument and a dict literal right after it (`publish`,
    `announce_to_account`); and for a literal bound to a plain name (`event = {...}`), (c) every
    `<name>["<key>"] = ...` in the same function is one of its keys too.

    A `**` spread in a site's literal is read when it spreads a builder of `builders`, the
    `(file, name)` pairs of module-level functions the guard pins: `**name(...)`, `**await
    name(...)`, or `**var` where `var` is bound in the same function by exactly one `var =
    name(...)` and never rebound, stored into or changed in place. The builder's keys are the
    union of its returns, each of which must be a dict literal, read by the same rules (its
    own spreads are followed again, a cycle is refused). A spread of a plain name is excused
    when `(file, "**<name>")` is in `not_producers`: it adds no key, the site's own keys are
    still read, and the pair is reported in `excused` like a callee. The `**` prefix never
    collides with a callee, which is an identifier or a dotted expression, and the anchor that
    passes the pair proves what the name holds (tests/test_live_view_wire_types.py, the
    lease manager's verdict in the web server's direct reply).

    Raises AssertionError, naming the file and line, when a key cannot be read: a key that is
    no string literal, a `**` spread of anything else, a builder that returns something other
    than a dict literal or whose def is missing or doubled, a computed stored key,
    `.update`/`.setdefault` or `|=` on the name, a literal bound to something that is no plain
    name, and a call that names the kind with no dict literal after it, unless `(file,
    callee)` is in `not_producers`, and a frame built as `dict(type="<kind>", ...)`. Named
    boundary: a copy (`payload = dict(event)`) and a helper the payload is handed to are not
    followed, except the `**` spread of a pinned builder, so such a site is found only by the
    literal it copies; and a type held in a name (`{"type": _KIND}`, `kind = "<kind>";
    publish(None, kind, payload)`) is not recognised as the kind at all."""
    return _scan(kind, *_args(not_producers, files, builders))[:2]


def followed_builders(kind: str, not_producers=frozenset(), files=None,
                      builders=frozenset()) -> frozenset:
    """The `(file, name)` of every pinned builder the scan of `kind` followed into, for a guard
    that keeps its list of builders free of stale entries."""
    return _scan(kind, *_args(not_producers, files, builders))[3]


def nested_sources(kind: str, field: str, not_producers=frozenset(),
                   builders=frozenset(), empty_list: bool = False) -> frozenset:
    """The `(where, (file, callee))` of every value of `field` the scan of `kind` met, in the
    site literals, their stored keys and the builders they spread: the plain name whose call
    makes that value. With `empty_list` (a field that holds a list, `<shape>[]`), an empty list
    display `[]` is a source too, with the callee None: it holds no object at all. A value that
    is no call of a plain name raises with its file and line, because the shape of what it
    makes cannot be read."""
    values = _scan(kind, *_args(not_producers, None, builders))[4]
    found, problems = set(), []
    for where, rel, key, value in values:
        if key != field:
            continue
        if empty_list and isinstance(value, ast.List) and not value.elts:
            found.add((where, (rel, None)))
            continue
        name = _builder_call(value)
        if name is None:
            problems.append(f"{where}: {kind}.{field} is {ast.unparse(value)[:80]}, no call of "
                            "the builder of its shape; build the nested object in that builder "
                            "and call it here")
        else:
            found.add((where, (rel, name)))
    assert not problems, "\n".join(problems)
    return frozenset(found)


def _bound_literal(scope: ast.AST, var: str):
    """The dict literal a plain name is bound to in `scope`: exactly one `var = {...}` and no
    other binding of `var` (a store into a key is no binding: ``_stored_keys`` reads it); else
    None."""
    bound, other = [], 0
    for node in ast.walk(scope):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == var
                and isinstance(node.value, ast.Dict)):
            bound.append(node)
        elif isinstance(node, ast.Name) and node.id == var and not isinstance(node.ctx, ast.Load):
            other += 1
        elif isinstance(node, ast.arg) and node.arg == var:
            other += 1
    # The one binding's own target is a store too.
    return bound[0].value if len(bound) == 1 and other == 1 else None


@functools.lru_cache(maxsize=None)
def _shape_builder(rel: str, name: str) -> tuple:
    """`(keys, returns_none, literal_keys, values)` of a shape's builder: see
    ``shape_builder_keys``; `literal_keys` holds the keys of each returned literal itself
    (without the keys stored into it later), `values` the `(where, rel, key, value node)` of
    every key the builder sets."""
    tree = next((tree for path, tree in _trees() if path.relative_to(ROOT).as_posix() == rel),
                None)
    assert tree is not None, f"anchor lost: {rel} is gone"
    reading = _Reading(frozenset())
    func = _module_def(tree, rel, name, f"{rel}", reading.problems)
    assert func is not None, "\n".join(reading.problems)
    keys, returns_none, literal_keys = set(), False, []
    for ret in _own_returns(func):
        at = f"{rel}:{ret.lineno}"
        if isinstance(ret.value, ast.Dict):
            own = _literal_keys(ret.value, at, reading, rel)
            keys |= own
            literal_keys.append(frozenset(own))
        elif ret.value is None or (isinstance(ret.value, ast.Constant) and ret.value.value is None):
            returns_none = True
        elif isinstance(ret.value, ast.Name) and _bound_literal(func, ret.value.id) is not None:
            own = _literal_keys(_bound_literal(func, ret.value.id), at, reading, rel)
            keys |= own | _stored_keys(func, ret.value.id, at, reading, rel)
            literal_keys.append(frozenset(own))
        else:
            reading.problems.append(f"{at}: {name}, the builder of a declared shape, returns "
                                    f"{ast.unparse(ret.value)[:80]}, neither a dict literal, a "
                                    "name bound once to one, nor None; return the object as a "
                                    "literal, or bind it once and store each later key as "
                                    "<name>[\"<key>\"]")
    assert not reading.problems, "\n".join(reading.problems)
    return frozenset(keys), returns_none, tuple(literal_keys), tuple(reading.values)


def shape_builder_keys(rel: str, name: str) -> tuple:
    """`(keys, returns_none)` of a shape's builder, the module-level `def <name>` of `rel`: the
    keys of its dict-literal returns (no spread, no computed key) and whether it also returns
    None. A return of a name counts as its literal when the name is bound once in the builder
    to a dict literal and changed only by stores of string-literal keys (`entry["k"] = ...`,
    read like a frame site's stored keys: a computed key, `.update`, `.setdefault` and `|=`
    raise). Any other return raises with its file and line. Named boundary: an alias of the
    bound name (`other = entry; other["k"] = ...`) is not followed, as a frame site's copy is
    not."""
    keys, returns_none, _, _ = _shape_builder(rel, name)
    return keys, returns_none


def shape_builder_literals(rel: str, name: str) -> tuple:
    """The keys of each object a shape's builder returns as built in the literal itself, one
    set per return: the keys every object from that return carries."""
    return _shape_builder(rel, name)[2]


def shape_builder_sources(rel: str, name: str, field: str) -> frozenset:
    """The `(where, (file, callee))` of every value of `field` a shape's builder sets, in its
    returned literals and the keys stored into them: the plain name whose call makes that
    value. A value that is no call of a plain name raises with its file and line."""
    found, problems = set(), []
    for where, file, key, value in _shape_builder(rel, name)[3]:
        if key != field:
            continue
        callee = _builder_call(value)
        if callee is None:
            problems.append(f"{where}: {name} sets {field} to {ast.unparse(value)[:80]}, no call "
                            "of the builder of its shape; build the nested value there and "
                            "call it here")
        else:
            found.add((where, (file, callee)))
    assert not problems, "\n".join(problems)
    return frozenset(found)


@functools.lru_cache(maxsize=None)
def _scan(kind: str, not_producers: frozenset, files, builders: frozenset) -> tuple:
    """``frame_producers``, ``producer_callees``, ``followed_builders`` and the values of
    ``nested_sources``, once per argument set, as `(sites, excused, callees, followed,
    values)`: the trees are parsed once, so the answer cannot change within a run. A scan that
    raises is not cached and raises again."""
    sites, excused, callees, seen = [], set(), set(), set()
    reading = _Reading(builders, not_producers)
    problems = reading.problems
    for path, tree in _trees():
        rel = path.relative_to(ROOT).as_posix()
        if files is not None and rel not in files:
            continue
        parents = _parents(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if (isinstance(node.func, ast.Name) and node.func.id == "dict" and any(
                        kw.arg == "type" and isinstance(kw.value, ast.Constant)
                        and kw.value.value == kind for kw in node.keywords)):
                    problems.append(f"{rel}:{node.lineno}: dict(type={kind!r}, ...) builds the "
                                    "frame from keywords the scan does not read; write it as a "
                                    "dict literal")
                for index, arg in enumerate(node.args):
                    if not (isinstance(arg, ast.Constant) and arg.value == kind):
                        continue
                    where = f"{rel}:{node.lineno}"
                    after = node.args[index + 1] if index + 1 < len(node.args) else None
                    if isinstance(after, ast.Dict):
                        seen.add(id(after))
                        sites.append((where, _literal_keys(after, where, reading, rel, tree,
                                                           parents)))
                        callees.add((rel, ast.unparse(node.func)))
                    elif (rel, _callee(node)) in not_producers:
                        excused.add((rel, _callee(node)))
                    else:
                        problems.append(
                            f"{where}: {_callee(node)}(...) names {kind} with no dict literal "
                            f"after it ({ast.unparse(node)[:120]}); build the payload as a "
                            "literal at the call, or, when the call builds no payload, name it "
                            "with its reason in the not_producers the guard passes (today "
                            "_NOT_PRODUCERS in tests/test_frame_payload_fields.py, and the "
                            "anchors in tests/test_live_view_wire_types.py)")
            elif isinstance(node, ast.Dict) and _names_kind(node, kind) and id(node) not in seen:
                seen.add(id(node))
                where = f"{rel}:{node.lineno}"
                keys = _literal_keys(node, where, reading, rel, tree, parents)
                parent = parents.get(node)
                if isinstance(parent, (ast.Assign, ast.AnnAssign)) and parent.value is node:
                    targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
                    if len(targets) == 1 and isinstance(targets[0], ast.Name):
                        keys |= _stored_keys(_scope_of(parents, node, tree), targets[0].id,
                                             where, reading, rel)
                    else:
                        problems.append(f"{where}: the payload is bound to "
                                        f"{', '.join(ast.unparse(t) for t in targets)}, which "
                                        "the scan does not follow; bind it to a plain name")
                sites.append((where, keys))
    assert not problems, "\n".join(problems)
    excused |= reading.excused
    return (tuple((where, frozenset(keys)) for where, keys in sites), frozenset(excused),
            frozenset(callees), frozenset(reading.followed), tuple(reading.values))
