# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The frames web/app/page.tsx rebuilds field by field, as the field guards read them.

Two halves of one contract written in two languages: a producer under vaf/ builds a frame's
payload, and page.tsx copies it key by key from `data` (typed `any`), so a key one side adds and
the other does not carry is no error anywhere. The guards that pin both halves to the declared
payload fields (tests/test_live_view_wire_types.py for the live views,
tests/test_frame_payload_fields.py for the other frames) share this module:

- the page scanner: the one `data.type === '<kind>'` branch of a type and the `data.<field>`
  reads in its code (comments and string text are no reads);
- the producer scan, ``frame_producers``: every site under vaf/ that builds a frame of a type,
  with the keys it builds, or the site's file and line when its keys cannot be read.
"""
import ast
import functools
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "app" / "page.tsx"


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

def _page_branch(src: str, kind: str) -> str:
    """The text of page.tsx's `data.type === '<kind>'` branch, up to the next one."""
    head = f"data.type === '{kind}'"
    count = src.count(head)
    if count != 1:
        raise AssertionError(f"page.tsx has {count} `{head}` branches, expected exactly one")
    start = src.index(head) + len(head)
    end = src.find("data.type ===", start)
    return src[start:end if end != -1 else len(src)]


# An index into the frame that a string literal follows: `data[` or `data?.[`.
_INDEX_OPEN = re.compile(r"(?<![\w$.])data\s*(?:\?\.)?\[\s*$")
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")


