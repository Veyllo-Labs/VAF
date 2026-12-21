# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every literal catalogue key the web code looks up exists in web/messages/en.json.

The web UI binds a translator with ``const t = useTranslations('ns')`` (or
``await getTranslations('ns')``) and calls ``t('key')``, ``t.rich``, ``t.markup``, ``t.raw``
or ``t.has``. There is no typed-messages augmentation for next-intl in web/, so for tsc every
key is a plain ``string`` and a wrong one builds; at run time next-intl renders the raw path
(``notifications.cancel``) in every language. tests/test_i18n_catalog_parity.py holds the six
other catalogues equal to en.json, so checking a key against en.json alone covers all seven.

The scanner reads each file once through ``tests/_web_source.blank_js_literals`` (comments and
literal contents blanked, offsets kept): bindings and calls are found in the blanked text, so a
call inside a comment, a string or template text never counts, and the key is read from the raw
text at the same offset. A binding's scope runs from the binding to the ``}`` that closes its
enclosing block (brace depth in the blanked text); a call is attributed to the innermost binding
of its name whose scope contains it. Scope ends, template ends and the attribution are each one
linear pass. Checks:

- a literal key (string or no-substitution template that is the whole first argument) with no
  method, ``.rich`` or ``.markup`` must name a string; with ``.raw`` it must name anything;
- a template key with a non-empty static head (``phase.${x}``) must be the head of at least one
  string; ``.has`` is never checked, it is the run-time existence test;
- a literal key with a backslash fails (no key needs one), and so does every
  ``useTranslations`` or ``getTranslations`` in code that is not a recognized binding
  (``const name = useTranslations('ns');``), a ``typeof`` operand or a name in an import: a
  renamed import, an alias, a cast, a destructured or reassigned translator, a non-literal
  namespace. A bound translator assigned to another name (``const translate = tCommon;``,
  exactly which forms in (a)) fails too. A shape the scanner cannot follow is noticed
  instead of skipped (155 bindings in 71 files today, no renamed import, no alias).

With node and web/node_modules/typescript installed, the TypeScript checker resolves every
call's identifier to its declaration over every web script and over the seeded random programs,
and its records must equal the scanner's (skipped otherwise). ``VAF_FUZZ_DRAWS`` (default 300)
and ``VAF_FUZZ_SEED`` (default 723) size a larger run outside the suite.

Named boundaries, measured on the tree by the oracle (it turns red the day one of them changes
what the scanner reads); ``_BOUNDARY_SHAPES`` holds one shape each of (c) and (d):

(a) A translator handed on as an argument, a prop or an object property and received as a
    parameter or a destructured prop is not checked: no binding in its scope names a namespace.
    55 calls in 4 files today (web/app/page.tsx 48 through ``t={tMain}``,
    outbox/HeldSendCard.tsx 4, lib/toolBundles.ts 1, lib/wsRefusal.ts 2). An alias is refused
    when a plain ``=`` assigns a bound translator and the statement ends there, in the block of
    its binding (``const translate = tCommon;``, ``obj.translate = t;``). Whether the statement
    ends is read from the next line's first character, so two shapes are read wrongly: a next
    line that starts with ``++`` or ``--`` counts as a continuation (``const translate = t``
    followed by ``++n;`` is not refused), and a braceless arrow body is not a block, so a
    parameter it shadows is read as the translator (``const copy = (t) => obj.value = t`` is
    refused). Not checked: a compound assignment (``??=``, ``||=``), a comma declaration unless
    the translator is its last declarator (``const a = 1, b = t;`` is refused,
    ``const a = t, b = 1;`` is not), a conditional, ``.bind``, an alias in a nested block or in
    a function with a braced body. No alias in the tree today.
