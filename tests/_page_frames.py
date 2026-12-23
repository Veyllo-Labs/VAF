# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The frames web/app/page.tsx rebuilds field by field, as the field guards read them.

Two halves of one contract written in two languages: a producer under vaf/ builds a frame's
payload, and page.tsx copies it key by key from `data`, typed by the generated `ServerFrame`
(web/lib/wsProtocol.ts), whose values have their declared types. The type refuses a stray read
and a value read as another type; a dropped read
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
  web/components/chat/liveView.ts, which rebuilds one transcript element field by field);
- the inline walk, ``shape_values`` and ``shape_literals``: for the shapes a guard names as
  built inline (the room shapes), every value of a nested field from the frames down, an
  object written as a literal where it is built, a list display, comprehension or accumulator
  of them, a list builder's returns, a list the guard's anchor proves; and
  ``payload_violations``, which checks a real payload against the declaration.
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
# The types a second listener handles too: the live call forgets the task delegated to a turn
# that was dropped, beside the page, which clears the chat's loader. Its reads are pinned like
# the first reader's.
ALSO_READ = {"turn_left_queue": ROOT / "web" / "components" / "VoiceCallLayer.tsx"}
# The types no page reads: the answer to a `chat` frame is the attached terminal's, which tells
# its own messages apart by it; the page sends no `client_id` and counts nothing.
TERMINAL_ONLY = frozenset({"chat_queued"})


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


def second_reader(kind: str) -> tuple:
    """`(reads, unreadable)` of the `<kind>` branch in its second listener (``ALSO_READ``)."""
    path = ALSO_READ[kind]
    branch = _page_branch(path.read_text(encoding="utf-8"), kind, path.name)
    return _reads_of(branch), _unreadable_of(branch)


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
    # The page clears what a dropped turn left waiting in its chat, whichever turn it was: a
    # Stop takes every waiting turn of the chat.
    "turn_left_queue": frozenset({"turnId"}),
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
    proven spreads of `not_producers` (`(file, "**<name>")`) and of `proven_spreads` it met, in
    `excused`. `proven_spreads` maps a proven spread to the builder `(file, def)` whose
    dict-literal returns the scan reads in its place."""

    def __init__(self, builders: frozenset, not_producers: frozenset = frozenset(),
                 proven_spreads: dict = None) -> None:
        self.builders = builders
        self.not_producers = not_producers
        self.proven_spreads = dict(proven_spreads or {})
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


def name_bindings(tree: ast.AST, name: str, defs: bool = True) -> list:
    """Every place in `tree` that binds or deletes `name`, as `(node, text)`: an assignment of
    any form, a `del`, an augmented assignment, a walrus, a `for`, `with` or comprehension
    target (a store of the name), a parameter, a `global` or `nonlocal`, an import under the
    name and a star import (which may bind any name), an `except ... as`, a `match` capture
    (`case x`, `case ... as x`, `*x`, `**x`), and with `defs` a `def` or `class` of the name.
    One list for every guard that asks whether a name is bound only where it says."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load):
            found.append((node, f"line {node.lineno}: {name} bound or deleted"))
        elif isinstance(node, ast.arg) and node.arg == name:
            found.append((node, f"line {node.lineno}: parameter {name}"))
        elif isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            found.append((node, f"line {node.lineno}: {type(node).__name__.lower()} {name}"))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            found += [(node, f"line {node.lineno}: {ast.unparse(node)}") for alias in node.names
                      if alias.name == "*"
                      or (alias.asname or alias.name.split(".")[0]) == name]
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            found.append((node, f"line {node.lineno}: except ... as {name}"))
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == name:
            found.append((node, f"line {node.lineno}: match capture {name}"))
        elif isinstance(node, ast.MatchMapping) and node.rest == name:
            found.append((node, f"line {node.lineno}: match capture **{name}"))
        elif (defs and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
              and node.name == name):
            found.append((node, f"line {node.lineno}: {type(node).__name__} {name}"))
    return found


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
    rebound = [text for _node, text in name_bindings(tree, name, defs=False)]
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


def _tree_of(rel: str):
    """The parsed module of `rel` and its parent map, or (None, None)."""
    tree = next((tree for path, tree in _trees() if path.relative_to(ROOT).as_posix() == rel),
                None)
    return (tree, _parents(tree)) if tree is not None else (None, None)


