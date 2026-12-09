# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The kinds of a background request are named in ONE place, `vaf/core/thinking_requests.py`.

A request's kind decides whether it is chased, followed up, counted by the ask back-off, and how
the main agent's pickup frames a reply. Those decisions used to be five literal comparisons in
three modules, so a new kind had to be taught to each of them by hand - the first notice kind was
chased like a question because one place still compared against the old literal.

The guard below refuses a comparison of a kind-bearing expression against a kind literal anywhere
in `vaf/` outside the registry. The one deliberate exception is the relevance rung's own brake,
which counts that rung only.

MUTATION: put `_unchased = (req.get("kind") or "") == "relevance"` back into
`deliver_tracked_message` -> the scan names it."""
import ast
import sys
from pathlib import Path

import vaf.core.thinking_requests as tr

_VAF = Path(tr.__file__).resolve().parents[1]
_REGISTRY = Path(tr.__file__).resolve()
_KIND_LITERALS = {tr.KIND_GETTO, tr.KIND_RELEVANCE, tr.KIND_INBOX, tr.KIND_MEMORY_TIDY}
# (file, enclosing function): counts its own rung only, on purpose.
_ALLOWED = {("core/thinking_mode.py", "relevance_watch_allowed")}


def _literals(node) -> set:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        out = set()
        for elt in node.elts:
            out |= _literals(elt)
        return out
    return set()


def _mentions_kind(node, src: str) -> bool:
    seg = ast.get_source_segment(src, node) or ""
    return "kind" in seg.lower()


def _violations():
    found = []
    for path in sorted(_VAF.rglob("*.py")):
        if path.resolve() == _REGISTRY:
            continue
        src = path.read_text(encoding="utf-8")
        if not any(f'"{k}"' in src or f"'{k}'" in src for k in _KIND_LITERALS):
            continue
        tree = ast.parse(src)
        rel = path.relative_to(_VAF).as_posix()
        stack = []

        class V(ast.NodeVisitor):
            def visit_FunctionDef(self, node):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Compare(self, node):
                operands = [node.left, *node.comparators]
                lits = set()
                for op in operands:
                    lits |= _literals(op) & _KIND_LITERALS
                if lits and any(_mentions_kind(op, src) for op in operands if not _literals(op)):
                    if not any((rel, fn) in _ALLOWED for fn in stack):
                        found.append(f"{rel}:{node.lineno} compares a kind against {sorted(lits)}")
                self.generic_visit(node)

        V().visit(tree)
    return found


def test_no_kind_literal_is_compared_outside_the_registry():
    bad = _violations()
    assert not bad, ("kind literals compared outside vaf/core/thinking_requests.py - use its "
                     "constants or helpers:\n" + "\n".join(bad))


def test_the_scan_sees_a_comparison_when_one_is_there(tmp_path, monkeypatch):
    """The guard must not be vacuous: a planted comparison is reported."""
    pkg = tmp_path / "vaf"
    (pkg / "core").mkdir(parents=True)
    (pkg / "core" / "planted.py").write_text(
        'def f(req):\n    return (req.get("kind") or "") == "inbox"\n', encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_VAF", pkg)
    assert _violations() == ["core/planted.py:2 compares a kind against ['inbox']"]


def test_the_registry_partitions_the_kinds():
    assert tr.FYI_KINDS == {"relevance", "inbox"}
    assert tr.UNCHASED_KINDS == tr.FYI_KINDS | {"memory_tidy"}
    assert tr.ASK_KINDS == {"", "getto"}
    assert not (tr.ASK_KINDS & tr.UNCHASED_KINDS)
    assert tr.is_ask(None) and tr.is_ask("") and tr.is_ask(" getto ")
    assert tr.is_fyi("inbox") and not tr.is_fyi("memory_tidy")
    assert tr.is_unchased("memory_tidy") and not tr.is_unchased("")