(b) Dynamic keys are not checked: 46 calls today (conditionals with literal branches, variables,
    helper returns, templates that start with ``${``); 42 templates get only the head check;
    the 10 ``.has`` calls are never checked. 3645 calls have a literal key.
(c) A parameter or inner name that shadows a bound translator inside its scope is read as the
    binding, a call that textually precedes its binding is not checked, and ``var`` is read as
    block-scoped. Zero of each today.
(d) ``blank_js_literals``' own boundary (a): a quote or a ``//`` in JSX text can blank a call or
    a brace on that line. Not in any file with a binding today.
"""
import bisect
import json
import os
import random
import re
import shutil
import subprocess
from collections import Counter
from functools import lru_cache
from typing import NamedTuple

import pytest
from _web_source import REPO, WEB, blank_js_literals, web_scripts

_TS = WEB / "node_modules" / "typescript"
_EN = WEB / "messages" / "en.json"
_DRAWS = int(os.environ.get("VAF_FUZZ_DRAWS", "300"))
_SEED = int(os.environ.get("VAF_FUZZ_SEED", "723"))
_FLOOR = 3000

# Every hook name in code. Each one must be a recognized binding below, a `typeof` operand or
# a name in an import or re-export clause; anything else (an alias, a cast, a destructured or
# reassigned translator, a non-literal namespace) is a shape the scanner cannot follow.
_HOOK = re.compile(r"(?<![\w$])(?:useTranslations|getTranslations)(?![\w$])")
_TYPEOF = re.compile(r"(?<![\w$.])typeof\s+$")
_IMPORT_CLAUSE = re.compile(r"(?<![\w$.])(?:import|export)\b[^;'\"`()=]*?\bfrom\s*['\"]")
# A hook imported or re-exported under another name: its local name is not followed.
_RENAMED = re.compile(r"\s+as\b")
# A bound translator handed to another name by a plain `=` that ends its statement
# (`const translate = tCommon;`, `obj.translate = t`, `x = t as T;`): the new name is not
# followed, so it is refused like a reassigned hook. A line break ends the statement only when
# the next line does not continue the expression (`t\n('k')`, `t\n.rich(`, `t\n ? a : b`); `\s`
# is in the refused set so that `\s*` cannot stop short of the next line's first character.
_ALIAS = re.compile(
    r"(?<![=!<>+\-*/%&|^?])=(?![=>])\s*([A-Za-z_$][\w$]*)(?![\w$])[ \t]*(?:as\b[^;\n\r]*)?"
    r"(?=;|\Z|[\n\r]\s*(?:\Z|(?![-\s(.?\[+*/%&|^<>=,`]|!=|(?:as|in|instanceof|satisfies)\b)))")
_BINDING = re.compile(
    r"(?<![\w$.])(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:await\s+)?"
    r"((?:use|get)Translations)\s*\(\s*(?:(['\"])([^'\"\n\r]*)\3\s*)?\)(?=[ \t]*(?:;|[\n\r]|$))")
# A call of a name: `t(`, `t?.(`, `t.rich(`, `t?.rich(`, `t.rich?.(`. Not after `$` or a word
# character (`xt(`, `$t(` are other names); a member name (`obj.t(`, `obj. t(`, `obj?.t(`) is
# told apart by `_is_member`.
_CALL = re.compile(
    r"(?<![\w$])([A-Za-z_$][\w$]*)(?![\w$])\s*"
    r"(?:\??\.\s*(rich|markup|raw|has)(?![\w$])\s*)?(?:\?\.)?\s*\(")
_STRUCTURE = re.compile(r"\$\{|[{}`]")
_SPACE = re.compile(r"\s*")
_QUOTED = re.compile(r"(['\"])[^'\"\n\r]*\1")
_LINE_END = re.compile("[\n\r\u2028\u2029]")


class _Use(NamedTuple):
    line: int
    ns: str
    method: str  # "" for a plain call
    cls: str  # "literal", "template" or "dynamic"
    value: str | None  # the raw key, the template's static head, or None


class _Scan(NamedTuple):
    uses: list[_Use]
    unrecognized: list[int]  # lines of hook names that are not a recognized binding
    aliases: list[int]  # lines where a bound translator is assigned to another name


def _is_member(blanked: str, pos: int) -> bool:
    """Whether the name at `pos` follows a member dot (`obj.t`, `obj. t`, `obj?.t`, with
    whitespace or a blanked comment between); a spread (`...t`) is not one. The walk back
    covers only the whitespace right before this name, so all calls together stay linear."""
    k = pos - 1
    while k >= 0 and blanked[k].isspace():
        k -= 1
    return k >= 0 and blanked[k] == "." and blanked[max(0, k - 2):k] != ".."


def _structure(blanked: str, points: list[int]) -> tuple[list[int], list[int], dict[int, int]]:
    """One pass over the blanked text: for each point (positions in ascending order) the end of
    its enclosing block (the `}` that closes it, or the end of the text) and that block's
    opening brace (-1 at the top level), and the closing backtick of every template literal by
    its opening one. In blanked text the only structure left is `{`, `}`, the backticks and
    `${`: string, template-text, regex and comment contents are spaces."""
    ends = [len(blanked)] * len(points)
    openers = [-1] * len(points)
    template_end: dict[int, int] = {}
    # (kind, open position, points waiting for this block to close)
    stack: list[tuple[str, int, list[int]]] = [("code", -1, [])]
    nxt = 0
    for m in _STRUCTURE.finditer(blanked):
        at, tok = m.start(), m.group()
        while nxt < len(points) and points[nxt] < at:
            stack[-1][2].append(nxt)
            openers[nxt] = stack[-1][1]
            nxt += 1
        kind, opened, waiting = stack[-1]
        if kind == "template":
            if tok == "`":
                stack.pop()
                template_end[opened] = at
            elif tok == "${":
                stack.append(("code", at, []))
            continue
        if tok == "`":
            stack.append(("template", at, []))
        elif tok == "}":
            if len(stack) > 1:
                stack.pop()
                for b in waiting:
                    ends[b] = at
        else:
            stack.append(("code", at, []))
    while nxt < len(points):
        openers[nxt] = stack[-1][1]
        nxt += 1
    return ends, openers, template_end


def _argument(raw: str, blanked: str, at: int, template_end: dict[int, int]) -> tuple[str, str | None]:
    """The class of the first argument starting at `at` (right after the call's `(`)."""
    p = _SPACE.match(blanked, at).end()
    c = blanked[p:p + 1]
    if c in ("'", '"'):
        m = _QUOTED.match(blanked, p)
        if not m:
            return "dynamic", None
        close, cls, value = m.end() - 1, "literal", raw[p + 1:m.end() - 1]
    elif c == "`":
        close = template_end.get(p)
        if close is None:
            return "dynamic", None
        dollar = blanked.find("$", p + 1, close)
        if dollar < 0:
            cls, value = "literal", raw[p + 1:close]
        elif dollar > p + 1:
            cls, value = "template", raw[p + 1:dollar]
        else:
            return "dynamic", None
    else:
        return "dynamic", None
    after = _SPACE.match(blanked, close + 1).end()
    if blanked[after:after + 1] in (",", ")"):
        return cls, value
    return "dynamic", None


def _key_uses(text: str) -> _Scan:
    """Every call of a bound translator in `text` (LF line ends), in position order, and the
    lines of the hook names that are not a recognized binding."""
    if "useTranslations" not in text and "getTranslations" not in text:
        return _Scan([], [], [])
    blanked = blank_js_literals(text)
    line_starts = [m.end() for m in _LINE_END.finditer(text)]

    def line(pos: int) -> int:
        return bisect.bisect_right(line_starts, pos) + 1

    found = list(_BINDING.finditer(blanked))
    accepted = {m.start(2) for m in found}
    for m in _IMPORT_CLAUSE.finditer(blanked):
        accepted.update(h.start() for h in _HOOK.finditer(blanked, m.start(), m.end())
                        if not _RENAMED.match(blanked, h.end()))
    unrecognized = [line(m.start()) for m in _HOOK.finditer(blanked) if m.start() not in accepted
                    and not _TYPEOF.search(blanked, max(0, m.start() - 40), m.start())]
    names = [m.group(1) for m in found]
    spaces = [text[m.start(4):m.end(4)] if m.group(3) else "" for m in found]
    starts = [m.start() for m in found]
    bound = set(names)
    calls = [m for m in _CALL.finditer(blanked) if m.group(1) in bound and not _is_member(blanked, m.start())]
    aliased = [m for m in _ALIAS.finditer(blanked) if m.group(1) in bound]
    points = sorted(starts + [m.start(1) for m in aliased])
    point_ends, point_openers, template_end = _structure(blanked, points)
    at_point = {pos: k for k, pos in enumerate(points)}
    ends = [point_ends[at_point[s]] for s in starts]
    # The block each binding and each alias sits in: an alias is refused only in the block of
    # its binding, where no parameter, loop variable or inner declaration can shadow the name.
    block = [point_openers[at_point[s]] for s in starts]
    alias_block = [point_openers[at_point[m.start(1)]] for m in aliased]
    # One sweep in position order; per name a stack of the live bindings, innermost on top.
    events = sorted([(s, 0, i) for i, s in enumerate(starts)]
                    + [(m.start(), 1, i) for i, m in enumerate(calls)]
                    + [(m.start(1), 2, i) for i, m in enumerate(aliased)])
    live: dict[str, list[int]] = {}
    uses, aliases = [], []
    for pos, kind, i in events:
        name = names[i] if kind == 0 else (calls if kind == 1 else aliased)[i].group(1)
        stack = live.setdefault(name, [])
        while stack and ends[stack[-1]] <= pos:
            stack.pop()
        if kind == 0:
            stack.append(i)
        elif kind == 2:
            if stack and block[stack[-1]] == alias_block[i]:
                aliases.append(line(pos))
        elif stack:
            m = calls[i]
            cls, value = _argument(text, blanked, m.end(), template_end)
            uses.append(_Use(line(pos), spaces[stack[-1]], m.group(2) or "", cls, value))
    return _Scan(uses, unrecognized, aliases)


def _flatten(tree: dict, prefix: str = "") -> dict[str, object]:
    """Every path of the catalogue, objects included, to its value."""
    out: dict[str, object] = {}
    for key, value in tree.items():
        path = prefix + key
        out[path] = value
        if isinstance(value, dict):
            out.update(_flatten(value, path + "."))
    return out


@lru_cache(maxsize=1)
def _en() -> dict[str, object]:
    return _flatten(json.loads(_EN.read_bytes().decode("utf-8")))


_FIX = "; add it to all seven web/messages/*.json, or use the translator whose namespace has it"


def _problems(scan: _Scan, catalogue: dict[str, object]) -> list[tuple[int, str]]:
    """(line, message) for every defect the scan shows against `catalogue` (a `_flatten`)."""
    out = [(n, "a useTranslations or getTranslations the scanner cannot follow: import it under "
               "its own name and bind it as `const name = useTranslations('namespace');`")
           for n in scan.unrecognized]
    out += [(n, "a translator assigned to another name, which the scanner cannot follow: call "
                "the translator itself") for n in scan.aliases]
    for use in scan.uses:
        if use.cls == "dynamic" or use.method == "has":
            continue
        full = f"{use.ns}.{use.value}" if use.ns else use.value
        if use.cls == "literal":
            if "\\" in use.value:
                out.append((use.line, f"{full}: a key with a backslash"))
            elif use.method == "raw":
                if full not in catalogue:
                    out.append((use.line, f"{full}: no such key in web/messages/en.json{_FIX}"))
            elif full in catalogue and not isinstance(catalogue[full], str):
                out.append((use.line, f"{full}: not a string in web/messages/en.json: name one "
                                      "key inside it, or read it with .raw"))
            elif full not in catalogue:
                out.append((use.line, f"{full}: no such string in web/messages/en.json{_FIX}"))
        else:
            wanted = (lambda v: True) if use.method == "raw" else (lambda v: isinstance(v, str))
            if not any(path.startswith(full) and wanted(v) for path, v in catalogue.items()):
                out.append((use.line, f"{full}${{...}}: no key starts with this template head in "
                                      f"web/messages/en.json{_FIX}"))
    return out


@lru_cache(maxsize=1)
def _tree() -> dict[str, tuple[str, _Scan]]:
    """The scan of every web script, by its repo-relative posix path."""
    return {path.relative_to(REPO).as_posix(): (text, _key_uses(text)) for path, text in web_scripts()}


def test_every_literal_key_in_web_exists():
    """MUTATION, each red: `t('cancel')` back at NotificationsModal.tsx's Remove step;
    `tMain('toolNameUnknown')` in page.tsx misspelt; `t('ovCtDelistConfirm')` misspelt; the
    prefilter misspelt as `useTranslatoins` (the floor: nothing is scanned)."""
    catalogue = _en()
    bad, literal = [], 0
    for rel, (_, scan) in _tree().items():
        literal += sum(use.cls == "literal" for use in scan.uses)
        bad += [f"{rel}:{line} {msg}" for line, msg in _problems(scan, catalogue)]
    assert literal > _FLOOR, f"only {literal} literal key uses found: the scanner matches nothing"
    assert not bad, "\n".join(bad)


_CATALOGUE = _flatten({
    "main": {"title": "T", "phase": {"idle": "I", "busy": "B"}, "roomRole_owner": "O"},
    "common": {"cancel": "Cancel"},
    "rawOnly": {"list": ["a", "b"]},
})


def _component(body: str, ns: str = "main") -> str:
    return f"export function C() {{\n  const t = useTranslations('{ns}');\n{body}\n}}\n"


# (id, source, the line and the text of the failure)
_DEFECTS = [
    ("misspelt", _component("  return t('titel');"), 3, "main.titel: no such string"),
    ("misspelt rich", _component("  return t.rich('titel', { b: (c) => c });"), 3, "main.titel: no such"),
    ("misspelt markup", _component("  return t.markup('titel', {});"), 3, "main.titel: no such"),
    ("object key", _component("  return t('phase');"), 3, "main.phase: not a string"),
    ("template head", _component("  return t(`phaze.${x}`);"), 3, "main.phaze.${...}: no key starts"),
    ("backslash", _component("  return t('ti\\tle');"), 3, "main.ti\\tle: a key with a backslash"),
    ("backslash template", _component("  return t(`ti\\tle`);"), 3, "a key with a backslash"),
    ("raw missing", _component("  return t.raw('nope');"), 3, "main.nope: no such key"),
    ("alias", "import { useTranslations } from 'next-intl';\nconst tr = useTranslations;\nconst t = tr('main');\n",
     2, "cannot follow"),
    ("cast", "const a = 1;\nconst t = useTranslations('main') as T;\n", 2, "cannot follow"),
    ("reassigned", "let t;\nt = useTranslations('main');\n", 2, "cannot follow"),
    ("two in one", "const t = useTranslations('main'), u = 1;\n", 1, "cannot follow"),
    ("destructured", "const a = 1;\nconst { t } = { t: useTranslations('main') };\n", 2, "cannot follow"),
    ("namespace variable", "const t = useTranslations(ns);\nt('title');\n", 1, "cannot follow"),
    ("namespace template", "const t = useTranslations(`main`);\n", 1, "cannot follow"),
    ("server", "export async function P() {\n  const t = await getTranslations('common');\n"
               "  return t('cancl');\n}\n", 3, "common.cancl: no such"),
    ("root", "export function C() {\n  const t = useTranslations();\n  return t('main.titel');\n}\n",
     3, "main.titel: no such"),
    ("optional", _component("  return t?.('titel');"), 3, "main.titel: no such"),
    ("optional rich", _component("  return t.rich?.('titel', {});"), 3, "main.titel: no such"),
    ("optional member", _component("  return t?.rich('titel', {});"), 3, "main.titel: no such"),
    ("spread call", _component("  return [...t.raw('phase'), ...t('titel')];"), 3, "main.titel: no such"),
    ("member beside a call", _component("  obj. t('titel');\n  obj?.\n    t('titel');\n"
                                        "  obj /* c */ . /* d */ t('titel');\n  return t('tittle');"),
     7, "main.tittle: no such"),
    ("renamed import", "import { useTranslations as useT } from 'next-intl';\nconst t = useT('main');\n"
                       "t('titel');\n", 1, "import it under its own name"),
    ("renamed re-export", "export { getTranslations as getT } from 'next-intl/server';\n", 1, "cannot follow"),
    ("namespace import", "import * as intl from 'next-intl';\nconst t = intl.useTranslations('main');\n",
     2, "cannot follow"),
    ("translator alias", _component("  const translate = t;\n  return translate('titel');"), 3,
     "assigned to another name"),
    ("alias to a member", _component("  obj.translate = t;\n  return 1;"), 3, "assigned to another name"),
    ("alias at the end of the text", "const t = useTranslations('main');\nexport const x = t", 2,
     "assigned to another name"),
    ("alias before a new statement", _component("  const translate = t\n  return 1;"), 3, "assigned to another name"),
    ("translator alias cast", "const tc = useTranslations('common');\nlet x;\nx = tc as T;\n", 3,
     "assigned to another name"),
    ("any file shape", "const t = useTranslations('main');\nexport const x = [\n  t(\n    'titel',\n  ),\n];\n",
     3, "main.titel: no such"),
]


@pytest.mark.parametrize("src, line, expected", [(s, n, e) for _, s, n, e in _DEFECTS],
                         ids=[i for i, *_ in _DEFECTS])
def test_the_guard_names_each_defect(src, line, expected):
    """The one failure names the line and the full key path. MUTATION, each red: the object
    check dropped (object key); the template head check dropped; the backslash refusal
    dropped; the unrecognized-hook list dropped; `?.` dropped from the call pattern; the
    member test reverted to a `.` right before the name (member beside a call); a spread
    read as a member (spread call); renamed imports accepted; the alias list dropped; the
    fix hint dropped from a missing-key failure."""
    problems = _problems(_key_uses(src), _CATALOGUE)
    assert len(problems) == 1 and problems[0][0] == line and expected in problems[0][1], problems
    if "no such" in expected or "no key starts" in expected:
        assert "add it to all seven web/messages/*.json, or use the translator" in problems[0][1]


# (id, source, how many calls the scanner attributes)
_CLEAN = [
    ("in a comment", _component("  // t('titel')\n  /* t('titel') */\n  return t('title');"), 1),
    ("in a string", _component("  const s = \"t('titel')\";\n  return `t('titel')` + s;"), 0),
    ("in template text", _component("  return `see t('titel') ${t('title')}`;"), 1),
    ("in a regex", _component("  return /t\\('titel'\\)/.test(x);"), 0),
    ("has", _component("  return t.has('missing') && t?.has('nope') && t.has(`x${y}`);"), 3),
    ("raw object", _component("  return t.raw('phase');"), 1),
    ("raw list", _component("  return t.raw('list');", ns="rawOnly"), 1),
    ("template", _component("  return t(`phase.${p}`) + t(`roomRole_${r}`);"), 2),
    ("dynamic", _component("  return t(k) + t(c ? 'a' : 'b') + t('a' + x) + t(`${x}`) + t() + t(('a'));"), 6),
    ("after the block", "function A() {\n  const t = useTranslations('main');\n  t('title');\n}\n"
                        "t('titel');\n", 1),
    ("inner re-binding", "function A() {\n  const t = useTranslations('common');\n"
                         "  { const t = useTranslations('main'); t('title'); }\n  t('cancel');\n}\n", 2),
    ("sibling blocks", "{ const t = useTranslations('main'); t('title'); }\n"
                       "{ const t = useTranslations('common'); t('cancel'); }\n", 2),
    ("root binding", "function A() {\n  const t = useTranslations();\n  return t('main.phase.idle');\n}\n", 1),
    ("member and other names", _component("  return obj.t('titel') + xt('titel') + $t('titel');"), 0),
    ("member after whitespace", _component("  return obj. t('titel') + obj?.\n t('titel')"
                                           " + obj /* c */ . t('titel');"), 0),
    ("spread", _component("  return [...t.raw('phase'), ... t('title')];"), 2),
    ("handed on, not aliased", _component("  const v = t('title');\n  f(t);\n  return <A t={t} o={{ t }} />;"), 1),
    ("comparison, not an alias", _component("  if (x === t) return t == y;\n  const g = (a = t) => a;"), 0),
    ("operators, not an alias", _component("  const ok = a === t;\n  x !== t;\n  x += t;\n  y ||= t;\n"
                                           "  z ??= t;\n  w <= t;"), 0),
    ("call continued on the next line", _component("  const a = t\n('title');\n  const b = t\n  .rich('title');\n"
                                                   "  const c = t\n    ?.('title');"), 3),
    ("expression continued on the next line", _component("  const a = t\n ? 1 : 2;\n  const b = t\n + 1;\n"
                                                         "  const c = t\n  [k];\n  const d = t\n  , e = 1;"), 0),
    ("parameter shadows the translator", "const t = useTranslations('main');\n"
                                         "function copy(t: number) { const value = t; }\n"
                                         "for (const t of xs) { obj.v = t; }\n", 0),
    ("alias after the block", "{ const t = useTranslations('main'); }\nconst x = t;\n", 0),
    ("optional forms", _component("  return t?.('title') + t.rich?.('title', {}) + t?.markup('title');"), 3),
    ("second argument", _component("  return t('title', { n: 1 }) + t.rich(`title`, { b: (c) => c });"), 2),
    ("hook word in a comment", "// call useTranslations('x') inside\nimport { useTranslations } from 'next-intl';\n", 0),
    ("hook names allowed", "import {\n  useLocale,\n  useTranslations,\n} from 'next-intl';\n"
                           "export { getTranslations } from 'next-intl/server';\n"
                           "type T = ReturnType<typeof useTranslations>;\n", 0),
]


@pytest.mark.parametrize("src, count", [(s, n) for _, s, n in _CLEAN], ids=[i for i, *_ in _CLEAN])
def test_the_guard_leaves_these_alone(src, count):
    """MUTATION, each red: the raw text scanned instead of the blanked one (calls in comments
    count); `.has` checked; a binding's scope made the whole file; the outermost live binding
    picked instead of the innermost; `?.` dropped from the call pattern (a call is missed); the
    alias pattern's look-behind dropped (operators); its next-line continuation check dropped,
    or whitespace taken out of its refused set (continued rows); the same-block condition of an
    alias dropped (parameter shadows); an alias recorded with no live binding (after the
    block)."""
    scan = _key_uses(src)
    assert _problems(scan, _CATALOGUE) == []
    assert len(scan.uses) == count, scan.uses


# ------------------------------------------------------------------ the TypeScript checker

_CHECKER_SCRIPT = r"""
const path = require('path');
const req = require('module').createRequire(path.join(process.argv[1], 'package.json'));
const ts = req('typescript');
const items = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const texts = new Map(items);
const host = {
  getSourceFile: (f, lang) => texts.has(f) ? ts.createSourceFile(f, texts.get(f), lang, true) : undefined,
  getDefaultLibFileName: () => '/lib.d.ts', writeFile: () => {}, getCurrentDirectory: () => '/',
  getDirectories: () => [], fileExists: (f) => texts.has(f), readFile: (f) => texts.get(f),
  directoryExists: () => false, getCanonicalFileName: (f) => f, useCaseSensitiveFileNames: () => true,
  getNewLine: () => '\n',
};
const program = ts.createProgram({rootNames: items.map(([f]) => f), host, options: {
  noResolve: true, noLib: true, allowJs: true, types: [], jsx: ts.JsxEmit.Preserve}});
const checker = program.getTypeChecker();
const HOOKS = ['useTranslations', 'getTranslations'];
const METHODS = ['rich', 'markup', 'raw', 'has'];
const out = items.map(([f]) => {
  const sf = program.getSourceFile(f);
  const records = [];
  const namespaceOf = (decl) => {
    if (!decl || !ts.isVariableDeclaration(decl) || !ts.isIdentifier(decl.name)) return null;
    let init = decl.initializer;
    if (init && ts.isAwaitExpression(init)) init = init.expression;
    if (!init || !ts.isCallExpression(init) || !ts.isIdentifier(init.expression)
        || !HOOKS.includes(init.expression.text)) return null;
    if (init.arguments.length === 0) return '';
    const a = init.arguments[0];
    if (init.arguments.length === 1 && ts.isStringLiteral(a)) return a.getText(sf).slice(1, -1);
    return null;
  };
  const visit = (node) => {
    if (ts.isCallExpression(node)) {
      let callee = node.expression, method = '';
      if (ts.isPropertyAccessExpression(callee) && METHODS.includes(callee.name.text)
          && ts.isIdentifier(callee.expression)) {
        method = callee.name.text;
        callee = callee.expression;
      }
      if (ts.isIdentifier(callee)) {
        const sym = checker.getSymbolAtLocation(callee);
        const decl = sym && (sym.declarations || []).find((d) => d.getSourceFile() === sf);
        const ns = namespaceOf(decl);
        if (ns !== null) {
          const line = sf.getLineAndCharacterOfPosition(callee.getStart(sf)).line + 1;
          const a = node.arguments[0];
          let cls = 'dynamic', value = null;
          if (a && (ts.isStringLiteral(a) || ts.isNoSubstitutionTemplateLiteral(a))) {
            cls = 'literal'; value = a.getText(sf).slice(1, -1);
          } else if (a && ts.isTemplateExpression(a)) {
            const head = sf.text.slice(a.head.getStart(sf) + 1, a.head.getEnd() - 2);
            if (head) { cls = 'template'; value = head; }
          }
          records.push([line, ns, method, cls, value]);
        }
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
  return {records, diags: sf.parseDiagnostics.length};
});
process.stdout.write(JSON.stringify(out));
"""


class _Checked(NamedTuple):
    records: list[_Use]
    diags: int


def _checker(items: list[tuple[str, str]]) -> list[_Checked]:
    """The TypeScript checker's records for each (file name, text), in one node process."""
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    raw = subprocess.run(["node", "-e", _CHECKER_SCRIPT, str(WEB)], input=json.dumps(items),
                         capture_output=True, text=True, check=True, encoding="utf-8",
                         timeout=600).stdout
    return [_Checked([_Use(*r) for r in entry["records"]], entry["diags"]) for entry in json.loads(raw)]


def test_the_scanner_matches_typescript_on_every_web_script():
    """Over every web script the scanner's records equal the checker's as a multiset, so the
    named boundaries (a) to (d) are what the counts in the docstring say. MUTATION, each red:
    a binding's scope made the whole file (page.tsx gains the prop-passed calls); `?.(`
    dropped from the call pattern."""
    tree = _tree()
    names = sorted(tree)
    checked = _checker([("/" + rel, tree[rel][0]) for rel in names])
    want = Counter((rel, *use) for rel, entry in zip(names, checked) for use in entry.records)
    got = Counter((rel, *use) for rel in names for use in tree[rel][1].uses)
    assert sum(entry.diags for entry in checked) == 0
    assert sum(want.values()) > _FLOOR
    missing, extra = want - got, got - want
    assert not missing and not extra, (
        "records are (file, line, namespace, method, class, key or template head)\n"
        f"only the checker: {sorted(missing.elements())[:10]}\n"
        f"only the scanner: {sorted(extra.elements())[:10]}")


# ------------------------------------------------------------------ labelled random programs

_NAMES = ("t", "tc", "tMain")
_SPACES = ("main", "common", "a.b", "")
_KEYS = ("k", "a.b", "x_y", "ovNoData", "a-b", "")
# (call suffix after the name, the method it calls)
_FORMS = (("(", ""), ("?.(", ""), (".rich(", "rich"), (".raw(", "raw"), (".markup(", "markup"),
          (".has(", "has"), (".rich?.(", "rich"), ("?.has(", "has"), ("?.raw(", "raw"), (" (", ""))
_JSX_TEXT = ("Hello", "x y", "{v}", "Done.")


class _Gen:
    """One random program and, maintained while it is written, what the scanner must read from
    it: each real call's line, namespace (from a scope stack), method and argument class."""

    def __init__(self, rng: random.Random, tsx: bool):
        self.rng, self.tsx = rng, tsx
        self.parts: list[str] = []
        self.line = 1
        # Per open block: the names bound in it, and the names referenced in it or below it. A
        # name is bound in a block only before any reference to it there, so no call precedes
        # its binding (boundary (c)).
        self.scopes: list[tuple[dict[str, str], set[str]]] = [({}, set())]
        self.labels: list[_Use] = []
        self.serial = 0

    def emit(self, text: str) -> None:
        self.parts.append(text)
        self.line += text.count("\n")

    def uid(self) -> int:
        self.serial += 1
        return self.serial

    def argument(self) -> tuple[str, str, str | None]:
        rng = self.rng
        k = rng.randint(0, 11)
        key = rng.choice(_KEYS)
        q = rng.choice("'\"")
        if k <= 2:
            return f"{q}{key}{q}", "literal", key
        if k == 3:
            return f"`{key}`", "literal", key
        if k == 4:
            return f"/* c */ {q}{key}{q} /* d */, {{ n: 1 }}", "literal", key
        if k == 5:
            head = rng.choice(("phase.", "role_", "a$"))
            return f"`{head}${{x}}.{key}`", "template", head
        return rng.choice((
            ("x", "dynamic", None), (f"c ? {q}a{q} : {q}b{q}", "dynamic", None),
            (f"{q}{key}{q} + x", "dynamic", None), ("`${x}.tail`", "dynamic", None),
            ("`a${x}` + y", "dynamic", None), (f"(({q}{key}{q}))", "dynamic", None),
            ("", "dynamic", None), (f"{q}a{q} as K", "dynamic", None),
        ))

    def call_text(self) -> tuple[str, str, str]:
        """A call of a pool name, labelled if a binding of that name is live."""
        rng = self.rng
        live = sorted({n for bound, _ in self.scopes for n in bound})
        name = rng.choice(live) if live and rng.random() < 0.75 else rng.choice(_NAMES + ("tx",))
        suffix, method = rng.choice(_FORMS)
        arg, cls, value = self.argument()
        for _, seen in self.scopes:
            seen.add(name)
        ns = next((bound[name] for bound, _ in reversed(self.scopes) if name in bound), None)
        tail = ", { b: (c) => c })" if method == "rich" and arg and "," not in arg else ")"
        return name + suffix + arg + tail, ns, (method, cls, value)

    def call(self, prefix: str, suffix: str) -> None:
        text, ns, (method, cls, value) = self.call_text()
        self.emit(prefix)
        if ns is not None:
            self.labels.append(_Use(self.line, ns, method, cls, value))
        self.emit(text + suffix)

    def decoy(self) -> None:
        rng = self.rng
        name = rng.choice(_NAMES)
        i = self.uid()
        self.emit(rng.choice((
            f"// {name}('k') and {name}.rich('k')\n",
            f"/* {name}('k')\n   {name}?.('k') */\n",
            f"const s{i} = \"{name}('k')\";\n",
            f"const s{i} = '{name}(\"k\")';\n",
            f"const s{i} = `text {name}('k')`;\n",
            f"const r{i} = /{name}\\('k'\\)/g;\n",
            f"obj.{name}('k');\n",
            f"obj. {name}('k');\n",
            f"obj?.\n  {name}.rich('k');\n",
            f"obj /* c */ . {name}('k');\n",
            f"x{name}('k');\n",
        )))

    def bind(self, in_function: bool) -> None:
        bound, seen = self.scopes[-1]
        free = [n for n in _NAMES if n not in bound and n not in seen]
        if not free:
            return
        rng = self.rng
        name = rng.choice(free)
        ns = rng.choice(_SPACES)
        q = rng.choice("'\"")
        arg = f"{q}{ns}{q}" if ns or rng.random() < 0.3 else ""
        hook = "await getTranslations" if in_function and rng.random() < 0.3 else "useTranslations"
        self.emit(f"{rng.choice(('const', 'let'))} {name} = {hook}({arg});\n")
        bound[name] = ns

    def block(self, depth: int, in_function: bool) -> None:
        rng = self.rng
        i = self.uid()
        k = rng.randint(0, 3)
        if k == 0:
            opening, closing, in_function = f"async function f{i}(a) {{\n", "}\n", True
        elif k == 1:
            opening, closing, in_function = f"const f{i} = async () => {{\n", "};\n", True
        elif k == 2:
            opening, closing = "if (a) {\n", "}\n"
        else:
            opening, closing = "{\n", "}\n"
        self.emit(opening)
        self.scopes.append(({}, set()))
        self.body(depth + 1, in_function)
        _, seen = self.scopes.pop()
        self.scopes[-1][1].update(seen)
        self.emit(closing)

    def statement(self, depth: int, in_function: bool) -> None:
        rng = self.rng
        k = rng.randint(0, 10 if self.tsx else 9)
        i = self.uid()
        if k <= 1:
            self.bind(in_function)
        elif k in (2, 10):
            self.call("", ";\n")
        elif k == 3:
            self.call(f"const v{i} = ", ";\n")
        elif k == 4:
            self.emit(f"const s{i} = `a ")
            self.call("${", "} b`;\n")
        elif k == 5:
            self.emit(f"const o{i} = {{ a: {{ b: [1, 2] }}, c: `x${{ {{ d: 1 }}.d }}y`, e: ")
            self.call("", " };\n")
        elif k == 6:
            self.decoy() if rng.random() < 0.7 else self.call(f"const a{i} = [1, ...", "];\n")
        elif k in (7, 8) and depth < 3:
            self.block(depth, in_function)
        elif k == 9 and self.tsx:
            self.emit(f"const el{i} = (<div title=\"t('k')\">{rng.choice(_JSX_TEXT)}")
            self.call("{", f"}}<p>{rng.choice(_JSX_TEXT)}</p></div>);\n")
        else:
            self.call("", ";\n")

    def body(self, depth: int, in_function: bool) -> None:
        for _ in range(self.rng.randint(2, 7)):
            self.statement(depth, in_function)


def _draws() -> list[tuple[str, str, list[_Use]]]:
    """(file suffix, program, the labelled uses) per draw."""
    rng = random.Random(_SEED)
    out = []
    for _ in range(_DRAWS):
        tsx = rng.random() < 0.5
        gen = _Gen(rng, tsx)
        gen.emit("export {};\n")  # a module, so a draw's top-level names stay in its own file
        gen.body(0, False)
        out.append(("tsx" if tsx else "ts", "".join(gen.parts), gen.labels))
    return out


def test_key_scanner_fuzz():
    """Seeded labelled programs: the scanner reads exactly the labelled calls, with their line,
    namespace, method and argument class, and no unrecognized hook. MUTATION, each red: the
    outermost live binding instead of the innermost; a binding's scope ended at the brace after
    its block's; a literal accepted when `+` follows it."""
    bad = []
    real = 0
    for _, src, labels in _draws():
        real += len(labels)
        scan = _key_uses(src)
        if scan.uses != labels or scan.unrecognized or scan.aliases:
            bad.append((src, labels, scan))
    assert real > 3 * _DRAWS, f"only {real} real calls in {_DRAWS} draws: the generator degraded"
    assert not bad, f"{len(bad)} of {_DRAWS} draws differ, the first:\n{bad[0][0]}\nwant {bad[0][1]}\ngot {bad[0][2]}"


def test_key_scanner_matches_typescript_fuzz():
    """The same programs through the TypeScript checker: its records equal the labels (so the
    generator is right) and the scanner's. At most 10 % of the draws may be discarded for a
    parse error, so the generator cannot degrade silently. MUTATION, each red: the three of
    the test above."""
    draws = _draws()
    checked = _checker([(f"/d/{i}.{kind}", src) for i, (kind, src, _) in enumerate(draws)])
    discarded = 0
    bad = []
    for (_, src, labels), entry in zip(draws, checked):
        if entry.diags:
            discarded += 1
            continue
        if entry.records != labels or _key_uses(src).uses != entry.records:
            bad.append((src, labels, entry.records))
    assert discarded < _DRAWS / 10, f"{discarded} of {_DRAWS} draws do not parse"
    assert not bad, f"{len(bad)} of {_DRAWS} draws differ, the first:\n{bad[0][0]}\nlabels {bad[0][1]}\nchecker {bad[0][2]}"


# The named boundaries (c) and (d), one shape each, with the scanner's current (wrong) reading.
# A row whose reading changes, or that the checker starts to read the same way, means the
# boundary is gone: drop it from the module docstring and from here.
_BOUNDARY_SHAPES = [
    ("c", "parameter shadowing", "export function A() {\n  const t = useTranslations('main');\n"
                                 "  const f = (t) => t('x');\n}\n",
     [_Use(3, "main", "", "literal", "x")]),
    ("c", "call before its binding", "export function A() {\n  const f = () => t('x');\n"
                                     "  const t = useTranslations('main');\n}\n", []),
    ("c", "var in a block", "export function A() {\n  if (a) { var t = useTranslations('main'); }\n"
                            "  return t('x');\n}\n", []),
    ("d", "quote in JSX text", "export function A() {\n  const t = useTranslations('main');\n"
                               "  return <p>it's {t('x')}</p>;\n}\n", []),
]


@pytest.mark.parametrize("src, reading", [(s, r) for _, _, s, r in _BOUNDARY_SHAPES],
                         ids=[f"{b} {i}" for b, i, _, _ in _BOUNDARY_SHAPES])
def test_the_boundary_shapes_are_still_boundaries(src, reading):
    """The scanner still reads each shape as pinned, and the checker still reads it otherwise.
    MUTATION: a pinned reading made the checker's (the parameter row read as nothing) - red."""
    assert _key_uses(src).uses == reading
    (entry,) = _checker([("/b/shape.tsx", src)])
    assert entry.diags == 0
    assert entry.records != reading, "the checker reads it the same way: the boundary is gone"


def _nested(n: int) -> str:
    """N nested functions, each binding its own name and calling it, closed by N braces."""
    opening = "".join(f"function f{i}() {{\n  const t{i} = useTranslations('main');\n  t{i}('k');\n"
                      for i in range(n))
    return opening + "}\n" * n


def test_the_scan_is_linear_in_nested_bindings():
    """Pinned by growth: 2000 nested bindings cost at most 8x of 500 (linear is 4x, quadratic
    16x), timed by process time. Measured: 0.05 s for 2000 (150 KB) here; a forward walk per
    binding for its scope end took 13 s. MUTATION: that walk instead of the one pass - red."""
    from command_cost import best_cpu_time, cpu_clock_step

    small, large = _nested(500), _nested(2000)
    assert len(_key_uses(large).uses) == 2000
    short = max(best_cpu_time(lambda: _key_uses(small)), 4 * cpu_clock_step())
    long = best_cpu_time(lambda: _key_uses(large), bound=8 * short)
    assert long <= 8 * short, (short, long)