def _proven_keys(pair: tuple, where: str, reading: _Reading) -> set:
    """The keys of the builder a proven spread names: the union of its dict-literal returns,
    read as the site's own keys (their values too, at the builder's file and line)."""
    rel, name = reading.proven_spreads[pair]
    tree, parents = _tree_of(rel)
    if tree is None:
        reading.problems.append(f"{where}: the builder of {pair[1]}, {rel}, is gone")
        return set()
    func = _module_def(tree, rel, name, where, reading.problems)
    if func is None:
        return set()
    keys = set()
    for ret in _own_returns(func):
        at = f"{rel}:{ret.lineno}"
        if isinstance(ret.value, ast.Dict):
            keys |= _literal_keys(ret.value, at, reading, rel, tree, parents)
        else:
            reading.problems.append(
                f"{at}: {name}, the builder of the proven spread {pair[1]}, returns "
                f"{ast.unparse(ret.value) if ret.value is not None else 'nothing'}, not a dict "
                "literal; return the payload as a literal")
    return keys


def _literal_keys(node: ast.Dict, where: str, reading: _Reading, rel: str = "",
                  tree: ast.AST = None, parents: dict = None, frame: bool = True) -> set:
    """The keys of a dict literal, read by the rules of ``frame_producers``. A frame's literal
    (`frame`) names its type in `type`, which is no payload field; any other literal (a shape
    builder's return, an object built inline) keeps it as a key like any other."""
    keys = set()
    for key, value in zip(node.keys, node.values):
        if key is None:
            name = _builder_call(value)
            if name is None and isinstance(value, ast.Name) and tree is not None:
                name = _bound_builder(_scope_of(parents, node, tree), value.id)
            if name is not None and (rel, name) in reading.builders:
                keys |= _builder_keys(rel, tree, parents, name, f"{rel}:{value.lineno}", reading)
                continue
            if isinstance(value, ast.Name) and (rel, f"**{value.id}") in reading.proven_spreads:
                # A spread the guard's anchor proves, read through the builder it names.
                pair = (rel, f"**{value.id}")
                reading.excused.add(pair)
                keys |= _proven_keys(pair, f"{rel}:{value.lineno}", reading)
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
    if frame:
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


def _args(not_producers, files, builders, proven_spreads=None) -> tuple:
    return (frozenset(not_producers), None if files is None else frozenset(files),
            frozenset(builders), frozenset((proven_spreads or {}).items()))


def producer_callees(kind: str, not_producers=frozenset(), files=None,
                     builders=frozenset(), proven_spreads=None) -> frozenset:
    """The `(file, callee)` of every rule-(b) site of `kind` (a call that names the kind with a
    dict literal right after it), from the same scan as ``frame_producers``: the callables a
    payload reaches the port through, for a guard that pins them. The callee is the call's
    whole function expression as written (`publish`, `agent_events.publish`, `_push`), not
    only its last name, so `other.publish(...)` is not mistaken for the port."""
    return _scan(kind, *_args(not_producers, files, builders, proven_spreads))[2]