def _code_text(src: str) -> str:
    """The code of TypeScript text, without what only looks like a read: `//` and `/* */`
    comments are dropped, and so is the text of every string and template literal, so a field
    named in a comment, a log line or a label is no read. Kept: the expressions inside a
    template's `${...}`, which are code, and a string that is the identifier index of
    `data['x']`, which is a read. Named boundary: a regular expression literal that holds a
    quote, `//` or `/*` is not recognised; the branches scanned here hold none.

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
                keep = bool(_INDEX_OPEN.search("".join(out[-40:]))) and _IDENTIFIER.fullmatch(body)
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
_READ = re.compile(r"(?<![\w$.])data\s*(?:\?\.\s*|\.\s*)([A-Za-z_$][\w$]*)"
                   r"|(?<![\w$.])data\s*(?:\?\.)?\[\s*(['\"`])([A-Za-z_$][\w$]*)\2\s*\]")
# A read whose field cannot be named: a computed index, a spread, a destructuring, and an alias
# of the frame (`const d = data`, `d = data`), whose reads `d.x` the scan would not follow. The
# alias's lookahead holds its own whitespace, so `data === x`, `data ? a : b` and `data\n.x`
# after an `=` are no alias (a greedy space before the lookahead would backtrack past it).
_UNREADABLE = re.compile(r"(?<![\w$.])data\s*(?:\?\.)?\[(?!\s*['\"`][A-Za-z_$][\w$]*['\"`]\s*\])"
                         r"|\.\.\.\s*data\b|\}\s*=\s*data\b"
                         r"|(?<![\w$.])(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*(?::[^=;]+)?=\s*data"
                         r"(?!\s*[\w$.?\[!=])"
                         r"|(?<![\w$.=!<>])[A-Za-z_$][\w$]*\s*=\s*data(?!\s*[\w$.?\[!=])")


def _reads_of(text: str) -> set:
    return {match.group(1) or match.group(3) for match in _READ.finditer(_code_text(text))}


def _unreadable_of(text: str) -> list:
    return [match.group(0) for match in _UNREADABLE.finditer(_code_text(text))]


# The routing stamps of the web interface and the server: no declared set holds one
# (tests/test_frame_payload_fields.py), and a server's own frame that stamps one itself
# (`workflow_run_state`) is checked without it.
ROUTING_KEYS = frozenset({"sessionId", "roomId"})
# What a page branch may read beside the declared fields: the routing stamps and the page's
# own marker for a replayed frame.
PAGE_EXTRAS = ROUTING_KEYS | {"replay"}


def page_reads(kind: str) -> set:
    """The fields page.tsx's `<kind>` branch reads. An alias of the frame (`const d = data`) is
    refused as unreadable (``page_unreadable``). Named boundary: `(data as any).x`, `data!.x`,
    an alias through a cast or a non-null assertion (`const d = data as any`, `const d =
    data!`), an alias ended by a line break instead of a semicolon (`const d = data` with
    `d.x` on the next line: the alias check takes the next line's first character for part of
    the expression) and an alias with a fallback (`const d = data ?? {}`): none of these is
    refused, and their reads are not seen. Measured on web/app/page.tsx: of its 1573 `const`,
    `let` and `var` lines, 1248 end in a semicolon and the other 325 continue the expression on
    the next line (an open bracket or operator at the end, or an operator at the start of the
    next line), none is ended by a line break, and no `= data` ends a line or meets a `??`.
    `Object.keys(data)` and a helper the frame is handed to (`pick(data)`, `(d => d.x)(data)`)
    are not seen either. All of them can only ADD a read: the reads-only check misses it, and
    the forward check fails safe (a declared field read only that way counts as dropped)."""
    return _reads_of(_page_branch(PAGE.read_text(encoding="utf-8"), kind))


def page_unreadable(kind: str) -> list:
    """The reads of the `<kind>` branch whose field cannot be named."""
    return _unreadable_of(_page_branch(PAGE.read_text(encoding="utf-8"), kind))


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


def _literal_keys(node: ast.Dict, where: str, problems: list) -> set:
    keys = set()
    for key in node.keys:
        if key is None:
            problems.append(f"{where}: a ** spread in the payload; its keys cannot be read. "
                            "Write each key into the literal")
        elif not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            problems.append(f"{where}: a payload key that is not a string literal "
                            f"({ast.unparse(key)}); write the key as a string literal")
        else:
            keys.add(key.value)
    keys.discard("type")
    return keys


def _stored_keys(scope: ast.AST, name: str, where: str, problems: list) -> set:
    """The keys stored later into the payload bound to `name` in `scope`: `name["k"] = ...`.
    A computed key, `name |= ...` and an in-place change that hides its key (`.update`,
    `.setdefault`) are problems."""
    keys = set()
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


def producer_callees(kind: str, not_producers=frozenset(), files=None) -> frozenset:
    """The `(file, callee)` of every rule-(b) site of `kind` (a call that names the kind with a
    dict literal right after it), from the same scan as ``frame_producers``: the callables a
    payload reaches the port through, for a guard that pins them. The callee is the call's
    whole function expression as written (`publish`, `agent_events.publish`, `_push`), not
    only its last name, so `other.publish(...)` is not mistaken for the port."""
    return _scan(kind, frozenset(not_producers),
                 None if files is None else frozenset(files))[2]


def frame_producers(kind: str, not_producers=frozenset(), files=None):
    """Every site under vaf/ (or only `files`, paths relative to the repo) that builds a frame
    of `kind`, as `(sites, excused)`: `sites` is a list of `("<file>:<line>", keys)`, `excused`
    the `(file, callee)` pairs of `not_producers` that were met. A site whose keys cannot be
    read is never returned: it raises (below).

    A site is (a) a dict literal holding `"type": "<kind>"`, its keys minus `type`; (b) a call
    with `"<kind>"` as a positional argument and a dict literal right after it (`publish`,
    `announce_to_account`); and for a literal bound to a plain name (`event = {...}`), (c) every
    `<name>["<key>"] = ...` in the same function is one of its keys too.

    Raises AssertionError, naming the file and line, when a key cannot be read: a key that is
    no string literal, a `**` spread, a computed stored key, `.update`/`.setdefault` or `|=`
    on the name, a literal bound to something that is no plain name, and a call that names
    the kind with no dict literal after it, unless `(file, callee)` is in `not_producers`, and
    a frame built as `dict(type="<kind>", ...)`. Named boundary: a copy (`payload =
    dict(event)`) and a helper the payload is handed to are not followed, so such a site is
    found only by the literal it copies; and a type held in a name (`{"type": _KIND}`, `kind =
    "<kind>"; publish(None, kind, payload)`) is not recognised as the kind at all."""
    return _scan(kind, frozenset(not_producers),
                 None if files is None else frozenset(files))[:2]


@functools.lru_cache(maxsize=None)
def _scan(kind: str, not_producers: frozenset, files) -> tuple:
    """``frame_producers`` and ``producer_callees``, once per argument set, as `(sites,
    excused, callees)`: the trees are parsed once, so the answer cannot change within a run. A
    scan that raises is not cached and raises again."""
    sites, excused, callees, problems, seen = [], set(), set(), [], set()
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
                        sites.append((where, _literal_keys(after, where, problems)))
                        callees.add((rel, ast.unparse(node.func)))
                    elif (rel, _callee(node)) in not_producers:
                        excused.add((rel, _callee(node)))
                    else:
                        problems.append(
                            f"{where}: {_callee(node)}(...) names {kind} with no dict literal "
                            f"after it ({ast.unparse(node)[:120]}); build the payload as a "
                            "literal at the call, or, when the call builds no payload, name it "
                            "with its reason in the not_producers the guard passes (today "
                            "_NOT_PRODUCERS in tests/test_frame_payload_fields.py; the browser "
                            "views' anchor in tests/test_live_view_wire_types.py passes none)")
            elif isinstance(node, ast.Dict) and _names_kind(node, kind) and id(node) not in seen:
                seen.add(id(node))
                where = f"{rel}:{node.lineno}"
                keys = _literal_keys(node, where, problems)
                parent = parents.get(node)
                if isinstance(parent, (ast.Assign, ast.AnnAssign)) and parent.value is node:
                    targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
                    if len(targets) == 1 and isinstance(targets[0], ast.Name):
                        keys |= _stored_keys(_scope_of(parents, node, tree), targets[0].id,
                                             where, problems)
                    else:
                        problems.append(f"{where}: the payload is bound to "
                                        f"{', '.join(ast.unparse(t) for t in targets)}, which "
                                        "the scan does not follow; bind it to a plain name")
                sites.append((where, keys))
    assert not problems, "\n".join(problems)
    return (tuple((where, frozenset(keys)) for where, keys in sites), frozenset(excused),
            frozenset(callees))