def frame_producers(kind: str, not_producers=frozenset(), files=None, builders=frozenset(),
                    proven_spreads=None):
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
    lease manager's verdict in the web server's direct reply). A spread of a plain name in
    `proven_spreads`, `{(file, "**<name>"): (builder file, def)}`, is excused the same way and
    read through the builder the anchor proves: the dict-literal returns of that module-level
    def (`_module_def`'s rules) count as the site's own keys, their values at the builder's
    file and line (tests/test_frame_payload_fields.py, the Veyllo App room's view).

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
    return _scan(kind, *_args(not_producers, files, builders, proven_spreads))[:2]


def frame_producer_values(kind: str, not_producers=frozenset(), files=None,
                          builders=frozenset(), proven_spreads=None) -> tuple:
    """The value of every key the scan of `kind` read (``frame_producers``' sites, the keys
    stored into them later and the builders their spreads follow), as `(where, file, key, value
    node)`: what a guard of the declared value types reads a producer's expression from."""
    return _scan(kind, *_args(not_producers, files, builders, proven_spreads))[4]


def followed_builders(kind: str, not_producers=frozenset(), files=None,
                      builders=frozenset(), proven_spreads=None) -> frozenset:
    """The `(file, name)` of every pinned builder the scan of `kind` followed into, for a guard
    that keeps its list of builders free of stale entries."""
    return _scan(kind, *_args(not_producers, files, builders, proven_spreads))[3]


def nested_sources(kind: str, field: str, not_producers=frozenset(),
                   builders=frozenset(), empty_list: bool = False,
                   proven_spreads=None) -> frozenset:
    """The `(where, (file, callee))` of every value of `field` the scan of `kind` met, in the
    site literals, their stored keys and the builders they spread: the plain name whose call
    makes that value. With `empty_list` (a field that holds a list, `<shape>[]`), an empty list
    display `[]` is a source too, with the callee None: it holds no object at all. A value that
    is no call of a plain name raises with its file and line, because the shape of what it
    makes cannot be read."""
    values = _scan(kind, *_args(not_producers, None, builders, proven_spreads))[4]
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
            own = _literal_keys(ret.value, at, reading, rel, frame=False)
            keys |= own
            literal_keys.append(frozenset(own))
        elif ret.value is None or (isinstance(ret.value, ast.Constant) and ret.value.value is None):
            returns_none = True
        elif isinstance(ret.value, ast.Name) and _bound_literal(func, ret.value.id) is not None:
            own = _literal_keys(_bound_literal(func, ret.value.id), at, reading, rel,
                                frame=False)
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
def _scan(kind: str, not_producers: frozenset, files, builders: frozenset,
          proven_spreads: frozenset = frozenset()) -> tuple:
    """``frame_producers``, ``producer_callees``, ``followed_builders`` and the values of
    ``nested_sources``, once per argument set, as `(sites, excused, callees, followed,
    values)`: the trees are parsed once, so the answer cannot change within a run. A scan that
    raises is not cached and raises again."""
    sites, excused, callees, seen = [], set(), set(), set()
    reading = _Reading(builders, not_producers, dict(proven_spreads))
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


# ── the room shapes: objects built inline where they are built ──────────────

def _constant_slice(node: ast.AST) -> bool:
    """`x[:N]`, `x[a:b]` with constant bounds: a slice keeps the elements as they are."""
    return (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice)
            and all(part is None or isinstance(part, ast.Constant)
                    for part in (node.slice.lower, node.slice.upper, node.slice.step)))


def _accumulator(scope: ast.AST, name: str, values: tuple, rel: str, problems: list):
    """The elements put into the local list `name` of `scope`, or None when `name` is no
    accumulator: bound once to `[]` (`x = []`, `x: list = []`), and every other occurrence a
    load that is the receiver of `.append(<one element>)` or `.sort(...)`, or one of `values`
    (the places the list is handed on as the value). Anything else on the name is a problem
    with its file and line: a second binding, `.extend`, `+=`, a pass to a call, a store into
    it."""
    bound, elements, wrong = [], [], []
    parents = {child: parent for parent in ast.walk(scope)
               for child in ast.iter_child_nodes(parent)}
    allowed = {id(node) for node in values}
    for node in ast.walk(scope):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if (len(targets) == 1 and isinstance(targets[0], ast.Name) and targets[0].id == name
                    and isinstance(node.value, ast.List) and not node.value.elts):
                bound.append(targets[0])
        if not (isinstance(node, ast.Name) and node.id == name):
            continue
        if any(node is target for target in bound):
            continue
        parent = parents.get(node)
        if not isinstance(node.ctx, ast.Load):
            wrong.append(f"line {node.lineno}: {name} bound again")
        elif id(node) in allowed:
            continue
        elif (isinstance(parent, ast.Attribute) and parent.attr in ("append", "sort")
              and isinstance(parents.get(parent), ast.Call)
              and parents.get(parent).func is parent):
            call = parents.get(parent)
            if parent.attr == "append":
                if len(call.args) == 1 and not call.keywords:
                    elements.append(call.args[0])
                else:
                    wrong.append(f"line {node.lineno}: {ast.unparse(call)}")
        else:
            wrong.append(f"line {node.lineno}: {ast.unparse(parent) if parent else name}")
    if len(bound) != 1:
        return None
    if wrong:
        problems.append(f"{rel}: {name} is the list a room object is put into, and the scan "
                        f"reads only `{name} = []`, `{name}.append(<object>)`, `{name}.sort(...)` "
                        f"and the list handed on as the value; {'; '.join(wrong)}. Build the list "
                        "in that form")
    return elements


class _Walk:
    """What the walk from the frames down to their inline objects collects: per nesting
    `(owner, field)`, where the frame type or the shape holds the field, its records
    `(where, form, detail)`. A form is `literal` (an object built inline, detail its keys),
    `call` (a builder's or a list builder's call, detail `(file, name)`), `empty` (an empty list,
    detail `(file, None)`) or `proven` (a list the guard's anchor proves, detail `(file,
    name)`)."""

    def __init__(self, inline, read_lists, proven_lists) -> None:
        self.inline = frozenset(inline)
        self.read_lists = dict(read_lists)
        self.proven_lists = dict(proven_lists)
        self.records: dict = {}
        self.problems: list = []
        self.reading: list = []

    def add(self, owner, field, where, form, detail) -> None:
        self.records.setdefault((owner, field), set()).add((where, form, detail))


def _walk_value(walk: _Walk, owner: str, field: str, ref: str, value: ast.AST, rel: str,
                tree: ast.AST, parents: dict) -> None:
    """Classify one value of a nested field (module docstring of the guard, forms V1 to V7)."""
    from vaf.harness.ws_protocol import SHAPE_NESTED

    shape, is_list = ref.removesuffix("[]"), ref.endswith("[]")
    where = f"{rel}:{getattr(value, 'lineno', 0)}"
    if isinstance(value, ast.IfExp):
        for arm in (value.body, value.orelse):
            _walk_value(walk, owner, field, ref, arm, rel, tree, parents)
        return

    def _object(node: ast.AST) -> None:
        at = f"{rel}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Dict):
            reading = _Reading(frozenset())
            keys = _literal_keys(node, at, reading, rel, tree, parents, frame=False)
            walk.problems += reading.problems
            walk.add(owner, field, at, "literal", frozenset(keys))
            for inner, inner_ref in (SHAPE_NESTED.get(shape) or {}).items():
                for _where, _rel, key, inner_value in reading.values:
                    if key == inner:
                        _walk_value(walk, shape, inner, inner_ref, inner_value, rel, tree,
                                    parents)
        elif _builder_call(node) is not None and not isinstance(node, ast.Await):
            walk.add(owner, field, at, "call", (rel, _builder_call(node)))
        else:
            walk.problems.append(f"{at}: {owner}.{field} holds {ast.unparse(node)[:80]}, neither "
                                 f"a {shape} literal nor a call of its builder; build the object "
                                 "there as a literal, or call the builder of its shape")

    if not is_list:
        _object(value)
        return
    node = value.value if _constant_slice(value) else value
    if isinstance(node, ast.List):
        if not node.elts:
            walk.add(owner, field, where, "empty", (rel, None))
        for elt in node.elts:
            _object(elt)
    elif isinstance(node, ast.ListComp):
        _object(node.elt)
    elif isinstance(node, ast.Name) and (rel, node.id) in walk.proven_lists:
        walk.add(owner, field, where, "proven", (rel, node.id))
        func_name, index = walk.proven_lists[(rel, node.id)]
        func = _module_def(tree, rel, func_name, where, walk.problems)
        if func is None:
            return
        for ret in _own_returns(func):
            if not (isinstance(ret.value, ast.Tuple) and len(ret.value.elts) > index
                    and isinstance(ret.value.elts[index], ast.Name)):
                walk.problems.append(f"{rel}:{ret.lineno}: {func_name} returns "
                                     f"{ast.unparse(ret.value)[:80]}; the anchor reads element "
                                     f"{index} of a tuple of names")
                continue
            elt = ret.value.elts[index]
            elements = _accumulator(func, elt.id, (elt,), rel, walk.problems)
            if elements is None:
                walk.problems.append(f"{rel}:{ret.lineno}: {func_name} returns {elt.id}, no "
                                     "list bound once to [] in it")
                continue
            for element in elements:
                _object(element)
    elif isinstance(node, ast.Name):
        scope = _scope_of(parents, node, tree)
        elements = _accumulator(scope, node.id, (node,), rel, walk.problems)
        if elements is None:
            walk.problems.append(f"{where}: {owner}.{field} is the name {node.id}, which is no "
                                 "list bound once to [] in its function; build the list there")
            return
        for element in elements:
            _object(element)
    elif _builder_call(node) is not None and not isinstance(node, ast.Await):
        name = _builder_call(node)
        walk.add(owner, field, where, "call", (rel, name))
        if walk.read_lists.get(shape) == (rel, name) and (rel, name) not in walk.reading:
            func = _module_def(tree, rel, name, where, walk.problems)
            if func is None:
                return
            walk.reading.append((rel, name))
            for ret in _own_returns(func):
                if ret.value is None:
                    walk.problems.append(f"{rel}:{ret.lineno}: {name} returns nothing")
                    continue
                _walk_list_return(walk, owner, field, ref, ret, func, rel, tree, parents)
            walk.reading.pop()
    else:
        walk.problems.append(f"{where}: {owner}.{field} is {ast.unparse(value)[:80]}, which the "
                             f"scan cannot read as a list of {shape}: write a list display or a "
                             "comprehension of literals, a list bound once to [] and appended "
                             "to, or a call of the shape's list builder")


def _walk_list_return(walk: _Walk, owner, field, ref, ret, func, rel, tree, parents) -> None:
    """A return of a list builder the guard reads, classified like a value at the call: its
    accumulator is looked up in the builder itself."""
    value = ret.value
    node = value.value if _constant_slice(value) else value
    if isinstance(node, ast.Name) and (rel, node.id) not in walk.proven_lists:
        elements = _accumulator(func, node.id, (node,), rel, walk.problems)
        if elements is None:
            walk.problems.append(f"{rel}:{ret.lineno}: {func.name} returns {node.id}, no list "
                                 "bound once to [] in it")
            return
        shape = ref.removesuffix("[]")
        for element in elements:
            fake = ast.List(elts=[element], ctx=ast.Load())
            ast.copy_location(fake, element)
            _walk_value(walk, owner, field, f"{shape}[]", fake, rel, tree, parents)
        return
    _walk_value(walk, owner, field, ref, value, rel, tree, parents)


@functools.lru_cache(maxsize=None)
def _shape_walk(not_producers: frozenset, builders: frozenset, proven_spreads: frozenset,
                inline: frozenset, read_lists: frozenset, proven_lists: frozenset) -> tuple:
    from vaf.harness.ws_protocol import PAYLOAD_NESTED

    walk = _Walk(inline, dict(read_lists), dict(proven_lists))
    for kind, nested in sorted(PAYLOAD_NESTED.items()):
        wanted = {field: ref for field, ref in nested.items()
                  if ref.removesuffix("[]") in walk.inline}
        if not wanted:
            continue
        values = _scan(kind, not_producers, None, builders, proven_spreads)[4]
        for _where, rel, key, value in values:
            if key in wanted:
                tree, parents = _tree_of(rel)
                _walk_value(walk, kind, key, wanted[key], value, rel, tree, parents)
    assert not walk.problems, "\n".join(walk.problems)
    return tuple(sorted((owner, field, frozenset(records))
                        for (owner, field), records in walk.records.items()))


def shape_values(owner: str, field: str, not_producers=frozenset(), builders=frozenset(),
                 proven_spreads=None, inline=frozenset(), read_lists=None,
                 proven_lists=None) -> frozenset:
    """The `(where, form, detail)` of every value of the nested field `field` of `owner` (a
    frame type or a shape) that the walk from the frames down met, for the shapes in `inline`.
    The walk starts at the values ``frame_producers`` reads for each nested field of a frame
    (`PAYLOAD_NESTED`) whose shape is inline, and reads a value in one of these forms:

    - a call of a plain name (`builder(...)`, the shape's builder for one object, its list
      builder for a list): form `call`; the list builders in `read_lists` (shape -> `(file,
      name)`) have their own returns read by the forms below, the others are the guard's to pin;
    - `[]` for a list: form `empty`;
    - a dict literal, one object of the shape: form `literal`, with its keys (`type` kept), and
      its own nested fields (`SHAPE_NESTED`) read the same way;
    - a list comprehension of such literals or builder calls, a list display of them, either
      in a constant slice (`[...][:N]`);
    - `a if c else b`, both arms in one of these forms;
    - a local accumulator: a name bound once in its function to `[]`, read only by
      `.append(<object>)` and `.sort(...)` and handed on as the value (also in a slice);
    - a name `(file, name)` in `proven_lists`, mapped to `(def, index)`: the anchor proves the
      name is element `index` of the tuple the module-level def returns, each an accumulator
      of that def: form `proven`, and its elements read as above.

    Anything else raises with its file and line. Named boundary: an alias of an accumulator and
    a helper an inline literal is handed to are not followed, like a frame site's copy."""
    records = _shape_walk(frozenset(not_producers), frozenset(builders),
                          frozenset((proven_spreads or {}).items()), frozenset(inline),
                          frozenset((read_lists or {}).items()),
                          frozenset((proven_lists or {}).items()))
    return next((found for o, f, found in records if (o, f) == (owner, field)), frozenset())


def shape_literals(shape: str, not_producers=frozenset(), builders=frozenset(),
                   proven_spreads=None, inline=frozenset(), read_lists=None,
                   proven_lists=None) -> tuple:
    """`(where, keys)` of every object of `shape` the walk (``shape_values``) found built inline,
    from the frames down: in a site literal, inside another inline object, in a list builder it
    reads or a list the anchor proves."""
    from vaf.harness.ws_protocol import PAYLOAD_NESTED, SHAPE_NESTED

    records = _shape_walk(frozenset(not_producers), frozenset(builders),
                          frozenset((proven_spreads or {}).items()), frozenset(inline),
                          frozenset((read_lists or {}).items()),
                          frozenset((proven_lists or {}).items()))
    refs = {**{(kind, field): ref for kind, inner in PAYLOAD_NESTED.items()
               for field, ref in inner.items()},
            **{(owner, field): ref for owner, inner in SHAPE_NESTED.items()
               for field, ref in inner.items()}}
    return tuple(sorted((where, detail) for owner, field, found in records
                        if refs[(owner, field)].removesuffix("[]") == shape
                        for where, form, detail in found if form == "literal"))


def payload_violations(kind: str, payload: dict, seen: dict = None) -> list:
    """What a real payload of `kind` (a frame as sent) does beyond its declaration: each path
    whose keys leave the declared fields (the frame's without `type` and the routing stamps,
    a shape's), and each nested value of the wrong container (one object or null for
    `<shape>`, a list of objects for `<shape>[]`). With `seen`, the keys met per shape are
    added to it (shape -> set), for a draw that wants to know what it reached."""
    from vaf.harness.ws_protocol import (PAYLOAD_FIELDS, PAYLOAD_NESTED, PAYLOAD_SHAPES,
                                         SHAPE_NESTED)

    out = []

    def _walk(path: str, obj, fields, nested, shape=None) -> None:
        if not isinstance(obj, dict):
            out.append(f"{path}: {type(obj).__name__}, no object")
            return
        keys = set(obj) - ({"type"} | ROUTING_KEYS if shape is None else set())
        if shape is not None and seen is not None:
            seen.setdefault(shape, set()).update(obj)
        beyond = sorted(keys - set(fields))
        if beyond:
            out.append(f"{path}: {beyond} beyond {shape or kind}")
        for field, ref in (nested or {}).items():
            if field not in obj:
                continue
            child, is_list = ref.removesuffix("[]"), ref.endswith("[]")
            value = obj[field]
            if is_list:
                if not isinstance(value, list):
                    out.append(f"{path}.{field}: {type(value).__name__}, no list")
                    continue
                for index, item in enumerate(value):
                    _walk(f"{path}.{field}[{index}]", item, PAYLOAD_SHAPES[child],
                          SHAPE_NESTED.get(child), child)
            elif value is not None:
                _walk(f"{path}.{field}", value, PAYLOAD_SHAPES[child], SHAPE_NESTED.get(child),
                      child)

    _walk(kind, payload, PAYLOAD_FIELDS[kind], PAYLOAD_NESTED.get(kind))
    return out


# The object nestings a page stores whole into a declared state (`DeclaredShape`): the page
# reads none of their keys in the branch, so the every-nested-key read test skips them; the
# reads-only test still applies. Value: the page's type of the stored object.
PAGE_STORED = {
    ("room_transcript", "room"): "RoomView",
    ("room_invitation", "invitation"): "RoomInvitationBrief",
}


def _name_reads(path: Path, func: str, name: str) -> set:
    """The keys the one function or method `func` of `path` reads of its local name `name`:
    `<name>.get("k")` and `<name>["k"]`. Anchored on the function's name, not on a line; a
    computed key raises with its line."""
    rel = path.relative_to(ROOT).as_posix()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [node for node in ast.walk(tree)
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func]
    assert len(found) == 1, f"anchor lost: {rel} {func}"
    reads = set()
    for node in ast.walk(found[0]):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == name and node.args
                and isinstance(node.args[0], ast.Constant)):
            reads.add(node.args[0].value)
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
              and node.value.id == name):
            assert isinstance(node.slice, ast.Constant), (
                f"{rel} {func} reads a computed key of {name} at line {node.lineno}")
            reads.add(node.slice.value)
    return reads
